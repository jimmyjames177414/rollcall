"""The provider-adapter contract, plus the parsing every adapter needs.

An adapter's job is deliberately narrow: declare what it can do, say whether it can run at
all, and return only the sessions it can actually evidence. Anything a provider does not
expose is ``unavailable(...)`` -- never a zero, never a guess, never a plausible-looking
default. A provider CLI that is missing, slow or broken is a ``CollectionNote`` and a
capability of ``False``; it is never an exception, because one unavailable provider must
not cost the user the rest of the roll call.
"""

from __future__ import annotations

import abc
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from ...config import Config
from ...model import AgentProcess, CollectionNote, ProviderCapabilities, Session, SessionState

__all__ = [
    "CommandResult",
    "CommandRunner",
    "ProviderAdapter",
    "UnverifiedAdapter",
    "normalise_state",
    "parse_epoch_ms",
    "parse_iso8601",
    "run_command",
]


# --------------------------------------------------------------------------- subprocess


class CommandResult(NamedTuple):
    """The outcome of one provider CLI call. ``error`` is set exactly when ``ok`` is False."""

    ok: bool
    stdout: str
    error: str | None = None


CommandRunner = Callable[[Sequence[str], float], CommandResult]
"""``(argv, timeout_seconds) -> CommandResult``. Injected so adapters are testable without
a live CLI on the machine."""


