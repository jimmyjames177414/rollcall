"""The Claude adapter, against captured-shape fixtures rather than a live CLI.

The two entry shapes in ``claude agents --json`` are the point of most of this file. An
interactive entry has a pid and a ``status``; a background entry has neither -- it has an
``id`` and a ``state`` -- and the adapter must not paper over that with a zero.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

import pytest

from rollcall.config import Config
from rollcall.discovery.providers.base import CommandResult
from rollcall.discovery.providers.claude import (
    ClaudeAdapter,
    claude_project_roots,
    parse_daemon_status,
    project_dir_names,
    resolve_project_dir,
)
from rollcall.model import SessionKind, SessionState
from rollcall.provenance import (
    SRC_CLAUDE_AGENTS_JSON,
    SRC_CLAUDE_DAEMON,
    SRC_CLAUDE_SESSION_FILE,
    Provenance,
)

FIXTURES = Path(__file__).parent / "fixtures" / "discovery"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def runner_returning(
    payload: str,
    *,
    daemon: str = "",
    seen: list[tuple[Sequence[str], float]] | None = None,
):
    """Dispatches on argv: the adapter runs `agents --json` and, when there is a background
    session to corroborate, `daemon status`. The daemon default is empty output, which the
    adapter treats as "could not tell" and which therefore changes nothing."""

    def run(argv: Sequence[str], timeout_s: float) -> CommandResult:
        if seen is not None:
            seen.append((list(argv), timeout_s))
        if "daemon" in argv:
            return CommandResult(True, daemon)
        return CommandResult(True, payload)

    return run


def runner_failing(error: str):
    def run(argv: Sequence[str], timeout_s: float) -> CommandResult:
        return CommandResult(False, "", error)

    return run


def adapter(tmp_path: Path, runner, *, installed: bool = True) -> ClaudeAdapter:
    return ClaudeAdapter(
        home=tmp_path,
        runner=runner,
        which=(lambda name: "/fake/bin/claude") if installed else (lambda name: None),
    )


def by_id(sessions) -> dict[str, object]:
    return {s.session_id: s for s in sessions}


# --------------------------------------------------------------- the two entry shapes


def test_interactive_entry_carries_a_reported_pid(tmp_path: Path) -> None:
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    session = by_id(sessions)["b7c1d2e3-0000-4000-8000-000000000002"]
    assert session.kind is SessionKind.INTERACTIVE
    assert session.pid.value == 4242
    assert session.pid.provenance is Provenance.PROVIDER_REPORTED
    assert session.raw_state == "idle"
    assert session.state is SessionState.IDLE


def test_background_entry_has_no_pid_and_says_so(tmp_path: Path) -> None:
    """Never 0, never invented: the orphan check is built on pid identity."""
    sessions, notes = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    session = by_id(sessions)["b7c1d2e3-0000-4000-8000-000000000001"]
    assert session.kind is SessionKind.BACKGROUND
    assert session.pid.value is None
    assert session.pid.provenance is Provenance.UNAVAILABLE
    assert "background" in (session.pid.note or "")
    assert session.raw_state == "blocked"
    assert session.state is SessionState.BLOCKED
    assert any("no pid" in n.message for n in notes)


def test_status_and_state_keys_are_both_understood(tmp_path: Path) -> None:
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    states = {s.session_id[-1]: (s.raw_state, s.state) for s in sessions}
    assert states["1"] == ("blocked", SessionState.BLOCKED)  # background -> "state"
    assert states["2"] == ("idle", SessionState.IDLE)  # interactive -> "status"
    assert states["3"] == ("busy", SessionState.WORKING)


def test_started_at_is_epoch_milliseconds(tmp_path: Path) -> None:
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    session = by_id(sessions)["b7c1d2e3-0000-4000-8000-000000000002"]
    assert session.started_at.value == datetime.fromtimestamp(
        1788447878842 / 1000.0, tz=timezone.utc
    )


def test_context_is_unavailable_because_nothing_reports_it(tmp_path: Path) -> None:
    """A cumulative token count is not context occupancy, and no file on the machine holds
    the latter, so it stays UNAVAILABLE rather than becoming an invented percentage."""
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    for session in sessions:
        for field in (session.context_used_tokens, session.context_limit_tokens):
            assert field.provenance is Provenance.UNAVAILABLE
            assert field.value is None
            assert field.note


def test_session_names_are_redacted(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {
                "pid": 5,
                "kind": "interactive",
                "cwd": "/home/dev/repos/widget",
                "sessionId": "b7c1d2e3-0000-4000-8000-00000000000a",
                "name": "rotate ANTHROPIC_API_KEY=sk-ant-0123456789abcdefghij now",
                "status": "busy",
                "startedAt": 1788447878842,
            }
        ]
    )
    sessions, _ = adapter(tmp_path, runner_returning(payload)).discover(Config(), [])
    assert "sk-ant-0123456789abcdefghij" not in str(sessions[0].name.value)


# --------------------------------------------------------------------- failure modes


def test_missing_binary_yields_a_note_and_no_sessions(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    claude = adapter(tmp_path, runner_returning("[]"), installed=False)
    sessions, notes = claude.discover(Config(), [])
    assert sessions == []
    assert any("not on PATH" in n.message for n in notes)
    assert claude.capabilities().session_discovery is False


def test_missing_binary_and_no_claude_dir_is_silent(tmp_path: Path) -> None:
    sessions, notes = adapter(tmp_path, runner_returning("[]"), installed=False).discover(
        Config(), []
    )
    assert (sessions, notes) == ([], [])


def test_timeout_is_a_note_not_an_exception(tmp_path: Path) -> None:
    claude = adapter(tmp_path, runner_failing("claude did not answer within 10s"))
    sessions, notes = claude.discover(Config(timeout_s=10.0), [])
    assert sessions == []
    assert any("did not answer within 10s" in n.message for n in notes)
    assert claude.capabilities().session_discovery is False


def test_the_configured_timeout_reaches_the_subprocess(tmp_path: Path) -> None:
    seen: list[tuple[Sequence[str], float]] = []
    adapter(tmp_path, runner_returning("[]", seen=seen)).discover(Config(timeout_s=2.5), [])
    assert seen and seen[0][1] == 2.5
    assert list(seen[0][0])[1:] == ["agents", "--json"]


def test_malformed_json_is_a_note_not_an_exception(tmp_path: Path) -> None:
    claude = adapter(tmp_path, runner_returning("{ this is not json"))
    sessions, notes = claude.discover(Config(), [])
    assert sessions == []
    assert any("not JSON" in n.message for n in notes)
    assert claude.capabilities().session_discovery is False


def test_unexpected_top_level_shape_is_rejected(tmp_path: Path) -> None:
    claude = adapter(tmp_path, runner_returning('{"sessions": []}'))
    sessions, notes = claude.discover(Config(), [])
    assert sessions == []
    assert any("not the" in n.message and "array" in n.message for n in notes)


def test_unusable_entries_are_dropped_and_counted(tmp_path: Path) -> None:
    sessions, notes = adapter(
        tmp_path, runner_returning(load("claude_agents_messy.json"))
    ).discover(Config(), [])
    assert [s.session_id for s in sessions] == ["b7c1d2e3-0000-4000-8000-000000000009"]
    assert any("no usable sessionId" in n.message for n in notes)


def test_a_surviving_messy_entry_degrades_field_by_field(tmp_path: Path) -> None:
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents_messy.json"))).discover(
        Config(), []
    )
    session = sessions[0]
    assert session.kind is SessionKind.UNKNOWN
    assert session.state is SessionState.UNKNOWN
    assert session.raw_state == "ruminating"  # normalisation is never lossy
    assert session.cwd.provenance is Provenance.UNAVAILABLE
    assert session.name.provenance is Provenance.UNAVAILABLE
    assert session.pid.provenance is Provenance.UNAVAILABLE
    assert session.started_at.provenance is Provenance.UNAVAILABLE


def test_empty_array_is_a_valid_empty_answer(tmp_path: Path) -> None:
    claude = adapter(tmp_path, runner_returning("[]"))
    sessions, notes = claude.discover(Config(), [])
    assert (sessions, notes) == ([], [])
    assert claude.capabilities().session_discovery is True


# --------------------------------------------------------------- transcript last activity


def test_last_activity_comes_from_the_transcript_mtime(tmp_path: Path) -> None:
    project = tmp_path / ".claude" / "projects" / "-home-dev-repos-widget"
    project.mkdir(parents=True)
    transcript = project / "b7c1d2e3-0000-4000-8000-000000000002.jsonl"
    transcript.write_text('{"type":"ai-title","sessionId":"x"}\n', encoding="utf-8")

    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    found = by_id(sessions)
    with_file = found["b7c1d2e3-0000-4000-8000-000000000002"]
    without_file = found["b7c1d2e3-0000-4000-8000-000000000003"]
    assert with_file.last_activity.provenance is Provenance.OBSERVED
    assert with_file.last_activity.value is not None
    assert "transcript" in (with_file.last_activity.note or "")
    assert without_file.last_activity.provenance is Provenance.UNAVAILABLE


# --------------------------------------------------------------------- capabilities


def test_capabilities_are_not_all_true(tmp_path: Path) -> None:
    caps = adapter(tmp_path, runner_returning("[]")).capabilities()
    assert caps.provider == "claude"
    assert caps.session_discovery is True
    assert caps.context_usage is False
    assert (caps.cost, caps.quota) == (False, False)
    assert "background" in caps.notes


def test_token_usage_is_declared_because_the_transcripts_carry_counters(tmp_path: Path) -> None:
    """The flag describes the provider and the tool, not this adapter: `claude agents
    --json` has no counters, but the transcripts do and the usage layer reads them."""
    caps = adapter(tmp_path, runner_returning("[]")).capabilities()
    assert caps.token_usage is True
    assert "transcripts" in caps.notes


def test_the_note_scopes_its_denials_to_the_command(tmp_path: Path) -> None:
    """ "Not exposed" has to say by what. Claude Code exposes token counts; the command does
    not, and a note that blurred the two is what made the matrix contradict itself."""
    notes = adapter(tmp_path, runner_returning("[]")).capabilities().notes
    assert "That command exposes no model, context size or token counts" in notes
    assert "no readable remaining-allowance figure" in notes


# --------------------------------------------- project path decoding (used by the git layer)


def test_confirmed_decode_is_observed(tmp_path: Path) -> None:
    (tmp_path / "home" / "dev" / "repos" / "widget").mkdir(parents=True)
    result = resolve_project_dir("-home-dev-repos-widget", root=tmp_path)
    assert result.provenance is Provenance.OBSERVED
    assert result.value == str(tmp_path / "home" / "dev" / "repos" / "widget")


def test_hyphenated_segment_resolves_only_because_the_directory_exists(tmp_path: Path) -> None:
    """The encoding cannot distinguish 'widget-core' from 'widget/core'. The filesystem can."""
    (tmp_path / "home" / "dev" / "widget-core").mkdir(parents=True)
    result = resolve_project_dir("-home-dev-widget-core", root=tmp_path)
    assert result.provenance is Provenance.OBSERVED
    assert result.value == str(tmp_path / "home" / "dev" / "widget-core")


def test_dot_directory_double_separator_is_decoded(tmp_path: Path) -> None:
    (tmp_path / "home" / "dev" / "widget" / ".claude" / "worktrees" / "auth").mkdir(parents=True)
    result = resolve_project_dir("-home-dev-widget--claude-worktrees-auth", root=tmp_path)
    assert result.provenance is Provenance.OBSERVED
    assert result.value.endswith(str(Path(".claude") / "worktrees" / "auth"))


def test_unconfirmed_decode_is_estimated_with_a_stated_assumption(tmp_path: Path) -> None:
    result = resolve_project_dir("-home-dev-repos-widget-core", root=tmp_path)
    assert result.provenance is Provenance.ESTIMATED
    assert result.note and "could not be confirmed" in result.note
    assert result.value == str(tmp_path / "home" / "dev" / "repos" / "widget" / "core")


def test_partial_match_estimates_only_the_unconfirmed_tail(tmp_path: Path) -> None:
    (tmp_path / "home" / "dev" / "repos").mkdir(parents=True)
    result = resolve_project_dir("-home-dev-repos-gone-away", root=tmp_path)
    assert result.provenance is Provenance.ESTIMATED
    assert result.value.startswith(str(tmp_path / "home" / "dev" / "repos"))


def test_empty_name_is_unavailable() -> None:
    assert resolve_project_dir("   ").provenance is Provenance.UNAVAILABLE
    assert resolve_project_dir("-").provenance is Provenance.UNAVAILABLE


def test_project_dir_names_are_sorted_and_files_ignored(tmp_path: Path) -> None:
    projects = tmp_path / ".claude" / "projects"
    projects.mkdir(parents=True)
    (projects / "-home-dev-b").mkdir()
    (projects / "-home-dev-a").mkdir()
    (projects / "stray.json").write_text("{}", encoding="utf-8")
    assert project_dir_names(tmp_path) == ["-home-dev-a", "-home-dev-b"]


def test_project_dir_names_without_claude_is_empty(tmp_path: Path) -> None:
    assert project_dir_names(tmp_path) == []


def test_claude_project_roots_labels_each_candidate(tmp_path: Path) -> None:
    home = tmp_path / "home"
    projects = home / ".claude" / "projects"
    projects.mkdir(parents=True)
    (projects / "-home-dev-real").mkdir()
    (projects / "-home-dev-imaginary-place").mkdir()
    (tmp_path / "home" / "dev" / "real").mkdir(parents=True)

    roots = claude_project_roots(home, root=tmp_path)
    provenances = {r.provenance for r in roots}
    assert provenances == {Provenance.OBSERVED, Provenance.ESTIMATED}
    assert len(roots) == 2


@pytest.mark.live
def test_real_project_roots_are_all_labelled() -> None:
    for root in claude_project_roots():
        assert root.provenance in {Provenance.OBSERVED, Provenance.ESTIMATED}
        assert root.value


# ------------------------------------------------- background sessions and the daemon

SESSION = "b7c1d2e3-0000-4000-8000-000000000002"

DAEMON_DOWN = load("claude_daemon_status_down.txt")
"""Captured from a real machine on 2026-09-03 with the daemon stopped, paths synthesised."""


def test_daemon_status_down_is_parsed_from_the_real_output() -> None:
    status = parse_daemon_status(DAEMON_DOWN)
    assert status.reports_not_running is True
    assert status.roster_age_s == 1180573
    assert status.error is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "running (pid 4242)\n",
        "daemon: up\n",
        "Not Running Yet, hold on\n",
        "bg sessions:\n  roster.json:  updated 5s ago\n",
    ],
)
def test_anything_not_the_verified_line_is_not_treated_as_down(text: str) -> None:
    """There is no "is running" branch on purpose. The running form of this human-readable
    block was never observed, so only the one line that was gets acted on."""
    assert parse_daemon_status(text).reports_not_running is False


def test_a_dead_daemon_makes_background_state_unknown(tmp_path: Path) -> None:
    """`claude agents --json` keeps listing background sessions after their daemon has
    gone; without this they read as live agents holding a worktree."""
    sessions, notes = adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon=DAEMON_DOWN)
    ).discover(Config(), [])
    background = [s for s in sessions if s.kind is SessionKind.BACKGROUND]
    assert background
    for session in background:
        assert session.state is SessionState.UNKNOWN
        assert session.raw_state == "blocked"  # the provider's own word is never lost
        assert session.pid.provenance is Provenance.UNAVAILABLE
        assert session.pid.source == SRC_CLAUDE_DAEMON
    assert any("daemon is not running" in n.message for n in notes)
    assert any("13.7 days" in n.message for n in notes)


def test_a_dead_daemon_does_not_hide_the_sessions(tmp_path: Path) -> None:
    """A leftover roster entry is information. Dropping it would lose it."""
    sessions, _ = adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon=DAEMON_DOWN)
    ).discover(Config(), [])
    assert len(sessions) == 3
    assert sum(1 for s in sessions if s.kind is SessionKind.BACKGROUND) == 1


def test_a_dead_daemon_leaves_interactive_sessions_alone(tmp_path: Path) -> None:
    sessions, _ = adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon=DAEMON_DOWN)
    ).discover(Config(), [])
    interactive = by_id(sessions)["b7c1d2e3-0000-4000-8000-000000000002"]
    assert interactive.state is SessionState.IDLE
    assert interactive.pid.value == 4242
    assert interactive.pid.source == SRC_CLAUDE_AGENTS_JSON


def test_the_daemon_is_not_asked_when_there_is_nothing_to_corroborate(tmp_path: Path) -> None:
    """One extra subprocess per run is worth paying only when a background session exists."""
    payload = json.dumps(
        [
            {
                "pid": 4242,
                "kind": "interactive",
                "cwd": "/home/dev/repos/widget",
                "sessionId": "b7c1d2e3-0000-4000-8000-00000000000b",
                "name": "widget-main",
                "status": "busy",
                "startedAt": 1788447878842,
            }
        ]
    )
    seen: list[tuple[Sequence[str], float]] = []
    adapter(tmp_path, runner_returning(payload, seen=seen)).discover(Config(), [])
    assert [list(argv)[1:] for argv, _ in seen] == [["agents", "--json"]]


def test_the_daemon_call_uses_the_configured_budget(tmp_path: Path) -> None:
    seen: list[tuple[Sequence[str], float]] = []
    adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon=DAEMON_DOWN, seen=seen)
    ).discover(Config(timeout_s=3.5), [])
    assert [list(argv)[1:] for argv, _ in seen] == [["agents", "--json"], ["daemon", "status"]]
    assert {timeout for _, timeout in seen} == {3.5}


def test_an_unreadable_daemon_says_so_and_changes_nothing(tmp_path: Path) -> None:
    def run(argv: Sequence[str], timeout_s: float) -> CommandResult:
        if "daemon" in argv:
            return CommandResult(False, "", "claude did not answer within 10s")
        return CommandResult(True, load("claude_agents.json"))

    sessions, notes = adapter(tmp_path, run).discover(Config(), [])
    background = [s for s in sessions if s.kind is SessionKind.BACKGROUND]
    assert background[0].state is SessionState.BLOCKED  # unchanged: we could not tell
    assert any(
        "could not be corroborated" in n.message and "did not answer" in n.message for n in notes
    )


def test_unrecognised_daemon_output_is_silent_rather_than_alarming(tmp_path: Path) -> None:
    """We cannot tell a healthy daemon from a changed output format, and warning on every
    run of a working machine would be worse than leaving the CLI's answer alone."""
    sessions, notes = adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon="running (pid 4242)\n")
    ).discover(Config(), [])
    background = [s for s in sessions if s.kind is SessionKind.BACKGROUND]
    assert background[0].state is SessionState.BLOCKED
    assert not any("daemon" in n.message for n in notes)


