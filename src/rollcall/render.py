"""Terminal rendering. OWNER: implementation agent 5.

Pure: takes a Snapshot, returns a string. No printing, no colour detection side effects, so
the output is testable byte-for-byte.

Three rules shape everything here:

* **The unclaimed line is the product.** Everything above it is a nicer ``ps``. It is
  always printed, including when the count is zero, because zero is a real and reassuring
  answer and suppressing it would make its absence ambiguous.
* **Provenance survives to the screen.** An UNAVAILABLE value renders as ``-`` through
  ``Observed.render()``, never as ``0`` and never as an empty cell; an ESTIMATED one keeps
  its ``~``. A screenshot that cannot be told apart from a fabricated one is worthless.
* **Synthetic data says so.** ``is_demo`` produces a banner that cannot be missed.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sys
import textwrap
import unicodedata

from .model import (
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Risk,
    RiskSeverity,
    Session,
    SessionState,
    Snapshot,
    Worktree,
)
from .provenance import Provenance

__all__ = [
    "render_capabilities",
    "render_risks",
    "render_sessions",
    "render_summary",
    "render_table",
]

DEFAULT_WIDTH = 100
MIN_WIDTH = 60
PID_WIDTH = 13  # "pid 3754467" plus the two-space gutter
CTX_WIDTH = 6  # "100%" plus the two-space gutter
MAX_WIDTH = 200
INDENT = "  "

# --------------------------------------------------------------------------- glyphs


@dataclasses.dataclass(frozen=True)
class _Glyphs:
    active: str
    idle: str
    unclaimed: str
    shared: str
    unknown: str
    dot: str
    rule: str
    ellipsis: str
    yes: str
    no: str
    dash: str


UNICODE_GLYPHS = _Glyphs("●", "○", "!", "◆", "?", "·", "═", "…", "✅", "❌", "—")
ASCII_GLYPHS = _Glyphs("*", "o", "!", "#", "?", "-", "=", "...", "yes", "no", "-")


def _ascii_only() -> bool:
    """True when stdout cannot encode the glyph set.

    Asked by trying the actual characters rather than by matching encoding names: a Windows
    console reporting ``cp437`` and one reporting ``cp65001`` differ in exactly this, and a
    ``UnicodeEncodeError`` at print time would take the whole roll call with it.
    """
    encoding = getattr(sys.stdout, "encoding", None)
    if not encoding:
        return True
    try:
        "".join(
            (
                UNICODE_GLYPHS.active,
                UNICODE_GLYPHS.idle,
                UNICODE_GLYPHS.shared,
                UNICODE_GLYPHS.dot,
                UNICODE_GLYPHS.rule,
                UNICODE_GLYPHS.ellipsis,
                UNICODE_GLYPHS.yes,
                UNICODE_GLYPHS.no,
                UNICODE_GLYPHS.dash,
            )
        ).encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return True
    return False


def _glyphs() -> _Glyphs:
    return ASCII_GLYPHS if _ascii_only() else UNICODE_GLYPHS


# --------------------------------------------------------------------------- colour

_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_CYAN = "\x1b[36m"

_STATE_COLOR: dict[OwnershipState, str] = {
    OwnershipState.ACTIVE: _GREEN,
    OwnershipState.IDLE: _CYAN,
    OwnershipState.UNCLAIMED: _YELLOW + _BOLD,
    OwnershipState.SHARED: _RED + _BOLD,
    OwnershipState.UNKNOWN: _DIM,
}

# The states the ownership correlator treats as "doing something". Duplicated rather than
# imported so this module stays a pure function of a Snapshot and does not depend on gitscan.
_SESSION_WORKING = frozenset({SessionState.WORKING, SessionState.WAITING_FOR_INPUT})

_SEVERITY_COLOR: dict[RiskSeverity, str] = {
    RiskSeverity.CRITICAL: _RED + _BOLD,
    RiskSeverity.HIGH: _RED,
    RiskSeverity.MEDIUM: _YELLOW,
    RiskSeverity.INFO: _DIM,
}


def _c(text: str, code: str, *, color: bool) -> str:
    return f"{code}{text}{_RESET}" if color and text else text


# ------------------------------------------------------------------------- geometry


def _width() -> int:
    cols = shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns
    return max(MIN_WIDTH, min(MAX_WIDTH, cols))


def _dw(text: str) -> int:
    """Display width in terminal cells. ``✅`` and friends occupy two."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _dw(text))


