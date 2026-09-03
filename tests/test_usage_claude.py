"""Provider readers: what comes out of a transcript, and what deliberately does not.

Every fixture in ``tests/fixtures/usage`` is synthetic. The two that matter most encode the
traps found by inspecting real files on 2026-09-03: Claude writes the same ``message.id``
several times with identical usage, and Codex's ``total_token_usage`` is cumulative. Both
mistakes inflate the numbers rather than crashing, which is why each has a test that fails
loudly if the deduplication or the last-wins rule is removed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import make_session
from rollcall.config import Config
from rollcall.model import SessionKind
from rollcall.provenance import Provenance
from rollcall.usage import claude_usage, codex_usage, pricing

FIXTURES = Path(__file__).parent / "fixtures" / "usage"

CLAUDE_SESSION = "11111111-1111-4111-8111-111111111111"
CODEX_SESSION = "22222222-2222-4222-8222-222222222222"


def claude_home(tmp_path: Path, fixture: str, session_id: str) -> Path:
    """Build ``<projects>/<encoded>/<session>.jsonl`` from a fixture transcript."""
    projects = tmp_path / "claude" / "projects" / "-home-dev-repos-widget"
    projects.mkdir(parents=True)
    (projects / f"{session_id}.jsonl").write_bytes((FIXTURES / fixture).read_bytes())
    return tmp_path / "claude" / "projects"


def codex_home(tmp_path: Path, fixture: str, session_id: str) -> Path:
    day = tmp_path / "codex" / "sessions" / "2026" / "09" / "03"
    day.mkdir(parents=True)
    name = f"rollout-2026-09-03T09-00-00-{session_id}.jsonl"
    (day / name).write_bytes((FIXTURES / fixture).read_bytes())
    return tmp_path / "codex" / "sessions"


# --------------------------------------------------------------------------- claude


def test_duplicate_message_ids_are_counted_once(tmp_path: Path) -> None:
    """The same assistant turn appears three times with identical usage; it counts once.

    Without the deduplication this fixture reports 350 input tokens instead of 150.
    """
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)
    usage, cwd, skipped = claude_usage.read_transcript(
        root / "-home-dev-repos-widget" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_SESSION
    )
    totals = usage.totals
    assert totals.input_tokens == 150
    assert totals.output_tokens == 275
    assert totals.cache_creation_input_tokens == 1000
    assert totals.cache_read_input_tokens == 13000
    assert totals.total_tokens == 14425
    assert cwd == "/home/dev/repos/widget"
    assert skipped == 0


def test_transcript_is_streamed_never_read_whole(tmp_path: Path, monkeypatch) -> None:
    """The largest transcript on the verification machine was 105 MB."""
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)

    def explode(*args: object, **kwargs: object) -> str:
        raise AssertionError("transcript must be streamed, not read into memory")

    monkeypatch.setattr(Path, "read_text", explode)
    monkeypatch.setattr(Path, "read_bytes", explode)
    usage, _, _ = claude_usage.read_transcript(
        root / "-home-dev-repos-widget" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_SESSION
    )
    assert usage.totals.input_tokens == 150


def test_truncated_final_line_does_not_raise(tmp_path: Path) -> None:
    """A session being written to right now ends mid-record."""
    root = claude_home(tmp_path, "claude-truncated.jsonl", CLAUDE_SESSION)
    usage, _, skipped = claude_usage.read_transcript(
        root / "-home-dev-repos-widget" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_SESSION
    )
    assert skipped == 1
    assert set(usage.by_model) == {"claude-sonnet-4-5", "claude-3-5-haiku"}
    assert usage.totals.input_tokens == 17


def test_no_message_content_is_retained(tmp_path: Path) -> None:
    """Counters only. A snapshot can be served over HTTP and pasted into a bug report."""
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)
    usage, _, _ = claude_usage.read_transcript(
        root / "-home-dev-repos-widget" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_SESSION
    )
    rendered = json.dumps(
        {
            "session": usage.session_id,
            "cwd": usage.recorded_cwd,
            "models": {m: c.as_dict() for m, c in usage.by_model.items()},
        }
    )
    assert "REDACTED-SYNTHETIC" not in rendered


def test_find_transcript_locates_by_session_id(tmp_path: Path) -> None:
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)
    assert claude_usage.find_transcript(CLAUDE_SESSION, root) is not None
    assert claude_usage.find_transcript("no-such-session", root) is None


def test_background_session_without_transcript_is_a_note_not_a_zero(tmp_path: Path) -> None:
    """Background sessions write no transcript, but they do consume allowance."""
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)
    session = make_session("aaaaaaaa-0000-4000-8000-000000000000", kind=SessionKind.BACKGROUND)
    usages, _, notes = claude_usage.collect(Config(), [session], root)
    assert usages == []
    assert any("background session" in n.message for n in notes)
    assert any(n.level == "limitation" for n in notes)


def test_claude_quota_is_unavailable_with_a_stated_reason(tmp_path: Path) -> None:
    """Verified 2026-09-03: no rate-limit file and no ``claude usage`` subcommand."""
    root = claude_home(tmp_path, "claude-dedupe.jsonl", CLAUDE_SESSION)
    _, quota, _ = claude_usage.collect(Config(), [], root)
    assert {m.window for m in quota} == {"5h", "weekly"}
    for metric in quota:
        assert metric.value.provenance is Provenance.UNAVAILABLE
        assert metric.value.value is None
        assert metric.value.note and "statusline" in metric.value.note


def test_missing_claude_home_is_reported_not_guessed(tmp_path: Path) -> None:
    usages, quota, notes = claude_usage.collect(Config(), [], tmp_path / "absent")
    assert usages == []
    assert all(m.value.provenance is Provenance.UNAVAILABLE for m in quota)
    assert any("no Claude transcript directory" in n.message for n in notes)


# --------------------------------------------------------------------------- codex


def test_cumulative_totals_take_the_last_event_not_the_sum(tmp_path: Path) -> None:
    """Codex writes a running total per event. Summing them multiplies the answer.

    The fixture's three events carry 100, 500 and 1000 input tokens. The truth is 1000.
    """
    root = codex_home(tmp_path, "codex-cumulative.jsonl", CODEX_SESSION)
    path = codex_usage.find_rollout(CODEX_SESSION, root)
    assert path is not None
    usage, samples, skipped = codex_usage.read_rollout(path, CODEX_SESSION)

    counts = usage.totals
    # 1000 input of which 700 cached; the non-cached remainder is 300.
    assert counts.input_tokens == 300
    assert counts.cache_read_input_tokens == 700
    assert counts.output_tokens == 120
    assert counts.input_tokens + counts.cache_read_input_tokens == 1000
    assert skipped == 0
    assert samples


def test_codex_parts_reconcile_with_its_own_reported_total(tmp_path: Path) -> None:
    """``total_tokens == input + output``; cached input is a subset, not an addition."""
    root = codex_home(tmp_path, "codex-cumulative.jsonl", CODEX_SESSION)
    path = codex_usage.find_rollout(CODEX_SESSION, root)
    assert path is not None
    usage, _, _ = codex_usage.read_rollout(path, CODEX_SESSION)

    reported_total = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        payload = record.get("payload") or {}
        if payload.get("type") == "token_count":
            reported_total = payload["info"]["total_token_usage"]["total_tokens"]
    assert usage.totals.total_tokens == reported_total


def test_codex_declares_cache_writes_unavailable_rather_than_zero(tmp_path: Path) -> None:
    root = codex_home(tmp_path, "codex-cumulative.jsonl", CODEX_SESSION)
    path = codex_usage.find_rollout(CODEX_SESSION, root)
    assert path is not None
    usage, _, _ = codex_usage.read_rollout(path, CODEX_SESSION)
    assert "cache_creation_input_tokens" in usage.unavailable_counters
    assert usage.unavailable_note


def test_codex_rate_limits_are_provider_reported_and_timestamped(tmp_path: Path) -> None:
    """Codex genuinely exposes an allowance; the sample's own time goes on the metric."""
    root = codex_home(tmp_path, "codex-cumulative.jsonl", CODEX_SESSION)
    session = make_session(CODEX_SESSION, provider="codex")
    _, quota, _ = codex_usage.collect(Config(), [session], root)

    by_window = {m.window: m for m in quota}
    assert set(by_window) == {"5h", "weekly"}
    five = by_window["5h"]
    assert five.value.provenance is Provenance.PROVIDER_REPORTED
    assert five.value.value == 6.0
    assert five.value.observed_at is not None
    assert five.value.observed_at.year == 2026 and five.value.observed_at.month == 9
    assert five.resets_at is not None and five.resets_at.value is not None
    assert by_window["weekly"].value.value == 1.5


