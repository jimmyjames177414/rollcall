"""Cross-platform discovery of coding-agent processes, and pid-reuse-safe liveness.

Two rules govern everything here.

**A process that vanishes mid-scan is the normal case, not an error.** A roll call of
agents is taken while those agents are starting, exiting and forking; any single-process
failure is swallowed and the scan continues. Only aggregate, actionable limitations become
notes.

**A pid is not an identity.** ``create_time`` is read for every process and is mandatory on
``AgentProcess`` because the flagship finding -- a dirty worktree whose owner is dead --
is worthless if a recycled pid can impersonate the owner.
"""

from __future__ import annotations

import dataclasses
import platform
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

import psutil

from ..config import Config
from ..model import AgentProcess, CollectionNote
from ..redact import redact_argv
from ..snapshot import is_wsl

__all__ = [
    "CREATE_TIME_TOLERANCE_S",
    "KNOWN_AGENTS",
    "AgentSignature",
    "discover_processes",
    "is_alive",
    "match_provider",
]

CREATE_TIME_TOLERANCE_S = 1.0
"""psutil, /proc and the Windows kernel round process start times differently, and a
snapshot may be compared against a value recorded a moment earlier. One second is wide
enough to survive that and far narrower than any realistic pid-recycling window."""

_MAX_ANCESTOR_DEPTH = 24


@dataclasses.dataclass(frozen=True)
class AgentSignature:
    """How one coding-agent CLI is recognised in a process table.

    ``exe_names`` are matched against the basename of the executable, the OS process name
    and the first non-interpreter argument. ``argv_markers`` are substrings of the joined
    command line, and exist for agents that run as ``node <path>/index.js`` where no token
    carries the product name.
    """

    provider: str
    exe_names: tuple[str, ...]
    argv_markers: tuple[str, ...] = ()


KNOWN_AGENTS: tuple[AgentSignature, ...] = (
    AgentSignature(
        "claude",
        exe_names=("claude", "claude-code"),
        argv_markers=("@anthropic-ai/claude-code", "/claude-code/cli.js"),
    ),
    AgentSignature(
        "codex",
        exe_names=("codex", "codex-cli"),
        argv_markers=("@openai/codex", "/codex/bin/"),
    ),
    AgentSignature(
        "gemini",
        exe_names=("gemini", "gemini-cli"),
        argv_markers=("@google/gemini-cli",),
    ),
    AgentSignature(
        "copilot",
        exe_names=("copilot", "copilot-cli", "github-copilot-cli"),
        argv_markers=("@github/copilot",),
    ),
    AgentSignature(
        "opencode",
        exe_names=("opencode", "opencode-ai"),
        argv_markers=("opencode-ai/", "/opencode/bin/"),
    ),
    AgentSignature(
        "aider",
        exe_names=("aider", "aider-chat"),
        argv_markers=("aider.main", "/aider/__main__.py"),
    ),
    AgentSignature(
        "cursor-agent",
        exe_names=("cursor-agent",),
        argv_markers=("cursor-agent",),
    ),
)

_INTERPRETERS = frozenset(
    {
        "node",
        "nodejs",
        "bun",
        "deno",
        "python",
        "python3",
        "pythonw",
        "py",
        "npx",
        "pnpm",
        "yarn",
        "uv",
        "uvx",
        "sh",
        "bash",
        "zsh",
        "env",
    }
)

_STRIPPED_SUFFIXES = (".exe", ".cmd", ".bat", ".ps1", ".js", ".mjs", ".cjs")

_HELPER_MARKERS = (
    "mcp-server",
    "mcp_server",
    "mcp-servers",
    "language-server",
    "lsp-server",
    "tsserver",
)
"""Children worth keeping for tree context. An agent also spawns ``git``, ``rg`` and
``bash`` constantly; those are noise and are dropped."""

_WSL_MESSAGE = (
    "Running under WSL: Windows-side agent processes are not in the Linux process table, "
    "so an agent started in Windows Terminal is invisible here -- and a rollcall run on "
    "Windows cannot see these Linux processes either. Counts on this page are for the "
    "Linux side only."
)

_BASE_ATTRS = ("pid", "ppid", "name", "exe", "cmdline", "cwd", "create_time", "username", "status")


def _proc_attrs() -> list[str]:
    """``Process.terminal`` is POSIX-only and ``as_dict`` rejects an attribute the platform
    does not have, so the list is built from what this psutil actually exposes."""
    attrs = list(_BASE_ATTRS)
    if hasattr(psutil.Process, "terminal"):
        attrs.append("terminal")
    return attrs


# --------------------------------------------------------------------------- matching


def _basename(value: str) -> str:
    text = value.replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1]


def _normalise_token(value: str) -> str:
    token = _basename(value).lower()
    for suffix in _STRIPPED_SUFFIXES:
        if token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    return token