def _truncate_left(text: str, width: int, ellipsis: str) -> str:
    """Keep the tail. ``.claude/worktrees/poc-aws-move`` is meaningful at the end, not the
    start, and so is a branch name."""
    if _dw(text) <= width:
        return text
    keep = width - len(ellipsis)
    return ellipsis[:width] if keep <= 0 else ellipsis + text[-keep:]


def _truncate_right(text: str, width: int, ellipsis: str) -> str:
    """Keep the head. A session name or a provider is identified by how it starts."""
    if _dw(text) <= width:
        return text
    keep = width - len(ellipsis)
    return ellipsis[:width] if keep <= 0 else text[:keep] + ellipsis


def _truncate_smart(text: str, width: int, ellipsis: str) -> str:
    """Paths lose their head, identifiers lose their tail. A session name truncated from
    the left is unrecognisable; a path truncated from the right is."""
    if "/" in text or "\\" in text:
        return _truncate_left(text, width, ellipsis)
    return _truncate_right(text, width, ellipsis)


def _fit(text: str, width: int, glyphs: _Glyphs, gutter: int = 2) -> str:
    """Truncate to ``width - gutter`` and pad to ``width`` so two full cells never touch."""
    return _pad(_truncate_left(text, max(1, width - gutter), glyphs.ellipsis), width)


def _fit_right(text: str, width: int, glyphs: _Glyphs, gutter: int = 2) -> str:
    """``_fit`` for a column holding an identifier rather than a path."""
    return _pad(_truncate_right(text, max(1, width - gutter), glyphs.ellipsis), width)


def _wrap(text: str, width: int, indent: str, subsequent: str | None = None) -> list[str]:
    tail = indent if subsequent is None else subsequent
    body = textwrap.wrap(text, width=max(20, width - len(tail))) or [""]
    return [(indent if i == 0 else tail) + line for i, line in enumerate(body)]


# ------------------------------------------------------------------------ row model


@dataclasses.dataclass(frozen=True)
class _Row:
    state: OwnershipState
    dirty: bool
    label: str
    owner: str
    pid: str
    branch: str
    changes: str
    facts: str
    explanation: str


_STATE_RANK: dict[OwnershipState, int] = {
    OwnershipState.SHARED: 0,
    OwnershipState.UNCLAIMED: 1,  # +1 when clean: dirty and unowned is the headline
    OwnershipState.UNKNOWN: 3,
    OwnershipState.ACTIVE: 4,
    OwnershipState.IDLE: 5,
}


def _state_glyph(state: OwnershipState, glyphs: _Glyphs) -> str:
    return {
        OwnershipState.ACTIVE: glyphs.active,
        OwnershipState.IDLE: glyphs.idle,
        OwnershipState.UNCLAIMED: glyphs.unclaimed,
        OwnershipState.SHARED: glyphs.shared,
        OwnershipState.UNKNOWN: glyphs.unknown,
    }[state]


def _worktree_label(worktree: Worktree) -> str:
    """Directory name for a primary worktree, path relative to the repo for the rest."""
    root = worktree.repo_root.rstrip("/\\")
    if worktree.path.rstrip("/\\") == root:
        return os.path.basename(root) or worktree.path
    for sep in ("/", "\\"):
        if worktree.path.startswith(root + sep):
            return worktree.path[len(root) + 1 :]
    return worktree.path


