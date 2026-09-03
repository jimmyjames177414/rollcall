"""Terminal rendering. OWNER: implementation agent 5.

Pure: takes a Snapshot, returns a string. No printing, no colour detection side effects, so
the output is testable byte-for-byte.
"""

from __future__ import annotations

from .model import Snapshot

__all__ = ["render_capabilities", "render_risks", "render_summary", "render_table"]


def render_table(snapshot: Snapshot, *, color: bool = True, wide: bool = False) -> str:
    """The default view: one row per worktree, ownership state first."""
    raise NotImplementedError


def render_summary(snapshot: Snapshot, *, color: bool = True) -> str:
    """The headline counts, including the unclaimed count that is the point of the tool."""
    raise NotImplementedError


def render_risks(snapshot: Snapshot, *, color: bool = True) -> str:
    raise NotImplementedError


def render_capabilities(snapshot: Snapshot, *, color: bool = True) -> str:
    """What each provider adapter can and cannot do. Honesty made visible."""
    raise NotImplementedError
