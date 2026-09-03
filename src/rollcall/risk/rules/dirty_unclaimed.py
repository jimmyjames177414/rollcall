"""DIRTY_UNCLAIMED -- uncommitted work that no live process owns. HIGH.

The flagship finding, and the one the whole join exists to produce: it needs the process
table (is the owner alive?), provider session metadata (who was the owner?) and git (is
there anything here?) at the same time. No single-source tool can compute it.

Which is exactly why its false positives matter more than any other rule's. Two are guarded
explicitly:

* **Unreadable git is not a clean tree, and it is not a dirty one either.** If
  ``WorkingState.error`` is set, cleanliness is unknown; claiming uncommitted work would be
  inventing the finding the tool is named for. The rule stays silent and health reports
  UNKNOWN for that worktree.
* **UNKNOWN ownership is not UNCLAIMED.** "We could not tell who owns this" and "nobody owns
  this" are different answers, and conflating them would turn every worktree the correlator
  could not resolve into a headline warning.
"""

from __future__ import annotations

from ...model import OwnershipState, Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import bounded_list, changed_paths, describe_claim, leaf

KIND = RiskKind.DIRTY_UNCLAIMED
SEVERITY = RiskSeverity.HIGH


def evaluate(snapshot: Snapshot) -> list[Risk]:
    risks: list[Risk] = []
    for worktree in sorted(snapshot.worktrees, key=lambda w: w.path):
        state = worktree.state
        if not state.is_known:
            continue
        if not state.is_dirty:
            continue
        ownership = snapshot.ownership_for(worktree.path)
        if ownership is None or ownership.state is not OwnershipState.UNCLAIMED:
            continue
        if ownership.owner_alive is True:
            # A record that says UNCLAIMED and also says the owner is alive contradicts
            # itself. The liveness fact is the more specific one, and this severity is too
            # high to raise on a contradictory record.
            continue
        risks.append(_risk(worktree, describe_claim(ownership)))
    return risks


def _risk(worktree: Worktree, claim: str) -> Risk:
    state = worktree.state
    changed = changed_paths(worktree)
    count = len(changed)
    modified, staged, untracked = (
        len(state.dirty_files),
        len(state.staged_files),
        len(state.untracked_files),
    )

    evidence = [
        f"worktree {worktree.path}",
        f"branch={worktree.branch.render()} head={worktree.head.render()}",
        f"{count} uncommitted path(s): {modified} modified, {staged} staged, {untracked} untracked",
        f"files: {bounded_list(changed)}",
        claim,
        "no live process was found with this worktree as its working directory",
    ]
    if state.last_commit_at is not None and state.last_commit_at.is_available:
        evidence.append(f"last commit at {state.last_commit_at.render()}")
    if state.ahead is not None and state.ahead.is_available:
        evidence.append(f"ahead={state.ahead.render()} behind={_render_behind(worktree)}")

    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{count} uncommitted file(s) in {leaf(worktree.path)} with no live owner",
        explanation=(
            f"{worktree.path} holds {count} uncommitted file(s) "
            f"({modified} modified, {staged} staged, {untracked} untracked) and no live process "
            "owns it. Whatever session made these changes has exited, so nothing is going to "
            "come back and finish them."
        ),
        subjects=(worktree.path,),
        evidence=tuple(evidence),
        suggested_action=(
            "Open the worktree and commit, stash or discard the changes deliberately. "
            "rollcall never writes to a repository."
        ),
    )


def _render_behind(worktree: Worktree) -> str:
    behind = worktree.state.behind
    return behind.render() if behind is not None else "-"