def _changes_text(worktree: Worktree) -> str:
    if not worktree.state.is_known:
        return "-"  # git could not be read: not the same thing as clean
    count = worktree.state.change_count
    if count == 0:
        return "clean"
    return "1 file" if count == 1 else f"{count} files"


def _context_text(session: Session | None) -> str:
    if session is None:
        return "-"
    fraction = session.context_fraction
    return "-" if fraction is None else f"{round(fraction * 100)}%"


def _rows(snapshot: Snapshot, glyphs: _Glyphs) -> list[_Row]:
    rows: list[_Row] = []
    for worktree in snapshot.worktrees:
        ownership = snapshot.ownership_for(worktree.path)
        state = ownership.state if ownership else OwnershipState.UNKNOWN
        session = (
            snapshot.session_by_id(ownership.session_id)
            if ownership and ownership.session_id
            else None
        )
        if session is not None:
            owner = f"{session.provider}/{session.kind.value}"
        elif ownership is not None and ownership.provider:
            owner = ownership.provider
        else:
            owner = "-"

        facts: list[str] = []
        if ownership is not None:
            facts.append(ownership.session_id or "no session")
            facts.append(f"basis {ownership.basis.value} ({ownership.confidence:.2f})")
        if session is not None:
            facts.append(f"model {session.model.render()}")
            facts.append(f"ctx {_context_text(session)}")
            facts.append(f"state {session.state.value}")
        ahead = worktree.state.ahead.render() if worktree.state.ahead else "-"
        behind = worktree.state.behind.render() if worktree.state.behind else "-"
        facts.append(f"ahead {ahead} behind {behind}")
        repo_name = os.path.basename(worktree.repo_root.rstrip("/\\")) or "-"
        facts.append(f"repo {repo_name}")
        if worktree.state.error:
            facts.append(f"git: {worktree.state.error}")

        rows.append(
            _Row(
                state=state,
                dirty=worktree.state.is_dirty,
                label=_worktree_label(worktree),
                owner=owner,
                pid=f"pid {ownership.pid}" if ownership and ownership.pid else "-",
                branch=worktree.branch.render(),
                changes=_changes_text(worktree),
                facts=f" {glyphs.dot} ".join(facts),
                explanation=ownership.explanation if ownership else "",
            )
        )

    def sort_key(row: _Row) -> tuple[int, str]:
        rank = _STATE_RANK.get(row.state, 6)
        if row.state is OwnershipState.UNCLAIMED and not row.dirty:
            rank += 1
        return (rank, row.label)

    return sorted(rows, key=sort_key)


# ------------------------------------------------------------------------- sections


def _banner(snapshot: Snapshot, *, color: bool, glyphs: _Glyphs, width: int) -> list[str]:
    """Synthetic data is labelled or it is a lie. Not optional, not subtle."""
    if not snapshot.is_demo:
        return []
    rule = INDENT + glyphs.rule * (width - len(INDENT) * 2)
    text = INDENT + f"DEMO DATA {glyphs.dash} synthetic, not this machine"
    code = _YELLOW + _BOLD
    return [_c(rule, code, color=color), _c(text, code, color=color), _c(rule, code, color=color)]


def _live_agents(snapshot: Snapshot) -> int:
    return sum(1 for p in snapshot.processes if p.is_agent_root)


def _background_sessions(snapshot: Snapshot) -> int:
    return sum(1 for s in snapshot.sessions if not s.pid.is_available)


def _unclaimed_dirty(snapshot: Snapshot) -> list[Worktree]:
    out: list[Worktree] = []
    for worktree in snapshot.worktrees:
        ownership = snapshot.ownership_for(worktree.path)
        if ownership and ownership.state is OwnershipState.UNCLAIMED and worktree.state.is_dirty:
            out.append(worktree)
    return out


