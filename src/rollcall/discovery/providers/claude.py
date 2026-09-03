"""Claude Code adapter.

Primary source is ``claude agents --json``, which is authoritative and structured. Its
output has **two shapes that coexist in one array**, verified by running it:

* interactive entries carry ``pid`` and report liveness under the key ``status``;
* background entries carry ``id`` instead, carry **no pid at all**, and report under
  ``state``.

That asymmetry is the whole reason this adapter is careful. A background session's pid is
``unavailable(...)`` with a note -- never ``0``, never the pid of some other process that
happens to be nearby, because ownership and the orphan check are built on pid identity and
a fabricated one would quietly corrupt the flagship finding.

Secondary source is ``~/.claude/projects/<encoded-path>/<session-uuid>.jsonl``. It is used
for two things and nothing else: the transcript file's modification time, which is a real
observed last-activity signal that the CLI does not report, and decoding the directory
names back into repository paths for root discovery. Those directory names are **lossy** --
the encoder replaces both ``/`` and ``.`` with ``-``, so ``-home-dev-proj--config-x`` and a
directory literally named ``proj-config`` are indistinguishable from the string alone.
Every decode is therefore a candidate, confirmed against the filesystem or labelled
``ESTIMATED``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from collections.abc import Callable, Iterator, Sequence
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
    SRC_CLAUDE_AGENTS_JSON,
    SRC_CLAUDE_DAEMON,
    SRC_CLAUDE_SESSION_FILE,
    Observed,
    estimated,
    observed,
    reported,
    unavailable,
)
from ...redact import redact
from .base import CommandRunner, ProviderAdapter, normalise_state, parse_epoch_ms

__all__ = [
    "CLAUDE_HOME_ENV",
    "ClaudeAdapter",
    "DaemonStatus",
    "claude_project_roots",
    "claude_root",
    "parse_daemon_status",
    "project_dir_names",
    "resolve_project_dir",
]

PROVIDER = "claude"
_CLAUDE_DIRNAME = ".claude"
_PROJECTS_DIRNAME = "projects"
CLAUDE_HOME_ENV = "CLAUDE_CONFIG_DIR"
"""Relocates the Claude root. Honoured here for the same reason the usage layer honours
it: on a machine that sets it, one layer reading transcripts from the real root while
another looked for their modification times under ``~/.claude`` would disagree silently."""
_WALK_BUDGET = 4000
"""Directory reads one decode may spend. A pathological name must cost a bounded amount of
I/O on a machine whose agents are mid-flight."""

_KIND_MAP = {
    "interactive": SessionKind.INTERACTIVE,
    "background": SessionKind.BACKGROUND,
}


# ----------------------------------------------------------------- background daemon


_DAEMON_DOWN_LINE = "not running"
_ROSTER_AGE = re.compile(r"roster\.json:\s*updated\s+(\d+)s\s+ago", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class DaemonStatus:
    """The two things ``claude daemon status`` states unambiguously, and nothing else.

    Only ``reports_not_running`` drives behaviour, and it is set on an exact match of one
    verified line. There is deliberately no "is running" case: the running form of that
    output was never observed, and the whole point of this parse is to avoid inventing a
    format. Anything unrecognised leaves the adapter behaving exactly as it did before, so
    a change to the human-readable block degrades to today's behaviour rather than to a
    wrong claim.
    """

    reports_not_running: bool = False
    roster_age_s: int | None = None
    error: str | None = None


def parse_daemon_status(text: str) -> DaemonStatus:
    """Read the daemon's own verdict out of ``claude daemon status``.

    Verified 2026-09-03: with the daemon down, the first line is exactly ``not running``
    and the roster line reads ``roster.json:  updated <n>s ago``. Both are matched
    narrowly; the rest of the block -- socket paths, worker counts, log size -- is
    human-readable prose and is left alone, because parsing it would be the beginning of
    this adapter rotting.
    """
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    match = _ROSTER_AGE.search(text)
    return DaemonStatus(
        reports_not_running=first.lower() == _DAEMON_DOWN_LINE,
        roster_age_s=int(match.group(1)) if match else None,
    )


_MODEL_TAIL_BYTES = 524_288
"""How much of a transcript's tail is read to find the model. These files reach tens of
megabytes -- 23 MB on the machine this was written against -- so the model comes from a
bounded tail rather than from streaming the whole thing. Reading the last half-megabyte
costs the same on a 100 KB file and a 100 MB one."""

_SYNTHETIC_MODEL_PREFIX = "<"
"""Claude Code writes ``<synthetic>`` as the model on messages it generated itself rather
than from a model turn. Reporting that as the session's model would be wrong, so anything
in angle brackets is skipped in favour of the most recent real one."""


def _tail_models(path: Path, window: int = _MODEL_TAIL_BYTES) -> tuple[str | None, int, int, bool]:
    """``(most recent model, distinct seen, bytes read, whole file read)`` from a tail.

    Only ``message.model`` is extracted. No prose, tool input or tool output is read out of
    another agent's conversation, and none of it reaches a Snapshot.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - window)
            handle.seek(start)
            chunk = handle.read()
    except OSError:
        return None, 0, 0, False

    lines = chunk.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # the window cut a record in half; that fragment is not JSON
    found: list[str] = []
    for line in lines:
        if '"model"' not in line:  # cheap filter: most records carry no model at all
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue  # a transcript being appended to right now ends in a partial line
        if not isinstance(record, dict):
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        model = message.get("model")
        if isinstance(model, str) and model and not model.startswith(_SYNTHETIC_MODEL_PREFIX):
            found.append(model)
    return (found[-1] if found else None), len(set(found)), len(chunk), start == 0


