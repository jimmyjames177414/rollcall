"""The entity graph. Owned by the principal architect; implementation modules import it.

Every type here is a frozen dataclass with no behaviour beyond serialisation. Collectors
produce these; the risk engine and the UI consume them. Nothing in this module touches the
operating system, git, the network or the clock, which is what makes the whole system
testable from fixtures.

Design note that matters more than it looks: the brief proposed a single worktree-state
enum containing ACTIVE, IDLE, ORPHANED, DIRTY, MERGED, STALE, CONFLICTED. Those are not
mutually exclusive -- a worktree can be actively owned *and* dirty *and* stale -- so a
single enum would have to lie. Ownership state and working state are therefore separate,
and risks are computed from the combination.
"""

from __future__ import annotations

import dataclasses
import enum
from datetime import datetime
from typing import Any

from .provenance import Observed

CXS_LIKE_VERSION = "0.1"
SNAPSHOT_VERSION = "rollcall-snapshot/0.1"


# --------------------------------------------------------------------------- enums


class SessionKind(enum.Enum):
    INTERACTIVE = "interactive"
    BACKGROUND = "background"
    UNKNOWN = "unknown"


class SessionState(enum.Enum):
    """Normalised across providers. Providers use different vocabularies; the raw string
    is preserved on the session so normalisation is never lossy."""

    WORKING = "working"
    WAITING_FOR_INPUT = "waiting_for_input"
    IDLE = "idle"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


class OwnershipBasis(enum.Enum):
    """How an ownership claim was reached. Ordered strongest first."""

    PROVIDER_REPORTED_CWD = "provider_reported_cwd"
    """The provider named this working directory for this session."""

    PROCESS_CWD = "process_cwd"
    """A live process's own cwd is inside the worktree."""

    PROCESS_CWD_ANCESTOR = "process_cwd_ancestor"
    """A live process's cwd is an ancestor of the worktree -- weaker: the agent may simply
    be running in the repo root and never have touched this worktree."""

    PATH_CONVENTION = "path_convention"
    """The path looks like a provider's worktree root (e.g. ``.claude/worktrees/<name>``).
    Suggestive only: it survives the process that made it, which is exactly the case where
    it must not be mistaken for a live owner."""

    NONE = "none"


class OwnershipState(enum.Enum):
    ACTIVE = "ACTIVE"
    """Exactly one live owner, and that session reports it is doing something."""

    IDLE = "IDLE"
    """Exactly one live owner, not currently working."""

    UNCLAIMED = "UNCLAIMED"
    """No live process owns this worktree. The flagship finding when combined with dirt."""

    SHARED = "SHARED"
    """More than one live owner. Almost always a mistake."""

    UNKNOWN = "UNKNOWN"
    """Ownership could not be determined. A real answer, never a default."""