@pytest.mark.live
def test_real_daemon_status_parses_or_is_ignored() -> None:
    """Whatever this machine's daemon says, the parse must not raise and must not invent a
    running state."""
    import shutil
    import subprocess

    exe = shutil.which("claude")
    if exe is None:
        pytest.skip("claude is not installed")
    out = subprocess.run(
        [exe, "daemon", "status"], capture_output=True, text=True, timeout=30, check=False
    )
    status = parse_daemon_status(out.stdout)
    assert isinstance(status.reports_not_running, bool)
    assert status.roster_age_s is None or status.roster_age_s >= 0


# ------------------------------------------------------- the model, from the transcript


def write_transcript(tmp_path: Path, session_id: str, *models: str, padding: int = 0) -> Path:
    """A transcript whose assistant turns used ``models``, in order."""
    project = tmp_path / ".claude" / "projects" / "-home-dev-repos-widget"
    project.mkdir(parents=True, exist_ok=True)
    lines = []
    for i, model in enumerate(models):
        record = {
            "type": "assistant",
            "cwd": "/home/dev/repos/widget",
            "message": {"id": f"msg_{i}", "model": model, "usage": {"input_tokens": 1}},
        }
        if padding:
            record["filler"] = "x" * padding
        lines.append(json.dumps(record))
    path = project / f"{session_id}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def only_session(tmp_path: Path, session_id: str, **kw: object):
    payload = json.dumps(
        [
            {
                "pid": 4242,
                "kind": "interactive",
                "cwd": "/home/dev/repos/widget",
                "sessionId": session_id,
                "name": "widget-main",
                "status": "busy",
                "startedAt": 1788447878842,
            }
        ]
    )
    sessions, _ = adapter(tmp_path, runner_returning(payload)).discover(Config(), [])
    return sessions[0]


