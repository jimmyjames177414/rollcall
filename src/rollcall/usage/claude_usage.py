"""Claude Code: token counters read out of session transcripts.

**Layout, verified on a real machine on 2026-09-03.** Transcripts live at
``~/.claude/projects/<encoded-project-path>/<session-uuid>.jsonl`` (``CLAUDE_CONFIG_DIR``
relocates the ``.claude`` root). Each line is one JSON record; records with
``type == "assistant"`` carry ``message.usage`` with ``input_tokens``, ``output_tokens``,
``cache_creation_input_tokens`` and ``cache_read_input_tokens``, plus ``message.model`` and
the ``cwd`` the turn ran in.

Four things about that file format decide whether the numbers come out right.

**The same message is written more than once.** On the file used to verify this, 35
assistant records carried only 19 distinct ``message.id`` values, and the duplicates held
*identical* usage. Summing every record over-counted that session by 84%. Counters are
therefore deduplicated by ``message.id``, and there is a test for it.

**The directory name is not a path.** ``-home-dev-repos-My-Project`` could decode to
several real paths, because the encoding maps both ``/`` and ``-`` onto ``-``. The ``cwd``
written inside the records is used instead; it is unambiguous and provider-reported.

**Background sessions write no transcript.** Of five live sessions on the verification
machine, the three interactive ones had a transcript file and the two background ones had
none, anywhere under ``~/.claude``. Their consumption is genuinely unreadable and is
reported as such -- which matters, because Anthropic documents that background sessions
draw on the same allowance as interactive ones, so silently omitting them would understate
a real cost.

**These files are large.** 930 MB across 680 files on the verification machine, the largest
single transcript 105 MB. Every read here is line-by-line; nothing is loaded whole.

Only counters are read. ``message.content`` is never touched, and no field containing
prose, tool input or tool output is copied into a ``Snapshot``. A snapshot can be written to
disk, served over HTTP and pasted into a bug report.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from pathlib import Path

from ..config import Config
from ..model import CollectionNote, Session, SessionKind, UsageMetric
from ..provenance import SRC_CLAUDE_SESSION_FILE, unavailable
from .attribution import UNKNOWN_MODEL, SessionUsage, TokenCounts

PROVIDER = "claude"

CLAUDE_HOME_ENV = "CLAUDE_CONFIG_DIR"

_COUNTER_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)

QUOTA_UNAVAILABLE_NOTE = (
    "Claude Code exposes no machine-readable remaining-allowance figure that rollcall can "
    "read. Verified 2026-09-03: there is no rate-limit file written by the CLI under the "
    "Claude home directory and no 'claude usage' subcommand. A statusline-state.json may be "
    "present but is written by the user's own statusline script, not by Claude Code, so it "
    "is deliberately not read -- it exists on one machine and would be a fabricated number "
    "on any other. Anthropic documents that background sessions consume subscription "
    "allowance the same as interactive ones, but that is a fact about billing, not a "
    "readable quota."
)


def claude_home() -> Path:
    """The ``.claude`` root, honouring ``CLAUDE_CONFIG_DIR``."""
    override = os.environ.get(CLAUDE_HOME_ENV)
    return Path(override) if override else Path.home() / ".claude"


def projects_dir() -> Path:
    return claude_home() / "projects"


def find_transcript(session_id: str, root: Path | None = None) -> Path | None:
    """Locate ``<projects>/*/<session_id>.jsonl``.

    Looked up by name rather than by scanning and parsing every transcript on the machine:
    the filename *is* the session id, so one directory listing answers it. Parsing all 930
    MB on every run to find a few live sessions would make the tool too slow to use.
    """
    base = root if root is not None else projects_dir()
    try:
        candidates = sorted(base.glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None
    return candidates[0] if candidates else None


def _as_count(value: object) -> int:
    """Non-negative int or nothing. ``bool`` is an ``int`` in Python and is not a count."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value >= 0 else 0


def read_transcript(path: Path, session_id: str) -> tuple[SessionUsage, str | None, int]:
    """Stream one transcript and return ``(usage, recorded_cwd, skipped_lines)``.

    ``skipped_lines`` counts records that would not parse. A transcript being appended to
    right now ends in a partial line; that is normal and must not raise.
    """
    by_model: dict[str, TokenCounts] = {}
    seen: set[str] = set()
    recorded_cwd: str | None = None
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

            cwd = record.get("cwd")
            if isinstance(cwd, str) and cwd:
                recorded_cwd = cwd

            if record.get("type") != "assistant":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue

            # Deduplicate. message.id is the provider's own identifier for the assistant
            # turn; requestId and uuid are fallbacks for older or partial records.
            key = message.get("id") or record.get("requestId") or record.get("uuid")
            if not isinstance(key, str) or not key:
                continue
            if key in seen:
                continue
            seen.add(key)

            model = message.get("model")
            model_name = model if isinstance(model, str) and model else UNKNOWN_MODEL
            counts = TokenCounts(**{k: _as_count(usage.get(k)) for k in _COUNTER_KEYS})
            by_model[model_name] = by_model.get(model_name, TokenCounts()) + counts

    return (
        SessionUsage(
            provider=PROVIDER,
            session_id=session_id,
            by_model=by_model,
            source=SRC_CLAUDE_SESSION_FILE,
            recorded_cwd=recorded_cwd,
        ),
        recorded_cwd,
        skipped,
    )


def collect(
    config: Config, sessions: Iterable[Session], root: Path | None = None
) -> tuple[list[SessionUsage], list[UsageMetric], list[CollectionNote]]:
    """Read consumption for the Claude sessions rollcall already discovered.

    Scoped to discovered sessions on purpose. Reading every transcript ever written would
    turn this into an account-wide usage dashboard -- which two incumbents already do far
    better -- and would cost seconds per run. The limitation is recorded as a note.
    """
    usages: list[SessionUsage] = []
    notes: list[CollectionNote] = []
    base = root if root is not None else projects_dir()

    if not base.is_dir():
        notes.append(
            CollectionNote(
                "info",
                f"usage:{PROVIDER}",
                f"no Claude transcript directory at {base}; no Claude usage read",
            )
        )
        return usages, _quota_metrics(), notes

    claude_sessions = [s for s in sessions if s.provider == PROVIDER]
    missing_background = 0
    missing_other: list[str] = []
    skipped_lines = 0
    budget_exceeded = False
    started = time.monotonic()

    for session in claude_sessions:
        if time.monotonic() - started > config.timeout_s:
            budget_exceeded = True
            break
        transcript = find_transcript(session.session_id, base)
        if transcript is None:
            if session.kind is SessionKind.BACKGROUND:
                missing_background += 1
            else:
                missing_other.append(session.session_id)
            continue
        try:
            usage, recorded_cwd, skipped = read_transcript(transcript, session.session_id)
        except OSError as exc:
            notes.append(
                CollectionNote(
                    "error",
                    f"usage:{PROVIDER}",
                    f"could not read transcript for session {session.session_id}: {exc}",
                )
            )
            continue
        skipped_lines += skipped
        if recorded_cwd is None and session.cwd.value:
            usage = SessionUsage(
                provider=usage.provider,
                session_id=usage.session_id,
                by_model=usage.by_model,
                source=usage.source,
                recorded_cwd=session.cwd.value,
            )
        usages.append(usage)

    if missing_background:
        notes.append(
            CollectionNote(
                "limitation",
                f"usage:{PROVIDER}",
                (
                    f"{missing_background} background session(s) have no transcript file, so "
                    f"their token consumption is UNAVAILABLE rather than zero. Background "
                    f"sessions do draw on the same allowance as interactive ones."
                ),
            )
        )
    if missing_other:
        notes.append(
            CollectionNote(
                "limitation",
                f"usage:{PROVIDER}",
                (
                    f"{len(missing_other)} session(s) had no transcript under {base}; their "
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
                    f"skipped {skipped_lines} unparseable transcript line(s); a session being "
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
                    f"stopped reading transcripts after the {config.timeout_s}s budget; "
                    f"{len(claude_sessions) - len(usages)} session(s) were not read and are "
                    f"absent from every total"
                ),
            )
        )

    notes.append(
        CollectionNote(
            "limitation",
            f"usage:{PROVIDER}",
            (
                "usage covers the sessions in this snapshot only, not every transcript on the "
                "machine; rollcall attributes consumption to worktrees rather than reporting "
                "account-wide totals"
            ),
        )
    )
    return usages, _quota_metrics(), notes


def _quota_metrics() -> list[UsageMetric]:
    """Both allowance windows, always UNAVAILABLE, always with the reason attached.

    Emitted rather than omitted: "we looked and Claude does not expose this" is a different
    statement from saying nothing, and only one of them can be checked.
    """
    return [
        UsageMetric(
            provider=PROVIDER,
            name="rate_limit_used_percent",
            value=unavailable(SRC_CLAUDE_SESSION_FILE, QUOTA_UNAVAILABLE_NOTE),
            unit="percent",
            window=window,
            scope=None,
        )
        for window in ("5h", "weekly")
    ]
