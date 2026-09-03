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
    project_dir_names,
    resolve_project_dir,
)
from rollcall.model import SessionKind, SessionState
from rollcall.provenance import Provenance

FIXTURES = Path(__file__).parent / "fixtures" / "discovery"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def runner_returning(payload: str, *, seen: list[tuple[Sequence[str], float]] | None = None):
    def run(argv: Sequence[str], timeout_s: float) -> CommandResult:
        if seen is not None:
            seen.append((list(argv), timeout_s))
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


def test_fields_the_command_does_not_expose_are_unavailable(tmp_path: Path) -> None:
    sessions, _ = adapter(tmp_path, runner_returning(load("claude_agents.json"))).discover(
        Config(), []
    )
    for session in sessions:
        for field in (session.model, session.context_used_tokens, session.context_limit_tokens):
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
    assert (caps.model_identification, caps.context_usage) == (False, False)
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
