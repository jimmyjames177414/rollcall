"""Layer 3 -- usage and quota, thin by design. OWNER: implementation agent 3.

Scope discipline: incumbent usage dashboards have 8,673 and 1,920 stars and cover more
providers than this ever will. The only thing they cannot do is attribute consumption to a
worktree, because they have no worktree model. That attribution is this layer's reason to
exist; everything else here is a courtesy and the README says so.

The shape of the work is therefore: read only what a provider genuinely writes down
(``claude_usage``, ``codex_usage``), join it onto the ownership graph
(``attribution``), and put a dated, overridable price table behind every dollar figure
(``pricing``). No burn rate, no forecast, no quota prediction -- those were cut in the
product thesis and are better served by the tools the README links to.

Read ``docs/usage-provenance.md`` for what each provider exposes, what it does not, and
what was checked to establish that.
"""

from __future__ import annotations

from types import ModuleType

from ..config import Config
from ..model import CollectionNote, Ownership, Session, UsageMetric
from . import attribution, claude_usage, codex_usage, pricing

__all__ = ["collect_usage"]

_PROVIDERS: tuple[tuple[str, ModuleType], ...] = (
    (claude_usage.PROVIDER, claude_usage),
    (codex_usage.PROVIDER, codex_usage),
)
"""The modules, not their ``collect`` functions: binding the function here would freeze it
at import time, which makes the adapter unpatchable and the failure path untestable."""


def collect_usage(
    config: Config, sessions: list[Session], ownerships: list[Ownership]
) -> tuple[list[UsageMetric], list[CollectionNote]]:
    """Read what each provider genuinely exposes and label every value with its provenance.

    A metric a provider does not expose is emitted as UNAVAILABLE, never omitted and never
    defaulted to zero.
    """
    table, overridden, price_error = pricing.load_price_table()

    metrics: list[UsageMetric] = []
    notes: list[CollectionNote] = []
    if price_error:
        notes.append(CollectionNote("limitation", "usage:pricing", price_error))

    wanted = set(config.providers) if config.providers else None
    usages: list[attribution.SessionUsage] = []

    for provider, module in _PROVIDERS:
        if wanted is not None and provider not in wanted:
            continue
        try:
            provider_usages, quota_metrics, provider_notes = module.collect(config, sessions)
        except Exception as exc:  # a broken adapter must not cost the other its output
            notes.append(
                CollectionNote("error", f"usage:{provider}", f"{type(exc).__name__}: {exc}")
            )
            continue
        usages.extend(provider_usages)
        metrics.extend(quota_metrics)
        notes.extend(provider_notes)

    attributed, attribution_notes = attribution.attribute(usages, ownerships, table, overridden)
    metrics.extend(attributed)
    notes.extend(attribution_notes)
    return metrics, notes
