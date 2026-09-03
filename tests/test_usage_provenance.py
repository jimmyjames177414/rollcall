"""The honesty properties, asserted directly against ``collect_usage`` output.

The rest of the usage tests check that individual readers get the arithmetic right. These
check the properties that make the output safe to put in front of someone: every value says
how it was obtained, every estimate names its assumption, nothing a provider does not expose
comes back as a number, and the columns reconcile.

The whole machine here is synthetic: a fake Claude home and a fake Codex home built in
``tmp_path`` from ``tests/fixtures/usage``, reached through the providers' own
``CLAUDE_CONFIG_DIR`` and ``CODEX_HOME`` environment variables. Nothing reads the real one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import make_ownership, make_session
from rollcall.config import Config
from rollcall.model import OwnershipBasis, Session, UsageMetric
from rollcall.provenance import Provenance
from rollcall.usage import collect_usage, pricing
from rollcall.usage.attribution import COUNTER_NAMES, total_name, unattributed_name

FIXTURES = Path(__file__).parent / "fixtures" / "usage"

CLAUDE_SESSION = "11111111-1111-4111-8111-111111111111"
CODEX_SESSION = "22222222-2222-4222-8222-222222222222"
CLAUDE_CWD = "/home/dev/repos/widget"
CODEX_CWD = "/home/dev/repos/gadget"


def build_machine(tmp_path: Path, monkeypatch, claude_fixture: str = "claude-dedupe.jsonl") -> None:
    """A synthetic two-provider machine, reachable only through the provider env vars."""
    projects = tmp_path / "claude" / "projects" / "-home-dev-repos-widget"
    projects.mkdir(parents=True)
    (projects / f"{CLAUDE_SESSION}.jsonl").write_bytes((FIXTURES / claude_fixture).read_bytes())

    day = tmp_path / "codex" / "sessions" / "2026" / "09" / "03"
    day.mkdir(parents=True)
    (day / f"rollout-2026-09-03T09-00-00-{CODEX_SESSION}.jsonl").write_bytes(
        (FIXTURES / "codex-cumulative.jsonl").read_bytes()
    )

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv(pricing.PRICE_OVERRIDE_ENV, raising=False)


def sessions() -> list[Session]:
    return [
        make_session(CLAUDE_SESSION, provider="claude", cwd=CLAUDE_CWD),
        make_session(CODEX_SESSION, provider="codex", cwd=CODEX_CWD),
    ]


def ownerships() -> list:
    return [
        make_ownership(CLAUDE_CWD, session_id=CLAUDE_SESSION, provider="claude"),
        make_ownership(
            CODEX_CWD,
            session_id=CODEX_SESSION,
            provider="codex",
            basis=OwnershipBasis.PROCESS_CWD_ANCESTOR,
            confidence=0.45,
        ),
    ]


@pytest.fixture
def metrics(tmp_path: Path, monkeypatch) -> list[UsageMetric]:
    build_machine(tmp_path, monkeypatch)
    collected, _ = collect_usage(Config(), sessions(), ownerships())
    return collected


def one(
    metrics: list[UsageMetric], provider: str, name: str, scope: str | None = None
) -> UsageMetric:
    matches = [m for m in metrics if m.provider == provider and m.name == name and m.scope == scope]
    assert len(matches) == 1, f"expected one {provider}/{name}@{scope}, got {len(matches)}"
    return matches[0]


# --------------------------------------------------------------- universal properties


def test_every_metric_carries_a_provenance(metrics: list[UsageMetric]) -> None:
    assert metrics
    for metric in metrics:
        assert isinstance(metric.value.provenance, Provenance)
        assert metric.value.source


def test_no_estimated_metric_lacks_a_note(metrics: list[UsageMetric]) -> None:
    """An estimate without a stated assumption is not reportable."""
    estimates = [m for m in metrics if m.value.provenance is Provenance.ESTIMATED]
    assert estimates, "the fixture machine should produce at least one estimate"
    for metric in estimates:
        assert metric.value.note, f"{metric.provider}/{metric.name} is ESTIMATED with no note"


def test_no_unavailable_metric_lacks_a_reason(metrics: list[UsageMetric]) -> None:
    """``UNAVAILABLE`` is a real answer, so it has to say why."""
    unavailable = [m for m in metrics if m.value.provenance is Provenance.UNAVAILABLE]
    assert unavailable
    for metric in unavailable:
        assert metric.value.value is None
        assert metric.value.note, f"{metric.provider}/{metric.name} is UNAVAILABLE with no reason"


def test_available_metrics_never_carry_none(metrics: list[UsageMetric]) -> None:
    for metric in metrics:
        if metric.value.provenance is not Provenance.UNAVAILABLE:
            assert metric.value.value is not None


def test_estimated_values_render_with_a_tilde(metrics: list[UsageMetric]) -> None:
    """So a screenshot cannot pass an assumption off as a measurement."""
    for metric in metrics:
        if metric.value.provenance is Provenance.ESTIMATED:
            assert metric.value.render().startswith("~")


# --------------------------------------------------------------- reconciliation


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("counter", COUNTER_NAMES)
def test_attributed_plus_unattributed_equals_total(
    metrics: list[UsageMetric], provider: str, counter: str
) -> None:
    """A total that does not reconcile is a lie by omission."""
    attributed = [
        m for m in metrics if m.provider == provider and m.name == counter and m.scope is not None
    ]
    bucket = one(metrics, provider, unattributed_name(counter))
    total = one(metrics, provider, total_name(counter))

    if total.value.provenance is Provenance.UNAVAILABLE:
        # A counter the provider never reports is unavailable at every scope, not zero.
        assert bucket.value.provenance is Provenance.UNAVAILABLE
        assert all(m.value.provenance is Provenance.UNAVAILABLE for m in attributed)
        return

    summed = sum(m.value.value or 0.0 for m in attributed)
    assert bucket.value.value is not None and total.value.value is not None
    assert summed + bucket.value.value == pytest.approx(total.value.value)


def test_both_providers_attributed_to_their_own_worktree(metrics: list[UsageMetric]) -> None:
    assert one(metrics, "claude", "input_tokens", CLAUDE_CWD).value.value == 150.0
    assert one(metrics, "codex", "input_tokens", CODEX_CWD).value.value == 300.0


def test_weak_ownership_basis_downgrades_the_metric(metrics: list[UsageMetric]) -> None:
    """Codex's ownership came through ``PROCESS_CWD_ANCESTOR`` in this fixture."""
    claude = one(metrics, "claude", "input_tokens", CLAUDE_CWD)
    codex = one(metrics, "codex", "input_tokens", CODEX_CWD)
    assert claude.value.provenance is Provenance.DERIVED
    assert codex.value.provenance is Provenance.ESTIMATED
    assert codex.value.note is not None
    assert OwnershipBasis.PROCESS_CWD_ANCESTOR.value in codex.value.note


