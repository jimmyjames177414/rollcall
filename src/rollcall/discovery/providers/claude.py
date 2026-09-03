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

import json
import os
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
)
from ...provenance import (
    SRC_CLAUDE_AGENTS_JSON,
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
    "claude_project_roots",
    "claude_root",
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
            model_identification=False,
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
                "count is not a context occupancy. No model is reported per session; the model "
                "id is in the transcripts and is used to price consumption, but nothing "
                "surfaces it on the session. Claude Code writes no readable "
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
        activity = self._transcript_mtimes()
        sessions: list[Session] = []
        malformed = 0
        pidless = 0
        for entry in payload:
            if not isinstance(entry, dict):
                malformed += 1
                continue
            session = self._session_from_entry(entry, activity)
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
        return sessions, notes

    def _session_from_entry(
        self, entry: dict[str, object], activity: dict[str, float]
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

        mtime = activity.get(session_id)
        last_activity: Observed[datetime] = (
            observed(
                datetime.fromtimestamp(mtime, tz=timezone.utc),
                SRC_CLAUDE_SESSION_FILE,
                "modification time of the session transcript, not a provider-reported field",
            )
            if mtime is not None
            else unavailable(SRC_CLAUDE_AGENTS_JSON, "no transcript file found for this session id")
        )

        return Session(
            provider=PROVIDER,
            session_id=session_id,
            kind=kind,
            state=normalise_state(raw_state),
            raw_state=raw_state,
            name=name,
            cwd=cwd,
            pid=pid,
            model=unavailable(
                SRC_CLAUDE_AGENTS_JSON, "`claude agents --json` does not report the model"
            ),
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

    def _transcript_mtimes(self) -> dict[str, float]:
        """``session id -> transcript mtime`` across every project directory.

        Directory listings and ``stat`` only: the transcripts themselves are another
        agent's conversation and are never read here.
        """
        base = self._claude_dir() / _PROJECTS_DIRNAME
        found: dict[str, float] = {}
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
                        if mtime > found.get(key, 0.0):
                            found[key] = mtime
            except OSError:
                continue
        return found