class RiskSeverity(enum.Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    INFO = "INFO"

    @property
    def rank(self) -> int:
        return {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "INFO": 3}[self.value]


class RiskKind(enum.Enum):
    SHARED_WORKTREE = "shared_worktree"
    DIRTY_UNCLAIMED = "dirty_unclaimed"
    FILE_COLLISION = "file_collision"
    STALE_BASE = "stale_base"
    ABANDONED_BRANCH = "abandoned_branch"
    PRUNABLE_WORKTREE = "prunable_worktree"
    HIGH_CONTEXT = "high_context"
    QUOTA_PRESSURE = "quota_pressure"


class Health(enum.Enum):
    """Categorical by decision. A 72/100 implies a precision the inputs do not support."""

    OK = "OK"
    ATTENTION = "ATTENTION"
    AT_RISK = "AT_RISK"
    UNKNOWN = "UNKNOWN"


# --------------------------------------------------------------------------- entities


@dataclasses.dataclass(frozen=True)
class AgentProcess:
    """A live OS process believed to be a coding agent.

    ``create_time`` is not decoration. A pid alone is not an identity: pids are reused, and
    an orphan check that trusts a stale pid will report a dead agent as alive. Liveness is
    only ever confirmed by matching pid *and* create_time.
    """

    pid: int
    ppid: int | None
    name: str
    exe: str | None
    cmdline: tuple[str, ...]
    """Already redacted. Collectors must pass command lines through ``redact.redact_argv``."""
    cwd: str | None
    create_time: float
    """Seconds since epoch, from the OS. The pid-reuse guard."""
    tty: str | None = None
    username: str | None = None
    provider_hint: str | None = None
    is_agent_root: bool = True
    """False for helper children (MCP servers, language servers) kept for tree context."""

    def to_json(self) -> dict[str, Any]:
        # `dataclasses.asdict` keeps `cmdline` a tuple. `json.dumps` happens to serialise a
        # tuple as an array, so `--json` looked fine, but the dict itself is not JSON: the
        # schema validator rejected it, and any consumer type-checking the value before
        # serialising would too. Caught by validating a snapshot from an installed wheel,
        # which is a check no run from the source tree performs.
        data: dict[str, Any] = dataclasses.asdict(self)
        data["cmdline"] = list(self.cmdline)
        return data


@dataclasses.dataclass(frozen=True)
class Session:
    """A provider-level session. May or may not have a live process attached."""

    provider: str
    session_id: str
    kind: SessionKind
    state: SessionState
    raw_state: str | None
    """The provider's own word, preserved so normalisation is never lossy."""
    name: Observed[str]
    cwd: Observed[str]
    pid: Observed[int]
    model: Observed[str]
    started_at: Observed[datetime]
    last_activity: Observed[datetime]
    context_used_tokens: Observed[int]
    context_limit_tokens: Observed[int]
    source: str = ""

    @property
    def context_fraction(self) -> float | None:
        used, limit = self.context_used_tokens.value, self.context_limit_tokens.value
        if used is None or not limit:
            return None
        return used / limit

    def to_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "session_id": self.session_id,
            "kind": self.kind.value,
            "state": self.state.value,
            "raw_state": self.raw_state,
            "name": self.name.to_json(),
            "cwd": self.cwd.to_json(),
            "pid": self.pid.to_json(),
            "model": self.model.to_json(),
            "started_at": _obs_dt(self.started_at),
            "last_activity": _obs_dt(self.last_activity),
            "context_used_tokens": self.context_used_tokens.to_json(),
            "context_limit_tokens": self.context_limit_tokens.to_json(),
            "source": self.source,
        }


@dataclasses.dataclass(frozen=True)
class Repository:
    root: str
    name: str
    default_branch: Observed[str]
    remotes: tuple[tuple[str, str], ...] = ()
    """(name, url) pairs. URLs are redacted of embedded credentials."""

    def to_json(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "name": self.name,
            "default_branch": self.default_branch.to_json(),
            "remotes": [list(r) for r in self.remotes],
        }


@dataclasses.dataclass(frozen=True)
class WorkingState:
    """The git working-copy facts for one worktree."""

    dirty_files: tuple[str, ...] = ()
    staged_files: tuple[str, ...] = ()
    untracked_files: tuple[str, ...] = ()
    ahead: Observed[int] | None = None
    behind: Observed[int] | None = None
    base_branch: Observed[str] | None = None
    last_commit_at: Observed[datetime] | None = None
    error: str | None = None
    """Set when git could not be read. Never silently treated as clean."""

    @property
    def is_dirty(self) -> bool:
        return bool(self.dirty_files or self.staged_files or self.untracked_files)

    @property
    def change_count(self) -> int:
        return len(set(self.dirty_files) | set(self.staged_files) | set(self.untracked_files))

    @property
    def is_known(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "dirty_files": list(self.dirty_files),
            "staged_files": list(self.staged_files),
            "untracked_files": list(self.untracked_files),
            "ahead": self.ahead.to_json() if self.ahead else None,
            "behind": self.behind.to_json() if self.behind else None,
            "base_branch": self.base_branch.to_json() if self.base_branch else None,
            "last_commit_at": _obs_dt(self.last_commit_at) if self.last_commit_at else None,
            "error": self.error,
        }


