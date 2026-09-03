"""rollcall must never modify a repository it observes.

This is the one property whose failure would make the tool worse than useless. It reads
working directories that live agents are actively using: an invocation that takes
``index.lock`` or refreshes the on-disk index interferes with an agent mid-edit, and a
subcommand that writes could destroy work no one has committed. "We were careful" is not a
control, so the guarantee is asserted four ways, each of which catches what the others miss.

1. **Source text.** No write-capable git subcommand appears anywhere in the layer.
2. **Call sites.** Every git invocation goes through :mod:`rollcall.gitscan.gitcmd`, and
   every argument list is one the module's own read-only allowlist accepts.
3. **Runtime.** The helper prepends ``--no-optional-locks`` to every invocation it makes,
   and refuses a write invocation even when one is constructed dynamically -- which is the
   case the source grep cannot see.
4. **Observed effect.** A real scan over a real repository leaves the index files and the
   reported status byte-for-byte as they were.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

from conftest import requires_git
from rollcall.config import Config
from rollcall.errors import ContractError
from rollcall.gitscan import correlate_ownership, discover_repositories, gitcmd

GITSCAN_DIR = Path(__file__).resolve().parents[1] / "src" / "rollcall" / "gitscan"

WRITE_SUBCOMMANDS = (
    "commit",
    "add",
    "checkout",
    "reset",
    "clean",
    "push",
    "merge",
    "rebase",
    "stash",
    "prune",
    "gc",
    "fetch",
    "pull",
    "switch",
    "restore",
    "apply",
    "am",
    "cherry-pick",
    "revert",
    "update-ref",
    "update-index",
    "gui",
    "init",
    "clone",
    "mv",
    "rm",
)

# Words that cannot appear in this layer even in prose, because they have no read-only
# meaning here. ``commit`` and ``add`` are excluded from this tier and covered by the string
# literal tier below: they are ordinary English and ordinary Python (``last_commit_at``,
# ``list.append``), so a bare word search on them would only teach the reader to ignore it.
PROSE_BANNED = (
    "checkout",
    "reset",
    "push",
    "rebase",
    "stash",
    "prune",
    "fetch",
    "pull",
    "switch",
    "restore",
    "cherry-pick",
    "update-ref",
    "update-index",
)


def gitscan_sources() -> list[Path]:
    found = sorted(GITSCAN_DIR.glob("*.py"))
    assert found, "no gitscan sources found -- the guarantee below would be vacuous"
    return found


# ------------------------------------------------------------------ 1. source text


@pytest.mark.parametrize("path", gitscan_sources(), ids=lambda p: p.name)
def test_no_write_subcommand_word_appears(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for word in PROSE_BANNED:
        assert not re.search(rf"\b{re.escape(word)}\b", text), (
            f"{path.name} mentions the write-capable git subcommand {word!r}"
        )


@pytest.mark.parametrize("path", gitscan_sources(), ids=lambda p: p.name)
def test_no_write_subcommand_string_literal(path: Path) -> None:
    """No string literal in the layer equals a write-capable subcommand.

    Exact equality rather than substring: ``"prunable"`` is a porcelain field name and
    ``last_commit_at`` is an attribute, while a literal ``"add"`` could only ever be an
    argument to git.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert node.value not in WRITE_SUBCOMMANDS, (
                f"{path.name}:{node.lineno} contains the literal {node.value!r}"
            )


# ------------------------------------------------------------------ 2. call sites


@pytest.mark.parametrize("path", gitscan_sources(), ids=lambda p: p.name)
def test_only_gitcmd_starts_a_process(path: Path) -> None:
    """Nothing outside the helper may start a subprocess.

    Centralisation is what makes ``--no-optional-locks`` impossible to forget, so a second
    process-spawning site anywhere in the layer defeats the whole design.
    """
    text = path.read_text(encoding="utf-8")
    if path.name == "gitcmd.py":
        assert "subprocess.run" in text
        return
    for forbidden in ("subprocess", "os.system", "os.popen", "Popen", "os.exec"):
        assert forbidden not in text, f"{path.name} spawns processes outside gitcmd ({forbidden})"


