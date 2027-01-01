"""Terminal rendering.

The assertions here are mostly about honesty rather than looks: that an unavailable value
renders as ``-`` and never as ``0``, that an estimate keeps its ``~``, that synthetic data
is labelled, and that the unclaimed line is printed even when the count is zero.

Risk, ProviderCapabilities and CollectionNote are built directly because conftest has no
builder for them.
"""

from __future__ import annotations

import dataclasses
import re
import sys
from typing import Any

import pytest

from conftest import (
    make_ownership,
    make_process,
    make_repository,
    make_session,
    make_snapshot,
    make_usage,
    make_working_state,
    make_worktree,
)
from rollcall import render
from rollcall.model import (
    CollectionNote,
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Risk,
    RiskKind,
    RiskSeverity,
    SessionKind,
    SessionState,
    Snapshot,
)
from rollcall.provenance import estimated, unavailable

ROW = re.compile(r"^  \S\s+(ACTIVE|IDLE|UNCLAIMED|SHARED|UNKNOWN)\s", re.MULTILINE)


@pytest.fixture(autouse=True)
def fixed_terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """Byte-for-byte assertions need a width that does not depend on the developer's
    terminal. shutil.get_terminal_size honours COLUMNS before it asks the OS."""
    monkeypatch.setenv("COLUMNS", "100")


def mixed_snapshot() -> Snapshot:
    """One of every ownership state, plus the awkward values."""
    dirty = make_working_state(dirty=("a.py", "b.py"), untracked=("c.py",))
    unreadable = dataclasses.replace(
        make_working_state(ahead=None, behind=None, base=None), error="permission denied"
    )
    estimated_state = dataclasses.replace(
        make_working_state(), ahead=estimated(2, "git", "no upstream configured")
    )
    return make_snapshot(
        processes=[make_process(1000), make_process(1001, name="codex", provider_hint="codex")],
        sessions=[
            make_session(
                "sess-1", name="web-api main", context_used=91000, context_limit=100000, model="m-1"
            ),
            make_session(
                "sess-2", name="auth tests", provider="codex", pid=1001, state=SessionState.IDLE
            ),
            make_session("sess-3", name="nightly sweep", pid=None, kind=SessionKind.BACKGROUND),
        ],
        repositories=[make_repository()],
        worktrees=[
            make_worktree("/repo"),
            make_worktree("/repo/wt/idle", is_primary=False, branch="feat/idle"),
            make_worktree("/repo/wt/dirty", is_primary=False, branch="feat/dirty", state=dirty),
            make_worktree("/repo/wt/clean-orphan", is_primary=False, branch="feat/clean"),
            make_worktree(
                "/repo/wt/shared", is_primary=False, branch="feat/shared", state=estimated_state
            ),
            make_worktree("/repo/wt/gone", is_primary=False, branch=None, state=unreadable),
        ],
        ownerships=[
            make_ownership("/repo", state=OwnershipState.ACTIVE),
            make_ownership(
                "/repo/wt/idle",
                state=OwnershipState.IDLE,
                session_id="sess-2",
                provider="codex",
                pid=1001,
            ),
            make_ownership(
                "/repo/wt/dirty",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.PATH_CONVENTION,
                owner_alive=False,
                confidence=0.25,
                explanation="path convention only; nothing live holds it",
            ),
            make_ownership(
                "/repo/wt/clean-orphan",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.NONE,
                owner_alive=False,
                confidence=0.0,
            ),
            make_ownership("/repo/wt/shared", state=OwnershipState.SHARED, competing=("sess-2",)),
            make_ownership(
                "/repo/wt/gone",
                state=OwnershipState.UNKNOWN,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.NONE,
                owner_alive=None,
                confidence=0.0,
            ),
        ],
        usage=[
            make_usage(),
            make_usage(
                "cost_usd",
                value=estimated(4.12, "assumption:price-table", "public price table, not billed"),
                unit="usd",
                scope="/repo/wt/shared",
            ),
            make_usage(
                "quota", value=unavailable("codex:session-index", "not exposed"), provider="codex"
            ),
        ],
        risks=[
            Risk(
                RiskKind.SHARED_WORKTREE,
                RiskSeverity.CRITICAL,
                "two live owners",
                "both sessions hold it",
                ("/repo/wt/shared",),
                ("sess-1 pid 1000",),
                "split them",
            ),
            Risk(
                RiskKind.DIRTY_UNCLAIMED,
                RiskSeverity.HIGH,
                "uncommitted work, no owner",
                "nobody is working on this",
                ("/repo/wt/dirty",),
                ("3 changed files",),
            ),
            Risk(
                RiskKind.ABANDONED_BRANCH,
                RiskSeverity.INFO,
                "quiet branch",
                "no activity",
                ("/repo/wt/clean-orphan",),
                ("no commit in 20 days",),
            ),
        ],
        capabilities=[
            ProviderCapabilities(
                "claude", True, True, True, True, True, False, False, False, "cost is not reported"
            ),
            ProviderCapabilities("gemini", notes="declared unsupported"),
        ],
        notes=[
            CollectionNote("limitation", "platform", "WSL cannot see Windows-side processes"),
            CollectionNote("error", "gitscan", "PermissionError: /root/secret"),
            CollectionNote("info", "discovery", "codex CLI not installed"),
        ],
    )


