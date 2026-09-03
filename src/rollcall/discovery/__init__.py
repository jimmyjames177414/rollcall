"""Layer 1 -- process and provider-session discovery. OWNER: implementation agent 1.

The three functions below are the entire contract with the rest of the system. Their
signatures are fixed by the principal architect; their bodies delegate to ``processes`` and
to the provider adapters in ``providers/``.

Two invariants hold across everything in this package. Nothing raises: a provider CLI that
is missing, slow, broken or lying becomes a ``CollectionNote`` and a capability of
``False``, because one bad provider must not cost the user the rest of the roll call.
And nothing is invented: a value a provider does not expose is ``unavailable(...)``, never
a zero and never a plausible default.
"""

from __future__ import annotations

from ..config import Config
from ..model import AgentProcess, CollectionNote, ProviderCapabilities, Session
from .processes import discover_processes as _discover_processes
from .processes import is_alive as _is_alive
from .providers.claude import claude_project_roots, resolve_project_dir
from .providers.codex import codex_recent_cwds
from .providers.registry import adapters_for

__all__ = [
    "claude_project_roots",
    "codex_recent_cwds",
    "discover_processes",
    "discover_sessions",
    "is_alive",
    "resolve_project_dir",
]


def discover_processes(config: Config) -> tuple[list[AgentProcess], list[CollectionNote]]:
    """Find live coding-agent processes. Cross-platform. Never raises for a process that
    vanished mid-scan -- that is the normal case, not an error."""
    return _discover_processes(config)


def discover_sessions(
    config: Config, processes: list[AgentProcess]
) -> tuple[list[Session], list[ProviderCapabilities], list[CollectionNote]]:
    """Ask every available provider adapter for its sessions, and declare what each adapter
    can actually do. A capability set with everything True is a bug."""
    sessions: list[Session] = []
    capabilities: list[ProviderCapabilities] = []
    notes: list[CollectionNote] = []
    for adapter in adapters_for(config):
        try:
            found, adapter_notes = adapter.discover(config, processes)
        except Exception as exc:
            found, adapter_notes = (
                [],
                [
                    CollectionNote(
                        "error",
                        f"provider:{adapter.name}",
                        f"adapter failed: {type(exc).__name__}: {exc}",
                    )
                ],
            )
        sessions.extend(found)
        notes.extend(adapter_notes)
        # After discover(), so an adapter reports the capability it actually had this run
        # rather than the one it hoped for.
        capabilities.append(adapter.capabilities())
    return sessions, capabilities, notes


def is_alive(pid: int, create_time: float | None = None) -> bool:
    """Liveness, pid-reuse safe.

    A pid on its own is not an identity. If ``create_time`` is given it must match the live
    process within a small tolerance, otherwise this returns False: the original process is
    gone and something else has inherited its number.
    """
    return _is_alive(pid, create_time)
