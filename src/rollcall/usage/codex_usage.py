"""Codex: token counters and rate limits read out of rollout files.

**Layout, verified on a real machine on 2026-09-03.** Rollouts live at
``~/.codex/sessions/YYYY/MM/DD/rollout-<timestamp>-<session-id>.jsonl`` (``CODEX_HOME``
relocates the root). The session id is in the filename, so a session resolves to its file
by name. Records seen: ``session_meta`` (``session_id``, ``cwd``, ``cli_version``, ``git``),
``turn_context`` (``cwd``, ``model``), ``response_item``, and ``event_msg``.

**``total_token_usage`` is cumulative, and summing it is the trap.** Each
``event_msg``/``token_count`` record carries ``info.total_token_usage`` -- a running total
for the session, verified monotonic. On the file used here, 16 such events ran from 17,037
to 709,213 tokens; adding them up would have reported roughly forty times the real
consumption. The last event is the session total, and there is a test that a fixture whose
events sum to far more than the last value reports the last value.

**Codex's own arithmetic.** ``total_tokens == input_tokens + output_tokens``;
``cached_input_tokens`` is a *subset* of ``input_tokens`` and ``reasoning_output_tokens`` a
subset of ``output_tokens``. Counts are re-expressed so the parts add up the same way: the
non-cached remainder becomes ``input_tokens``, the cached part becomes
``cache_read_input_tokens``, and the derived total still equals Codex's reported total.

**Cache *writes* are not reported at all**, so ``cache_creation_input_tokens`` is declared
unavailable rather than filled in as zero. That distinction is why the counter can be
withheld per provider.

**Rate limits are real here.** ``event_msg``/``token_count`` carries ``rate_limits`` with
``primary`` and ``secondary`` windows, each with ``used_percent``, ``window_minutes`` and
``resets_at``. This is provider-reported and is emitted as such -- but Codex only writes it
while a session is running, so the figure is as of the moment it was written, not as of
now. The metric therefore carries the event's own timestamp as ``observed_at`` and says so
in its note. Reading a two-month-old sample and presenting it as the current allowance
would be worse than reporting nothing.

**``session_index.jsonl`` holds no counters.** Verified: its records carry only ``id``,
``thread_name`` and ``updated_at``. It is read for nothing here, and that is recorded as a
note so the absence is not mistaken for an oversight.

Only counters and limits are read. Message text, reasoning, tool arguments and tool output
are never touched.
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from ..config import Config
from ..model import CollectionNote, Session, UsageMetric
from ..provenance import SRC_CODEX_ROLLOUT, reported, unavailable
from .attribution import UNKNOWN_MODEL, SessionUsage, TokenCounts

PROVIDER = "codex"

CODEX_HOME_ENV = "CODEX_HOME"

UNREPORTED_COUNTERS = frozenset({"cache_creation_input_tokens"})

UNREPORTED_NOTE = (
    "Codex does not report cache-write tokens as a separate counter. Its total_tokens is "
    "input_tokens + output_tokens, with cached_input_tokens a subset of input_tokens, so the "
    "total is complete even though this breakdown is missing."
)

QUOTA_STALE_NOTE = (
    "Codex writes rate limits only while a session is running, so this is the allowance as "
    "observed at the timestamp on this metric, not as of now"
)

_WINDOW_NAMES = {300: "5h", 10080: "weekly"}


def codex_home() -> Path:
    override = os.environ.get(CODEX_HOME_ENV)
    return Path(override) if override else Path.home() / ".codex"


def sessions_dir() -> Path:
    return codex_home() / "sessions"


def find_rollout(session_id: str, root: Path | None = None) -> Path | None:
    """Locate ``sessions/YYYY/MM/DD/rollout-*<session_id>.jsonl``."""
    base = root if root is not None else sessions_dir()
    try:
        candidates = sorted(base.glob(f"*/*/*/rollout-*{session_id}.jsonl"))
    except OSError:
        return None
    return candidates[-1] if candidates else None


@dataclasses.dataclass(frozen=True)
class RateLimitSample:
    """One window of a provider-reported allowance, with the time it was reported."""

    used_percent: float
    window_minutes: int
    resets_at: datetime | None
    observed_at: datetime | None

    @property
    def window(self) -> str:
        return _WINDOW_NAMES.get(self.window_minutes, f"{self.window_minutes}m")


def _as_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value >= 0 else 0


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _epoch(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _counts_from_total(total: dict[str, object]) -> TokenCounts:
    """Re-express Codex's cumulative totals so the parts sum to its own ``total_tokens``."""
    raw_input = _as_count(total.get("input_tokens"))
    cached = min(_as_count(total.get("cached_input_tokens")), raw_input)
    return TokenCounts(
        input_tokens=raw_input - cached,
        output_tokens=_as_count(total.get("output_tokens")),
        cache_creation_input_tokens=0,
        cache_read_input_tokens=cached,
    )


