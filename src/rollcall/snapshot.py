"""Orchestration: the one place the five layers meet.

Owned by the principal architect. Implementation packages expose exactly the functions
called here and nothing else is wired in. If a layer raises, its absence becomes a
CollectionNote and the rest of the snapshot is still produced -- a partial answer beats a
traceback when the user is trying to find out what is running.
"""

from __future__ import annotations

import dataclasses
import platform
import socket
import time
from datetime import datetime, timezone

from .config import Config
from .model import (
    SNAPSHOT_VERSION,
    AgentProcess,
    CollectionNote,
    Ownership,
    ProviderCapabilities,
    Repository,
    Session,
    Snapshot,
    UsageMetric,
    Worktree,
)
from .version import __version__


def collect(config: Config | None = None) -> Snapshot:
    """Read the machine once and return an immutable Snapshot."""
    cfg = config or Config()
    started = time.monotonic()
    notes: list[CollectionNote] = []

    if cfg.demo:
        from .demo import load_demo_snapshot

        return load_demo_snapshot()

    # --- layer 1: processes and provider sessions ---------------------------------
    processes: list[AgentProcess] = []
    sessions: list[Session] = []
    capabilities: list[ProviderCapabilities] = []
    try:
        from . import discovery

        processes, p_notes = discovery.discover_processes(cfg)
        notes.extend(p_notes)
        sessions, capabilities, s_notes = discovery.discover_sessions(cfg, processes)
        notes.extend(s_notes)
    except Exception as exc:
        notes.append(CollectionNote("error", "discovery", f"{type(exc).__name__}: {exc}"))

    # --- layer 2: git graph and ownership -----------------------------------------
    repositories: list[Repository] = []
    worktrees: list[Worktree] = []
    ownerships: list[Ownership] = []
    try:
        from . import gitscan

        repositories, worktrees, g_notes = gitscan.discover_repositories(cfg, processes, sessions)
        notes.extend(g_notes)
        ownerships, o_notes = gitscan.correlate_ownership(worktrees, sessions, processes)
        notes.extend(o_notes)
    except Exception as exc:
        notes.append(CollectionNote("error", "gitscan", f"{type(exc).__name__}: {exc}"))

    # --- layer 3: usage -----------------------------------------------------------
    usage: list[UsageMetric] = []
    if cfg.include_usage:
        try:
            from . import usage as usage_mod

            usage, u_notes = usage_mod.collect_usage(cfg, sessions, ownerships)
            notes.extend(u_notes)
        except Exception as exc:
            notes.append(CollectionNote("error", "usage", f"{type(exc).__name__}: {exc}"))

    snap = Snapshot(
        version=SNAPSHOT_VERSION,
        created_at=datetime.now(timezone.utc),
        host=_hostname(),
        platform=_platform_string(),
        tool_version=__version__,
        processes=tuple(processes),
        sessions=tuple(sessions),
        repositories=tuple(repositories),
        worktrees=tuple(worktrees),
        ownerships=tuple(ownerships),
        usage=tuple(usage),
        capabilities=tuple(capabilities),
        notes=tuple(notes),
        collect_ms=int((time.monotonic() - started) * 1000),
    )

    # --- layer 4: risk (pure function of the snapshot above) ----------------------
    if cfg.include_risks:
        try:
            from . import risk

            snap = dataclasses.replace(snap, risks=tuple(risk.evaluate(snap)))
        except Exception as exc:
            note = CollectionNote("error", "risk", f"{type(exc).__name__}: {exc}")
            snap = dataclasses.replace(snap, notes=(*snap.notes, note))
    return snap


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return "unknown"


def _platform_string() -> str:
    base = f"{platform.system().lower()}-{platform.machine()}"
    if is_wsl():
        base += "-wsl"
    return base


def is_wsl() -> bool:
    """WSL matters enough to be a first-class fact.

    Under WSL, Windows-side processes are not in ``/proc``, so an agent running in Windows
    Terminal is invisible from here and vice versa. Reporting "0 agents" in that situation
    without saying why would be the tool's worst failure mode.
    """
    if platform.system().lower() != "linux":
        return False
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as fh:
            return "microsoft" in fh.read().lower()
    except OSError:
        return False
