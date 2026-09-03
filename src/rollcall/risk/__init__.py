"""Layer 4 -- the risk engine. OWNER: implementation agent 4.

``evaluate`` is a pure function of a Snapshot: same snapshot in, same risks out, no clock,
no filesystem, no network. That is what makes every rule testable from a fixture.

The rules themselves live one per module under ``rules/``; ``engine`` runs them and orders
the result; ``health`` turns the result into the four categorical answers. What each rule
fires on, what it deliberately refuses to fire on, and every threshold it uses are written
up in ``docs/risks.md``.
"""

from __future__ import annotations

from ..model import Health, Risk, Snapshot
from . import engine, health

__all__ = ["evaluate", "health_for_worktree", "overall_health"]


def evaluate(snapshot: Snapshot) -> list[Risk]:
    """Return risks, most severe first. Every risk carries the evidence that produced it."""
    return engine.evaluate(snapshot)


def health_for_worktree(snapshot: Snapshot, worktree_path: str) -> Health:
    """Categorical, never numeric: the inputs do not support a score out of 100."""
    return health.health_for_worktree(snapshot, worktree_path)


def overall_health(snapshot: Snapshot) -> Health:
    return health.overall_health(snapshot)