# ------------------------------------------------------------------ the headline


def test_unclaimed_line_is_present_even_when_it_is_zero() -> None:
    out = render.render_table(make_snapshot(), color=False)
    assert "0 worktrees hold uncommitted changes and no live process owns them." in out


def test_unclaimed_line_counts_only_dirty_unowned_worktrees() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    assert "1 worktree holds uncommitted changes and no live process owns it." in out


def test_unclaimed_line_pluralises() -> None:
    snapshot = mixed_snapshot()
    extra = make_worktree(
        "/repo/wt/second",
        is_primary=False,
        branch="feat/second",
        state=make_working_state(dirty=("x.py",)),
    )
    snapshot = dataclasses.replace(
        snapshot,
        worktrees=(*snapshot.worktrees, extra),
        ownerships=(
            *snapshot.ownerships,
            make_ownership(
                "/repo/wt/second",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                owner_alive=False,
            ),
        ),
    )
    assert "2 worktrees hold uncommitted changes" in render.render_table(snapshot, color=False)


def test_unknown_ownership_is_reported_separately_from_unclaimed() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    assert "1 worktree could not be attributed to any session." in out


def _with_an_agent_above(snapshot: Snapshot, path: str) -> Snapshot:
    """The same machine once somebody opens an agent in the repository root."""
    above = make_ownership(
        path,
        state=OwnershipState.UNKNOWN,
        session_id=None,
        pid=1000,
        basis=OwnershipBasis.PROCESS_CWD_ANCESTOR,
        owner_alive=None,
        confidence=0.45,
    )
    kept = tuple(o for o in snapshot.ownerships if o.worktree_path != path)
    return dataclasses.replace(snapshot, ownerships=(*kept, above))


def test_an_agent_in_the_main_folder_does_not_hide_abandoned_work() -> None:
    """One session open in the repository root is ordinary, and it makes the owner of every
    folder beneath it uncertain. Uncertain is not "0 worktrees"."""
    snapshot = _with_an_agent_above(mixed_snapshot(), "/repo/wt/dirty")
    for out in (
        render.render_table(snapshot, color=False),
        render.render_summary(snapshot, color=False),
    ):
        assert "1 worktree holds uncommitted changes and no live process sits in it." in out
        assert "It may belong to an agent in a folder above, so the owner is UNKNOWN." in out
        # /repo/wt/gone is still the only one with no basis at all
        assert "1 worktree could not be attributed to any session." in out


def test_one_finding_needs_and_two_need() -> None:
    snapshot = mixed_snapshot()
    one = dataclasses.replace(snapshot, risks=snapshot.risks[:1])
    assert "1 finding needs attention (1 critical)." in render.render_table(one, color=False)
    assert "2 findings need attention" in render.render_table(snapshot, color=False)


