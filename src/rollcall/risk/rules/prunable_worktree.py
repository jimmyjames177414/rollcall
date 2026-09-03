"""PRUNABLE_WORKTREE -- git has a worktree registration whose directory is gone. MEDIUM.

Anthropic documents this accumulating in normal use: deleting a session in Agent View is
meant to remove the worktree it created, some deletes leave the directory behind, and
directories git no longer recognises never appear in ``git worktree list`` at all -- so the
remedy in the vendor's own docs is to remove them by hand.

The suggested action therefore names ``git worktree remove`` and ``git worktree prune``.
That is advice text and nothing else: this tool executes no git subcommand that writes, and
a test in the repository greps the source to prove it.
"""

from __future__ import annotations

from ...model import Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import describe_claim, has_live_owner, leaf

KIND = RiskKind.PRUNABLE_WORKTREE
SEVERITY = RiskSeverity.MEDIUM


def evaluate(snapshot: Snapshot) -> list[Risk]:
    risks: list[Risk] = []
    for worktree in sorted(snapshot.worktrees, key=lambda w: w.path):
        if not (worktree.is_prunable or not worktree.exists_on_disk):
            continue
        risks.append(_risk(snapshot, worktree))
    return risks


def _risk(snapshot: Snapshot, worktree: Worktree) -> Risk:
    reasons = []
    if worktree.is_prunable:
        reasons.append("git reports the registration as prunable")
    if not worktree.exists_on_disk:
        reasons.append("the directory was not found on disk")

    evidence = [
        f"worktree {worktree.path}: branch={worktree.branch.render()}",
        f"repository {worktree.repo_root}",
        f"is_prunable={worktree.is_prunable} exists_on_disk={worktree.exists_on_disk}",
    ]
    ownership = snapshot.ownership_for(worktree.path)
    if ownership is not None:
        evidence.append(describe_claim(ownership))
        if has_live_owner(ownership):
            evidence.append(
                "a live session still claims this path, so the directory went away underneath it"
            )
    if worktree.is_locked:
        evidence.append("the worktree is locked, so git will refuse to prune it until unlocked")

    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"Leftover worktree registration for {leaf(worktree.path)}",
        explanation=(
            f"{worktree.path} is registered against {worktree.repo_root} but "
            + " and ".join(reasons)
            + ". Registrations like this accumulate as agent sessions come and go, and the "
            "documented remedy is to remove them by hand."
        ),
        subjects=(worktree.path,),
        evidence=tuple(evidence),
        suggested_action=(
            f"Once you are sure nothing there is needed: `git worktree remove {worktree.path}`, "
            f"or `git worktree prune` in {worktree.repo_root}. rollcall only reports this -- it "
            "never runs either command."
        ),
    )