def run_command(argv: Sequence[str], timeout_s: float) -> CommandResult:
    """Run a provider CLI under a wall-clock budget.

    Never raises. ``shell=False`` and ``stdin=DEVNULL`` are both load-bearing: the first
    because argv comes from a table in this repo and must stay uninterpreted, the second
    because an agent CLI that decides to prompt would otherwise hang the whole snapshot.
    """
    args = list(argv)
    if not args:
        return CommandResult(False, "", "empty command")
    exe = args[0]
    if os.sep not in exe and (os.altsep is None or os.altsep not in exe):
        resolved = shutil.which(exe)
        if resolved is None:
            return CommandResult(False, "", f"{exe} is not installed or not on PATH")
        args[0] = resolved
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(False, "", f"{exe} did not answer within {timeout_s:g}s")
    except FileNotFoundError:
        return CommandResult(False, "", f"{exe} is not installed or not on PATH")
    except OSError as exc:
        return CommandResult(False, "", f"{exe} could not be run: {exc}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        first = detail[0][:200] if detail else "no output"
        return CommandResult(
            False, completed.stdout, f"{exe} exited {completed.returncode}: {first}"
        )
    return CommandResult(True, completed.stdout)


# --------------------------------------------------------------------------- parsing

_STATE_MAP: dict[str, SessionState] = {
    "busy": SessionState.WORKING,
    "working": SessionState.WORKING,
    "running": SessionState.WORKING,
    "active": SessionState.WORKING,
    "in_progress": SessionState.WORKING,
    "idle": SessionState.IDLE,
    "ready": SessionState.IDLE,
    "waiting": SessionState.WAITING_FOR_INPUT,
    "waiting_for_input": SessionState.WAITING_FOR_INPUT,
    "needs_input": SessionState.WAITING_FOR_INPUT,
    "awaiting_input": SessionState.WAITING_FOR_INPUT,
    "blocked": SessionState.BLOCKED,
    "paused": SessionState.BLOCKED,
    "completed": SessionState.COMPLETED,
    "complete": SessionState.COMPLETED,
    "done": SessionState.COMPLETED,
    "finished": SessionState.COMPLETED,
    "failed": SessionState.FAILED,
    "error": SessionState.FAILED,
    "errored": SessionState.FAILED,
    "stopped": SessionState.STOPPED,
    "killed": SessionState.STOPPED,
    "cancelled": SessionState.STOPPED,
    "canceled": SessionState.STOPPED,
}


def normalise_state(raw: object) -> SessionState:
    """Map a provider's own word onto the shared vocabulary.

    Unrecognised input is ``UNKNOWN`` rather than a guess. Callers must still keep the raw
    string on ``Session.raw_state`` so normalisation is never lossy.
    """
    if not isinstance(raw, str):
        return SessionState.UNKNOWN
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    return _STATE_MAP.get(key, SessionState.UNKNOWN)


_EPOCH_MS_MIN = 631_152_000_000  # 1990-01-01
_EPOCH_MS_MAX = 4_102_444_800_000  # 2100-01-01


def parse_epoch_ms(value: object) -> datetime | None:
    """Epoch milliseconds to an aware UTC datetime, or None if the value is not one.

    Bounded to 1990-2100 so a field that turns out to hold seconds, nanoseconds or a
    sentinel is rejected instead of rendering as a date in 1970 or 55000.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not _EPOCH_MS_MIN <= value <= _EPOCH_MS_MAX:
        return None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


_ISO_FRACTION = re.compile(r"(?<=\.)(\d+)")


def parse_iso8601(value: object) -> datetime | None:
    """Tolerant ISO-8601 parse, or None.

    ``datetime.fromisoformat`` on Python 3.10 rejects a trailing ``Z``, and every version
    rejects sub-microsecond precision. Codex writes both -- ``session_index.jsonl`` carries
    nanoseconds like ``2026-06-29T21:00:21.778088342Z`` -- so the fraction is truncated to
    microseconds and the zone suffix is normalised before parsing. A naive result is taken
    as UTC, which is what every provider file observed so far actually writes.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    text = _ISO_FRACTION.sub(lambda m: m.group(1)[:6].ljust(6, "0"), text, count=1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- adapters


class ProviderAdapter(abc.ABC):
    """One coding-agent provider.

    Adapters take ``home`` and ``runner`` so the whole suite runs against fixtures: no test
    may depend on a provider being installed, and no adapter may write anything anywhere.
    """

    name: str = ""

    def __init__(
        self,
        *,
        home: Path | None = None,
        runner: CommandRunner | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.home = Path(home) if home is not None else Path.home()
        self.runner: CommandRunner = runner if runner is not None else run_command
        self.which: Callable[[str], str | None] = which if which is not None else shutil.which

    @abc.abstractmethod
    def is_available(self) -> bool:
        """True when this adapter has something on this machine to read."""

    @abc.abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Declared honestly. A capability set with everything True is a bug."""

    @abc.abstractmethod
    def discover(
        self, config: Config, processes: Sequence[AgentProcess]
    ) -> tuple[list[Session], list[CollectionNote]]:
        """Return the sessions this adapter can evidence, and what it could not do."""

    def note(self, level: str, message: str) -> CollectionNote:
        return CollectionNote(level=level, scope=f"provider:{self.name}", message=message)


class UnverifiedAdapter(ProviderAdapter):
    """A provider whose live-session semantics have not been verified on a real machine.

    Presence is detectable -- the home directory is either there or it is not -- but nothing
    about *sessions* is known, so this returns none and declares every capability ``False``.

    Shipping a plausible-looking adapter for a provider nobody has actually observed would
    fabricate a capability, which is the one thing this project's provenance model exists to
    prevent. A row that says "not supported, here is what is missing" is a true statement; a
    row of invented pids is not.
    """

    marker_dirs: tuple[str, ...] = ()
    missing: str = ""

    def _present_dirs(self) -> list[Path]:
        return [self.home / d for d in self.marker_dirs if (self.home / d).is_dir()]

    def is_available(self) -> bool:
        return bool(self._present_dirs())

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider=self.name,
            notes=(
                f"Declared unsupported. {self.missing} rollcall reports no {self.name} sessions "
                "rather than guessing at them. If you use it and know how its live sessions are "
                "exposed, a pull request adding a verified adapter is welcome: see "
                "docs/providers.md for what an adapter has to prove."
            ),
        )

    def discover(
        self, config: Config, processes: Sequence[AgentProcess]
    ) -> tuple[list[Session], list[CollectionNote]]:
        present = self._present_dirs()
        if not present:
            return [], []
        where = ", ".join(str(p) for p in present)
        running = sum(1 for proc in processes if proc.provider_hint == self.name)
        suffix = (
            f" {running} matching process(es) are running and appear in the process list, but "
            "they cannot be tied to a session."
            if running
            else ""
        )
        return [], [
            self.note(
                "limitation",
                f"{self.name} appears to be installed ({where}) but rollcall has no verified "
                f"way to list its sessions. {self.missing}{suffix}",
            )
        ]