def read_rollout(path: Path, session_id: str) -> tuple[SessionUsage, list[RateLimitSample], int]:
    """Stream one rollout and return ``(usage, rate_limit_samples, skipped_lines)``.

    The last ``token_count`` event wins for both counters and limits, because both are
    snapshots of a running total rather than increments.
    """
    recorded_cwd: str | None = None
    model = UNKNOWN_MODEL
    latest_total: dict[str, object] | None = None
    latest_limits: tuple[dict[str, object], datetime | None] | None = None
    skipped = 0

    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            if not isinstance(record, dict):
                skipped += 1
                continue
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue

            kind = record.get("type")
            if kind in ("session_meta", "turn_context"):
                cwd = payload.get("cwd")
                if isinstance(cwd, str) and cwd:
                    recorded_cwd = cwd
                name = payload.get("model")
                if isinstance(name, str) and name:
                    model = name
                continue

            if kind != "event_msg" or payload.get("type") != "token_count":
                continue

            info = payload.get("info")
            if isinstance(info, dict):
                total = info.get("total_token_usage")
                if isinstance(total, dict):
                    latest_total = total
            limits = payload.get("rate_limits")
            if isinstance(limits, dict):
                latest_limits = (limits, _parse_ts(record.get("timestamp")))

    by_model = {model: _counts_from_total(latest_total)} if latest_total is not None else {}
    usage = SessionUsage(
        provider=PROVIDER,
        session_id=session_id,
        by_model=by_model,
        source=SRC_CODEX_ROLLOUT,
        recorded_cwd=recorded_cwd,
        unavailable_counters=UNREPORTED_COUNTERS,
        unavailable_note=UNREPORTED_NOTE,
    )
    return usage, _samples(latest_limits), skipped


def _samples(
    latest: tuple[dict[str, object], datetime | None] | None,
) -> list[RateLimitSample]:
    if latest is None:
        return []
    limits, at = latest
    out: list[RateLimitSample] = []
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        minutes = window.get("window_minutes")
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            continue
        out.append(
            RateLimitSample(
                used_percent=float(used),
                window_minutes=minutes,
                resets_at=_epoch(window.get("resets_at")),
                observed_at=at,
            )
        )
    return out


