"""Provenance: how a value was obtained.

Every value that leaves a collector carries one of these. This module is owned by the
principal architect and is a frozen contract -- implementation modules import it, they do
not change it.

The distinction this encodes is the reason the project exists. Four coding agents expose
four different things, and a tool that presents an inferred dollar figure with the same
weight as a vendor-reported token count is lying by layout.
"""

from __future__ import annotations

import dataclasses
import enum
from datetime import datetime, timezone
from typing import Generic, TypeVar

T = TypeVar("T")


class Provenance(enum.Enum):
    """How much a value can be trusted, and why."""

    PROVIDER_REPORTED = "PROVIDER_REPORTED"
    """The provider stated it. `claude agents --json` returning a pid is this."""

    OBSERVED = "OBSERVED"
    """Read directly from the operating system or git. `psutil` cwd, `git rev-parse` are this."""

    DERIVED = "DERIVED"
    """Computed from PROVIDER_REPORTED or OBSERVED values by a rule with no free parameters.
    Ahead/behind counts, or owner-liveness from a verified pid, are DERIVED."""

    ESTIMATED = "ESTIMATED"
    """Computed using an assumption that could be wrong -- a price table, a token
    approximation, a heuristic path convention. Never rendered as a plain number."""

    UNAVAILABLE = "UNAVAILABLE"
    """The provider or the OS does not expose enough to answer. This is a real answer and
    must be shown as one, never as zero and never omitted."""


# Source constants. Free-form strings are permitted, but anything routine belongs here so
# the set of things the tool actually reads stays enumerable and auditable.
SRC_CLAUDE_AGENTS_JSON = "claude:agents-json"
SRC_CLAUDE_SESSION_FILE = "claude:session-file"
SRC_CLAUDE_DAEMON = "claude:daemon-status"
SRC_CODEX_SESSION_INDEX = "codex:session-index"
SRC_CODEX_ROLLOUT = "codex:rollout-jsonl"
SRC_CODEX_STATE_DB = "codex:state-sqlite"
SRC_PROCESS = "os:process"
SRC_PROCESS_TREE = "os:process-tree"
SRC_GIT = "git"
SRC_PATH_CONVENTION = "heuristic:path-convention"
SRC_PRICE_TABLE = "assumption:price-table"
SRC_NONE = "none"


@dataclasses.dataclass(frozen=True)
class Observed(Generic[T]):
    """A value plus how it was obtained.

    ``value`` is ``None`` exactly when ``provenance is Provenance.UNAVAILABLE``. That
    invariant is asserted in ``__post_init__`` rather than documented, because the whole
    point is that an unavailable metric cannot be quietly rendered as a zero.
    """

    value: T | None
    provenance: Provenance
    source: str
    observed_at: datetime | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        if self.provenance is Provenance.UNAVAILABLE and self.value is not None:
            raise ValueError("UNAVAILABLE must carry value=None")
        if self.provenance is not Provenance.UNAVAILABLE and self.value is None:
            raise ValueError(
                f"value=None requires provenance=UNAVAILABLE, got {self.provenance.value}"
            )

    @property
    def is_available(self) -> bool:
        return self.provenance is not Provenance.UNAVAILABLE

    def render(self, unavailable: str = "-") -> str:
        """Display form. ESTIMATED values are prefixed so a screenshot cannot mislead."""
        if not self.is_available:
            return unavailable
        if self.provenance is Provenance.ESTIMATED:
            return f"~{self.value}"
        return str(self.value)

    def to_json(self) -> dict[str, object]:
        return {
            "value": self.value,
            "provenance": self.provenance.value,
            "source": self.source,
            "observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "note": self.note,
        }


def unavailable(source: str = SRC_NONE, note: str | None = None) -> Observed[T]:
    """The only correct way to say 'we could not find this out'."""
    return Observed(value=None, provenance=Provenance.UNAVAILABLE, source=source, note=note)


def reported(value: T, source: str, note: str | None = None) -> Observed[T]:
    return Observed(
        value=value,
        provenance=Provenance.PROVIDER_REPORTED,
        source=source,
        observed_at=_now(),
        note=note,
    )


def observed(value: T, source: str, note: str | None = None) -> Observed[T]:
    return Observed(
        value=value,
        provenance=Provenance.OBSERVED,
        source=source,
        observed_at=_now(),
        note=note,
    )


def derived(value: T, source: str, note: str | None = None) -> Observed[T]:
    return Observed(
        value=value,
        provenance=Provenance.DERIVED,
        source=source,
        observed_at=_now(),
        note=note,
    )


def estimated(value: T, source: str, note: str) -> Observed[T]:
    """``note`` is required: an estimate without a stated assumption is not reportable."""
    return Observed(
        value=value,
        provenance=Provenance.ESTIMATED,
        source=source,
        observed_at=_now(),
        note=note,
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)
