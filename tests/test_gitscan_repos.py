"""Repository identity, metadata, and the end-to-end discovery pass.

The grouping question is the interesting one. A linked worktree is indistinguishable from an
independent repository if you only look at the working directory: it has a ``.git`` entry,
git works inside it, and its branch differs. Grouping by working directory would report one
repository per worktree, which is the confusion this tool is supposed to remove. The
worktrees of a repository are exactly the paths that agree on ``--git-common-dir``, and the
first test below asserts precisely that.

Where a test needs repository state the read-only rules forbid creating -- a remote, a
published default branch -- it writes the underlying file directly. That is a file write in
a temporary directory, not a git invocation, and it keeps the ban on write subcommands
intact.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from conftest import requires_git
from rollcall.config import Config
from rollcall.gitscan import discover_repositories
from rollcall.gitscan.repos import build_repository, default_branch, remotes, resolve_repo
from rollcall.gitscan.roots import path_key
from rollcall.provenance import Provenance


def _config(root: Path, **kw: object) -> Config:
    base: dict[str, object] = {
        "roots": (str(root),),
        "scan_cwd": False,
        "scan_process_cwds": False,
        "scan_provider_history": False,
        "max_depth": 1,
    }
    base.update(kw)
    return Config(**base)  # type: ignore[arg-type]


# ------------------------------------------------------------------------ identity


@requires_git
def test_a_repository_resolves_to_its_common_directory(git_repo: Path) -> None:
    identity, limitation = resolve_repo(str(git_repo), timeout_s=10.0)
    assert identity is not None
    assert limitation is None
    assert identity.common_dir == path_key(str(git_repo / ".git"))


@requires_git
def test_every_worktree_resolves_to_the_same_repository(git_repo_with_worktrees: Path) -> None:
    """The grouping key. Without it, four worktrees would be reported as four repositories."""
    paths = [
        git_repo_with_worktrees,
        git_repo_with_worktrees.parent / "wt" / "clean",
        git_repo_with_worktrees.parent / "wt" / "dirty",
        git_repo_with_worktrees.parent / "wt" / "ahead",
    ]
    keys = {resolve_repo(str(p), timeout_s=10.0)[0].common_dir for p in paths}  # type: ignore[union-attr]
    assert len(keys) == 1


@requires_git
def test_a_subdirectory_resolves_to_its_repository(git_repo: Path) -> None:
    nested = git_repo / "deep" / "deeper"
    nested.mkdir(parents=True)
    identity, _ = resolve_repo(str(nested), timeout_s=10.0)
    assert identity is not None
    assert identity.common_dir == path_key(str(git_repo / ".git"))


def test_a_directory_that_is_not_a_repository_resolves_to_nothing(tmp_path: Path) -> None:
    """And says nothing about it: most candidate directories are not repositories."""
    assert resolve_repo(str(tmp_path), timeout_s=10.0) == (None, None)


@requires_git
def test_a_repository_that_could_not_be_read_in_time_becomes_a_note(git_repo: Path) -> None:
    """A scan that ran out of budget must not look identical to an empty machine.

    ``timeout_s`` is the only thing standing between a slow filesystem and a hang, so it
    has to be both honoured and *reported* -- a repository silently dropped for want of
    budget is indistinguishable from one that does not exist.
    """
    identity, limitation = resolve_repo(str(git_repo), timeout_s=0.000001)
    assert identity is None
    assert limitation is not None and "could not be read within" in limitation

    _, _, notes = discover_repositories(_config(git_repo, timeout_s=0.000001), [], [])
    assert any(n.level == "limitation" and "could not be read" in n.message for n in notes)


# ------------------------------------------------------------------------ metadata


@requires_git
def test_the_repository_takes_its_name_from_its_root(git_repo: Path) -> None:
    repository = build_repository(str(git_repo), str(git_repo), timeout_s=10.0)
    assert repository.root == str(git_repo)
    assert repository.name == "repo"


@requires_git
def test_a_default_branch_with_no_remote_is_estimated_and_says_so(git_repo: Path) -> None:
    """A conventional name is a convention, not a fact, so it is never labelled OBSERVED."""
    branch = default_branch(str(git_repo), timeout_s=10.0)
    assert branch.value == "main"
    assert branch.provenance is Provenance.ESTIMATED
    assert branch.note


@requires_git
def test_a_default_branch_published_by_a_remote_is_observed(git_repo: Path) -> None:
    head = git_repo / ".git" / "refs" / "remotes" / "origin"
    head.mkdir(parents=True)
    (head / "main").write_text((git_repo / ".git" / "refs" / "heads" / "main").read_text())
    (head / "HEAD").write_text("ref: refs/remotes/origin/main\n")
    _write_remote(git_repo, "https://example.invalid/dev/thing.git")
    branch = default_branch(str(git_repo), timeout_s=10.0)
    assert branch.value == "main"
    assert branch.provenance is Provenance.OBSERVED


@requires_git
def test_a_repository_with_no_remote_reports_no_remotes(git_repo: Path) -> None:
    assert remotes(str(git_repo), timeout_s=10.0) == ()


@requires_git
def test_credentials_embedded_in_a_remote_url_are_removed(git_repo: Path) -> None:
    """A snapshot can be written to disk, served over HTTP and pasted into a bug report."""
    _write_remote(git_repo, "https://dev:hunter2@example.invalid/dev/thing.git")
    found = remotes(str(git_repo), timeout_s=10.0)
    assert found == (("origin", "https://[REDACTED]@example.invalid/dev/thing.git"),)
    assert "hunter2" not in found[0][1]


# ------------------------------------------------------------------------ end to end


@requires_git
def test_discovery_reports_one_repository_and_all_of_its_worktrees(
    git_repo_with_worktrees: Path,
) -> None:
    repositories, worktrees, notes = discover_repositories(_config(git_repo_with_worktrees), [], [])
    assert [r.name for r in repositories] == ["repo"]
    assert [Path(w.path).name for w in worktrees] == ["repo", "ahead", "clean", "dirty"]
    assert sum(w.is_primary for w in worktrees) == 1
    root = path_key(str(git_repo_with_worktrees))
    assert all(path_key(w.repo_root) == root for w in worktrees)
    assert notes == []


@requires_git
def test_discovery_carries_working_state_for_each_worktree(
    git_repo_with_worktrees: Path,
) -> None:
    _, worktrees, _ = discover_repositories(_config(git_repo_with_worktrees), [], [])
    by_name = {Path(w.path).name: w for w in worktrees}
    assert not by_name["clean"].state.is_dirty
    assert by_name["dirty"].state.is_dirty
    assert by_name["dirty"].state.change_count == 2
    assert by_name["ahead"].state.ahead is not None
    assert by_name["ahead"].state.ahead.value == 1
    assert all(w.state.error is None for w in worktrees)


@requires_git
def test_a_process_working_directory_is_enough_to_find_a_repository(
    git_repo_with_worktrees: Path,
) -> None:
    """Zero-config discovery: an agent is, by definition, somewhere."""
    from conftest import make_process

    config = Config(
        scan_cwd=False, scan_provider_history=False, scan_process_cwds=True, max_depth=0
    )
    repositories, worktrees, _ = discover_repositories(
        config, [make_process(cwd=str(git_repo_with_worktrees.parent / "wt" / "dirty"))], []
    )
    assert [r.name for r in repositories] == ["repo"]
    assert len(worktrees) == 4


@requires_git
def test_two_unrelated_repositories_are_reported_separately(git_repo: Path, tmp_path: Path) -> None:
    """Grouping must not over-collapse either: separate repositories stay separate."""
    second = tmp_path / "second"
    shutil.copytree(git_repo, second)
    repositories, worktrees, _ = discover_repositories(
        Config(
            roots=(str(git_repo), str(second)),
            scan_cwd=False,
            scan_provider_history=False,
            scan_process_cwds=False,
            max_depth=0,
        ),
        [],
        [],
    )
    assert sorted(r.name for r in repositories) == ["repo", "second"]
    assert len(worktrees) == 2


@requires_git
def test_a_directory_holding_an_empty_git_entry_is_not_a_repository(tmp_path: Path) -> None:
    (tmp_path / "hollow" / ".git").mkdir(parents=True)
    repositories, worktrees, _ = discover_repositories(_config(tmp_path / "hollow"), [], [])
    assert repositories == []
    assert worktrees == []


def test_discovery_of_nothing_produces_nothing(tmp_path: Path) -> None:
    """``rollcall`` on a machine with no repositories exits with an empty answer, not a crash."""
    repositories, worktrees, notes = discover_repositories(_config(tmp_path), [], [])
    assert repositories == []
    assert worktrees == []
    assert notes == []


def _write_remote(repo: Path, url: str) -> None:
    config = repo / ".git" / "config"
    config.write_text(config.read_text() + f'[remote "origin"]\n\turl = {url}\n')
