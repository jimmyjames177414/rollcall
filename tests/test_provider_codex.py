"""The Codex adapter, whose honesty problem is the interesting part.

Codex publishes no live session list, so a session is matched to a running process by
working directory and start time. That link can be wrong, so the fields that depend on it
are ESTIMATED and ``session_state`` is declared ``False``. These tests exist mostly to make
sure that admission survives refactoring: a filled-in state column here would be a
fabrication, not a feature.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import make_process
from rollcall.config import Config
from rollcall.discovery.providers.base import parse_iso8601
from rollcall.discovery.providers.codex import (
    CodexAdapter,
    codex_recent_cwds,
    probe_state_files,
)
from rollcall.model import SessionState
from rollcall.provenance import Provenance

FIXTURES = Path(__file__).parent / "fixtures" / "discovery"
WIDGET = "/home/dev/repos/widget"
GADGET = "/home/dev/repos/gadget"
STARTED = datetime(2026, 8, 18, 22, 42, 0, 423000, tzinfo=timezone.utc)
SESSION_A = "01ab0000-0000-7000-8000-000000000001"
SESSION_B = "01ab0000-0000-7000-8000-000000000002"
MODEL = "gpt-5-test-not-in-the-price-table"


def codex_home(tmp_path: Path) -> Path:
    home = tmp_path / ".codex"
    (home / "sessions").mkdir(parents=True)
    return home


def write_rollout(
    home: Path,
    *,
    session_id: str = SESSION_A,
    cwd: str = WIDGET,
    started: datetime = STARTED,
    day: tuple[str, str, str] = ("2026", "08", "18"),
    model: str | None = MODEL,
    body: str | None = None,
) -> Path:
    """A rollout header: the ``session_meta`` line, then the ``turn_context`` line that
    carries the model. ``model=None`` writes a file with no turn_context at all, which is
    what an older or aborted session looks like."""
    template = json.loads((FIXTURES / "codex_rollout_session_meta.json").read_text())
    template["payload"]["session_id"] = session_id
    template["payload"]["id"] = session_id
    template["payload"]["cwd"] = cwd
    template["payload"]["timestamp"] = started.isoformat().replace("+00:00", "Z")
    lines = [json.dumps(template)]
    if model is not None:
        lines.append(
            json.dumps(
                {
                    "timestamp": started.isoformat().replace("+00:00", "Z"),
                    "type": "turn_context",
                    "payload": {"cwd": cwd, "model": model},
                }
            )
        )
    folder = home / "sessions" / day[0] / day[1] / day[2]
    folder.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y-%m-%dT%H-%M-%S")
    path = folder / f"rollout-{stamp}-{session_id}.jsonl"
    path.write_text(body if body is not None else "\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_index(home: Path) -> None:
    (home / "session_index.jsonl").write_text(
        (FIXTURES / "codex_session_index.jsonl").read_text(), encoding="utf-8"
    )


def codex_process(pid: int = 5000, *, cwd: str = WIDGET, started: datetime = STARTED, **kw):
    return make_process(
        pid,
        cwd=cwd,
        name="codex",
        cmdline=("codex",),
        provider_hint="codex",
        create_time=started.timestamp(),
        **kw,
    )


# --------------------------------------------------------------------------- presence


def test_absent_codex_home_yields_nothing(tmp_path: Path) -> None:
    adapter = CodexAdapter(home=tmp_path)
    assert adapter.is_available() is False
    assert adapter.discover(Config(), [codex_process()]) == ([], [])


def test_state_databases_are_probed_by_pattern_not_by_version(tmp_path: Path) -> None:
    """The numeric infix changes between Codex releases, so no name may be hard-coded."""
    home = codex_home(tmp_path)
    for name in ("logs_2.sqlite", "queue_7.sqlite", "state_9999.sqlite", "config.toml"):
        (home / name).write_text("", encoding="utf-8")
    assert probe_state_files(tmp_path) == ["logs_2.sqlite", "queue_7.sqlite", "state_9999.sqlite"]


def test_state_databases_are_reported_but_never_opened(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    (home / "state_9999.sqlite").write_text("not a real database", encoding="utf-8")
    sessions, notes = CodexAdapter(home=tmp_path).discover(Config(), [])
    assert sessions == []
    assert len(notes) == 1
    assert notes[0].level == "info"
    assert "state_9999.sqlite" in notes[0].message
    assert "not opened" in notes[0].message


# --------------------------------------------------------------------------- correlation


def test_live_process_is_matched_to_its_session_file(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    write_index(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert [s.session_id for s in sessions] == [SESSION_A]
    session = sessions[0]
    assert session.pid.value == 5000
    assert session.pid.provenance is Provenance.OBSERVED
    assert session.cwd.value == WIDGET


def test_the_matched_name_is_estimated_because_the_link_is_an_assumption(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    write_index(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    name = sessions[0].name
    assert name.value == "Explain branch purpose"
    assert name.provenance is Provenance.ESTIMATED
    assert name.note and "working directory and start time" in name.note


def test_last_activity_from_a_matched_file_is_estimated(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].last_activity.provenance is Provenance.ESTIMATED


def test_a_session_file_from_another_directory_does_not_match(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, cwd=GADGET)
    sessions, notes = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].session_id == "codex:pid-5000"
    assert any("could not be matched" in n.message for n in notes)


def test_a_session_file_from_another_time_does_not_match(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, started=STARTED - timedelta(hours=6))
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].session_id == "codex:pid-5000"


def test_unmatched_process_is_still_reported_with_a_local_identifier(tmp_path: Path) -> None:
    """Omitting a live agent would be a worse failure than admitting we cannot name it."""
    codex_home(tmp_path)
    sessions, notes = CodexAdapter(home=tmp_path).discover(Config(), [codex_process(pid=7777)])
    assert [s.session_id for s in sessions] == ["codex:pid-7777"]
    assert sessions[0].name.provenance is Provenance.UNAVAILABLE
    assert sessions[0].pid.value == 7777
    assert any("rollcall-local identifier" in n.message for n in notes)


def test_two_processes_in_one_directory_do_not_share_a_session(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, session_id=SESSION_A, started=STARTED)
    write_rollout(home, session_id=SESSION_B, started=STARTED + timedelta(seconds=30))
    processes = [
        codex_process(pid=5000, started=STARTED),
        codex_process(pid=5001, started=STARTED + timedelta(seconds=30)),
    ]
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), processes)
    ids = [s.session_id for s in sessions]
    assert ids == [SESSION_A, SESSION_B]
    assert len(set(ids)) == 2


def test_a_process_without_a_working_directory_cannot_be_correlated(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(
        Config(), [codex_process(pid=5000, cwd=None)]
    )
    assert sessions[0].session_id == "codex:pid-5000"
    assert sessions[0].cwd.provenance is Provenance.UNAVAILABLE


def test_only_root_agent_processes_become_sessions(tmp_path: Path) -> None:
    codex_home(tmp_path)
    helper = codex_process(pid=5001, is_agent_root=False)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process(5000), helper])
    assert [s.pid.value for s in sessions] == [5000]


def test_other_providers_processes_are_ignored(tmp_path: Path) -> None:
    codex_home(tmp_path)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [make_process(1, cwd=WIDGET)])
    assert sessions == []


# --------------------------------------------------------------------------- robustness


@pytest.mark.parametrize(
    "body",
    [
        "",
        "\n",
        "this is not json\n",
        "[]\n",
        '{"type":"session_meta"}\n',
        '{"type":"session_meta","payload":{"cwd":"/home/dev/repos/widget"}}\n',
        '{"type":"session_meta","payload":"a string"}\n',
    ],
)
def test_malformed_session_files_are_skipped(tmp_path: Path, body: str) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, body=body)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].session_id == "codex:pid-5000"


def test_malformed_index_lines_are_skipped(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, session_id=SESSION_B)
    write_index(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].name.value == "Tidy the parser"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-07-22T14:17:25Z", datetime(2026, 7, 22, 14, 17, 25, tzinfo=timezone.utc)),
        (
            "2026-06-29T21:00:21.778088342Z",
            datetime(2026, 6, 29, 21, 0, 21, 778088, tzinfo=timezone.utc),
        ),
        (
            "2026-08-18T22:42:00.423Z",
            datetime(2026, 8, 18, 22, 42, 0, 423000, tzinfo=timezone.utc),
        ),
        (
            "2026-08-18T22:42:00+02:00",
            datetime(2026, 8, 18, 20, 42, 0, tzinfo=timezone.utc),
        ),
        ("not a timestamp", None),
        (None, None),
        (1788447878842, None),
    ],
)
def test_timestamps_including_nanoseconds_are_parsed(text: object, expected: object) -> None:
    """Codex writes nanosecond precision and a Z suffix; fromisoformat rejects both."""
    parsed = parse_iso8601(text)
    if expected is None:
        assert parsed is None
    else:
        assert parsed is not None
        assert parsed.astimezone(timezone.utc) == expected


def test_recent_cwds_are_deduplicated_newest_first(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home, session_id=SESSION_A, cwd=WIDGET, day=("2026", "08", "17"))
    write_rollout(home, session_id=SESSION_B, cwd=GADGET, day=("2026", "08", "19"))
    write_rollout(
        home,
        session_id="01ab0000-0000-7000-8000-000000000003",
        cwd=GADGET,
        day=("2026", "08", "18"),
    )
    assert codex_recent_cwds(tmp_path) == [GADGET, WIDGET]


def test_recent_cwds_without_codex_is_empty(tmp_path: Path) -> None:
    assert codex_recent_cwds(tmp_path) == []


# --------------------------------------------------------------------------- capabilities


def test_live_state_is_unknown_and_declared_unsupported(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    adapter = CodexAdapter(home=tmp_path)
    sessions, _ = adapter.discover(Config(), [codex_process()])
    assert sessions[0].state is SessionState.UNKNOWN
    assert sessions[0].raw_state is None
    assert adapter.capabilities().session_state is False


def test_capabilities_are_not_all_true(tmp_path: Path) -> None:
    caps = CodexAdapter(home=tmp_path).capabilities()
    assert caps.provider == "codex"
    assert caps.session_discovery is True
    assert not any(
        (
            caps.session_state,
            caps.context_usage,
            caps.cost,
        )
    )
    assert "ESTIMATED" in caps.notes


def test_token_usage_and_quota_are_declared_from_the_rollout_files(tmp_path: Path) -> None:
    """`total_token_usage` and `rate_limits` are both in the rollouts and both read."""
    caps = CodexAdapter(home=tmp_path).capabilities()
    assert (caps.token_usage, caps.quota) == (True, True)
    assert "total_token_usage" in caps.notes
    assert "rate_limits" in caps.notes


def test_the_quota_caveat_is_stated_where_the_capability_is_claimed(tmp_path: Path) -> None:
    """Codex only writes a rate-limit sample while a session runs, so a True quota flag that
    did not say so would promise a number the machine may not have."""
    notes = CodexAdapter(home=tmp_path).capabilities().notes
    assert "only writes a rate-limit sample while a session is running" in notes
    assert "UNAVAILABLE" in notes


def test_token_fields_are_unavailable(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    session = sessions[0]
    for field in (session.context_used_tokens, session.context_limit_tokens):
        assert field.provenance is Provenance.UNAVAILABLE
        assert field.note


# --------------------------------------------------------------------------- the model


def test_the_model_comes_from_turn_context(tmp_path: Path) -> None:
    home = codex_home(tmp_path)
    write_rollout(home)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    model = sessions[0].model
    assert model.value == MODEL
    assert model.provenance is Provenance.PROVIDER_REPORTED


def test_the_model_provider_string_is_not_mistaken_for_a_model(tmp_path: Path) -> None:
    """`session_meta` records `model_provider: "openai"`, which names a vendor, not a model.
    Without a turn_context record there is nothing to report."""
    home = codex_home(tmp_path)
    path = write_rollout(home, model=None)
    assert '"model_provider": "openai"' in path.read_text()
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    model = sessions[0].model
    assert model.provenance is Provenance.UNAVAILABLE
    assert model.note and "model provider" in model.note


def test_an_unmatched_process_has_no_model(tmp_path: Path) -> None:
    codex_home(tmp_path)
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    model = sessions[0].model
    assert model.provenance is Provenance.UNAVAILABLE
    assert model.note and "no Codex session file matched" in model.note


def test_the_model_is_found_past_the_session_meta_line(tmp_path: Path) -> None:
    """turn_context sat at line 7 in every real file checked, behind a session_meta line
    that embeds the whole system prompt."""
    home = codex_home(tmp_path)
    path = write_rollout(home)
    lines = path.read_text().splitlines()
    filler = [json.dumps({"type": "response_item", "payload": {"content": "x" * 400}})] * 5
    path.write_text("\n".join([lines[0], *filler, lines[1]]) + "\n", encoding="utf-8")
    sessions, _ = CodexAdapter(home=tmp_path).discover(Config(), [codex_process()])
    assert sessions[0].model.value == MODEL


def test_model_identification_is_declared(tmp_path: Path) -> None:
    caps = CodexAdapter(home=tmp_path).capabilities()
    assert caps.model_identification is True
    assert "turn_context" in caps.notes