def test_the_headline_adds_the_uncertain_ones_to_the_unclaimed_ones() -> None:
    snapshot = mixed_snapshot()
    dirty = make_working_state(dirty=("x.py",))
    second = make_worktree("/repo/wt/second", is_primary=False, branch="b", state=dirty)
    snapshot = dataclasses.replace(snapshot, worktrees=(*snapshot.worktrees, second))
    out = render.render_table(_with_an_agent_above(snapshot, "/repo/wt/second"), color=False)
    assert "2 worktrees hold uncommitted changes and no live process sits in them." in out
    assert "1 of them may belong to an agent in a folder above" in out


def test_when_all_of_them_are_uncertain_it_says_they() -> None:
    dirty = make_working_state(dirty=("x.py",))
    second = make_worktree("/repo/wt/second", is_primary=False, branch="b", state=dirty)
    snapshot = mixed_snapshot()
    snapshot = dataclasses.replace(snapshot, worktrees=(*snapshot.worktrees, second))
    for path in ("/repo/wt/dirty", "/repo/wt/second"):
        snapshot = _with_an_agent_above(snapshot, path)
    out = render.render_table(snapshot, color=False)
    assert "They may belong to an agent in a folder above" in out


def test_risks_view_is_not_calm_while_work_lies_abandoned() -> None:
    snapshot = dataclasses.replace(
        _with_an_agent_above(mixed_snapshot(), "/repo/wt/dirty"), risks=()
    )
    out = render.render_risks(snapshot, color=False)
    assert "0 findings" in out
    assert "nothing needs attention" not in out
    assert "1 worktree holds uncommitted changes" in out


def test_a_clean_folder_below_an_agent_is_not_in_the_headline() -> None:
    snapshot = _with_an_agent_above(make_snapshot(), "/repo")
    out = render.render_table(snapshot, color=False)
    assert "0 worktrees hold uncommitted changes and no live process owns them." in out


def test_header_counts_agents_worktrees_and_repos() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    header = out.splitlines()[0]
    assert "2 agents live" in header
    assert "1 background session" in header
    assert "6 worktrees" in header
    assert "1 repo" in header
    assert "rollcall 0.1.0" in header


def test_high_severity_findings_get_a_pointer_line() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    assert "2 findings need attention (1 critical, 1 high). Run: rollcall risks" in out


# ------------------------------------------------------------------- provenance


def test_unavailable_renders_as_a_dash_never_as_zero_or_blank() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    row = next(line for line in out.splitlines() if "UNKNOWN" in line)
    # owner, pid, branch and changes: four things we do not know, four dashes.
    assert row.split().count("-") == 4, row
    assert "clean" not in row, "a worktree git could not read is not clean"
    assert re.search(r"\s0\s", row) is None, "an unknown value must never appear as 0"


def test_estimated_values_keep_their_tilde() -> None:
    out = render.render_table(mixed_snapshot(), color=False, wide=True)
    assert "ahead ~2" in out
    assert "~4.12 usd" in out


def test_unavailable_usage_has_no_unit_and_states_why() -> None:
    out = render.render_table(mixed_snapshot(), color=False, wide=True)
    line = next(line for line in out.splitlines() if "quota" in line)
    assert "UNAVAILABLE" in line
    assert "- tokens" not in line
    assert "not exposed" in out


def test_wide_shows_the_ownership_basis_and_confidence() -> None:
    out = render.render_table(mixed_snapshot(), color=False, wide=True)
    assert "basis path_convention (0.25)" in out
    assert "path convention only; nothing live holds it" in out


# ----------------------------------------------------------------------- layout


def test_problems_are_listed_first() -> None:
    states = ROW.findall(render.render_table(mixed_snapshot(), color=False))
    assert states == ["SHARED", "UNCLAIMED", "UNCLAIMED", "UNKNOWN", "ACTIVE", "IDLE"]


def test_the_dirty_unclaimed_worktree_outranks_the_clean_one() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    rows = [line for line in out.splitlines() if ROW.match(line)]
    unclaimed = [line for line in rows if "UNCLAIMED" in line]
    assert "dirty" in unclaimed[0]
    assert "clean-orphan" in unclaimed[1]


def test_rows_respect_the_terminal_width() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    for line in out.splitlines():
        if ROW.match(line):
            assert len(line) <= 100, line


