"""ABANDONED_BRANCH -- clean, unowned, and nothing has happened in it for a while. INFO.

INFO on purpose. This is the one rule whose input is genuinely ambiguous: a branch nobody
has touched for a fortnight is just as likely to be merged and forgotten as to be work that
was dropped. It earns a line of output, never an alarm.

Time is measured against ``Snapshot.created_at``, never a live clock, so replaying an old
snapshot reports what was true when it was taken rather than what is true now.
"""

from __future__ import annotations

from ...model import Ownership, OwnershipState, Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import age_days, describe_claim, leaf

KIND = RiskKind.ABANDONED_BRANCH
SEVERITY = RiskSeverity.INFO

ABANDONED_MIN_AGE_DAYS = 14.0
"""Days since the last commit before a clean, unowned worktree is called abandoned.

A fortnight is longer than any plausible pause in an active agent workflow -- a branch
parked over a weekend, a week off -- and short enough to still surface things genuinely
dropped. Because the severity is INFO, the cost of the threshold being wrong is one extra
line of output rather than a false alarm, which is why it is set by judgement and stated
here rather than tuned.
"""


def evaluate(snapshot: Snapshot) -> list[Risk]:
    risks: list[Risk] = []
    for worktree in sorted(snapshot.worktrees, key=lambda w: w.path):
        if worktree.is_primary:
            # The repository's own checkout being old and clean is the normal resting state
            # of every repository on the machine, not an abandoned branch.
            continue
        if worktree.is_prunable or not worktree.exists_on_disk:
            # Already reported, more specifically, as PRUNABLE_WORKTREE.
            continue
        state = worktree.state
        if not state.is_known or state.is_dirty:
            continue
        ownership = snapshot.ownership_for(worktree.path)
        if ownership is None or ownership.state is not OwnershipState.UNCLAIMED:
            # UNKNOWN ownership is not UNCLAIMED, here for the same reason as in the
            # DIRTY_UNCLAIMED rule.
            continue
        if ownership.owner_alive is True:
            continue
        if state.last_commit_at is None or not state.last_commit_at.is_available:
            continue
        last_commit = state.last_commit_at.value
        if last_commit is None:
            continue
        age = age_days(snapshot.created_at, last_commit)
        if age is None or age < ABANDONED_MIN_AGE_DAYS:
            continue
        risks.append(_risk(snapshot, worktree, ownership, age))
    return risks


def _risk(snapshot: Snapshot, worktree: Worktree, ownership: Ownership, age: float) -> Risk:
    state = worktree.state
    days = int(age)
    evidence = [
        f"worktree {worktree.path}: branch={worktree.branch.render()}",
        "working tree clean: 0 modified, 0 staged, 0 untracked",
        f"last commit {state.last_commit_at.render() if state.last_commit_at else '-'}",
        f"snapshot taken {snapshot.created_at.isoformat()} ({days} days later)",
        f"threshold: {ABANDONED_MIN_AGE_DAYS:.0f} days",
        describe_claim(ownership),
    ]
    if state.ahead is not None and state.ahead.is_available:
        evidence.append(f"ahead={state.ahead.render()}")

    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{leaf(worktree.path)} has been idle for {days} days",
        explanation=(
            f"No live process owns {worktree.path}, its working tree is clean, and its last "
            f"commit was {days} days before this snapshot was taken. Nothing is at stake here; "
            "it is a candidate for cleanup, not a problem."
        ),
        subjects=(worktree.path,),
        evidence=tuple(evidence),
        suggested_action=(
            "Nothing to do if the branch has already merged. rollcall does not delete branches "
            "or worktrees."
        ),
    )