def _transcript_mtime(path: Path) -> Observed[datetime]:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return unavailable(SRC_CLAUDE_SESSION_FILE, "the session transcript could not be read")
    return observed(
        datetime.fromtimestamp(mtime, tz=timezone.utc),
        SRC_CLAUDE_SESSION_FILE,
        "modification time of the session transcript, not a provider-reported field",
    )


def _transcript_model(path: Path) -> Observed[str]:
    """The model on the most recent assistant turn of a session.

    An Opus session dispatching Sonnet subagents writes several models into one transcript,
    which is the normal case rather than an edge one. The most recent turn is reported and
    the fact that it varied goes in the note: silently picking one of several and
    presenting it as *the* model is the kind of quiet flattening this project exists to
    avoid.
    """
    model, distinct, read, complete = _tail_models(path)
    if model is None:
        return unavailable(
            SRC_CLAUDE_SESSION_FILE,
            "no assistant turn carrying a model in the tail of this session's transcript",
        )
    note = None
    if distinct > 1:
        note = (
            f"most recent of {distinct} models in this session; earlier turns used others"
            f"{'' if complete else f' (from the last {read // 1024} KB of the transcript)'}"
        )
    elif not complete:
        # One model in the window is not evidence of one model in the session. Saying
        # nothing here would let a bounded read read as a complete one.
        note = (
            f"from the most recent assistant turn; only the last {read // 1024} KB of this "
            "transcript was read, so earlier turns may have used other models"
        )
    return reported(model, SRC_CLAUDE_SESSION_FILE, note)


def _as_stale_background(session: Session) -> Session:
    """A background session the daemon does not back.

    The pid is re-issued against ``SRC_CLAUDE_DAEMON`` rather than merely left unavailable:
    "no pid is reported for background sessions" and "no daemon is running to have one" are
    different facts, and the second is the one that tells an ownership check this session
    cannot be a live claimant.
    """
    return dataclasses.replace(
        session,
        state=SessionState.UNKNOWN,
        pid=unavailable(
            SRC_CLAUDE_DAEMON,
            "background sessions are reported without a pid, and `claude daemon status` "
            "reports no daemon running, so nothing on this machine backs this session",
        ),
    )


def _humanise_seconds(seconds: int) -> str:
    if seconds >= 172_800:
        return f"{seconds / 86_400:.1f} days"
    if seconds >= 7_200:
        return f"{seconds / 3_600:.1f} hours"
    if seconds >= 120:
        return f"{seconds // 60} minutes"
    return f"{seconds}s"


# ------------------------------------------------------- project-path decoding (agent 2)


def _segment_tokens(segment: str) -> list[str]:
    """The tokens the encoder produces for one real path segment.

    ``.local`` encodes to ``-local``, so in token space it is ``["", "local"]``; that empty
    token is the only trace left of a leading dot, and matching on it is what lets
    ``...-web-api--local-tools`` resolve to ``.../web-api/.local/tools``.
    """
    return segment.replace(".", "-").split("-")


