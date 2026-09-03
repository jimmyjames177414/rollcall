"""rollcall -- a read-only roll call of the AI coding agents running on this machine.

Reads three sources that no other tool joins: the OS process table, provider session
metadata, and git worktree state. The join answers one question the single-source tools
structurally cannot -- *who owns this work, and are they still alive?*

Nothing in this package writes to a repository, launches an agent, or sends anything over
a network.
"""

from __future__ import annotations

from .model import (
    ActivityEvent,
    AgentProcess,
    CollectionNote,
    Health,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Repository,
    Risk,
    RiskKind,
    RiskSeverity,
    Session,
    SessionKind,
    SessionState,
    Snapshot,
    UsageMetric,
    WorkingState,
    Worktree,
)
from .provenance import Observed, Provenance
from .version import __version__

__all__ = [
    "ActivityEvent",
    "AgentProcess",
    "CollectionNote",
    "Health",
    "Observed",
    "Ownership",
    "OwnershipBasis",
    "OwnershipState",
    "Provenance",
    "ProviderCapabilities",
    "Repository",
    "Risk",
    "RiskKind",
    "RiskSeverity",
    "Session",
    "SessionKind",
    "SessionState",
    "Snapshot",
    "UsageMetric",
    "WorkingState",
    "Worktree",
    "__version__",
]
