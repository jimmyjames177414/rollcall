"""Layer 4 -- the risk engine. OWNER: implementation agent 4.

``evaluate`` is a pure function of a Snapshot: same snapshot in, same risks out, no clock,
no filesystem, no network. That is what makes every rule testable from a fixture.
"""

from __future__ import annotations

from ..model import Health, Risk, Snapshot

__all__ = ["evaluate", "health_for_worktree", "overall_health"]


def evaluate(snapshot: Snapshot) -> list[Risk]:
    """Return risks, most severe first. Every risk carries the evidence that produced it."""
    raise NotImplementedError


def health_for_worktree(snapshot: Snapshot, worktree_path: str) -> Health:
    """Categorical, never numeric: the inputs do not support a score out of 100."""
    raise NotImplementedError


def overall_health(snapshot: Snapshot) -> Health:
    raise NotImplementedError