def test_long_paths_are_truncated_from_the_left() -> None:
    deep = "/repo/very/deeply/nested/path/that/will/not/fit/in/the/column/at/all"
    snapshot = make_snapshot(
        worktrees=[make_worktree(deep, is_primary=False, branch="main")],
        ownerships=[
            make_ownership(
                deep,
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                owner_alive=False,
            )
        ],
    )
    out = render.render_table(snapshot, color=False)
    row = next(line for line in out.splitlines() if ROW.match(line))
    assert "column/at/all" in row, row
    assert row.count("…") == 1
    assert "very/deeply" not in row


def test_an_empty_machine_renders_without_inventing_activity() -> None:
    out = render.render_table(make_snapshot(), color=False)
    assert "0 agents live" in out
    assert "no agent processes and no worktrees found." in out
    assert "0 worktrees hold uncommitted changes" in out


def test_sessions_owning_no_worktree_are_not_silently_dropped() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    assert "1 session owns no worktree. Run: rollcall sessions" in out
    wide = render.render_table(mixed_snapshot(), color=False, wide=True)
    assert "sessions with no worktree" in wide
    assert "sess-3" in wide


def test_wide_adds_a_column_header_and_the_usage_block() -> None:
    wide = render.render_table(mixed_snapshot(), color=False, wide=True)
    assert "STATE" in wide and "WORKTREE" in wide and "CHANGES" in wide
    assert "usage" in wide
    assert "STATE" not in render.render_table(mixed_snapshot(), color=False)


# ------------------------------------------------------------- notes and banner


def test_limitations_and_errors_are_surfaced() -> None:
    out = render.render_table(mixed_snapshot(), color=False)
    assert "WSL cannot see Windows-side processes" in out
    assert "PermissionError: /root/secret" in out
    assert "codex CLI not installed" not in out  # info notes are not warnings


def test_demo_data_is_labelled_at_the_top() -> None:
    snapshot = dataclasses.replace(mixed_snapshot(), is_demo=True)
    lines = render.render_table(snapshot, color=False).splitlines()
    assert "DEMO DATA" in lines[1]
    assert "synthetic, not this machine" in lines[1]
    assert set(lines[0]) == {"=", " "} or set(lines[0].strip()) == {"═"}


def test_real_data_carries_no_banner() -> None:
    assert "DEMO" not in render.render_table(mixed_snapshot(), color=False)


# ------------------------------------------------------------- colour and glyphs


def test_no_ansi_escapes_when_colour_is_off() -> None:
    for out in (
        render.render_table(mixed_snapshot(), color=False, wide=True),
        render.render_sessions(mixed_snapshot(), color=False),
        render.render_risks(mixed_snapshot(), color=False),
        render.render_capabilities(mixed_snapshot(), color=False),
        render.render_summary(mixed_snapshot(), color=False),
    ):
        assert "\x1b[" not in out


def test_colour_is_emitted_when_asked_for() -> None:
    out = render.render_table(mixed_snapshot(), color=True)
    assert "\x1b[" in out
    assert render._RESET in out


def _force_encoding(monkeypatch: pytest.MonkeyPatch, encoding: str | None) -> None:
    class _Stream:
        pass

    stream = _Stream()
    if encoding is not None:
        stream.encoding = encoding  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "stdout", stream)


def test_ascii_fallback_when_the_console_cannot_encode(monkeypatch: pytest.MonkeyPatch) -> None:
    _force_encoding(monkeypatch, "cp437")
    out = render.render_table(dataclasses.replace(mixed_snapshot(), is_demo=True), color=False)
    assert out.isascii(), "a Windows console that cannot encode the glyphs must still work"
    assert "* ACTIVE" in out
    assert "DEMO DATA - synthetic" in out


def test_unicode_glyphs_when_the_console_can_encode(monkeypatch: pytest.MonkeyPatch) -> None:
    _force_encoding(monkeypatch, "utf-8")
    out = render.render_table(mixed_snapshot(), color=False)
    assert "● ACTIVE" in out
    assert "○ IDLE" in out
    assert "◆ SHARED" in out


