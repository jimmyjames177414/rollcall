"""Layer 1 -- process and provider-session discovery. OWNER: implementation agent 1.

The two functions below are the entire contract with the rest of the system. Their
signatures are fixed by the principal architect; their bodies are agent 1's.
"""

from __future__ import annotations

from ..config import Config
from ..model import AgentProcess, CollectionNote, ProviderCapabilities, Session

__all__ = ["discover_processes", "discover_sessions", "is_alive"]


def discover_processes(config: Config) -> tuple[list[AgentProcess], list[CollectionNote]]:
    """Find live coding-agent processes. Cross-platform. Never raises for a process that
    vanished mid-scan -- that is the normal case, not an error."""
    raise NotImplementedError


def discover_sessions(
    config: Config, processes: list[AgentProcess]
) -> tuple[list[Session], list[ProviderCapabilities], list[CollectionNote]]:
    """Ask every available provider adapter for its sessions, and declare what each adapter
    can actually do. A capability set with everything True is a bug."""
    raise NotImplementedError


def is_alive(pid: int, create_time: float | None = None) -> bool:
    """Liveness, pid-reuse safe.

    A pid on its own is not an identity. If ``create_time`` is given it must match the live
    process within a small tolerance, otherwise this returns False: the original process is
    gone and something else has inherited its number.
    """
    raise NotImplementedError