def test_codex_rollout_without_token_count_yields_no_fabricated_usage(tmp_path: Path) -> None:
    session_id = "33333333-3333-4333-8333-333333333333"
    root = codex_home(tmp_path, "codex-no-usage.jsonl", session_id)
    session = make_session(session_id, provider="codex")
    usages, quota, notes = codex_usage.collect(Config(), [session], root)
    assert usages == []
    assert any("no token_count event" in n.message for n in notes)
    assert all(m.value.provenance is Provenance.UNAVAILABLE for m in quota)


def test_codex_session_index_absence_is_recorded(tmp_path: Path) -> None:
    """It carries only id/thread_name/updated_at, so not reading it is a decision."""
    root = codex_home(tmp_path, "codex-cumulative.jsonl", CODEX_SESSION)
    _, _, notes = codex_usage.collect(Config(), [], root)
    assert any("session_index.jsonl" in n.message for n in notes)


# --------------------------------------------------------------------------- pricing


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-sonnet-4-5", "claude-sonnet-4-5"),
        ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5"),
        ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5"),
        ("claude-3-5-haiku-20241022", "claude-3-5-haiku"),
        ("claude-opus-4-1-20250805", "claude-opus-4-1"),
    ],
)
def test_model_ids_resolve_to_the_intended_row(model: str, expected: str) -> None:
    assert pricing.lookup(model) is pricing.PRICE_TABLE[expected]