def collect(
    config: Config, sessions: Iterable[Session], root: Path | None = None
) -> tuple[list[SessionUsage], list[UsageMetric], list[CollectionNote]]:
    """Read consumption and allowance for the Codex sessions rollcall already discovered."""
    usages: list[SessionUsage] = []
    notes: list[CollectionNote] = []
    base = root if root is not None else sessions_dir()

    if not base.is_dir():
        notes.append(
            CollectionNote(
                "info",
                f"usage:{PROVIDER}",
                f"no Codex session directory at {base}; no Codex usage read",
            )
        )
        return usages, _quota_metrics([]), notes

    codex_sessions = [s for s in sessions if s.provider == PROVIDER]
    missing: list[str] = []
    skipped_lines = 0
    newest: tuple[float, list[RateLimitSample]] | None = None
    budget_exceeded = False
    started = time.monotonic()

    for session in codex_sessions:
        if time.monotonic() - started > config.timeout_s:
            budget_exceeded = True
            break
        rollout = find_rollout(session.session_id, base)
        if rollout is None:
            missing.append(session.session_id)
            continue
        try:
            usage, samples, skipped = read_rollout(rollout, session.session_id)
            mtime = rollout.stat().st_mtime
        except OSError as exc:
            notes.append(
                CollectionNote(
                    "error",
                    f"usage:{PROVIDER}",
                    f"could not read rollout for session {session.session_id}: {exc}",
                )
            )
            continue
        skipped_lines += skipped
        if not usage.by_model:
            notes.append(
                CollectionNote(
                    "limitation",
                    f"usage:{PROVIDER}",
                    (
                        f"rollout for session {session.session_id} carried no token_count "
                        f"event; its consumption is not counted in any total"
                    ),
                )
            )
        else:
            usages.append(usage)
        # Only the most recently written rollout's limits are worth reporting: an older
        # sample describes an allowance window that has since reset.
        if samples and (newest is None or mtime > newest[0]):
            newest = (mtime, samples)

    if missing:
        notes.append(
            CollectionNote(
                "limitation",
                f"usage:{PROVIDER}",
                (
                    f"{len(missing)} session(s) had no rollout file under {base}; their "
                    f"consumption is not counted in any total"
                ),
            )
        )
    if skipped_lines:
        notes.append(
            CollectionNote(
                "info",
                f"usage:{PROVIDER}",
                (
                    f"skipped {skipped_lines} unparseable rollout line(s); a session being "
                    f"written to right now ends in a partial line"
                ),
            )
        )
    if budget_exceeded:
        notes.append(
            CollectionNote(
                "limitation",
                f"usage:{PROVIDER}",
                (
                    f"stopped reading rollouts after the {config.timeout_s}s budget; "
                    f"{len(codex_sessions) - len(usages)} session(s) were not read and are "
                    f"absent from every total"
                ),
            )
        )

    notes.append(
        CollectionNote(
            "info",
            f"usage:{PROVIDER}",
            (
                "session_index.jsonl is not read for usage: its records carry only id, "
                "thread_name and updated_at, with no token counters"
            ),
        )
    )
    return usages, _quota_metrics(newest[1] if newest else []), notes


def _quota_metrics(samples: list[RateLimitSample]) -> list[UsageMetric]:
    """Both allowance windows: provider-reported when sampled, UNAVAILABLE when not.

    A window with no sample is still emitted, so "Codex reports this but no running session
    has written one" reads differently from silence.
    """
    by_window = {sample.window: sample for sample in samples}
    out: list[UsageMetric] = []
    for window in ("5h", "weekly"):
        sample = by_window.get(window)
        if sample is None:
            out.append(
                UsageMetric(
                    provider=PROVIDER,
                    name="rate_limit_used_percent",
                    value=unavailable(
                        SRC_CODEX_ROLLOUT,
                        (
                            "Codex reports rate limits inside a running session's rollout; no "
                            "rollout for a discovered session carried one"
                        ),
                    ),
                    unit="percent",
                    window=window,
                    scope=None,
                )
            )
            continue
        value = reported(sample.used_percent, SRC_CODEX_ROLLOUT, QUOTA_STALE_NOTE)
        if sample.observed_at is not None:
            value = dataclasses.replace(value, observed_at=sample.observed_at)
        out.append(
            UsageMetric(
                provider=PROVIDER,
                name="rate_limit_used_percent",
                value=value,
                unit="percent",
                window=window,
                resets_at=(
                    reported(sample.resets_at, SRC_CODEX_ROLLOUT)
                    if sample.resets_at is not None
                    else unavailable(SRC_CODEX_ROLLOUT, "no resets_at in the sample")
                ),
                scope=None,
            )
        )
    return out


__all__ = [
    "PROVIDER",
    "RateLimitSample",
    "collect",
    "find_rollout",
    "read_rollout",
]
