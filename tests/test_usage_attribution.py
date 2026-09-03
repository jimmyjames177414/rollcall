"""The join: consumption tied to a worktree, and consumption honestly not tied to one.

This is the layer's reason to exist, so the tests are mostly about what it refuses to do --
it does not drop usage it cannot place, it does not spread it proportionally to make the
columns add up, and it does not claim an attribution is stronger than the ownership claim
underneath it.
"""

from __future__ import annotations

import pytest

from conftest import make_ownership
from rollcall.model import OwnershipBasis, OwnershipState, UsageMetric
from rollcall.provenance import Provenance
from rollcall.usage import pricing
from rollcall.usage.attribution import (
    COUNTER_NAMES,
    UNKNOWN_MODEL,
    SessionUsage,
    TokenCounts,
    attribute,
    total_name,
    unattributed_name,
)

WT_A = "/home/dev/repos/widget"
WT_B = "/home/dev/repos/widget/.claude/worktrees/feature"
WT_C = "/home/dev/repos/gadget"


def usage(
    session_id: str = "sess-1",
    *,
    provider: str = "claude",
    model: str = "claude-sonnet-4-5",
    counts: TokenCounts | None = None,
    recorded_cwd: str | None = None,
) -> SessionUsage:
    return SessionUsage(
        provider=provider,
        session_id=session_id,
        by_model={model: counts or TokenCounts(100, 200, 300, 400)},
        source="test",
        recorded_cwd=recorded_cwd,
    )


def find(metrics: list[UsageMetric], name: str, scope: str | None = None) -> UsageMetric:
    matches = [m for m in metrics if m.name == name and m.scope == scope]
    assert matches, f"no metric {name!r} at scope {scope!r}"
    assert len(matches) == 1, f"{len(matches)} metrics named {name!r} at scope {scope!r}"
    return matches[0]


def attributed_total(metrics: list[UsageMetric], counter: str) -> float:
    return sum(m.value.value or 0.0 for m in metrics if m.name == counter and m.scope is not None)


# --------------------------------------------------------------- basis -> provenance


def test_provider_reported_cwd_attribution_is_derived() -> None:
    metrics, _ = attribute(
        [usage()], [make_ownership(WT_A, basis=OwnershipBasis.PROVIDER_REPORTED_CWD)]
    )
    metric = find(metrics, "input_tokens", WT_A)
    assert metric.value.provenance is Provenance.DERIVED
    assert metric.value.value == 100.0


def test_process_cwd_attribution_is_derived() -> None:
    metrics, _ = attribute([usage()], [make_ownership(WT_A, basis=OwnershipBasis.PROCESS_CWD)])
    assert find(metrics, "input_tokens", WT_A).value.provenance is Provenance.DERIVED


@pytest.mark.parametrize(
    "basis", [OwnershipBasis.PROCESS_CWD_ANCESTOR, OwnershipBasis.PATH_CONVENTION]
)
def test_weak_basis_attribution_is_estimated_and_names_the_basis(
    basis: OwnershipBasis,
) -> None:
    """An agent whose cwd merely sits above a worktree may never have touched it."""
    metrics, _ = attribute([usage()], [make_ownership(WT_A, basis=basis)])
    metric = find(metrics, "input_tokens", WT_A)
    assert metric.value.provenance is Provenance.ESTIMATED
    assert metric.value.note is not None
    assert basis.value in metric.value.note


def test_ownership_with_no_basis_does_not_attribute() -> None:
    metrics, _ = attribute(
        [usage()],
        [
            make_ownership(
                WT_A, basis=OwnershipBasis.NONE, state=OwnershipState.UNKNOWN, session_id="sess-1"
            )
        ],
    )
    assert find(metrics, unattributed_name("input_tokens")).value.value == 100.0
    assert not [m for m in metrics if m.name == "input_tokens" and m.scope == WT_A]


