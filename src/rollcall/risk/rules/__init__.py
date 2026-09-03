"""One module per rule, and the registry that lists them.

A rule is a pure function ``(Snapshot) -> list[Risk]``. It reads only the snapshot handed to
it, raises nothing in normal operation, and returns an empty list when it has nothing
truthful to say -- which is the common case and is not a failure.

The registry order is the order rules run in. It is not the order they are reported in:
``engine.evaluate`` sorts by severity with a content-based tiebreak, so adding a rule here
cannot reshuffle the output of the others.
"""

from __future__ import annotations

from collections.abc import Callable

from ...model import Risk, Snapshot
from . import (
    abandoned_branch,
    dirty_unclaimed,
    file_collision,
    high_context,
    prunable_worktree,
    quota_pressure,
    shared_worktree,
    stale_base,
)

RuleFn = Callable[[Snapshot], list[Risk]]

ALL_RULES: tuple[RuleFn, ...] = (
    shared_worktree.evaluate,
    dirty_unclaimed.evaluate,
    file_collision.evaluate,
    stale_base.evaluate,
    prunable_worktree.evaluate,
    abandoned_branch.evaluate,
    high_context.evaluate,
    quota_pressure.evaluate,
)

__all__ = [
    "ALL_RULES",
    "RuleFn",
    "abandoned_branch",
    "dirty_unclaimed",
    "file_collision",
    "high_context",
    "prunable_worktree",
    "quota_pressure",
    "shared_worktree",
    "stale_base",
]