def _maybe_owned_from_above(snapshot: Snapshot) -> list[Worktree]:
    """Uncommitted work with nobody in it, where an agent runs in a folder above.

    That agent may be working in it, so the state is UNKNOWN and not UNCLAIMED. It may just as
    well have nothing to do with it, and one agent open in the repository root is ordinary, so
    leaving these out of the headline would hide abandoned work most of the time.
    """
    out: list[Worktree] = []
    for worktree in snapshot.worktrees:
        ownership = snapshot.ownership_for(worktree.path)
        if (
            ownership
            and ownership.state is OwnershipState.UNKNOWN
            and ownership.basis is OwnershipBasis.PROCESS_CWD_ANCESTOR
            and worktree.state.is_dirty
        ):
            out.append(worktree)
    return out


def _header_line(snapshot: Snapshot, *, color: bool, glyphs: _Glyphs, width: int) -> str:
    agents = _live_agents(snapshot)
    parts = [f"{agents} agent{'' if agents == 1 else 's'} live"]
    background = _background_sessions(snapshot)
    if background:
        parts.append(f"{background} background session{'' if background == 1 else 's'}")
    parts.append(f"{len(snapshot.worktrees)} worktree{'' if len(snapshot.worktrees) == 1 else 's'}")
    parts.append(
        f"{len(snapshot.repositories)} repo{'' if len(snapshot.repositories) == 1 else 's'}"
    )
    left = INDENT + f" {glyphs.dot} ".join(parts)
    right = f"rollcall {snapshot.tool_version}"
    gap = max(1, width - _dw(left) - _dw(right) - len(INDENT))
    return _c(left, _BOLD, color=color) + " " * gap + _c(right, _DIM, color=color)


def _unclaimed_lines(snapshot: Snapshot, *, color: bool) -> list[str]:
    """The point of the tool. Printed even when the answer is zero."""
    maybe = len(_maybe_owned_from_above(snapshot))
    count = len(_unclaimed_dirty(snapshot)) + maybe
    # "owns" is more than is known about the ones an agent above may be working in.
    verb = "sits in" if maybe else "owns"
    if count == 1:
        text = f"1 worktree holds uncommitted changes and no live process {verb} it."
    else:
        text = f"{count} worktrees hold uncommitted changes and no live process {verb} them."
    code = _YELLOW + _BOLD if count else _GREEN
    lines = [_c(INDENT + text, code, color=color)]
    if maybe:
        subject = "It" if count == 1 else "They" if maybe == count else f"{maybe} of them"
        text = f"{subject} may belong to an agent in a folder above, so the owner is UNKNOWN."
        lines.append(_c(INDENT + text, _YELLOW, color=color))

    unknown = sum(
        1
        for w in snapshot.worktrees
        if (o := snapshot.ownership_for(w.path)) and o.state is OwnershipState.UNKNOWN
    )
    unknown -= maybe  # already named above
    if unknown:
        noun = "worktree" if unknown == 1 else "worktrees"
        lines.append(
            _c(
                INDENT + f"{unknown} {noun} could not be attributed to any session.",
                _DIM,
                color=color,
            )
        )
    return lines


def _risk_line(snapshot: Snapshot, *, color: bool) -> list[str]:
    critical = sum(1 for r in snapshot.risks if r.severity is RiskSeverity.CRITICAL)
    high = sum(1 for r in snapshot.risks if r.severity is RiskSeverity.HIGH)
    if not (critical or high):
        return []
    counts = ", ".join(
        part
        for part in (
            f"{critical} critical" if critical else "",
            f"{high} high" if high else "",
        )
        if part
    )
    total = critical + high
    noun = "finding needs" if total == 1 else "findings need"
    return [
        _c(
            INDENT + f"{total} {noun} attention ({counts}). Run: rollcall risks",
            _RED,
            color=color,
        )
    ]