# --------------------------------------------------- nothing unsupported gets a value


def test_claude_quota_is_unavailable(metrics: list[UsageMetric]) -> None:
    """Verified on a real machine: Claude Code writes no readable allowance figure."""
    quota = [m for m in metrics if m.provider == "claude" and m.name == "rate_limit_used_percent"]
    assert {m.window for m in quota} == {"5h", "weekly"}
    for metric in quota:
        assert metric.value.provenance is Provenance.UNAVAILABLE
        assert metric.value.note is not None and "statusline" in metric.value.note


def test_codex_quota_is_provider_reported(metrics: list[UsageMetric]) -> None:
    """Codex does write one, so it is reported as the provider's own number."""
    quota = {
        m.window: m
        for m in metrics
        if m.provider == "codex" and m.name == "rate_limit_used_percent"
    }
    assert quota["5h"].value.provenance is Provenance.PROVIDER_REPORTED
    assert quota["5h"].value.value == 6.0
    assert quota["weekly"].value.value == 1.5
    assert quota["5h"].value.note is not None and "not as of now" in quota["5h"].value.note


def test_codex_cache_writes_are_unavailable_not_zero(metrics: list[UsageMetric]) -> None:
    metric = one(metrics, "codex", "cache_creation_input_tokens", CODEX_CWD)
    assert metric.value.provenance is Provenance.UNAVAILABLE
    assert metric.value.value is None


def test_codex_cost_is_unavailable_because_no_price_is_on_file(
    metrics: list[UsageMetric],
) -> None:
    """The table carries no OpenAI prices, and inventing one would be the worst change."""
    assert one(metrics, "codex", "cost_usd", CODEX_CWD).value.provenance is Provenance.UNAVAILABLE


def test_claude_cost_is_estimated_and_dated(metrics: list[UsageMetric]) -> None:
    cost = one(metrics, "claude", "cost_usd", CLAUDE_CWD)
    assert cost.value.provenance is Provenance.ESTIMATED
    assert cost.value.note is not None and pricing.PRICES_AS_OF in cost.value.note


def test_an_unpriced_claude_model_yields_no_dollar_figure(tmp_path: Path, monkeypatch) -> None:
    build_machine(tmp_path, monkeypatch, claude_fixture="claude-unpriced-model.jsonl")
    collected, _ = collect_usage(Config(), sessions(), ownerships())
    cost = one(collected, "claude", "cost_usd", CLAUDE_CWD)
    assert cost.value.provenance is Provenance.UNAVAILABLE
    assert cost.value.note is not None and "claude-unpriced-9" in cost.value.note
    # The token counts behind it are still reported: only the price is missing.
    assert one(collected, "claude", "input_tokens", CLAUDE_CWD).value.value == 1000.0