def test_missing_stdout_encoding_falls_back_to_ascii(monkeypatch: pytest.MonkeyPatch) -> None:
    _force_encoding(monkeypatch, None)
    assert render._ascii_only() is True


# ------------------------------------------------------------------------ risks


def test_risks_are_ordered_by_severity_with_their_evidence() -> None:
    out = render.render_risks(mixed_snapshot(), color=False)
    assert out.index("CRITICAL") < out.index("HIGH") < out.index("INFO")
    assert "3 findings" in out
    assert "why    sess-1 pid 1000" in out
    assert "where  /repo/wt/shared" in out
    assert "do     split them" in out


def test_risks_view_says_so_when_there_is_nothing_wrong() -> None:
    out = render.render_risks(make_snapshot(), color=False)
    assert "0 findings" in out
    assert "nothing needs attention." in out
    assert "0 worktrees hold uncommitted changes" in out


# -------------------------------------------------------------------- sessions

SESSION_ROW = re.compile(r"^  (\S) (\S+/\S+)\s", re.MULTILINE)


def session_rows(text: str) -> list[tuple[str, str]]:
    return SESSION_ROW.findall(text)


def test_sessions_view_has_one_row_per_session() -> None:
    out = render.render_sessions(mixed_snapshot(), color=False)
    assert len(session_rows(out)) == 3
    assert "3 sessions" in out
    assert "2 providers" in out
    assert "1 background" in out


def test_sessions_without_a_worktree_sort_first_and_are_marked() -> None:
    rows = session_rows(render.render_sessions(mixed_snapshot(), color=False))
    assert rows[0] == ("!", "claude/background"), rows
    assert [glyph for glyph, _ in rows[1:]] == ["●", "○"]


def test_sessions_view_always_states_the_unattached_count() -> None:
    out = render.render_sessions(mixed_snapshot(), color=False)
    assert "1 session owns no worktree (marked ! above)." in out
    empty = render.render_sessions(make_snapshot(), color=False)
    assert "0 sessions own no worktree: every one of them maps to a worktree." in empty


def test_owning_no_worktree_is_never_rendered_as_a_dash() -> None:
    """`-` is reserved for what a provider does not expose. "This session holds no
    worktree" is a fact rollcall established, and it says so in words."""
    out = render.render_sessions(mixed_snapshot(), color=False)
    line = next(line for line in out.splitlines() if "no worktree" in line)
    assert "-" not in line


def test_sessions_view_keeps_provenance_on_every_column() -> None:
    out = render.render_sessions(mixed_snapshot(), color=False)
    background = next(line for line in out.splitlines() if "claude/background" in line)
    # pid, model and context are all unexposed for this session, and none of them is a 0.
    assert background.split().count("-") == 3, background
    assert re.search(r"\s0\s", background) is None


def test_sessions_view_marks_an_estimated_pid() -> None:
    snapshot = mixed_snapshot()
    estimated_pid = dataclasses.replace(
        snapshot.sessions[1], pid=estimated(1001, "os:process-tree", "matched by cwd")
    )
    snapshot = dataclasses.replace(
        snapshot, sessions=(snapshot.sessions[0], estimated_pid, snapshot.sessions[2])
    )
    assert "~1001" in render.render_sessions(snapshot, color=False)


def test_sessions_view_shows_context_when_the_provider_reports_it() -> None:
    out = render.render_sessions(mixed_snapshot(), color=False)
    working = next(line for line in out.splitlines() if "web-api main" in line)
    assert "91%" in working
    assert "m-1" in working


def test_sessions_view_on_a_machine_with_none() -> None:
    out = render.render_sessions(make_snapshot(), color=False)
    assert "0 sessions" in out
    assert "no provider sessions found." in out
    assert not session_rows(out)


def test_sessions_view_respects_the_terminal_width_and_shows_notes() -> None:
    out = render.render_sessions(mixed_snapshot(), color=False)
    for glyph, _ in session_rows(out):
        assert glyph
    for line in out.splitlines():
        if SESSION_ROW.match(line):
            assert len(line) <= 100, line
    assert "WSL cannot see Windows-side processes" in out


def test_sessions_view_labels_demo_data() -> None:
    snapshot = dataclasses.replace(mixed_snapshot(), is_demo=True)
    assert "DEMO DATA" in render.render_sessions(snapshot, color=False).splitlines()[1]