def test_the_model_comes_from_the_most_recent_assistant_turn(tmp_path: Path) -> None:
    write_transcript(tmp_path, SESSION, "claude-sonnet-5", "claude-opus-5")
    model = only_session(tmp_path, SESSION).model
    assert model.value == "claude-opus-5"
    assert model.provenance is Provenance.PROVIDER_REPORTED
    assert model.source == SRC_CLAUDE_SESSION_FILE


def test_a_session_with_one_model_read_whole_carries_no_caveat(tmp_path: Path) -> None:
    write_transcript(tmp_path, SESSION, "claude-opus-5", "claude-opus-5")
    assert only_session(tmp_path, SESSION).model.note is None


def test_several_models_in_one_session_are_reported_as_such(tmp_path: Path) -> None:
    """An Opus session dispatching Sonnet subagents is the normal case, not an edge one."""
    write_transcript(tmp_path, SESSION, "claude-opus-5", "claude-sonnet-5", "claude-opus-5")
    model = only_session(tmp_path, SESSION).model
    assert model.value == "claude-opus-5"
    assert model.note and "most recent of 2 models" in model.note


def test_synthetic_turns_do_not_become_the_model(tmp_path: Path) -> None:
    """Claude Code writes `<synthetic>` for messages it generated itself. It is not a model."""
    write_transcript(tmp_path, SESSION, "claude-opus-5", "<synthetic>")
    model = only_session(tmp_path, SESSION).model
    assert model.value == "claude-opus-5"
    assert model.note is None