@dataclasses.dataclass(frozen=True)
class Worktree:
    path: str
    repo_root: str
    branch: Observed[str]
    head: Observed[str]
    is_primary: bool
    is_detached: bool = False
    is_locked: bool = False
    is_prunable: bool = False
    """git itself reports the directory is gone. Cheap orphan signal, distinct from
    ownership: prunable means git lost it, UNCLAIMED means no agent holds it."""
    exists_on_disk: bool = True
    state: WorkingState = dataclasses.field(default_factory=WorkingState)

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "repo_root": self.repo_root,
            "branch": self.branch.to_json(),
            "head": self.head.to_json(),
            "is_primary": self.is_primary,
            "is_detached": self.is_detached,
            "is_locked": self.is_locked,
            "is_prunable": self.is_prunable,
            "exists_on_disk": self.exists_on_disk,
            "state": self.state.to_json(),
        }


@dataclasses.dataclass(frozen=True)
class Ownership:
    """A *claim* that a session/process owns a worktree. Never asserted without a basis."""

    worktree_path: str
    state: OwnershipState
    provider: str | None = None
    session_id: str | None = None
    pid: int | None = None
    basis: OwnershipBasis = OwnershipBasis.NONE
    owner_alive: bool | None = None
    confidence: float = 0.0
    """0.0-1.0. Derived from ``basis`` by a documented table, not by feel."""
    competing: tuple[str, ...] = ()
    """Other claimants of this worktree. Non-empty implies SHARED.

    Each entry identifies a claimant: its session id where it has one, otherwise
    ``pid:<n>``. Not every claimant is a session -- a worktree can be held by two bare
    processes the provider never reported -- and the original "session ids" wording made
    the correlator either drop those claimants or smuggle a display label in here, which
    then reached ``Risk.id``. Identifiers are stable and machine-readable; display strings
    belong in ``Ownership.explanation`` and ``Risk.evidence``.
    """
    explanation: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "worktree_path": self.worktree_path,
            "state": self.state.value,
            "provider": self.provider,
            "session_id": self.session_id,
            "pid": self.pid,
            "basis": self.basis.value,
            "owner_alive": self.owner_alive,
            "confidence": self.confidence,
            "competing": list(self.competing),
            "explanation": self.explanation,
        }


@dataclasses.dataclass(frozen=True)
class UsageMetric:
    """One number about consumption, with its window and its honesty label."""

    provider: str
    name: str
    value: Observed[float]
    unit: str
    window: str = "session"
    """session | 5h | daily | weekly | billing | lifetime"""
    resets_at: Observed[datetime] | None = None
    scope: str | None = None
    """What it is attributed to: a session id, a worktree path, or None for account-wide."""
    account: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "name": self.name,
            "value": self.value.to_json(),
            "unit": self.unit,
            "window": self.window,
            "resets_at": _obs_dt(self.resets_at) if self.resets_at else None,
            "scope": self.scope,
            "account": self.account,
        }


@dataclasses.dataclass(frozen=True)
class Risk:
    """Something that needs attention, with the evidence that produced it.

    ``evidence`` exists so the UI never shows a warning the user cannot audit. Every rule
    must be able to say which observed facts led to it.
    """

    kind: RiskKind
    severity: RiskSeverity
    title: str
    explanation: str
    subjects: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    suggested_action: str | None = None

    @property
    def id(self) -> str:
        return f"{self.kind.value}:{'|'.join(sorted(self.subjects))}"

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "severity": self.severity.value,
            "title": self.title,
            "explanation": self.explanation,
            "subjects": list(self.subjects),
            "evidence": list(self.evidence),
            "suggested_action": self.suggested_action,
        }