def _matching_children(base: Path, tokens: Sequence[str], index: int) -> Iterator[tuple[str, int]]:
    """Real subdirectories of ``base`` whose encoding matches the next tokens.

    Longest match first: a directory named ``web-api-v2`` must beat ``web-api`` when
    both exist, otherwise the decode walks into the wrong tree.
    """
    try:
        with os.scandir(base) as entries:
            names = sorted(e.name for e in entries if e.is_dir())
    except OSError:
        return
    matches: list[tuple[int, str]] = []
    for name in names:
        segment = _segment_tokens(name)
        end = index + len(segment)
        if list(tokens[index:end]) == segment:
            matches.append((len(segment), name))
    for length, name in sorted(matches, key=lambda m: (-m[0], m[1])):
        yield name, length


def _walk(
    base: Path, tokens: Sequence[str], index: int, budget: list[int]
) -> tuple[list[str], int, int]:
    """Deepest filesystem-confirmed decode of ``tokens[index:]`` below ``base``.

    Returns the segments matched, how many tokens they consumed, and how many *complete*
    decodes were found -- more than one means the name is genuinely ambiguous on this
    machine and the caller says so rather than picking silently.
    """
    if index >= len(tokens):
        return [], 0, 1
    if budget[0] <= 0:
        return [], 0, 0
    budget[0] -= 1
    best_segments: list[str] = []
    best_consumed = 0
    complete = 0
    for name, length in _matching_children(base, tokens, index):
        sub_segments, sub_consumed, sub_complete = _walk(
            base / name, tokens, index + length, budget
        )
        complete += sub_complete
        if length + sub_consumed > best_consumed:
            best_segments = [name, *sub_segments]
            best_consumed = length + sub_consumed
        if complete >= 2:
            break
    return best_segments, best_consumed, complete


def _naive_segments(tokens: Sequence[str]) -> list[str]:
    """Assume every ``-`` was a separator and every ``--`` a dot-directory.

    Right often enough to be useful, wrong for any segment containing a real hyphen, which
    is exactly why the result is only ever returned as ESTIMATED.
    """
    segments: list[str] = []
    pending_dot = False
    for token in tokens:
        if not token:
            pending_dot = True
            continue
        segments.append(f".{token}" if pending_dot else token)
        pending_dot = False
    return segments


def resolve_project_dir(
    encoded: str, *, root: str | os.PathLike[str] | None = None
) -> Observed[str]:
    """Decode one ``~/.claude/projects`` directory name back to a filesystem path.

    OBSERVED when the decode is confirmed to exist on disk, ESTIMATED otherwise. There is
    no third option: the encoding is lossy and a decoded string that nothing on the machine
    corroborates is a guess, and has to render as one.
    """
    name = encoded.strip()
    if not name:
        return unavailable(SRC_CLAUDE_SESSION_FILE, "empty project directory name")
    tokens = name.split("-")
    if name.startswith("-"):
        tokens = tokens[1:]  # the leading separator, not an empty segment
    if not any(tokens):
        return unavailable(SRC_CLAUDE_SESSION_FILE, f"no path could be read from {encoded!r}")

    base = Path(root) if root is not None else Path(os.sep)
    segments, consumed, complete = _walk(base, tokens, 0, [_WALK_BUDGET])
    if consumed == len(tokens) and segments:
        note = None
        if complete > 1:
            note = (
                f"{encoded!r} decodes to more than one existing directory; the encoding "
                "replaces both '/' and '.' with '-', so this is genuinely ambiguous"
            )
        return observed(str(base.joinpath(*segments)), SRC_CLAUDE_SESSION_FILE, note)

    remainder = _naive_segments(tokens[consumed:])
    guessed = base.joinpath(*segments, *remainder)
    return estimated(
        str(guessed),
        SRC_CLAUDE_SESSION_FILE,
        note=(
            f"{encoded!r} could not be confirmed on disk; '/' and '.' both encode to '-', "
            "so the segment split beyond "
            f"{str(base.joinpath(*segments)) if segments else str(base)!r} is assumed"
        ),
    )


