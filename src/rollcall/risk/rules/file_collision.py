"""FILE_COLLISION -- the same file is uncommitted in two live worktrees. HIGH.

Read the honesty note in ``docs/risks.md`` before extending this. In summary: this is
same-file overlap and nothing more. It does not simulate a merge, it does not parse the
files, and it cannot see two edits to different regions of the same file that would merge
cleanly, nor two edits to different files that would not. clash-sh/clash simulates the
actual pairwise merge between worktrees and is strictly stronger on this specific question.
This rule exists because it is free once the ownership join exists, not because it is the
best available answer.
"""

from __future__ import annotations

from ...model import Ownership, Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import bounded_list, changed_paths, describe_claim, has_live_owner, leaf

KIND = RiskKind.FILE_COLLISION

BOTH_UNCOMMITTED_SEVERITY = RiskSeverity.HIGH
"""Both sides hold uncommitted edits to the same path, so both are one commit from a
conflict.

The brief also allows MEDIUM for "one side committed but unmerged", and that branch is
deliberately absent rather than approximated. ``WorkingState`` carries no list of the files
touched by the commits a worktree is ahead by, so the only way to emit MEDIUM today would be
to see ``ahead > 0`` and guess that one of those commits touched this file. A guess dressed
as a warning is the exact failure mode this engine is built to avoid. The model field that
would make it real is named in docs/risks.md.
"""


def evaluate(snapshot: Snapshot) -> list[Risk]:
    live = _live_worktrees(snapshot)
    changed = {worktree.path: frozenset(changed_paths(worktree)) for worktree, _ in live}

    risks: list[Risk] = []
    for index, (worktree_a, ownership_a) in enumerate(live):
        for worktree_b, ownership_b in live[index + 1 :]:
            if worktree_a.path == worktree_b.path:
                continue
            if worktree_a.repo_root != worktree_b.repo_root:
                # Repo-relative paths are only comparable within one repository. Two
                # unrelated projects both holding a modified README.md is not a collision,
                # and reporting it as one would discredit every other row in the table.
                continue
            overlap = sorted(changed[worktree_a.path] & changed[worktree_b.path])
            if not overlap:
                continue
            risks.append(
                _risk(
                    (worktree_a, ownership_a),
                    (worktree_b, ownership_b),
                    overlap,
                )
            )
    return risks


def _live_worktrees(snapshot: Snapshot) -> list[tuple[Worktree, Ownership]]:
    """Worktrees with a live owner and a readable working state, in path order.

    Sorted by path so the pairs -- and therefore the emitted risks -- do not depend on the
    order the collectors happened to produce worktrees in.
    """
    live: list[tuple[Worktree, Ownership]] = []
    for worktree in sorted(snapshot.worktrees, key=lambda w: w.path):
        if not worktree.state.is_known:
            continue
        ownership = snapshot.ownership_for(worktree.path)
        if ownership is None or not has_live_owner(ownership):
            continue
        live.append((worktree, ownership))
    return live


def _risk(
    side_a: tuple[Worktree, Ownership],
    side_b: tuple[Worktree, Ownership],
    overlap: list[str],
) -> Risk:
    worktree_a, ownership_a = side_a
    worktree_b, ownership_b = side_b
    count = len(overlap)

    evidence = [
        f"repository {worktree_a.repo_root}",
        f"worktree {worktree_a.path}: branch={worktree_a.branch.render()}",
        describe_claim(ownership_a),
        f"worktree {worktree_b.path}: branch={worktree_b.branch.render()}",
        describe_claim(ownership_b),
        f"{count} shared repo-relative path(s): {bounded_list(overlap)}",
        "compared as uncommitted changes only (modified, staged and untracked); no merge was simulated",
    ]

    return Risk(
        kind=KIND,
        severity=BOTH_UNCOMMITTED_SEVERITY,
        title=(
            f"{count} file(s) uncommitted in both {leaf(worktree_a.path)} "
            f"and {leaf(worktree_b.path)}"
        ),
        explanation=(
            f"Two live sessions have uncommitted changes to the same {count} path(s) in "
            f"{worktree_a.repo_root}. Whichever branch merges second has to resolve them. This "
            "is same-file overlap only: it does not simulate a merge, so it neither proves a "
            "conflict nor rules one out elsewhere."
        ),
        subjects=tuple(sorted((worktree_a.path, worktree_b.path))),
        evidence=tuple(evidence),
        suggested_action=(
            "Agree which session owns these files before either commits. For an actual "
            "pairwise merge simulation between worktrees, use clash-sh/clash -- it does that "
            "properly and rollcall does not."
        ),
    )
