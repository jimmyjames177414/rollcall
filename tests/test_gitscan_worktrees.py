"""Parsing ``git worktree list --porcelain``, and reading it from a real repository.

The porcelain annotations are parsed individually because they mean different things.
``prunable`` in particular is a *git* fact -- git can no longer find the working tree -- and
is deliberately not the same as UNCLAIMED, which is a fact about agents. A worktree can be
prunable and owned (an agent deleted the directory out from under itself), or present and
unowned, and conflating the two would produce confident nonsense in both directions.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from conftest import make_working_state, requires_git
from rollcall.gitscan.worktrees import build_worktree, list_worktrees, parse_worktree_porcelain

PORCELAIN = """\
worktree /home/dev/repos/thing
HEAD 1111111111111111111111111111111111111111
branch refs/heads/main

worktree /home/dev/repos/thing/.claude/worktrees/poc
HEAD 2222222222222222222222222222222222222222
branch refs/heads/dev/poc

worktree /home/dev/repos/thing/wt/detached
HEAD 3333333333333333333333333333333333333333
detached

worktree /home/dev/repos/thing/wt/held
HEAD 4444444444444444444444444444444444444444
branch refs/heads/dev/held
locked on a removable drive

worktree /home/dev/repos/thing/wt/gone
HEAD 5555555555555555555555555555555555555555
branch refs/heads/dev/gone
prunable gitdir file points to non-existent location

worktree /home/dev/repos/thing/mirror.git
bare
"""


def test_every_record_is_parsed() -> None:
    records = parse_worktree_porcelain(PORCELAIN)
    assert [Path(r.path).name for r in records] == [
        "thing",
        "poc",
        "detached",
        "held",
        "gone",
        "mirror.git",
    ]


def test_the_first_record_is_the_primary_worktree() -> None:
    """git lists the main worktree first; nothing else identifies it."""
    records = parse_worktree_porcelain(PORCELAIN)
    assert records[0].is_primary
    assert not any(r.is_primary for r in records[1:])


def test_the_branch_ref_prefix_is_stripped() -> None:
    records = parse_worktree_porcelain(PORCELAIN)
    assert records[0].branch == "main"
    assert records[1].branch == "dev/poc"


def test_a_detached_worktree_reports_no_branch() -> None:
    detached = parse_worktree_porcelain(PORCELAIN)[2]
    assert detached.is_detached
    assert detached.branch is None


def test_a_lock_keeps_its_reason() -> None:
    held = parse_worktree_porcelain(PORCELAIN)[3]
    assert held.is_locked
    assert held.lock_reason == "on a removable drive"


def test_a_prunable_worktree_keeps_gits_reason() -> None:
    gone = parse_worktree_porcelain(PORCELAIN)[4]
    assert gone.is_prunable
    assert gone.prune_reason == "gitdir file points to non-existent location"
    assert not gone.is_locked


def test_a_bare_repository_is_flagged() -> None:
    bare = parse_worktree_porcelain(PORCELAIN)[5]
    assert bare.is_bare
    assert bare.branch is None
    assert bare.head is None


def test_a_lock_with_no_reason_is_still_a_lock() -> None:
    records = parse_worktree_porcelain(
        "worktree /home/dev/x\nHEAD " + "9" * 40 + "\nbranch refs/heads/main\nlocked\n"
    )
    assert records[0].is_locked
    assert records[0].lock_reason is None


def test_empty_output_parses_to_nothing() -> None:
    assert parse_worktree_porcelain("") == []


def test_a_trailing_record_without_a_blank_line_is_kept() -> None:
    records = parse_worktree_porcelain("worktree /home/dev/x\nHEAD " + "9" * 40)
    assert len(records) == 1
    assert records[0].path == "/home/dev/x"


# ------------------------------------------------------------------ model building


def test_a_detached_head_is_unavailable_rather_than_blank() -> None:
    record = parse_worktree_porcelain(PORCELAIN)[2]
    worktree = build_worktree(record, "/home/dev/repos/thing", make_working_state())
    assert not worktree.branch.is_available
    assert worktree.branch.value is None
    assert worktree.branch.note == "detached HEAD"


def test_a_worktree_git_remembers_but_disk_does_not_is_marked_absent() -> None:
    record = parse_worktree_porcelain(PORCELAIN)[4]
    worktree = build_worktree(record, "/home/dev/repos/thing", make_working_state())
    assert worktree.is_prunable
    assert not worktree.exists_on_disk


# ------------------------------------------------------------------ against real git


@requires_git
def test_a_real_repository_lists_its_worktrees(git_repo_with_worktrees: Path) -> None:
    records, result = list_worktrees(str(git_repo_with_worktrees), timeout_s=10.0)
    assert result.ok
    assert [Path(r.path).name for r in records] == ["repo", "ahead", "clean", "dirty"]
    assert records[0].is_primary
    assert records[1].branch == "feature/ahead"
    assert not any(r.is_prunable for r in records)


@requires_git
def test_deleting_a_worktree_directory_makes_git_call_it_prunable(
    git_repo_with_worktrees: Path,
) -> None:
    """The orphan signal that costs nothing: git itself noticing the directory is gone.

    This is evidence about git's bookkeeping, not about agents, and the ownership layer
    keeps the two apart.
    """
    shutil.rmtree(git_repo_with_worktrees.parent / "wt" / "clean")
    records, result = list_worktrees(str(git_repo_with_worktrees), timeout_s=10.0)
    assert result.ok
    gone = next(r for r in records if Path(r.path).name == "clean")
    assert gone.is_prunable
    assert gone.prune_reason
    worktree = build_worktree(gone, str(git_repo_with_worktrees), make_working_state())
    assert not worktree.exists_on_disk


@requires_git
def test_listing_a_directory_that_is_not_a_repository_reports_the_failure(tmp_path: Path) -> None:
    records, result = list_worktrees(str(tmp_path), timeout_s=10.0)
    assert records == []
    assert not result.ok
    assert result.error