def test_weakest_basis_wins_when_two_sessions_share_a_worktree() -> None:
    """A combined figure is only as trustworthy as its shakiest contributor."""
    ownerships = [
        make_ownership(WT_A, session_id="sess-1", basis=OwnershipBasis.PROVIDER_REPORTED_CWD),
        make_ownership(WT_A, session_id="sess-2", basis=OwnershipBasis.PATH_CONVENTION),
    ]
    strong_first, _ = attribute([usage("sess-1"), usage("sess-2")], ownerships)
    weak_first, _ = attribute([usage("sess-2"), usage("sess-1")], ownerships)
    for metrics in (strong_first, weak_first):
        metric = find(metrics, "input_tokens", WT_A)
        assert metric.value.provenance is Provenance.ESTIMATED
        assert metric.value.value == 200.0


# --------------------------------------------------------------- recorded-cwd fallback


def test_recorded_cwd_attributes_a_session_with_no_ownership_claim() -> None:
    """A session that has since exited still recorded where it ran."""
    metrics, _ = attribute(
        [usage("orphan", recorded_cwd=WT_A)],
        [make_ownership(WT_A, session_id=None, basis=OwnershipBasis.PATH_CONVENTION)],
    )
    metric = find(metrics, "input_tokens", WT_A)
    assert metric.value.provenance is Provenance.DERIVED
    assert metric.value.note is not None and "working directory" in metric.value.note


def test_longest_matching_worktree_wins() -> None:
    """``/repo`` contains ``/repo/.claude/worktrees/x`` on disk; the specific one wins."""
    metrics, _ = attribute(
        [usage("orphan", recorded_cwd=WT_B + "/src")],
        [
            make_ownership(WT_A, session_id=None),
            make_ownership(WT_B, session_id=None),
        ],
    )
    assert find(metrics, "input_tokens", WT_B).value.value == 100.0
    assert not [m for m in metrics if m.name == "input_tokens" and m.scope == WT_A]


def test_cwd_above_a_worktree_does_not_attribute() -> None:
    """Containment is only ever consulted downwards."""
    metrics, _ = attribute(
        [usage("orphan", recorded_cwd=WT_A)], [make_ownership(WT_B, session_id=None)]
    )
    assert find(metrics, unattributed_name("input_tokens")).value.value == 100.0


def test_ownership_claim_is_preferred_over_recorded_cwd() -> None:
    """The ownership layer saw the process table; this module did not."""
    metrics, _ = attribute(
        [usage("sess-1", recorded_cwd=WT_C)],
        [
            make_ownership(WT_A, session_id="sess-1"),
            make_ownership(WT_C, session_id=None),
        ],
    )
    assert find(metrics, "input_tokens", WT_A).value.value == 100.0


# --------------------------------------------------------------- reconciliation


def test_unattributed_usage_is_bucketed_never_dropped() -> None:
    metrics, notes = attribute([usage("nowhere")], [])
    assert find(metrics, unattributed_name("input_tokens")).value.value == 100.0
    assert find(metrics, total_name("input_tokens")).value.value == 100.0
    assert any("could not be tied to a worktree" in n.message for n in notes)


def test_unattributed_usage_is_not_spread_across_worktrees() -> None:
    """A proportional spread invents an attribution and is indistinguishable from a real one."""
    metrics, _ = attribute(
        [usage("sess-1"), usage("nowhere")],
        [make_ownership(WT_A, session_id="sess-1")],
    )
    assert find(metrics, "input_tokens", WT_A).value.value == 100.0
    assert find(metrics, unattributed_name("input_tokens")).value.value == 100.0


@pytest.mark.parametrize("counter", COUNTER_NAMES)
def test_attributed_plus_unattributed_reconciles_to_total(counter: str) -> None:
    """A total that does not reconcile is a lie by omission."""
    metrics, _ = attribute(
        [
            usage("sess-1", counts=TokenCounts(10, 20, 30, 40)),
            usage("sess-2", counts=TokenCounts(1, 2, 3, 4)),
            usage("nowhere", counts=TokenCounts(500, 600, 700, 800)),
        ],
        [
            make_ownership(WT_A, session_id="sess-1"),
            make_ownership(WT_C, session_id="sess-2"),
        ],
    )
    attributed = attributed_total(metrics, counter)
    unattributed = find(metrics, unattributed_name(counter)).value.value
    total = find(metrics, total_name(counter)).value.value
    assert unattributed is not None and total is not None
    assert attributed + unattributed == pytest.approx(total)
    assert attributed > 0 and unattributed > 0


