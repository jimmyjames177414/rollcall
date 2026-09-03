"""Categorical health for a worktree and for the machine.

Four answers and no fifth: OK, ATTENTION, AT_RISK, UNKNOWN. A percentage was cut in the
product thesis because the inputs do not support that precision -- ownership is a claim with
a confidence, liveness is a pid plus a create-time match, dirtiness is a file count -- and
combining those into a single number would invent a precision none of them have. There is no
internal numeric form of this either; the enum is the representation.

UNKNOWN is a real answer and is never a default. Reporting a worktree whose git state could
not be read as healthy is the failure mode that matters here: it is the one that would make
a developer trust a clean-looking table over the changes actually sitting on their disk.
"""

from __future__ import annotations

from ..model import Health, OwnershipState, Risk, RiskSeverity, Snapshot, Worktree
from .engine import evaluate

__all__ = ["health_for_worktree", "overall_health"]

_AT_RISK_SEVERITIES = frozenset({RiskSeverity.CRITICAL, RiskSeverity.HIGH})
_ERROR_NOTE_LEVEL = "error"


def health_for_worktree(snapshot: Snapshot, worktree_path: str) -> Health:
    """Health of one worktree, judged from the risks that name it.

    Uses ``snapshot.risks`` when the snapshot already carries them -- that is what the CLI
    and the web UI are showing, so health cannot disagree with the table beside it -- and
    evaluates the rules otherwise. Both paths are the same pure function of the same
    snapshot.
    """
    return _health_for_worktree(snapshot, worktree_path, _risks(snapshot))


def overall_health(snapshot: Snapshot) -> Health:
    """Health of the machine: the worst thing found, or UNKNOWN if the read was incomplete."""
    risks = _risks(snapshot)
    severities = {risk.severity for risk in risks}
    if severities & _AT_RISK_SEVERITIES:
        return Health.AT_RISK
    if RiskSeverity.MEDIUM in severities:
        return Health.ATTENTION
    if any(note.level == _ERROR_NOTE_LEVEL for note in snapshot.notes):
        # A collector failed outright, so the absence of findings is not evidence of health.
        return Health.UNKNOWN
    if any(
        _health_for_worktree(snapshot, worktree.path, risks) is Health.UNKNOWN
        for worktree in snapshot.worktrees
    ):
        return Health.UNKNOWN
    return Health.OK


def _health_for_worktree(snapshot: Snapshot, worktree_path: str, risks: list[Risk]) -> Health:
    worktree = _worktree(snapshot, worktree_path)
    if worktree is None:
        return Health.UNKNOWN

    severities = {risk.severity for risk in risks if worktree_path in risk.subjects}
    # Known trouble outranks unknown inputs: a shared worktree whose git could not be read is
    # still a shared worktree, and saying UNKNOWN there would bury the more serious fact.
    if severities & _AT_RISK_SEVERITIES:
        return Health.AT_RISK
    if RiskSeverity.MEDIUM in severities:
        return Health.ATTENTION

    if not worktree.state.is_known:
        return Health.UNKNOWN
    ownership = snapshot.ownership_for(worktree_path)
    if ownership is None or ownership.state is OwnershipState.UNKNOWN:
        return Health.UNKNOWN

    # INFO findings -- an idle branch, say -- deliberately land here. If everything the
    # engine has to say about a worktree is informational, it is OK, and ATTENTION keeps
    # meaning something.
    return Health.OK


def _risks(snapshot: Snapshot) -> list[Risk]:
    if snapshot.risks:
        return list(snapshot.risks)
    return evaluate(snapshot)


def _worktree(snapshot: Snapshot, worktree_path: str) -> Worktree | None:
    for worktree in snapshot.worktrees:
        if worktree.path == worktree_path:
            return worktree
    return None