def _note_lines(snapshot: Snapshot, *, color: bool, width: int) -> list[str]:
    """A "0 agents" answer without its explanation is this tool's worst failure mode."""
    lines: list[str] = []
    for note in snapshot.notes:
        if note.level not in ("limitation", "error"):
            continue
        code = _RED if note.level == "error" else _YELLOW
        wrapped = _wrap(f"{note.level}  {note.scope}: {note.message}", width, INDENT + "    ")
        wrapped[0] = f"{INDENT}! " + wrapped[0].lstrip()
        lines.extend(_c(line, code, color=color) for line in wrapped)
    return lines


def _unattached_sessions(snapshot: Snapshot) -> list[Session]:
    claimed: set[str] = set()
    for ownership in snapshot.ownerships:
        if ownership.session_id:
            claimed.add(ownership.session_id)
        claimed.update(ownership.competing)
    return [s for s in snapshot.sessions if s.session_id not in claimed]


def _usage_lines(snapshot: Snapshot, *, color: bool, width: int) -> list[str]:
    if not snapshot.usage:
        return []
    lines = ["", _c(INDENT + "usage", _BOLD, color=color)]
    for metric in snapshot.usage:
        rendered = metric.value.render()
        value = f"{rendered} {metric.unit}" if metric.value.is_available else rendered
        scope = metric.scope or metric.account or "account-wide"
        row = (
            f"{INDENT}  {_pad(metric.provider, 8)}{_pad(metric.name, 26)}"
            f"{_pad(value, 18)}{_pad(metric.value.provenance.value, 19)}"
            f"{_truncate_smart(scope, 30, _glyphs().ellipsis)}"
        )
        lines.append(row.rstrip())
        if metric.value.note:
            lines.extend(
                _c(line, _DIM, color=color)
                for line in _wrap(metric.value.note, width, INDENT + "    ")
            )
    return lines


# --------------------------------------------------------------------------- public


def render_table(snapshot: Snapshot, *, color: bool = True, wide: bool = False) -> str:
    """The default view: one row per worktree, ownership state first."""
    glyphs = _glyphs()
    width = _width()
    lines: list[str] = []
    lines.extend(_banner(snapshot, color=color, glyphs=glyphs, width=width))
    lines.append(_header_line(snapshot, color=color, glyphs=glyphs, width=width))
    lines.append("")

    rows = _rows(snapshot, glyphs)

    # Fixed columns, then the leftover split between the two that carry the meaning.
    fixed = len(INDENT) + 2 + 11 + 20 + PID_WIDTH + 9
    spare = max(30, width - fixed)
    label_w = max(18, int(spare * 0.6))
    branch_w = max(12, spare - label_w)

    if wide:
        header = (
            f"{INDENT}  {_pad('STATE', 11)}{_pad('WORKTREE', label_w)}{_pad('OWNER', 20)}"
            f"{_pad('PID', PID_WIDTH)}{_pad('BRANCH', branch_w)}CHANGES"
        )
        lines.append(_c(header.rstrip(), _DIM, color=color))

    for row in rows:
        glyph = _state_glyph(row.state, glyphs)
        code = _STATE_COLOR.get(row.state, "")
        head = _c(f"{INDENT}{glyph} {_pad(row.state.value, 11)}", code, color=color)
        body = (
            f"{_fit(row.label, label_w, glyphs)}{_fit_right(row.owner, 20, glyphs)}"
            f"{_fit_right(row.pid, PID_WIDTH, glyphs)}{_fit(row.branch, branch_w, glyphs)}"
            f"{row.changes}"
        )
        lines.append((head + body).rstrip())
        if wide:
            lines.extend(
                _c(line, _DIM, color=color).rstrip()
                for line in _wrap(row.facts, width, INDENT + "      ")
            )
            if row.explanation:
                lines.extend(
                    _c(line, _DIM, color=color)
                    for line in _wrap(row.explanation, width, INDENT + "      ")
                )

    if not rows:
        empty = (
            "no agent processes and no worktrees found."
            if not snapshot.processes and not snapshot.sessions
            else "no worktrees found."
        )
        lines.append(_c(INDENT + empty, _DIM, color=color))

    unattached = _unattached_sessions(snapshot)
    if unattached and (wide or not rows):
        lines.append("")
        lines.append(_c(INDENT + "sessions with no worktree", _BOLD, color=color))
        for session in unattached:
            pid = session.pid.render()
            line = (
                f"{INDENT}  {_pad(session.provider + '/' + session.kind.value, 22)}"
                f"{_pad(session.session_id, 26)}{_pad('pid ' + pid, 12)}"
                f"{session.cwd.render()}"
            )
            lines.append(line.rstrip())
    elif unattached:
        lines.append("")
        noun = "session" if len(unattached) == 1 else "sessions"
        verb = "owns" if len(unattached) == 1 else "own"
        lines.append(
            _c(
                f"{INDENT}{len(unattached)} {noun} {verb} no worktree. Run: rollcall sessions",
                _DIM,
                color=color,
            )
        )

    if wide:
        lines.extend(_usage_lines(snapshot, color=color, width=width))

    lines.append("")
    lines.extend(_unclaimed_lines(snapshot, color=color))
    lines.extend(_risk_line(snapshot, color=color))
    notes = _note_lines(snapshot, color=color, width=width)
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