def _candidate_tokens(name: str | None, exe: str | None, cmdline: Sequence[str]) -> set[str]:
    """The identity-bearing tokens of a process.

    ``argv[1]`` is included only when ``argv[0]`` is an interpreter, which is how every
    npm-installed agent appears: ``node /path/to/cli.js``.
    """
    tokens: set[str] = set()
    for raw in (name, exe):
        if raw:
            tokens.add(_normalise_token(raw))
    if cmdline:
        first = _normalise_token(cmdline[0])
        tokens.add(first)
        if first in _INTERPRETERS and len(cmdline) > 1:
            tokens.add(_normalise_token(cmdline[1]))
    tokens.discard("")
    return tokens


def match_provider(
    name: str | None,
    exe: str | None,
    cmdline: Sequence[str],
    *,
    allowed: Sequence[str] = (),
) -> str | None:
    """Return the provider a process belongs to, or None.

    Exact token matches are tried before command-line substrings: the tokens are precise,
    the markers are a fallback for interpreter-launched agents and are therefore written
    narrowly enough that ``grep claude`` cannot trip them.
    """
    allow = set(allowed)
    tokens = _candidate_tokens(name, exe, cmdline)
    joined = " ".join(cmdline).replace("\\", "/").lower()
    for signature in KNOWN_AGENTS:
        if allow and signature.provider not in allow:
            continue
        if tokens & set(signature.exe_names):
            return signature.provider
    for signature in KNOWN_AGENTS:
        if allow and signature.provider not in allow:
            continue
        if any(marker.lower() in joined for marker in signature.argv_markers):
            return signature.provider
    return None


def _looks_like_helper(cmdline: Sequence[str]) -> bool:
    joined = " ".join(cmdline).replace("\\", "/").lower()
    return any(marker in joined for marker in _HELPER_MARKERS)


# --------------------------------------------------------------------------- scanning


def _iter_processes() -> Iterator[Any]:
    """Seam for tests: the only place the real process table is touched."""
    return iter(psutil.process_iter())


def _safe_pid(proc: Any) -> int | None:
    try:
        pid = proc.pid
    except Exception:
        return None
    return pid if isinstance(pid, int) else None


def _as_str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item) for item in value)


def _ancestor_provider(
    pid: int, parents: dict[int, int | None], providers: dict[int, str]
) -> str | None:
    """Walk up the scanned tree looking for an enclosing agent. Depth-capped and
    visited-guarded because a process table read piecemeal can contain a pid cycle."""
    seen = {pid}
    current = parents.get(pid)
    for _ in range(_MAX_ANCESTOR_DEPTH):
        if current is None or current in seen or current <= 0:
            return None
        if current in providers:
            return providers[current]
        seen.add(current)
        current = parents.get(current)
    return None


def discover_processes(config: Config) -> tuple[list[AgentProcess], list[CollectionNote]]:
    """Find live coding-agent processes. Cross-platform, read-only, never raises for a
    process that vanished mid-scan."""
    notes: list[CollectionNote] = []
    if is_wsl():
        notes.append(CollectionNote("limitation", "processes", _WSL_MESSAGE))

    attrs = _proc_attrs()
    info_by_pid: dict[int, dict[str, Any]] = {}
    handles: dict[int, Any] = {}
    denied_scan: list[int] = []

    for proc in _iter_processes():
        try:
            info = proc.as_dict(attrs=attrs, ad_value=None)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue  # the normal case: it exited while we were walking the table
        except psutil.AccessDenied:
            pid = _safe_pid(proc)
            if pid is not None:
                denied_scan.append(pid)
            continue
        except OSError:
            continue
        pid = info.get("pid")
        if not isinstance(pid, int):
            continue
        if info.get("status") == psutil.STATUS_ZOMBIE:
            continue  # it has ended; its parent just has not collected it yet
        info_by_pid[pid] = info
        handles[pid] = proc

    allowed = tuple(config.providers)
    parents: dict[int, int | None] = {}
    providers: dict[int, str] = {}
    for pid, info in info_by_pid.items():
        parent = info.get("ppid")
        parents[pid] = parent if isinstance(parent, int) else None
        provider = match_provider(
            info.get("name") if isinstance(info.get("name"), str) else None,
            info.get("exe") if isinstance(info.get("exe"), str) else None,
            _as_str_tuple(info.get("cmdline")),
            allowed=allowed,
        )
        if provider is not None:
            providers[pid] = provider

    keep: dict[int, tuple[str, bool]] = {}
    for pid, provider in providers.items():
        enclosing = _ancestor_provider(pid, parents, providers)
        keep[pid] = (provider, enclosing is None)
    for pid, info in info_by_pid.items():
        if pid in keep:
            continue
        if not _looks_like_helper(_as_str_tuple(info.get("cmdline"))):
            continue
        enclosing = _ancestor_provider(pid, parents, providers)
        if enclosing is not None:
            keep[pid] = (enclosing, False)

    processes: list[AgentProcess] = []
    cwd_denied: list[int] = []
    no_start_time: list[int] = []
    for pid in sorted(keep):
        provider, is_root = keep[pid]
        info = info_by_pid[pid]
        handle = handles.get(pid)

        create_time = info.get("create_time")
        if not isinstance(create_time, (int, float)) or isinstance(create_time, bool):
            create_time = _refetch_create_time(handle)
        if create_time is None:
            # Without a start time liveness cannot be pid-reuse safe, and a half-identified
            # process is worse than an admitted gap.
            no_start_time.append(pid)
            continue

        cwd = info.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            cwd, denied = _refetch_cwd(handle)
            if denied:
                cwd_denied.append(pid)

        cmdline = redact_argv(_as_str_tuple(info.get("cmdline")))
        processes.append(
            AgentProcess(
                pid=pid,
                ppid=parents.get(pid),
                name=str(info.get("name") or ""),
                exe=info.get("exe") if isinstance(info.get("exe"), str) else None,
                cmdline=cmdline,
                cwd=cwd,
                create_time=float(create_time),
                tty=info.get("terminal") if isinstance(info.get("terminal"), str) else None,
                username=info.get("username") if isinstance(info.get("username"), str) else None,
                provider_hint=provider,
                is_agent_root=is_root,
            )
        )

    notes.extend(_scan_notes(denied_scan, cwd_denied, no_start_time))
    return processes, notes