def test_a_bounded_read_says_it_was_bounded(tmp_path: Path) -> None:
    """One model in the window is not evidence of one model in the session, and silence
    would let a partial read pass for a complete one."""
    write_transcript(tmp_path, SESSION, *["claude-opus-5"] * 40, padding=32_768)
    model = only_session(tmp_path, SESSION).model
    assert model.value == "claude-opus-5"
    assert model.note and "only the last" in model.note


def test_the_newest_turn_wins_even_in_a_huge_transcript(tmp_path: Path) -> None:
    write_transcript(
        tmp_path, SESSION, *(["claude-sonnet-5"] * 40 + ["claude-opus-5"]), padding=32_768
    )
    assert only_session(tmp_path, SESSION).model.value == "claude-opus-5"


def test_a_partial_trailing_line_does_not_break_the_read(tmp_path: Path) -> None:
    """A transcript being appended to right now ends mid-record."""
    path = write_transcript(tmp_path, SESSION, "claude-opus-5")
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type":"assistant","message":{"model":"claude-son')
    assert only_session(tmp_path, SESSION).model.value == "claude-opus-5"


def test_a_transcript_with_no_model_is_unavailable(tmp_path: Path) -> None:
    project = tmp_path / ".claude" / "projects" / "-home-dev-repos-widget"
    project.mkdir(parents=True)
    (project / f"{SESSION}.jsonl").write_text(
        json.dumps({"type": "ai-title", "sessionId": SESSION}) + "\n", encoding="utf-8"
    )
    model = only_session(tmp_path, SESSION).model
    assert model.provenance is Provenance.UNAVAILABLE
    assert model.note and "no assistant turn" in model.note


def test_a_session_with_no_transcript_gets_no_model(tmp_path: Path) -> None:
    """Background sessions write no transcript. There is no default model to fall back to."""
    sessions, _ = adapter(
        tmp_path, runner_returning(load("claude_agents.json"), daemon=DAEMON_DOWN)
    ).discover(Config(), [])
    for session in sessions:
        assert session.model.provenance is Provenance.UNAVAILABLE
        assert session.model.note and "no transcript" in session.model.note


def test_model_identification_is_declared_now_that_the_column_is_filled(tmp_path: Path) -> None:
    caps = adapter(tmp_path, runner_returning("[]")).capabilities()
    assert caps.model_identification is True
    assert "most recent assistant turn" in caps.notes