@pytest.mark.parametrize(
    "model",
    ["claude-opus-4-8", "claude-sonnet-5", "claude-fable-5-1", "gpt-nonexistent"],
)
def test_unpriced_models_resolve_to_nothing(model: str) -> None:
    """``claude-opus-4-8`` must not prefix-match ``claude-opus-4``.

    Silently pricing a newer model at an older model's rate produces a plausible, wrong
    number, which is worse than an empty cell.
    """
    assert pricing.lookup(model) is None
    assert pricing.estimate_cost_usd(model, {"input_tokens": 1_000_000}) is None


def test_cost_applies_the_cache_multipliers() -> None:
    dollars = pricing.estimate_cost_usd(
        "claude-sonnet-4-5",
        {
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
            "cache_creation_input_tokens": 1_000_000,
            "cache_read_input_tokens": 1_000_000,
        },
    )
    assert dollars == pytest.approx(3.0 + 15.0 + 3.0 * 1.25 + 3.0 * 0.1)


def test_price_override_merges_over_the_static_table(monkeypatch) -> None:
    monkeypatch.setenv(pricing.PRICE_OVERRIDE_ENV, str(FIXTURES / "prices-override.json"))
    table, overridden, error = pricing.load_price_table()
    assert overridden and error is None
    assert pricing.lookup("claude-unpriced-9", table) is not None
    assert pricing.lookup("claude-sonnet-4-5", table) is not None


def test_malformed_override_entries_are_surfaced_not_swallowed(monkeypatch) -> None:
    monkeypatch.setenv(pricing.PRICE_OVERRIDE_ENV, str(FIXTURES / "prices-malformed.json"))
    table, overridden, error = pricing.load_price_table()
    assert overridden
    assert error is not None and "bad-model" in error
    assert pricing.lookup("good-model", table) is not None
    assert pricing.lookup("bad-model", table) is None


def test_unreadable_override_falls_back_without_crashing(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv(pricing.PRICE_OVERRIDE_ENV, str(tmp_path / "missing.json"))
    table, overridden, error = pricing.load_price_table()
    assert not overridden
    assert error is not None and "unreadable" in error
    assert table == pricing.PRICE_TABLE


def test_price_note_names_the_assumption_and_its_date() -> None:
    note = pricing.price_note(["claude-sonnet-4-5"])
    assert pricing.PRICES_AS_OF in note
    assert "claude-sonnet-4-5" in note