def render_summary(snapshot: Snapshot, *, color: bool = True) -> str:
    """The headline counts, including the unclaimed count that is the point of the tool."""
    glyphs = _glyphs()
    width = _width()
    lines: list[str] = []
    lines.extend(_banner(snapshot, color=color, glyphs=glyphs, width=width))
    lines.append(_header_line(snapshot, color=color, glyphs=glyphs, width=width))
    lines.append("")
    lines.extend(_unclaimed_lines(snapshot, color=color))
    lines.extend(_risk_line(snapshot, color=color))
    notes = _note_lines(snapshot, color=color, width=width)
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


def _strip_provider_prefix(provider: str, model: str) -> str:
    """Drop a leading provider name that the OWNER column on the same row already shows.

    Safe by construction rather than by sampling: the only text this can remove is text
    already visible one column to the left, so the full id stays recoverable as
    ``<provider>-<shown>``. A model id that does not begin with its provider's name --
    ``gpt-5-codex`` under ``codex`` -- comes back untouched, which matters because the set
    of model ids a provider can return is not knowable in advance.
    """
    prefix = f"{provider.lower()}-"
    if model.lower().startswith(prefix) and len(model) > len(prefix):
        return model[len(prefix) :]
    return model


def _model_cell(session: Session) -> str:
    """The MODEL column: shortened for width, with its provenance marker intact.

    Display only. ``Session.model``, ``--json``, ``--wide`` and the web UI all keep the
    full id, because that is the string someone pastes into a bug report.
    """
    if not session.model.is_available:
        return session.model.render()
    marker = "~" if session.model.provenance is Provenance.ESTIMATED else ""
    return marker + _strip_provider_prefix(session.provider, str(session.model.value))


def _session_marker(session: Session, *, attached: bool, glyphs: _Glyphs) -> tuple[str, str]:
    """The glyph carries the ownership fact, because that is the question this view answers.
    The provider's own word for what the session is doing has its own column."""
    if not attached:
        return glyphs.unclaimed, _STATE_COLOR[OwnershipState.UNCLAIMED]
    if session.state in _SESSION_WORKING:
        return glyphs.active, _GREEN
    return glyphs.idle, _CYAN