def test_multiple_sessions_on_one_worktree_are_summed() -> None:
    metrics, _ = attribute(
        [usage("sess-1"), usage("sess-2")],
        [
            make_ownership(WT_A, session_id="sess-1"),
            make_ownership(WT_A, session_id="sess-2"),
        ],
    )
    assert find(metrics, "input_tokens", WT_A).value.value == 200.0


def test_providers_do_not_bleed_into_each_other() -> None:
    metrics, _ = attribute(
        [usage("sess-1"), usage("sess-2", provider="codex", model="synthetic-model-1")],
        [
            make_ownership(WT_A, session_id="sess-1"),
            make_ownership(WT_A, session_id="sess-2", provider="codex"),
        ],
    )
    claude = [m for m in metrics if m.provider == "claude" and m.name == "input_tokens"]
    codex = [m for m in metrics if m.provider == "codex" and m.name == "input_tokens"]
    assert len(claude) == 1 and len(codex) == 1
    assert claude[0].value.value == 100.0 and codex[0].value.value == 100.0


# --------------------------------------------------------------- cost


def test_cost_is_estimated_and_carries_the_price_assumption() -> None:
    metrics, _ = attribute([usage()], [make_ownership(WT_A)])
    cost = find(metrics, "cost_usd", WT_A)
    assert cost.value.provenance is Provenance.ESTIMATED
    assert cost.unit == "usd"
    assert cost.value.note is not None
    assert pricing.PRICES_AS_OF in cost.value.note


def test_cost_is_unavailable_when_a_contributing_model_has_no_price() -> None:
    """A partial sum would be an undercount presented as a total."""
    metrics, _ = attribute([usage(model="claude-unpriced-9")], [make_ownership(WT_A)])
    cost = find(metrics, "cost_usd", WT_A)
    assert cost.value.provenance is Provenance.UNAVAILABLE
    assert cost.value.value is None
    assert cost.value.note is not None and "claude-unpriced-9" in cost.value.note


def test_one_unpriced_model_withholds_the_whole_worktree_cost() -> None:
    metrics, _ = attribute(
        [
            SessionUsage(
                provider="claude",
                session_id="sess-1",
                by_model={
                    "claude-sonnet-4-5": TokenCounts(1000, 1000, 0, 0),
                    "claude-unpriced-9": TokenCounts(1000, 1000, 0, 0),
                },
                source="test",
            )
        ],
        [make_ownership(WT_A)],
    )
    assert find(metrics, "cost_usd", WT_A).value.provenance is Provenance.UNAVAILABLE


def test_a_bucket_with_an_unpriceable_record_costs_unavailable_not_zero() -> None:
    """A zero-token record naming no model must not be priced at 0.00.

    Regression: ``_cost_for`` used to skip any model with a zero token count, which
    removed it from the audit before it could be recorded as unpriced. A bucket holding
    exactly one such record then reported an available ``~0.0`` beside genuinely
    UNAVAILABLE rows, which reads as "this cost nothing" rather than "we could not price
    this". A zero is a value.
    """
    stranded = SessionUsage(
        provider="claude",
        session_id="no-model",
        by_model={UNKNOWN_MODEL: TokenCounts(0, 0, 0, 0)},
        source="test",
    )
    metrics, _ = attribute([stranded], [])
    for name in ("cost_usd_unattributed", "cost_usd_total"):
        cost = find(metrics, name)
        assert cost.value.provenance is Provenance.UNAVAILABLE
        assert cost.value.value is None
        assert cost.value.note is not None and "named no model" in cost.value.note