def claude_root(home: str | os.PathLike[str] | None = None) -> Path:
    """The ``.claude`` root. An explicit ``home`` always wins, so tests stay isolated from
    whatever the developer's environment happens to set."""
    if home is not None:
        return Path(home) / _CLAUDE_DIRNAME
    override = os.environ.get(CLAUDE_HOME_ENV)
    return Path(override) if override else Path.home() / _CLAUDE_DIRNAME


def project_dir_names(home: str | os.PathLike[str] | None = None) -> list[str]:
    """Directory names under ``~/.claude/projects``, sorted. Empty when Claude is absent."""
    base = claude_root(home) / _PROJECTS_DIRNAME
    try:
        with os.scandir(base) as entries:
            return sorted(e.name for e in entries if e.is_dir())
    except OSError:
        return []


def claude_project_roots(
    home: str | os.PathLike[str] | None = None, *, root: str | os.PathLike[str] | None = None
) -> list[Observed[str]]:
    """Candidate repository roots from Claude's own project history.

    Exposed for the git layer's zero-config root discovery. Every entry carries its own
    provenance, so a caller can choose to trust only the confirmed ones.
    """
    return [resolve_project_dir(name, root=root) for name in project_dir_names(home)]


# --------------------------------------------------------------------------- adapter


class ClaudeAdapter(ProviderAdapter):
    """Sessions from ``claude agents --json``, last activity from the transcript files."""

    name = PROVIDER

    def __init__(
        self,
        *,
        home: Path | None = None,
        runner: CommandRunner | None = None,
        which: Callable[[str], str | None] | None = None,
        binary: str = "claude",
    ) -> None:
        super().__init__(home=home, runner=runner, which=which)
        self._binary = binary
        self._claude_root = claude_root(home)
        self._cli_ok: bool | None = None

    # -- presence ---------------------------------------------------------------

    def _claude_dir(self) -> Path:
        return self._claude_root

    def is_available(self) -> bool:
        return self.which(self._binary) is not None or self._claude_dir().is_dir()

    def capabilities(self) -> ProviderCapabilities:
        discovery = (
            self._cli_ok if self._cli_ok is not None else self.which(self._binary) is not None
        )
        return ProviderCapabilities(
            provider=PROVIDER,
            session_discovery=discovery,
            process_mapping=discovery,
            session_state=discovery,
            model_identification=True,
            context_usage=False,
            token_usage=True,
            cost=False,
            quota=False,
            notes=(
                "`claude agents --json` reports session id, kind, cwd, name, start time and "
                "a live state, and a pid for interactive sessions only -- background sessions "
                "expose none, so their pid is UNAVAILABLE and their owner cannot be "
                "liveness-checked. That command exposes no model, context size or token "
                "counts. Token counts come from elsewhere: the session transcripts under the "
                "Claude home carry per-message counters and the usage layer reads them, which "
                "is why token_usage is True while context_usage is not -- a cumulative token "
                "count is not a context occupancy. The model is read from the same "
                "transcripts: the most recent assistant turn, with a note when a session "
                "used several, as an Opus session dispatching Sonnet subagents does. Claude "
                "Code writes no readable "
                "remaining-allowance figure, so quota is False, and it reports no cost, so any "
                "dollar figure is ESTIMATED from a price table rather than a capability. Last "
                "activity is the transcript file's modification time."
            ),
        )

    # -- discovery --------------------------------------------------------------

    def discover(
        self, config: Config, processes: Sequence[AgentProcess]
    ) -> tuple[list[Session], list[CollectionNote]]:
        notes: list[CollectionNote] = []
        exe = self.which(self._binary)
        if exe is None:
            self._cli_ok = False
            if self._claude_dir().is_dir():
                notes.append(
                    self.note(
                        "limitation",
                        f"{self._claude_dir()} exists but `{self._binary}` is not on PATH, so "
                        "live Claude sessions cannot be listed. Session discovery is off for "
                        "this provider; nothing about Claude is inferred from the files alone.",
                    )
                )
            return [], notes

        result = self.runner([exe, "agents", "--json"], config.timeout_s)
        if not result.ok:
            self._cli_ok = False
            notes.append(
                self.note(
                    "limitation",
                    f"`{self._binary} agents --json` did not produce a session list "
                    f"({result.error}). Claude sessions are omitted rather than guessed.",
                )
            )
            return [], notes

        try:
            payload = json.loads(result.stdout)
        except ValueError as exc:
            self._cli_ok = False
            notes.append(
                self.note(
                    "error",
                    f"`{self._binary} agents --json` returned output that is not JSON ({exc}). "
                    "Claude sessions are omitted.",
                )
            )
            return [], notes

        if not isinstance(payload, list):
            self._cli_ok = False
            notes.append(
                self.note(
                    "error",
                    f"`{self._binary} agents --json` returned {type(payload).__name__}, not the "
                    "expected array of session objects. Claude sessions are omitted.",
                )
            )
            return [], notes

        self._cli_ok = True
        transcripts = self._transcript_index()
        sessions: list[Session] = []
        malformed = 0
        pidless = 0
        for entry in payload:
            if not isinstance(entry, dict):
                malformed += 1
                continue
            session = self._session_from_entry(entry, transcripts)
            if session is None:
                malformed += 1
                continue
            if not session.pid.is_available:
                pidless += 1
            sessions.append(session)

        if malformed:
            notes.append(
                self.note(
                    "error",
                    f"{malformed} entr(y/ies) from `{self._binary} agents --json` had no usable "
                    "sessionId and were dropped.",
                )
            )
        if pidless:
            notes.append(
                self.note(
                    "limitation",
                    f"{pidless} Claude session(s) report no pid -- `{self._binary} agents "
                    "--json` does not expose one for background sessions. Their pid is "
                    "UNAVAILABLE and their liveness cannot be verified, so any worktree they "
                    "hold may be reported UNKNOWN rather than owned.",
                )
            )

        sessions, daemon_notes = self._corroborate_background(exe, config, sessions)
        notes.extend(daemon_notes)
        return sessions, notes

    def _corroborate_background(
        self, exe: str, config: Config, sessions: list[Session]
    ) -> tuple[list[Session], list[CollectionNote]]:
        """Check background sessions against the daemon that is supposed to be running them.

        ``claude agents --json`` lists background sessions out of a roster file, and it keeps
        listing them after the daemon that owned them has gone. Verified 2026-09-03: two were
        reported as live against a roster last written 13.7 days earlier, with no process on
        the machine behind either. They carry no pid, so the ownership layer cannot
        liveness-check them the usual way -- but the daemon's own status is a real provider
        signal, and it costs one extra subprocess only when there is a background session to
        corroborate.

        Unrecognised output is silent rather than alarming. We cannot tell a healthy daemon
        from a changed output format, and warning on every run of a working machine would be
        worse than leaving the sessions exactly as the CLI reported them.
        """
        background = [s for s in sessions if s.kind is SessionKind.BACKGROUND]
        if not background:
            return sessions, []

        status = self._daemon_status(exe, config.timeout_s)
        if not status.reports_not_running:
            if status.error is None:
                return sessions, []
            return sessions, [
                self.note(
                    "info",
                    f"{len(background)} background session(s) could not be corroborated "
                    f"against the daemon ({status.error}); they are reported exactly as "
                    f"`{self._binary} agents --json` gave them.",
                )
            ]

        age = (
            f", and its worker roster was last updated {_humanise_seconds(status.roster_age_s)} ago"
            if status.roster_age_s is not None
            else ""
        )
        note = self.note(
            "limitation",
            f"`{self._binary} daemon status` reports the background daemon is not running"
            f"{age}. The {len(background)} background session(s) listed by `{self._binary} "
            "agents --json` are roster entries with nothing behind them, so the state each "
            "one reports is stale. It is normalised to UNKNOWN here and the provider's own "
            "word is kept on raw_state. They are still listed rather than hidden: a leftover "
            "roster entry is information, and dropping it would lose it.",
        )
        return [
            _as_stale_background(s) if s.kind is SessionKind.BACKGROUND else s for s in sessions
        ], [note]

    def _daemon_status(self, exe: str, timeout_s: float) -> DaemonStatus:
        """Ask the daemon how it is, under the same budget as every other provider call.

        ``result.stdout`` is parsed even when the run is reported as failed: the observed
        command exits 0 while saying "not running", and the message is the signal rather
        than the exit code.
        """
        result = self.runner([exe, "daemon", "status"], timeout_s)
        if not result.stdout.strip():
            return DaemonStatus(
                error=result.error or f"`{self._binary} daemon status` produced no output"
            )
        return parse_daemon_status(result.stdout)

    def _session_from_entry(
        self, entry: dict[str, object], transcripts: dict[str, Path]
    ) -> Session | None:
        session_id = entry.get("sessionId")
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        session_id = session_id.strip()

        kind_raw = entry.get("kind")
        kind = (
            _KIND_MAP.get(kind_raw, SessionKind.UNKNOWN)
            if isinstance(kind_raw, str)
            else SessionKind.UNKNOWN
        )

        # Interactive entries report under "status", background entries under "state".
        # Whichever it is, the provider's own word is kept verbatim on raw_state so that
        # normalising it into SessionState is never lossy.
        raw_state: str | None = None
        for key in ("status", "state"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                raw_state = value
                break

        pid_value = entry.get("pid")
        if isinstance(pid_value, int) and not isinstance(pid_value, bool) and pid_value > 0:
            pid: Observed[int] = reported(pid_value, SRC_CLAUDE_AGENTS_JSON)
        elif kind is SessionKind.BACKGROUND:
            pid = unavailable(
                SRC_CLAUDE_AGENTS_JSON,
                "background sessions are reported without a pid by `claude agents --json`",
            )
        else:
            pid = unavailable(SRC_CLAUDE_AGENTS_JSON, "this session entry carried no usable pid")

        cwd_value = entry.get("cwd")
        cwd: Observed[str] = (
            reported(cwd_value, SRC_CLAUDE_AGENTS_JSON)
            if isinstance(cwd_value, str) and cwd_value
            else unavailable(SRC_CLAUDE_AGENTS_JSON, "no working directory in the session entry")
        )

        name_value = entry.get("name")
        name: Observed[str] = (
            reported(redact(name_value), SRC_CLAUDE_AGENTS_JSON)
            if isinstance(name_value, str) and name_value
            else unavailable(SRC_CLAUDE_AGENTS_JSON, "no session name reported")
        )

        started = parse_epoch_ms(entry.get("startedAt"))
        started_at: Observed[datetime] = (
            reported(started, SRC_CLAUDE_AGENTS_JSON)
            if started is not None
            else unavailable(
                SRC_CLAUDE_AGENTS_JSON, "startedAt was missing or not epoch milliseconds"
            )
        )

        transcript = transcripts.get(session_id)
        last_activity: Observed[datetime] = unavailable(
            SRC_CLAUDE_AGENTS_JSON, "no transcript file found for this session id"
        )
        model: Observed[str] = unavailable(
            SRC_CLAUDE_AGENTS_JSON,
            "`claude agents --json` does not report the model, and this session has no "
            "transcript to read one from",
        )
        if transcript is not None:
            last_activity = _transcript_mtime(transcript)
            model = _transcript_model(transcript)

        return Session(
            provider=PROVIDER,
            session_id=session_id,
            kind=kind,
            state=normalise_state(raw_state),
            raw_state=raw_state,
            name=name,
            cwd=cwd,
            pid=pid,
            model=model,
            started_at=started_at,
            last_activity=last_activity,
            context_used_tokens=unavailable(
                SRC_CLAUDE_AGENTS_JSON, "context usage is not exposed by `claude agents --json`"
            ),
            context_limit_tokens=unavailable(
                SRC_CLAUDE_AGENTS_JSON, "context limit is not exposed by `claude agents --json`"
            ),
            source=SRC_CLAUDE_AGENTS_JSON,
        )

    def _transcript_index(self) -> dict[str, Path]:
        """``session id -> newest transcript path`` across every project directory.

        Built from directory listings alone. The files behind these paths are opened later
        for exactly two facts -- the modification time, and the model on the most recent
        assistant turn -- and for nothing else.
        """
        base = self._claude_dir() / _PROJECTS_DIRNAME
        found: dict[str, Path] = {}
        newest: dict[str, float] = {}
        try:
            with os.scandir(base) as projects:
                project_dirs = [entry.path for entry in projects if entry.is_dir()]
        except OSError:
            return found
        for project in sorted(project_dirs):
            try:
                with os.scandir(project) as files:
                    for entry in files:
                        if not entry.name.endswith(".jsonl"):
                            continue
                        try:
                            mtime = entry.stat().st_mtime
                        except OSError:
                            continue
                        key = entry.name[: -len(".jsonl")]
                        if mtime > newest.get(key, 0.0):
                            newest[key] = mtime
                            found[key] = Path(entry.path)
            except OSError:
                continue
        return found
