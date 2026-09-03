"""STALE_BASE -- a live worktree has drifted well behind its base branch. MEDIUM."""

from __future__ import annotations

from ...model import Ownership, Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import describe_claim, has_live_owner, leaf

KIND = RiskKind.STALE_BASE
SEVERITY = RiskSeverity.MEDIUM

STALE_BASE_MIN_COMMITS_BEHIND = 20
"""Commits behind base before this is worth a line of output.

Twenty, not five and not two hundred. Below roughly this, a rebase is usually mechanical and
warning about it would put a row on the table for every worktree on any repository with an
active main branch, which is how a warning column becomes wallpaper. Well above it, the
agent working in that worktree is reasoning about a version of the codebase that no longer
exists, and that is worth interrupting for.

The number is deliberately coarse and named rather than inlined, because commit count is a
weak proxy for divergence: one repository-wide reformat is one commit, and twenty typo fixes
are twenty. It buys a hint, not a measurement, and docs/risks.md says so.
"""


def evaluate(snapshot: Snapshot) -> list[Risk]:
    risks: list[Risk] = []
    for worktree in sorted(snapshot.worktrees, key=lambda w: w.path):
        state = worktree.state
        if not state.is_known:
            continue
        ownership = snapshot.ownership_for(worktree.path)
        if ownership is None or not has_live_owner(ownership):
            continue
        if state.behind is None or not state.behind.is_available:
            continue
        behind = state.behind.value
        if behind is None or behind < STALE_BASE_MIN_COMMITS_BEHIND:
            continue
        risks.append(_risk(worktree, ownership, behind))
    return risks


def _risk(worktree: Worktree, ownership: Ownership, behind: int) -> Risk:
    state = worktree.state
    base = state.base_branch.render() if state.base_branch is not None else "-"
    ahead = state.ahead.render() if state.ahead is not None else "-"

    evidence = [
        f"worktree {worktree.path}: branch={worktree.branch.render()}",
        f"behind={behind} ahead={ahead} base={base}",
        f"threshold: behind >= {STALE_BASE_MIN_COMMITS_BEHIND} commits",
        describe_claim(ownership),
    ]
    if state.behind is not None:
        evidence.append(
            f"behind provenance={state.behind.provenance.value} source={state.behind.source}"
        )

    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{leaf(worktree.path)} is {behind} commits behind {base}",
        explanation=(
            f"A live session is working in {worktree.path}, which is {behind} commits behind "
            f"{base}. The longer it runs, the more of that work is written against code that "
            "has already changed."
        ),
        subjects=(worktree.path,),
        evidence=tuple(evidence),
        suggested_action=(
            "Rebase or merge the base branch in when the session reaches a safe point. "
            "rollcall does not run git commands that write."
        ),
    )