def test_sessions_view_colours_only_when_asked() -> None:
    assert "\x1b[" in render.render_sessions(mixed_snapshot(), color=True)
    assert "\x1b[" not in render.render_sessions(mixed_snapshot(), color=False)


def test_sessions_view_ascii_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _force_encoding(monkeypatch, "cp437")
    out = render.render_sessions(mixed_snapshot(), color=False)
    assert out.isascii()
    assert [glyph for glyph, _ in session_rows(out)] == ["!", "*", "o"]


def model_snapshot() -> Snapshot:
    """Sessions whose model ids span the shapes the adapters can return."""
    return make_snapshot(
        sessions=[
            make_session("s-claude", provider="claude", name="a", model="claude-sonnet-4-5"),
            make_session("s-codex", provider="codex", name="b", model="gpt-5-codex"),
            make_session("s-dated", provider="claude", name="c", model="claude-opus-4-1-20260805"),
            make_session("s-plain", provider="codex", name="d", model="o3"),
        ],
    )


def model_cells(text: str) -> list[str]:
    """The MODEL cell of each session row. The fixtures use single-word session names so
    the column can be found by position."""
    return [line.split()[5] for line in text.splitlines() if SESSION_ROW.match(line)]


def test_model_column_drops_a_prefix_the_owner_column_already_shows() -> None:
    out = render.render_sessions(model_snapshot(), color=False)
    assert "sonnet-4-5" in model_cells(out)
    assert "claude-sonnet-4-5" not in out


def test_model_column_leaves_an_unfamiliar_id_alone() -> None:
    """`gpt-5-codex` under provider `codex` shares no prefix, so nothing is removed. The
    rule cannot mangle a model id it has never seen, because it only ever removes the
    provider name printed one column to the left."""
    cells = model_cells(render.render_sessions(model_snapshot(), color=False))
    assert "gpt-5-codex" in cells
    assert "o3" in cells


def test_a_proxied_model_id_is_not_mangled() -> None:
    """The rule matches the row's own provider, never the string `claude-`.

    A Codex session reporting a Claude model through a proxy keeps its id whole: mangling
    that would be worse than the truncation this rule exists to fix, and it is the reason
    the prefix is taken from the OWNER column rather than from a list of vendor names.
    """
    snapshot = make_snapshot(
        sessions=[
            make_session("s-proxy", provider="codex", name="p", model="claude-sonnet-4-5"),
            make_session("s-swap", provider="claude", name="q", model="gpt-5-codex"),
        ]
    )
    assert model_cells(render.render_sessions(snapshot, color=False)) == [
        "gpt-5-codex",
        "claude-sonnet-4-5",
    ]


def test_a_model_id_too_long_even_when_shortened_loses_its_version() -> None:
    """Right-truncation, so the family survives and the version is what gets cut."""
    assert render._fit_right("sonnet-4-5-20260805", 14, render.UNICODE_GLYPHS).rstrip() == (
        "sonnet-4-5-…"
    )


def test_the_full_model_id_stays_recoverable_from_the_row() -> None:
    """Either the cell is the whole id, or the provider on the same row completes it."""
    snapshot = model_snapshot()
    cells = model_cells(render.render_sessions(snapshot, color=False))
    ordered = sorted(snapshot.sessions, key=lambda s: (s.provider, s.name.value or ""))
    for session, cell in zip(ordered, cells, strict=True):
        full = str(session.model.value)
        assert cell == full or f"{session.provider}-{cell}" == full, (cell, full)


def test_shortening_the_model_is_display_only() -> None:
    """The pasteable id survives everywhere it might be pasted from."""
    snapshot = model_snapshot()
    session = snapshot.session_by_id("s-claude")
    assert session is not None
    assert session.model.value == "claude-sonnet-4-5"
    assert session.model.render() == "claude-sonnet-4-5"
    assert snapshot.to_json()["sessions"][0]["model"]["value"] == "claude-sonnet-4-5"

    # `--wide` prints the detail line under the worktree its session owns, and that is one
    # of the places the full id has to survive.
    linked = make_snapshot(
        sessions=[make_session("s-1", model="claude-sonnet-4-5")],
        worktrees=[make_worktree("/repo")],
        ownerships=[make_ownership("/repo", session_id="s-1")],
    )
    assert "model claude-sonnet-4-5" in render.render_table(linked, color=False, wide=True)