def test_an_unpriceable_bucket_makes_the_total_unavailable_but_spares_priced_parts() -> None:
    """An UNAVAILABLE total over priced parts is correct; a total that drops them is not."""
    stranded = SessionUsage(
        provider="claude",
        session_id="no-model",
        by_model={UNKNOWN_MODEL: TokenCounts(0, 0, 0, 0)},
        source="test",
    )
    metrics, _ = attribute([usage("sess-1"), stranded], [make_ownership(WT_A, session_id="sess-1")])
    assert find(metrics, "cost_usd", WT_A).value.provenance is Provenance.ESTIMATED
    assert find(metrics, "cost_usd_unattributed").value.provenance is Provenance.UNAVAILABLE
    assert find(metrics, "cost_usd_total").value.provenance is Provenance.UNAVAILABLE


def test_a_bucket_with_no_consumption_at_all_costs_zero() -> None:
    """The boundary: nothing consumed is genuinely $0, not an unknown."""
    metrics, _ = attribute([usage("sess-1")], [make_ownership(WT_A, session_id="sess-1")])
    bucket = find(metrics, "cost_usd_unattributed")
    assert bucket.value.provenance is Provenance.ESTIMATED
    assert bucket.value.value == 0.0


def test_a_priced_model_with_zero_tokens_costs_zero() -> None:
    """Removing the zero-token skip must not turn a priced, idle model into an unknown."""
    idle = SessionUsage(
        provider="claude",
        session_id="sess-1",
        by_model={"claude-sonnet-4-5": TokenCounts(0, 0, 0, 0)},
        source="test",
    )
    metrics, _ = attribute([idle], [make_ownership(WT_A, session_id="sess-1")])
    cost = find(metrics, "cost_usd", WT_A)
    assert cost.value.provenance is Provenance.ESTIMATED
    assert cost.value.value == 0.0


def test_price_override_makes_a_previously_unpriced_model_costable() -> None:
    table = dict(pricing.PRICE_TABLE)
    table["claude-unpriced-9"] = pricing.ModelPrice(2.0, 10.0)
    metrics, _ = attribute(
        [usage(model="claude-unpriced-9")], [make_ownership(WT_A)], table, overridden=True
    )
    cost = find(metrics, "cost_usd", WT_A)
    assert cost.value.provenance is Provenance.ESTIMATED
    assert cost.value.note is not None and pricing.PRICE_OVERRIDE_ENV in cost.value.note


# --------------------------------------------------------------- unreported counters


def test_a_counter_the_provider_never_reports_is_unavailable_not_zero() -> None:
    """Codex does not break out cache writes; ``TokenCounts`` would otherwise supply a 0."""
    codex = SessionUsage(
        provider="codex",
        session_id="sess-1",
        by_model={"synthetic-model-1": TokenCounts(300, 120, 0, 700)},
        source="test",
        unavailable_counters=frozenset({"cache_creation_input_tokens"}),
        unavailable_note="Codex does not report cache-write tokens",
    )
    metrics, _ = attribute([codex], [make_ownership(WT_A)])
    for scope, name in (
        (WT_A, "cache_creation_input_tokens"),
        (None, unattributed_name("cache_creation_input_tokens")),
        (None, total_name("cache_creation_input_tokens")),
    ):
        metric = find(metrics, name, scope)
        assert metric.value.provenance is Provenance.UNAVAILABLE
        assert metric.value.value is None
        assert metric.value.note is not None
    # The counters it does report are unaffected.
    assert find(metrics, "input_tokens", WT_A).value.value == 300.0
    # And cost is withheld, because a missing priced counter makes any figure an undercount.
    assert find(metrics, "cost_usd", WT_A).value.provenance is Provenance.UNAVAILABLE


def test_no_metrics_at_all_when_there_is_no_usage() -> None:
    """An empty machine gets an empty answer, not a wall of zeroes."""
    metrics, notes = attribute([], [make_ownership(WT_A)])
    assert metrics == []
    assert notes == []