@pytest.mark.parametrize("path", gitscan_sources(), ids=lambda p: p.name)
def test_every_invocation_is_a_literal_the_allowlist_accepts(path: Path) -> None:
    """Every ``run_git`` call passes a literal argument list, and that list is read-only.

    Requiring a literal is deliberate: a computed argument list could not be checked here,
    so the shape that cannot be audited is not permitted in the first place.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    calls = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name != "run_git":
            continue
        calls += 1
        assert node.args, f"{path.name}:{node.lineno} run_git with no argument list"
        literal = node.args[0]
        assert isinstance(literal, (ast.List, ast.Tuple)), (
            f"{path.name}:{node.lineno} run_git argument list is not a literal"
        )
        args = [e.value if isinstance(e, ast.Constant) else "<computed>" for e in literal.elts]
        gitcmd.assert_read_only([str(a) for a in args])
    if path.name in ("repos.py", "status.py", "worktrees.py"):
        assert calls, f"{path.name} was expected to invoke git and did not"


def test_allowlist_contains_no_write_form() -> None:
    for subcommand, required in gitcmd.ALLOWED_INVOCATIONS.items():
        assert subcommand not in WRITE_SUBCOMMANDS
        for form in required or ():
            assert form not in WRITE_SUBCOMMANDS


# ------------------------------------------------------------------ 3. runtime


@pytest.mark.parametrize(
    "args",
    [
        ["rev-parse", "--git-common-dir"],
        ["worktree", "list", "--porcelain"],
        ["status", "--porcelain=v2", "--branch", "-z"],
        ["log", "-1", "--format=%cI"],
        ["rev-list", "--left-right", "--count", "main...HEAD"],
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/"],
        ["config", "--get-regexp", "^remote\\..*\\.url$"],
    ],
)
def test_no_optional_locks_is_always_first(
    args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv: list[str], **kwargs: object) -> _Proc:
        seen.append(argv)
        return _Proc()

    monkeypatch.setattr(gitcmd.subprocess, "run", fake_run)
    gitcmd.run_git(args, cwd="/somewhere")
    assert len(seen) == 1
    argv = seen[0]
    assert argv[1] == gitcmd.NO_OPTIONAL_LOCKS, argv
    assert argv[2:4] == ["-C", "/somewhere"], argv
    assert argv[4:] == args, argv


def test_no_optional_locks_is_present_without_a_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(
        gitcmd.subprocess, "run", lambda argv, **kw: (seen.append(argv), _Proc())[1]
    )
    gitcmd.run_git(["rev-parse", "--git-common-dir"])
    assert seen[0][1] == gitcmd.NO_OPTIONAL_LOCKS
    assert "-C" not in seen[0]


@pytest.mark.parametrize("subcommand", WRITE_SUBCOMMANDS)
def test_write_invocations_are_refused_at_runtime(subcommand: str) -> None:
    """Refused before a process starts, even when the caller built the list dynamically."""
    with pytest.raises(ContractError):
        gitcmd.run_git([subcommand, "--anything"])


@pytest.mark.parametrize(
    "args",
    [
        ["worktree", "add", "/tmp/x"],
        ["worktree", "remove", "/tmp/x"],
        ["worktree", "repair"],
        ["config", "--replace-all", "user.name", "x"],
        ["config", "user.name", "x"],
        ["--exec-path=/tmp", "status"],
        [],
    ],
)
def test_write_forms_of_read_subcommands_are_refused(args: list[str]) -> None:
    with pytest.raises(ContractError):
        gitcmd.run_git(args)


# ------------------------------------------------------------------ 4. observed effect


@requires_git
def test_a_real_scan_changes_nothing(git_repo_with_worktrees: Path, monkeypatch) -> None:
    """The load-bearing test: scan a real repository and prove nothing moved.

    ``.git/index`` is the file a careless ``git status`` rewrites, and every linked worktree
    has its own. Their modification times are recorded before the scan and compared after,
    alongside git's own view of the working tree.
    """
    repo = git_repo_with_worktrees
    trees = [
        repo,
        repo.parent / "wt" / "clean",
        repo.parent / "wt" / "dirty",
        repo.parent / "wt" / "ahead",
    ]

    def read_status(path: Path) -> str:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout

    before_status = {str(t): read_status(t) for t in trees}
    index_files = [*sorted(repo.glob(".git/**/index")), repo / ".git" / "index"]
    index_files = [p for p in index_files if p.is_file()]
    assert index_files, "expected at least one index file to guard"
    before_mtimes = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in index_files}

    monkeypatch.chdir(repo)
    config = Config(roots=(str(repo),), scan_provider_history=False, scan_process_cwds=False)
    repositories, worktrees, _ = discover_repositories(config, [], [])
    correlate_ownership(worktrees, [], [])
    assert repositories and worktrees

    after_mtimes = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in index_files}
    after_status = {str(t): read_status(t) for t in trees}
    assert after_mtimes == before_mtimes, "a scan wrote to a git index"
    assert after_status == before_status, "a scan changed the working tree"
