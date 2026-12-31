"""Working-copy state, parsed from ``--porcelain=v2`` and read from real repositories.

Two properties are load-bearing.

**Unreadable is not the same as unmodified.** If git cannot be read in a worktree,
:class:`~rollcall.model.WorkingState` says so through ``error``. Reporting such a worktree as
having no changes would hide the exact case rollcall exists to surface: work sitting
somewhere nobody is looking.

**Unknown is not zero.** A worktree with no upstream has no ahead/behind count. That is
reported UNAVAILABLE with a reason, never as ``0``, because a rendered zero is
indistinguishable from "up to date" and would be a lie by layout.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import _git, requires_git
from rollcall.gitscan import status
from rollcall.gitscan.gitcmd import GitResult
from rollcall.gitscan.status import StatusInfo, parse_status_porcelain_v2, read_working_state
from rollcall.provenance import Provenance


def z(*records: str) -> str:
    return "".join(r + "\x00" for r in records)


# ------------------------------------------------------------------------ parsing


def test_a_worktree_with_no_changes_parses_to_nothing() -> None:
    info = parse_status_porcelain_v2(z("# branch.oid " + "a" * 40, "# branch.head main"))
    assert info.branch == "main"
    assert info.staged == () and info.modified == () and info.untracked == ()


def test_a_modified_file_is_not_reported_as_staged() -> None:
    info = parse_status_porcelain_v2(
        z(
            "# branch.head main",
            "1 .M N... 100644 100644 100644 " + "a" * 40 + " " + "a" * 40 + " src.txt",
        )
    )
    assert info.modified == ("src.txt",)
    assert info.staged == ()


def test_a_staged_file_is_not_reported_as_modified() -> None:
    info = parse_status_porcelain_v2(
        z(
            "# branch.head main",
            "1 A. N... 000000 100644 100644 " + "0" * 40 + " " + "b" * 40 + " new.txt",
        )
    )
    assert info.staged == ("new.txt",)
    assert info.modified == ()


def test_a_file_both_staged_and_further_modified_appears_in_both() -> None:
    info = parse_status_porcelain_v2(
        z(
            "# branch.head main",
            "1 MM N... 100644 100644 100644 " + "a" * 40 + " " + "b" * 40 + " src.txt",
        )
    )
    assert info.staged == ("src.txt",)
    assert info.modified == ("src.txt",)


def test_untracked_files_are_kept_separate() -> None:
    info = parse_status_porcelain_v2(z("# branch.head main", "? new.txt", "! ignored.txt"))
    assert info.untracked == ("new.txt",)


def test_a_path_containing_a_space_survives() -> None:
    """The reason ``-z`` is used: a quoted path would corrupt the file list."""
    info = parse_status_porcelain_v2(z("# branch.head main", "? my notes.md"))
    assert info.untracked == ("my notes.md",)


def test_a_renamed_entry_consumes_its_source_path() -> None:
    """A ``2`` record is followed by a second NUL-terminated field for the original path.

    Missing that would leave the source path in the stream, where it would be parsed as the
    start of the next entry and produce a phantom file.
    """
    info = parse_status_porcelain_v2(
        z(
            "# branch.head main",
            "2 R. N... 100644 100644 100644 " + "a" * 40 + " " + "a" * 40 + " R100 new-name.txt",
            "old-name.txt",
            "? after.txt",
        )
    )
    assert info.staged == ("new-name.txt",)
    assert info.untracked == ("after.txt",)


def test_an_unmerged_entry_is_reported() -> None:
    info = parse_status_porcelain_v2(
        z(
            "# branch.head main",
            "u UU N... 100644 100644 100644 100644 "
            + " ".join([("a" * 40), ("b" * 40), ("c" * 40)])
            + " conflicted.txt",
        )
    )
    assert info.unmerged == ("conflicted.txt",)


def test_ahead_and_behind_come_from_the_branch_header() -> None:
    info = parse_status_porcelain_v2(
        z(
            "# branch.head dev/x",
            "# branch.upstream origin/dev/x",
            "# branch.ab +3 -2",
        )
    )
    assert (info.ahead, info.behind) == (3, 2)
    assert info.upstream == "origin/dev/x"


def test_a_missing_branch_ab_line_is_unknown_and_never_zero() -> None:
    """git omits ``# branch.ab`` entirely when the branch has no upstream.

    That is the normal state of a branch created by ``git worktree add -b``, so it is the
    common case rather than an edge one. Defaulting the absent line to 0/0 would report
    every fresh worktree as up to date with its base and hide the stale-base risk
    completely. Verbatim output from git 2.34.1 for such a worktree:
    """
    info = parse_status_porcelain_v2(
        z(
            "# branch.oid 9e8c17313a64762ce8ff34a80fb9a9d3ef2f0773",
            "# branch.head fix/oauth-refresh",
            "? src/auth.ts",
        )
    )
    assert info.branch == "fix/oauth-refresh"
    assert info.untracked == ("src/auth.ts",)
    assert info.upstream is None
    assert info.ahead is None and info.behind is None
    assert (info.ahead, info.behind) != (0, 0)


def test_a_detached_head_is_recognised() -> None:
    info = parse_status_porcelain_v2(z("# branch.oid " + "a" * 40, "# branch.head (detached)"))
    assert info.is_detached
    assert info.branch is None


def test_a_branch_with_no_commits_is_recognised() -> None:
    info = parse_status_porcelain_v2(z("# branch.oid (initial)", "# branch.head main"))
    assert info.is_initial
    assert info.oid is None


# ------------------------------------------------------------------ against real git


@requires_git
def test_a_worktree_with_no_local_changes_reads_as_unmodified(
    git_repo_with_worktrees: Path,
) -> None:
    state = read_working_state(
        str(git_repo_with_worktrees.parent / "wt" / "clean"),
        default_branch="main",
        timeout_s=10.0,
    )
    assert state.error is None
    assert not state.is_dirty
    assert state.change_count == 0


@requires_git
def test_a_dirty_worktree_reports_its_modified_and_untracked_files(
    git_repo_with_worktrees: Path,
) -> None:
    state = read_working_state(
        str(git_repo_with_worktrees.parent / "wt" / "dirty"),
        default_branch="main",
        timeout_s=10.0,
    )
    assert state.dirty_files == ("src.txt",)
    assert state.untracked_files == ("new.txt",)
    assert state.is_dirty
    assert state.change_count == 2


@requires_git
def test_commits_ahead_of_the_default_branch_are_counted(git_repo_with_worktrees: Path) -> None:
    """No upstream is configured, which is the normal state of an agent's worktree.

    The count against the local default branch is real, but it measures a different thing
    from a tracking-branch count, so it is labelled DERIVED and names the branch it used.
    """
    state = read_working_state(
        str(git_repo_with_worktrees.parent / "wt" / "ahead"),
        default_branch="main",
        timeout_s=10.0,
    )
    assert state.ahead is not None and state.behind is not None
    assert (state.ahead.value, state.behind.value) == (1, 0)
    assert state.ahead.provenance is Provenance.DERIVED
    assert state.base_branch is not None and state.base_branch.value == "main"
    assert "no upstream" in (state.ahead.note or "")


@requires_git
def test_no_upstream_and_no_other_base_is_unavailable_not_zero(
    git_repo_with_worktrees: Path,
) -> None:
    state = read_working_state(str(git_repo_with_worktrees), default_branch="main", timeout_s=10.0)
    assert state.ahead is not None
    assert state.ahead.provenance is Provenance.UNAVAILABLE
    assert state.ahead.value is None
    assert state.ahead.note


@requires_git
def test_the_repositorys_own_worktrees_are_not_its_changes(git_repo: Path) -> None:
    """Without `.claude/` in .gitignore the main folder was "1 uncommitted file, no owner"."""
    for name in ("one", "two"):
        _git(git_repo, "worktree", "add", "-q", f".claude/worktrees/{name}", "-b", name)
    nested = [str(git_repo / ".claude" / "worktrees" / name) for name in ("one", "two")]

    def untracked() -> tuple[str, ...]:
        return read_working_state(
            str(git_repo), default_branch="main", timeout_s=10.0, nested=nested
        ).untracked_files

    assert untracked() == ()
    (git_repo / ".claude" / "settings.json").write_text("{}")
    assert untracked() == (".claude/",), "a real file beside them must not disappear with them"
    (git_repo / "notes.txt").write_text("x")
    assert set(untracked()) == {".claude/", "notes.txt"}


@requires_git
def test_the_last_commit_time_is_read(git_repo_with_worktrees: Path) -> None:
    state = read_working_state(str(git_repo_with_worktrees), default_branch="main", timeout_s=10.0)
    assert state.last_commit_at is not None
    assert isinstance(state.last_commit_at.value, datetime)


def test_a_commit_time_in_utc_is_read_the_way_newer_git_writes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """git used to end a UTC time in "+00:00" and now ends it in "Z"."""
    answer = GitResult(ok=True, stdout="2026-09-04T16:29:19Z\n", stderr="", returncode=0)
    monkeypatch.setattr(status, "run_git", lambda *a, **k: answer)
    stamp = status._last_commit_at("/repo", StatusInfo(), 1.0)
    assert stamp.value == datetime(2026, 9, 4, 16, 29, 19, tzinfo=timezone.utc)


@requires_git
def test_a_directory_that_is_not_a_repository_is_an_error_not_a_no_change_result(
    tmp_path: Path,
) -> None:
    state = read_working_state(str(tmp_path), default_branch=None, timeout_s=10.0)
    assert state.error is not None
    assert not state.is_known
    assert not state.is_dirty


def test_a_missing_directory_is_an_error_not_a_no_change_result(tmp_path: Path) -> None:
    """A worktree git still lists but whose directory is gone. Never reported unmodified."""
    state = read_working_state(str(tmp_path / "deleted"), default_branch="main", timeout_s=10.0)
    assert state.error is not None and "not on disk" in state.error
    assert not state.is_known
    assert state.ahead is not None and state.ahead.value is None


@requires_git
def test_a_timeout_is_reported_rather_than_waited_on(tmp_path: Path) -> None:
    state = read_working_state(str(tmp_path), default_branch=None, timeout_s=0.000001)
    assert state.error is not None