@dataclasses.dataclass(frozen=True)
class ActivityEvent:
    """Reserved for v0.3. Only observable events -- never inferred reasoning."""

    at: datetime
    kind: str
    subject: str
    detail: str = ""
    source: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "at": self.at.isoformat(),
            "kind": self.kind,
            "subject": self.subject,
            "detail": self.detail,
            "source": self.source,
        }


@dataclasses.dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider adapter can actually do. Declared, never assumed.

    A capability set with everything ``True`` is a bug, not an achievement.
    """

    provider: str
    session_discovery: bool = False
    process_mapping: bool = False
    session_state: bool = False
    model_identification: bool = False
    context_usage: bool = False
    token_usage: bool = False
    cost: bool = False
    quota: bool = False
    notes: str = ""

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class CollectionNote:
    """Something the collector could not do, surfaced rather than swallowed.

    WSL visibility limits, a provider CLI that is not installed, a repo that could not be
    read: all of these become notes. A snapshot that silently omits half the machine is
    worse than one that says it did.
    """

    level: str  # info | limitation | error
    scope: str
    message: str


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """One complete read of the machine. Pure data; the only thing the UI renders."""

    version: str
    created_at: datetime
    host: str
    platform: str
    tool_version: str
    processes: tuple[AgentProcess, ...] = ()
    sessions: tuple[Session, ...] = ()
    repositories: tuple[Repository, ...] = ()
    worktrees: tuple[Worktree, ...] = ()
    ownerships: tuple[Ownership, ...] = ()
    usage: tuple[UsageMetric, ...] = ()
    risks: tuple[Risk, ...] = ()
    events: tuple[ActivityEvent, ...] = ()
    capabilities: tuple[ProviderCapabilities, ...] = ()
    notes: tuple[CollectionNote, ...] = ()
    is_demo: bool = False
    """True only for the bundled demo fixture. The CLI and UI must label it."""
    collect_ms: int = 0

    def ownership_for(self, worktree_path: str) -> Ownership | None:
        for o in self.ownerships:
            if o.worktree_path == worktree_path:
                return o
        return None

    def session_by_id(self, session_id: str) -> Session | None:
        for s in self.sessions:
            if s.session_id == session_id:
                return s
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "created_at": self.created_at.isoformat(),
            "host": self.host,
            "platform": self.platform,
            "tool_version": self.tool_version,
            "is_demo": self.is_demo,
            "collect_ms": self.collect_ms,
            "processes": [p.to_json() for p in self.processes],
            "sessions": [s.to_json() for s in self.sessions],
            "repositories": [r.to_json() for r in self.repositories],
            "worktrees": [w.to_json() for w in self.worktrees],
            "ownerships": [o.to_json() for o in self.ownerships],
            "usage": [u.to_json() for u in self.usage],
            "risks": [r.to_json() for r in self.risks],
            "events": [e.to_json() for e in self.events],
            "capabilities": [c.to_json() for c in self.capabilities],
            "notes": [dataclasses.asdict(n) for n in self.notes],
        }


# Confidence table for ownership bases. Referenced by the correlator so the numbers are
# defined once, in the contract, rather than invented per call site.
BASIS_CONFIDENCE: dict[OwnershipBasis, float] = {
    OwnershipBasis.PROVIDER_REPORTED_CWD: 0.95,
    OwnershipBasis.PROCESS_CWD: 0.85,
    OwnershipBasis.PROCESS_CWD_ANCESTOR: 0.45,
    OwnershipBasis.PATH_CONVENTION: 0.25,
    OwnershipBasis.NONE: 0.0,
}


def _obs_dt(o: Observed[datetime] | None) -> dict[str, Any] | None:
    if o is None:
        return None
    d: dict[str, Any] = dict(o.to_json())
    v = d.get("value")
    if isinstance(v, datetime):
        d["value"] = v.isoformat()
    return d
