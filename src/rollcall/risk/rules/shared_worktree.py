"""SHARED_WORKTREE -- two or more live sessions hold one worktree. CRITICAL.

The only rule here that can silently destroy work. Two agents editing one working copy do
not coordinate: each reads the file, each writes it back, the second write wins, and
neither agent is told that anything happened. Every other risk in this package costs a
rebase or a wasted branch; this one costs the work itself, which is why it outranks even
uncommitted changes nobody owns.
"""

from __future__ import annotations

from ...model import Ownership, OwnershipState, Risk, RiskKind, RiskSeverity, Snapshot, Worktree
from ._common import bounded_list, changed_paths, describe_claim, describe_session, leaf

KIND = RiskKind.SHARED_WORKTREE
SEVERITY = RiskSeverity.CRITICAL


def evaluate(snapshot: Snapshot) -> list[Risk]:
    worktrees = {w.path: w for w in snapshot.worktrees}
    risks: list[Risk] = []
    for ownership in sorted(snapshot.ownerships, key=lambda o: o.worktree_path):
        if not _is_shared(ownership):
            continue
        risks.append(_risk(snapshot, ownership, worktrees.get(ownership.worktree_path)))
    return risks


def _is_shared(ownership: Ownership) -> bool:
    """SHARED state, or competing claims against an owner that is not known to be dead.

    A stale ``competing`` list hanging off an owner whose process has exited is not a live
    collision -- that worktree is UNCLAIMED, and the DIRTY_UNCLAIMED rule is the one that
    should speak about it. Requiring the recorded owner to be confirmed alive is what stops
    this CRITICAL from firing on a dead session's leftovers.
    """
    if ownership.state is OwnershipState.SHARED:
        return True
    return bool(ownership.competing) and ownership.owner_alive is True


def _claimants(ownership: Ownership) -> tuple[str, ...]:
    named = [sid for sid in (ownership.session_id, *ownership.competing) if sid]
    return tuple(sorted(set(named)))


def _risk(snapshot: Snapshot, ownership: Ownership, worktree: Worktree | None) -> Risk:
    path = ownership.worktree_path
    claimants = _claimants(ownership)
    count = len(claimants)

    evidence: list[str] = [f"worktree {path}", describe_claim(ownership)]
    if worktree is not None:
        evidence.append(f"branch={worktree.branch.render()} head={worktree.head.render()}")
    if claimants:
        evidence.extend(describe_session(snapshot, sid) for sid in claimants)
    else:
        # SHARED with nobody named is still reportable -- the correlator's own record is the
        # evidence -- but the user must be told the claimants could not be enumerated rather
        # than left to assume the list was empty by accident.
        evidence.append("claimant session ids were not recorded on the ownership entry")
    if ownership.explanation:
        evidence.append(f"correlator: {ownership.explanation}")
    if worktree is not None and worktree.state.is_known and worktree.state.is_dirty:
        changed = changed_paths(worktree)
        evidence.append(f"{len(changed)} uncommitted file(s): {bounded_list(changed)}")

    who = f"{count} live sessions" if count >= 2 else "More than one live session"
    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{who} hold {leaf(path)}",
        explanation=(
            f"{path} is claimed by more than one live session at once. Neither agent sees the "
            "other's writes as anything but an unexplained change on disk, so the second write "
            "wins and the first agent's edit is gone without a message."
        ),
        subjects=(path, *claimants),
        evidence=tuple(evidence),
        suggested_action=(
            "Decide which session keeps this worktree and give the other its own checkout. "
            "rollcall reports this only; it never stops, moves or kills anything."
        ),
    )