def _refetch_create_time(handle: Any) -> float | None:
    if handle is None:
        return None
    try:
        value = handle.create_time()
    except (psutil.Error, OSError):
        return None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _refetch_cwd(handle: Any) -> tuple[str | None, bool]:
    """Second attempt at a working directory, distinguishing "denied" from "none".

    ``as_dict(ad_value=None)`` collapses both into ``None``, and the difference matters:
    a denied cwd is a limitation the user should be told about, a genuinely absent one is
    just a kernel thread.
    """
    if handle is None:
        return None, False
    try:
        value = handle.cwd()
    except psutil.AccessDenied:
        return None, True
    except (psutil.Error, OSError, NotImplementedError):
        return None, False
    return (value if isinstance(value, str) and value else None), False


def _scan_notes(
    denied_scan: Iterable[int], cwd_denied: Iterable[int], no_start_time: Iterable[int]
) -> list[CollectionNote]:
    notes: list[CollectionNote] = []
    denied = sorted(set(denied_scan))
    if denied:
        notes.append(
            CollectionNote(
                "limitation",
                "processes",
                f"{len(denied)} process(es) could not be inspected (permission denied); "
                f"any agent among them is missing from this roll call. "
                f"pids: {_pid_list(denied)}",
            )
        )
    missing_cwd = sorted(set(cwd_denied))
    if missing_cwd:
        notes.append(
            CollectionNote(
                "limitation",
                "processes",
                f"Working directory denied for {len(missing_cwd)} agent process(es) on "
                f"{platform.system() or 'this platform'}; they are reported without a cwd "
                f"rather than dropped, so ownership for them may be UNKNOWN. "
                f"pids: {_pid_list(missing_cwd)}",
            )
        )
    skipped = sorted(set(no_start_time))
    if skipped:
        notes.append(
            CollectionNote(
                "limitation",
                "processes",
                f"{len(skipped)} agent process(es) reported no start time and were skipped: "
                f"liveness must match pid and start time, and a pid alone can be a recycled "
                f"number. pids: {_pid_list(skipped)}",
            )
        )
    return notes


def _pid_list(pids: Sequence[int], limit: int = 10) -> str:
    shown = ", ".join(str(p) for p in pids[:limit])
    return shown if len(pids) <= limit else f"{shown}, +{len(pids) - limit} more"


# --------------------------------------------------------------------------- liveness


def is_alive(pid: int, create_time: float | None = None) -> bool:
    """Liveness, pid-reuse safe.

    With ``create_time`` supplied the live process must match it within
    ``CREATE_TIME_TOLERANCE_S``; a mismatch means the original process is gone and another
    has inherited its number, so this returns False.

    A start time that cannot be read is also False. That is deliberate, and it is the
    direction the architecture chose: reporting a dead agent as alive hides exactly the
    dirty, unowned worktree this tool exists to surface, whereas the opposite error
    produces a visible, auditable warning.
    """
    if pid <= 0:
        return False
    try:
        proc = psutil.Process(pid)
    except (psutil.NoSuchProcess, ValueError, OSError):
        return False

    try:
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False  # exited but unreaped: the agent is not doing anything
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        pass  # status is a courtesy check; identity below is the real one

    if create_time is None:
        try:
            return bool(proc.is_running())
        except (psutil.Error, OSError):
            return False

    try:
        actual = proc.create_time()
    except (psutil.Error, OSError):
        # Includes AccessDenied: the pid exists but its identity cannot be confirmed, and
        # an unverifiable pid is exactly the stale-pid trap this function exists to avoid.
        return False
    if not isinstance(actual, (int, float)) or isinstance(actual, bool):
        return False
    return abs(float(actual) - create_time) <= CREATE_TIME_TOLERANCE_S
