"""Codex adapter.

Codex has no equivalent of ``claude agents --json``. Its CLI can start, resume, fork,
archive and delete sessions, but nothing lists the ones that are *live*, so this adapter
cannot simply ask. It reads what is genuinely on disk and correlates:

* ``~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`` -- the first line of each is a
  ``session_meta`` record carrying ``session_id``, ``cwd`` and a start ``timestamp``;
* ``~/.codex/session_index.jsonl`` -- ``{"id", "thread_name", "updated_at"}`` per session;
* the live process table, for anything that is actually running now.

The join is by working directory and start time, and it is an assumption that can be wrong
-- two Codex sessions started seconds apart in one directory are indistinguishable. Every
field that depends on that join is therefore ESTIMATED, and ``session_state`` is declared
``False`` because Codex exposes no live state at all. A blank column that says so is worth
more than a filled-in one that does not.

Codex also keeps assorted sqlite files whose names carry a version-dependent number
(``logs_2.sqlite``, ``queue_1.sqlite``, ``state_5.sqlite`` on one install). They are probed
by pattern, never by hard-coded name, and never opened: a running Codex holds WAL locks,
and opening a live database is not the read-only behaviour this tool promises.
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from ...config import Config
from ...model import (
    AgentProcess,
    CollectionNote,
    ProviderCapabilities,
    Session,
    SessionKind,
    SessionState,
)
from ...provenance import (
    SRC_CODEX_ROLLOUT,
    SRC_CODEX_SESSION_INDEX,
    SRC_CODEX_STATE_DB,
    SRC_PROCESS,
    Observed,
    estimated,
    observed,
    reported,
    unavailable,
)
from ...redact import redact
from .base import CommandRunner, ProviderAdapter, parse_iso8601

__all__ = [
    "CODEX_HOME_ENV",
    "CodexAdapter",
    "codex_recent_cwds",
    "codex_root",
    "probe_state_files",
]

PROVIDER = "codex"
_CODEX_DIRNAME = ".codex"
CODEX_HOME_ENV = "CODEX_HOME"
"""Relocates the Codex root, and is honoured by the usage layer too. Two layers disagreeing
about where a provider's files live is a silent way to report nothing and call it zero."""
_SESSIONS_DIRNAME = "sessions"
_SESSION_INDEX = "session_index.jsonl"
_STATE_SUFFIXES = (".sqlite", ".sqlite3", ".db")

_MAX_ROLLOUT_FILES = 400
"""Newest-first cap. A machine with a year of Codex history must not turn a roll call into
a filesystem crawl."""

_MAX_INDEX_LINES = 20_000
_MAX_LINE_BYTES = 1_048_576
"""A ``session_meta`` line embeds the full system prompt, so it is large but bounded."""

_MAX_META_LINES = 64
"""How far into a rollout the model is looked for. ``turn_context`` sat at line 7 in every
file checked on 2026-09-03, roughly 80 KB in because the preceding ``session_meta`` line
carries the whole system prompt. Sixty-four lines is generous and still bounded."""

_MATCH_WINDOW_S = 120.0
"""How far apart a process start and a session file's own start timestamp may be and still
be treated as the same session. Wide enough for a slow start, narrow enough that yesterday's
session in the same directory cannot claim today's process."""


@dataclasses.dataclass(frozen=True)
class _RolloutMeta:
    session_id: str
    cwd: str | None
    started_at: datetime | None
    mtime: float
    path: str
    model: str | None = None
    """From ``turn_context.model``. Verified 2026-09-03 to be a real model id (``gpt-5.6-sol``)
    rather than the ``model_provider`` string ``"openai"`` that ``session_meta`` carries."""


# --------------------------------------------------------------------------- file reads


def codex_root(home: str | os.PathLike[str] | None = None) -> Path:
    """The ``.codex`` root. An explicit ``home`` always wins, so tests stay isolated."""
    if home is not None:
        return Path(home) / _CODEX_DIRNAME
    override = os.environ.get(CODEX_HOME_ENV)
    return Path(override) if override else Path.home() / _CODEX_DIRNAME