def test_model_column_keeps_an_estimated_marker() -> None:
    snapshot = model_snapshot()
    inferred = dataclasses.replace(
        snapshot.sessions[0],
        model=estimated("claude-sonnet-4-5", "codex:rollout-jsonl", "read from a rollout header"),
    )
    snapshot = dataclasses.replace(snapshot, sessions=(inferred, *snapshot.sessions[1:]))
    assert "~sonnet-4-5" in model_cells(render.render_sessions(snapshot, color=False))


def test_model_column_is_sized_to_what_it_holds() -> None:
    """A tick in the capability matrix over an unreadable column is the same contradiction
    as a cross over a populated one, so the column grows to fit its content."""
    out = render.render_sessions(model_snapshot(), color=False)
    for cell in model_cells(out):
        assert "…" not in cell, cell
    # And it does not grow without bound at the working directory's expense.
    long_id = make_session("s-long", provider="claude", name="e", model="x" * 60)
    wide_out = render.render_sessions(make_snapshot(sessions=[long_id]), color=False)
    assert "WORKING DIRECTORY" in wide_out


def test_context_column_fits_a_full_percentage() -> None:
    """CTX is `-` for every adapter today. If context_usage ever flips, the column has to
    hold the widest percentage there is rather than truncate it."""
    snapshot = make_snapshot(
        sessions=[make_session("s-full", name="f", context_used=200000, context_limit=200000)]
    )
    out = render.render_sessions(snapshot, color=False)
    assert "100%" in out
    assert "10…" not in out


# ----------------------------------------------------------------- capabilities


def test_capabilities_show_providers_that_can_do_nothing() -> None:
    out = render.render_capabilities(mixed_snapshot(), color=False)
    gemini = next(line for line in out.splitlines() if line.startswith("  gemini"))
    assert "✅" not in gemini
    assert gemini.count("❌") == 8
    assert "gemini    declared unsupported" in out
    assert "a declared absence is an answer" in out


def test_capability_columns_line_up_despite_wide_glyphs() -> None:
    out = render.render_capabilities(mixed_snapshot(), color=False)
    header = next(line for line in out.splitlines() if "PROVIDER" in line)
    rows = [line for line in out.splitlines() if render.UNICODE_GLYPHS.no in line]
    assert len(rows) == 2  # the matrix rows, not the footnotes
    # Every row ends at the same column as the header, except that a trailing "QUOTA" is
    # five cells and a trailing glyph is two. Pad by len() instead of display width and
    # each of the eight glyph columns drifts by one, which this difference catches.
    assert {render._dw(row) for row in rows} == {render._dw(header) - 3}


def test_capabilities_in_ascii_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    _force_encoding(monkeypatch, "ascii")
    out = render.render_capabilities(mixed_snapshot(), color=False)
    assert out.isascii()
    assert "yes" in out and "no" in out


def test_capabilities_with_no_adapters() -> None:
    out = render.render_capabilities(make_snapshot(), color=False)
    assert "no provider adapters reported capabilities." in out


# ---------------------------------------------------------------------- summary


def test_summary_is_the_counts_and_the_headline() -> None:
    out = render.render_summary(mixed_snapshot(), color=False)
    assert "2 agents live" in out
    assert "1 worktree holds uncommitted changes" in out
    assert "WSL cannot see Windows-side processes" in out
    assert not ROW.search(out), "the summary is not the table"


def test_every_renderer_is_pure(capsys: pytest.CaptureFixture[str]) -> None:
    snapshot = mixed_snapshot()
    renderers: list[Any] = [
        render.render_table,
        render.render_summary,
        render.render_sessions,
        render.render_risks,
        render.render_capabilities,
    ]
    for function in renderers:
        assert isinstance(function(snapshot, color=False), str)
    assert capsys.readouterr().out == "", "renderers return text, they never print it"