def test_an_unpriceable_record_yields_no_zero_cost_end_to_end(tmp_path: Path, monkeypatch) -> None:
    """The reported defect, reproduced through ``collect_usage``.

    A transcript record carrying usage but naming no model used to reach the unattributed
    bucket and come back as an available ``~0.0`` beside two UNAVAILABLE rows. Passing no
    ownerships puts the session in that bucket, which is where it was seen.
    """
    build_machine(tmp_path, monkeypatch, claude_fixture="claude-no-model.jsonl")
    collected, _ = collect_usage(Config(), sessions(), [])

    for name in ("cost_usd_unattributed", "cost_usd_total"):
        cost = one(collected, "claude", name)
        assert cost.value.provenance is Provenance.UNAVAILABLE, f"{name} is not UNAVAILABLE"
        assert cost.value.value is None
        assert cost.value.note is not None and "named no model" in cost.value.note


def test_an_unavailable_cost_anywhere_forces_an_unavailable_total(
    metrics: list[UsageMetric],
) -> None:
    """The total may not quietly exclude a bucket it could not price."""
    for provider in ("claude", "codex"):
        costs = [
            m
            for m in metrics
            if m.provider == provider and m.name.startswith("cost_usd") and m.scope is not None
        ]
        bucket = one(metrics, provider, "cost_usd_unattributed")
        total = one(metrics, provider, "cost_usd_total")
        unpriceable = [m for m in [*costs, bucket] if m.value.provenance is Provenance.UNAVAILABLE]
        if unpriceable:
            assert total.value.provenance is Provenance.UNAVAILABLE, (
                f"{provider} reports a total while {len(unpriceable)} bucket(s) are unpriceable"
            )


def test_no_cost_is_reported_as_zero_when_it_could_not_be_priced(
    tmp_path: Path, monkeypatch
) -> None:
    """A zero is a value, so ``UNAVAILABLE`` and ``0.0`` must never be interchangeable."""
    build_machine(tmp_path, monkeypatch, claude_fixture="claude-no-model.jsonl")
    collected, _ = collect_usage(Config(), sessions(), [])
    zero_costs = [
        m
        for m in collected
        if m.name.startswith("cost_usd")
        and m.value.provenance is not Provenance.UNAVAILABLE
        and m.value.value == 0.0
    ]
    assert zero_costs == [], [f"{m.provider}/{m.name}" for m in zero_costs]


def test_no_counter_is_silently_zero_for_a_provider_that_omits_it(
    metrics: list[UsageMetric],
) -> None:
    """The failure this guards is a fabricated ``0`` sitting next to real counters."""
    zeros = [
        m
        for m in metrics
        if m.unit == "tokens"
        and m.value.value == 0.0
        and m.value.provenance is not Provenance.UNAVAILABLE
        and "cache_creation" in m.name
        and m.provider == "codex"
    ]
    assert zeros == []


# --------------------------------------------------------------- notes and egress


def test_notes_are_scoped_and_levelled(tmp_path: Path, monkeypatch) -> None:
    build_machine(tmp_path, monkeypatch)
    _, notes = collect_usage(Config(), sessions(), ownerships())
    assert notes
    for note in notes:
        assert note.level in {"info", "limitation", "error"}
        assert note.scope.startswith("usage:")
        assert note.message


def test_scoped_to_discovered_sessions_is_declared_as_a_limitation(
    tmp_path: Path, monkeypatch
) -> None:
    """Usage covers this snapshot's sessions, not every transcript ever written."""
    build_machine(tmp_path, monkeypatch)
    _, notes = collect_usage(Config(), sessions(), ownerships())
    assert any("sessions in this snapshot only" in n.message for n in notes)


def test_serialised_metrics_contain_no_transcript_text(metrics: list[UsageMetric]) -> None:
    """A snapshot can be written to disk, served over HTTP and pasted into a bug report."""
    blob = json.dumps([m.to_json() for m in metrics])
    assert "REDACTED-SYNTHETIC" not in blob


# --------------------------------------------------------------- empty and filtered


def test_empty_machine_invents_no_activity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nothing"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nothing"))
    monkeypatch.delenv(pricing.PRICE_OVERRIDE_ENV, raising=False)
    collected, notes = collect_usage(Config(), [], [])

    assert all(m.value.provenance is Provenance.UNAVAILABLE for m in collected)
    assert not [m for m in collected if m.unit == "tokens"]
    assert any("no Claude transcript directory" in n.message for n in notes)
    assert any("no Codex session directory" in n.message for n in notes)


def test_provider_filter_is_honoured(tmp_path: Path, monkeypatch) -> None:
    build_machine(tmp_path, monkeypatch)
    collected, _ = collect_usage(Config(providers=("claude",)), sessions(), ownerships())
    assert {m.provider for m in collected} == {"claude"}


def test_a_broken_adapter_does_not_cost_the_other_its_output(tmp_path: Path, monkeypatch) -> None:
    build_machine(tmp_path, monkeypatch)

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("synthetic adapter failure")

    monkeypatch.setattr("rollcall.usage.codex_usage.collect", explode)
    collected, notes = collect_usage(Config(), sessions(), ownerships())
    assert any(m.provider == "claude" for m in collected)
    assert any("synthetic adapter failure" in n.message for n in notes)
    assert any(n.level == "error" for n in notes)