def probe_state_files(home: str | os.PathLike[str] | None = None) -> list[str]:
    """Names of Codex's local state databases, discovered by suffix.

    The numeric infixes change between Codex versions, so the pattern is probed rather than
    a filename assumed. Nothing here opens them.
    """
    base = codex_root(home)
    try:
        with os.scandir(base) as entries:
            return sorted(
                e.name for e in entries if e.is_file() and e.name.endswith(_STATE_SUFFIXES)
            )
    except OSError:
        return []


def _rollout_files(sessions_dir: Path, limit: int = _MAX_ROLLOUT_FILES) -> list[Path]:
    """Rollout transcripts, newest day first, capped.

    The ``YYYY/MM/DD`` layout sorts correctly as text, which is what makes "newest first"
    cheap: no file needs to be stat-ed to decide whether its directory is worth opening.
    """
    found: list[Path] = []
    for day in _descend_dated(sessions_dir, depth=3):
        try:
            with os.scandir(day) as entries:
                names = sorted(
                    (e.name for e in entries if e.is_file() and e.name.endswith(".jsonl")),
                    reverse=True,
                )
        except OSError:
            continue
        for name in names:
            found.append(day / name)
            if len(found) >= limit:
                return found
    return found


def _descend_dated(base: Path, *, depth: int) -> list[Path]:
    """Directory levels of a ``YYYY/MM/DD`` tree, newest first."""
    level = [base]
    for _ in range(depth):
        nxt: list[Path] = []
        for parent in level:
            try:
                with os.scandir(parent) as entries:
                    names = sorted((e.name for e in entries if e.is_dir()), reverse=True)
            except OSError:
                continue
            nxt.extend(parent / name for name in names)
        level = nxt
        if not level:
            return []
    return level


def _read_meta(path: Path) -> _RolloutMeta | None:
    """Read the identifying header of a rollout: ``session_meta``, then ``turn_context``.

    Bounded to the first few records, and only four fields are taken out of them --
    ``session_id``, ``cwd``, ``timestamp`` and ``model``. The conversation that follows is
    another agent's and none of it is extracted or reaches a Snapshot.
    """
    meta: dict[str, object] | None = None
    started: datetime | None = None
    model: str | None = None
    try:
        mtime = path.stat().st_mtime
        with path.open(encoding="utf-8", errors="replace") as handle:
            for _ in range(_MAX_META_LINES):
                line = handle.readline(_MAX_LINE_BYTES)
                if not line:
                    break
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    continue
                kind = record.get("type")
                if kind == "session_meta" and meta is None:
                    meta = payload
                    started = parse_iso8601(payload.get("timestamp")) or parse_iso8601(
                        record.get("timestamp")
                    )
                if model is None:
                    name = payload.get("model")
                    if isinstance(name, str) and name:
                        model = name
                if meta is not None and model is not None:
                    break
    except OSError:
        return None

    if meta is None:
        return None
    session_id = meta.get("session_id") or meta.get("id")
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    cwd = meta.get("cwd")
    return _RolloutMeta(
        session_id=session_id.strip(),
        cwd=cwd if isinstance(cwd, str) and cwd else None,
        started_at=started,
        mtime=mtime,
        path=str(path),
        model=model,
    )


def _read_session_index(path: Path) -> dict[str, str]:
    """``session id -> thread name`` from ``session_index.jsonl``. Malformed lines are skipped."""
    names: dict[str, str] = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for count, line in enumerate(handle):
                if count >= _MAX_INDEX_LINES:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                session_id = record.get("id")
                thread_name = record.get("thread_name")
                if isinstance(session_id, str) and isinstance(thread_name, str) and thread_name:
                    names[session_id.strip()] = thread_name
    except OSError:
        return names
    return names