def render_sessions(snapshot: Snapshot, *, color: bool = True) -> str:
    """One row per provider session: who is running, where, and whether it holds a worktree.

    A session that owns no worktree is the notable one here, so those sort to the top and
    carry the ``!`` marker. "Owns no worktree" is a known fact, not a missing one, and is
    never rendered as ``-``: that mark is reserved for what a provider does not expose.
    """
    glyphs = _glyphs()
    width = _width()
    lines: list[str] = []
    lines.extend(_banner(snapshot, color=color, glyphs=glyphs, width=width))

    unattached = {s.session_id for s in _unattached_sessions(snapshot)}
    providers = sorted({s.provider for s in snapshot.sessions})
    background = _background_sessions(snapshot)
    total = len(snapshot.sessions)

    parts = [f"{total} session{'' if total == 1 else 's'}"]
    parts.append(f"{len(providers)} provider{'' if len(providers) == 1 else 's'}")
    if background:
        parts.append(f"{background} background")
    left = INDENT + f" {glyphs.dot} ".join(parts)
    right = f"rollcall {snapshot.tool_version}"
    gap = max(1, width - _dw(left) - _dw(right) - len(INDENT))
    lines.append(_c(left, _BOLD, color=color) + " " * gap + _c(right, _DIM, color=color))
    lines.append("")

    # MODEL is sized to what it actually holds -- `opus-5` and `gpt-5-codex` want very
    # different widths -- and the working directory takes everything left over, since it
    # truncates from the left and is the most compressible thing on the row.
    cells = {s.session_id: _model_cell(s) for s in snapshot.sessions}
    widest = max((len(c) for c in cells.values()), default=0)
    model_w = min(26, max(len("MODEL"), widest) + 2)
    cwd_w = max(16, width - (len(INDENT) + 2 + 20 + 20 + 10 + 9 + CTX_WIDTH) - model_w)

    if snapshot.sessions:
        header = (
            f"{INDENT}  {_pad('OWNER', 20)}{_pad('SESSION', 20)}{_pad('STATE', 10)}"
            f"{_pad('PID', 9)}{_pad('MODEL', model_w)}{_pad('CTX', CTX_WIDTH)}WORKING DIRECTORY"
        )
        lines.append(_c(header.rstrip(), _DIM, color=color))

    def sort_key(session: Session) -> tuple[int, str, str]:
        first = 0 if session.session_id in unattached else 1
        return (first, session.provider, session.name.value or session.session_id)

    for session in sorted(snapshot.sessions, key=sort_key):
        glyph, code = _session_marker(
            session, attached=session.session_id not in unattached, glyphs=glyphs
        )
        name = session.name.render() if session.name.is_available else session.session_id
        state = _pad(_truncate_right(session.state.value, 8, glyphs.ellipsis), 10)
        row = (
            _c(f"{INDENT}{glyph} ", code, color=color)
            + _fit_right(f"{session.provider}/{session.kind.value}", 20, glyphs)
            + _fit_right(name, 20, glyphs)
            + state
            + _fit_right(session.pid.render(), 9, glyphs)
            + _fit_right(cells[session.session_id], model_w, glyphs)
            + _fit_right(_context_text(session), CTX_WIDTH, glyphs)
            + _truncate_left(session.cwd.render(), cwd_w, glyphs.ellipsis)
        )
        lines.append(row.rstrip())

    if not snapshot.sessions:
        lines.append(_c(INDENT + "no provider sessions found.", _DIM, color=color))

    lines.append("")
    count = len(unattached)
    if count == 1:
        text = "1 session owns no worktree (marked ! above)."
    elif count:
        text = f"{count} sessions own no worktree (marked ! above)."
    else:
        text = "0 sessions own no worktree: every one of them maps to a worktree."
    lines.append(_c(INDENT + text, _YELLOW + _BOLD if count else _GREEN, color=color))

    notes = _note_lines(snapshot, color=color, width=width)
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