def codex_recent_cwds(home: str | os.PathLike[str] | None = None) -> list[str]:
    """Working directories Codex has recorded recently, newest first, de-duplicated.

    Exposed for the git layer's zero-config root discovery: unlike Claude's encoded
    directory names these are literal paths, so they need no decoding and no estimate.
    """
    base = codex_root(home)
    seen: list[str] = []
    for path in _rollout_files(base / _SESSIONS_DIRNAME):
        meta = _read_meta(path)
        if meta is not None and meta.cwd and meta.cwd not in seen:
            seen.append(meta.cwd)
    return seen


# --------------------------------------------------------------------------- adapter


class CodexAdapter(ProviderAdapter):
    """Live Codex sessions, correlated from the process table and the session files."""

    name = PROVIDER

    def __init__(
        self,
        *,
        home: Path | None = None,
        runner: CommandRunner | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        super().__init__(home=home, runner=runner, which=which)
        self._root = codex_root(home)

    def _codex_dir(self) -> Path:
        return self._root

    def is_available(self) -> bool:
        return self._codex_dir().is_dir()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider=PROVIDER,
            session_discovery=True,
            process_mapping=True,
            session_state=False,
            model_identification=True,
            context_usage=False,
            token_usage=True,
            cost=False,
            quota=True,
            notes=(
                "Codex has no command that lists live sessions, so a session is matched to a "
                "running process by working directory and start time. That link is an "
                "assumption and every field depending on it is labelled ESTIMATED. Codex "
                "publishes no live session state, so state is UNKNOWN rather than guessed, and "
                "the model is read from the `turn_context` record in its rollout file, not from "
                "the `model_provider` string in `session_meta`, which is only `openai`. Its "
                "rollout files also carry `total_token_usage`, and `rate_limits` "
                "for a 5-hour and a weekly window with used_percent and resets_at; the usage "
                "layer reads both, which is why token_usage and quota are True. The quota "
                "caveat is on the metric: Codex only writes a rate-limit sample while a "
                "session is running, so it is the allowance as of the moment it was written "
                "and can still come back UNAVAILABLE. It reports no cost and no Codex prices "
                "are on file, so cost is always UNAVAILABLE. A context window id is not a "
                "token count, so context_usage is False. The sqlite state files are probed by "
                "pattern and never opened."
            ),
        )

    def discover(
        self, config: Config, processes: Sequence[AgentProcess]
    ) -> tuple[list[Session], list[CollectionNote]]:
        notes: list[CollectionNote] = []
        if not self.is_available():
            return [], notes

        state_files = probe_state_files(self.home)
        if state_files:
            notes.append(
                self.note(
                    "info",
                    f"Codex local state found in {len(state_files)} sqlite file(s) "
                    f"({', '.join(state_files[:6])}). Their names carry a version number, so "
                    "they are probed by pattern, and they are not opened: a running Codex "
                    f"holds write-ahead locks on them. Source: {SRC_CODEX_STATE_DB}.",
                )
            )

        live = [proc for proc in processes if proc.provider_hint == PROVIDER and proc.is_agent_root]
        if not live:
            return [], notes

        metas = [
            meta
            for meta in (
                _read_meta(path) for path in _rollout_files(self._codex_dir() / _SESSIONS_DIRNAME)
            )
            if meta is not None
        ]
        thread_names = _read_session_index(self._codex_dir() / _SESSION_INDEX)
        matched = _correlate(live, metas)

        sessions: list[Session] = []
        unmatched: list[int] = []
        for proc in sorted(live, key=lambda p: p.pid):
            meta = matched.get(proc.pid)
            if meta is None:
                unmatched.append(proc.pid)
            sessions.append(self._session_for(proc, meta, thread_names))

        if unmatched:
            notes.append(
                self.note(
                    "limitation",
                    f"{len(unmatched)} live Codex process(es) could not be matched to a session "
                    f"file by working directory and start time (pids "
                    f"{', '.join(str(p) for p in unmatched)}); a resumed session keeps its "
                    "original start time, which is the usual cause. They are listed with a "
                    "rollcall-local identifier, not a Codex session id.",
                )
            )
        return sessions, notes

    def _session_for(
        self, proc: AgentProcess, meta: _RolloutMeta | None, thread_names: dict[str, str]
    ) -> Session:
        started = observed(
            datetime.fromtimestamp(proc.create_time, tz=timezone.utc),
            SRC_PROCESS,
            "process start time; Codex reports no session start time to any command",
        )
        cwd: Observed[str] = (
            observed(proc.cwd, SRC_PROCESS)
            if proc.cwd
            else unavailable(SRC_PROCESS, "the process working directory could not be read")
        )

        if meta is None:
            return Session(
                provider=PROVIDER,
                session_id=f"codex:pid-{proc.pid}",
                kind=SessionKind.INTERACTIVE,
                state=SessionState.UNKNOWN,
                raw_state=None,
                name=unavailable(
                    SRC_PROCESS, "no Codex session file matched this process, so it has no name"
                ),
                cwd=cwd,
                pid=observed(proc.pid, SRC_PROCESS),
                model=unavailable(
                    SRC_PROCESS,
                    "no Codex session file matched this process, so no model can be read",
                ),
                started_at=started,
                last_activity=unavailable(
                    SRC_PROCESS, "no Codex session file matched this process"
                ),
                context_used_tokens=unavailable(SRC_PROCESS, "Codex reports no token counts"),
                context_limit_tokens=unavailable(SRC_PROCESS, "Codex reports no context limit"),
                source=SRC_PROCESS,
            )

        link = (
            "matched to this process by working directory and start time, which two "
            "concurrent Codex sessions in one directory could defeat"
        )
        thread_name = thread_names.get(meta.session_id)
        return Session(
            provider=PROVIDER,
            session_id=meta.session_id,
            kind=SessionKind.INTERACTIVE,
            state=SessionState.UNKNOWN,
            raw_state=None,
            name=(
                estimated(redact(thread_name), SRC_CODEX_SESSION_INDEX, note=link)
                if thread_name
                else unavailable(
                    SRC_CODEX_SESSION_INDEX,
                    "no thread name recorded for this session in session_index.jsonl",
                )
            ),
            cwd=cwd,
            pid=observed(proc.pid, SRC_PROCESS),
            model=(
                reported(meta.model, SRC_CODEX_ROLLOUT)
                if meta.model
                else unavailable(
                    SRC_CODEX_ROLLOUT,
                    "no turn_context record with a model in the header of this session file; "
                    "session_meta records only a model provider, which is not a model id",
                )
            ),
            started_at=started,
            last_activity=estimated(
                datetime.fromtimestamp(meta.mtime, tz=timezone.utc),
                SRC_CODEX_ROLLOUT,
                note=f"modification time of the session transcript, {link}",
            ),
            context_used_tokens=unavailable(
                SRC_CODEX_ROLLOUT, "Codex records a context window id, not a token count"
            ),
            context_limit_tokens=unavailable(
                SRC_CODEX_ROLLOUT, "Codex records a context window id, not a token count"
            ),
            source=SRC_CODEX_ROLLOUT,
        )


def _correlate(
    processes: Sequence[AgentProcess], metas: Sequence[_RolloutMeta]
) -> dict[int, _RolloutMeta]:
    """Assign at most one session file to each live process, and each file to at most one.

    Oldest process first, closest start time wins. Refusing to reuse a file is what stops
    two processes in one directory from both claiming the same session id.
    """
    taken: set[str] = set()
    result: dict[int, _RolloutMeta] = {}
    for proc in sorted(processes, key=lambda p: (p.create_time, p.pid)):
        if not proc.cwd:
            continue
        target = _norm(proc.cwd)
        best: _RolloutMeta | None = None
        best_delta = _MATCH_WINDOW_S + 1.0
        for meta in metas:
            if meta.session_id in taken or meta.cwd is None or meta.started_at is None:
                continue
            if _norm(meta.cwd) != target:
                continue
            delta = abs(meta.started_at.timestamp() - proc.create_time)
            if delta <= _MATCH_WINDOW_S and delta < best_delta:
                best, best_delta = meta, delta
        if best is not None:
            taken.add(best.session_id)
            result[proc.pid] = best
    return result


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))