def render_risks(snapshot: Snapshot, *, color: bool = True) -> str:
    glyphs = _glyphs()
    width = _width()
    lines: list[str] = []
    lines.extend(_banner(snapshot, color=color, glyphs=glyphs, width=width))

    risks: list[Risk] = sorted(snapshot.risks, key=lambda r: (r.severity.rank, r.title))
    count = len(risks)
    head = INDENT + (f"{count} finding" if count == 1 else f"{count} findings")
    right = f"rollcall {snapshot.tool_version}"
    gap = max(1, width - _dw(head) - _dw(right) - len(INDENT))
    lines.append(_c(head, _BOLD, color=color) + " " * gap + _c(right, _DIM, color=color))
    lines.append("")

    if not risks and not _unclaimed_dirty(snapshot) and not _maybe_owned_from_above(snapshot):
        lines.append(_c(INDENT + "nothing needs attention.", _GREEN, color=color))
    gutter = INDENT + " " * 12
    for risk in risks:
        code = _SEVERITY_COLOR.get(risk.severity, "")
        lines.append(
            _c(f"{INDENT}{glyphs.unclaimed} {_pad(risk.severity.value, 10)}", code, color=color)
            + risk.title
        )
        lines.extend(_c(line, _DIM, color=color) for line in _wrap(risk.explanation, width, gutter))
        for subject in risk.subjects:
            lines.append(f"{gutter}where  {subject}")
        for item in risk.evidence:
            lines.append(_c(f"{gutter}why    {item}", _DIM, color=color))
        if risk.suggested_action:
            lines.extend(_wrap("do     " + risk.suggested_action, width, gutter, gutter + " " * 7))
        lines.append("")

    lines.extend(_unclaimed_lines(snapshot, color=color))
    notes = _note_lines(snapshot, color=color, width=width)
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


_CAPABILITY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("SESSIONS", "session_discovery"),
    ("PROCESS", "process_mapping"),
    ("STATE", "session_state"),
    ("MODEL", "model_identification"),
    ("CONTEXT", "context_usage"),
    ("TOKENS", "token_usage"),
    ("COST", "cost"),
    ("QUOTA", "quota"),
)


def render_capabilities(snapshot: Snapshot, *, color: bool = True) -> str:
    """What each provider adapter can and cannot do. Honesty made visible."""
    glyphs = _glyphs()
    width = _width()
    lines: list[str] = []
    lines.extend(_banner(snapshot, color=color, glyphs=glyphs, width=width))
    lines.append(_c(INDENT + "what each provider adapter can and cannot do", _BOLD, color=color))
    lines.append("")

    providers: list[ProviderCapabilities] = sorted(snapshot.capabilities, key=lambda c: c.provider)
    if not providers:
        lines.append(_c(INDENT + "no provider adapters reported capabilities.", _DIM, color=color))
        return "\n".join(lines)

    name_w = max(len("PROVIDER"), *(len(p.provider) for p in providers)) + 2
    cell_w = max(_dw(glyphs.yes), _dw(glyphs.no)) + 2
    header = INDENT + _pad("PROVIDER", name_w)
    widths = [max(len(title) + 2, cell_w) for title, _ in _CAPABILITY_COLUMNS]
    for (title, _), column_w in zip(_CAPABILITY_COLUMNS, widths, strict=True):
        header += _pad(title, column_w)
    lines.append(_c(header.rstrip(), _DIM, color=color))

    for provider in providers:
        row = INDENT + _pad(provider.provider, name_w)
        for (_, attribute), column_w in zip(_CAPABILITY_COLUMNS, widths, strict=True):
            enabled = bool(getattr(provider, attribute))
            mark = glyphs.yes if enabled else glyphs.no
            row += _c(_pad(mark, column_w), _GREEN if enabled else _DIM, color=color)
        lines.append(row.rstrip())

    footnotes = [p for p in providers if p.notes]
    if footnotes:
        lines.append("")
        for provider in footnotes:
            lines.extend(
                _wrap(
                    _pad(provider.provider, name_w) + provider.notes,
                    width,
                    INDENT,
                    INDENT + " " * name_w,
                )
            )
    lines.append("")
    lines.append(
        _c(
            INDENT + "Providers with nothing enabled are listed on purpose: a declared"
            " absence is an answer.",
            _DIM,
            color=color,
        )
    )
    return "\n".join(lines)
