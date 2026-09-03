"""QUOTA_PRESSURE -- a provider-reported quota window is nearly spent. MEDIUM.

Two hard constraints, both of them about what this rule refuses to do.

**It never derives quota pressure from a session count.** "Four agents are running, that is
probably a lot of quota" is a guess wearing a warning's clothes, and this module never reads
``snapshot.sessions`` or ``snapshot.processes`` at all -- a test asserts that a snapshot with
a dozen live sessions and no usage metrics produces nothing here.

**It only reads PROVIDER_REPORTED numbers over a real rate-limit window.** A metric derived
from a price table, or a per-session token total with no limit beside it, cannot answer "how
much of the window is gone", so it is skipped rather than approximated.

The metric shapes it understands are a contract with the usage layer, stated in
docs/risks.md: a value already expressed against its window (unit ``percent`` or
``fraction``), or a paired ``<name>`` / ``<name>_limit`` in the same provider/account/window/
scope group. The usage layer emits the first shape today, as ``rate_limit_used_percent``.
"""

from __future__ import annotations

from ...model import Risk, RiskKind, RiskSeverity, Snapshot, UsageMetric
from ...provenance import Provenance

KIND = RiskKind.QUOTA_PRESSURE
SEVERITY = RiskSeverity.MEDIUM

QUOTA_PRESSURE_FRACTION = 0.80
"""Fraction of a quota window at which this is worth saying.

Lower than the context threshold on purpose: a context window ends a session, while an
exhausted quota window ends every session at once and the wait is measured in hours, so the
warning has to arrive with enough of the window left to change plans.
"""

QUOTA_WINDOWS = frozenset({"5h", "daily", "weekly", "billing"})
"""Windows that represent a real rate limit.

``session`` and ``lifetime`` are excluded deliberately. A session total against a session
limit is context pressure and HIGH_CONTEXT already covers it; a lifetime total has no window
to be running out of.
"""

LIMIT_SUFFIX = "_limit"
"""How a limit metric names itself relative to the value it bounds."""

PERCENT_UNIT = "percent"
FRACTION_UNIT = "fraction"
PERCENT_SCALE = 100.0
"""A metric whose unit is already relative to its window needs no limit beside it. This is
the shape the usage layer emits: ``rate_limit_used_percent``, unit ``percent``, window ``5h``
or ``weekly``, provider-reported when a running session wrote one and UNAVAILABLE when not."""

_GroupKey = tuple[str, str, str, str]


def evaluate(snapshot: Snapshot) -> list[Risk]:
    groups = _group(snapshot)
    risks: list[Risk] = []
    for key in sorted(groups):
        metrics = groups[key]
        for name in sorted(metrics):
            if name.endswith(LIMIT_SUFFIX):
                continue
            pressure = _pressure(metrics, name)
            if pressure is None:
                continue
            fraction, limit_metric = pressure
            if fraction < QUOTA_PRESSURE_FRACTION:
                continue
            risks.append(_risk(metrics[name], limit_metric, fraction))
    return risks


def _group(snapshot: Snapshot) -> dict[_GroupKey, dict[str, UsageMetric]]:
    """Provider-reported metrics over a rate-limit window, bucketed so a used value and its
    limit can find each other. Sorted input so a duplicate name resolves the same way every
    run regardless of collector order."""
    groups: dict[_GroupKey, dict[str, UsageMetric]] = {}
    ordered = sorted(
        snapshot.usage,
        key=lambda m: (m.provider, m.account or "", m.window, m.scope or "", m.name),
    )
    for metric in ordered:
        if metric.window not in QUOTA_WINDOWS:
            continue
        if metric.value.provenance is not Provenance.PROVIDER_REPORTED:
            continue
        if metric.value.value is None:
            continue
        key: _GroupKey = (
            metric.provider,
            metric.account or "",
            metric.window,
            metric.scope or "",
        )
        groups.setdefault(key, {})[metric.name] = metric
    return groups


def _pressure(
    metrics: dict[str, UsageMetric], name: str
) -> tuple[float, UsageMetric | None] | None:
    """The fraction of the window consumed, or None when it cannot be computed honestly."""
    used_metric = metrics[name]
    used = used_metric.value.value
    if used is None:
        return None

    limit_metric = metrics.get(f"{name}{LIMIT_SUFFIX}")
    if limit_metric is not None:
        limit = limit_metric.value.value
        if limit is None or limit <= 0:
            return None
        return used / limit, limit_metric

    if used_metric.unit == PERCENT_UNIT:
        return used / PERCENT_SCALE, None
    if used_metric.unit == FRACTION_UNIT:
        return used, None

    # A raw count with no limit beside it and no unit relative to the window says nothing
    # about how much of that window is gone. Skipped, not approximated.
    return None


def _risk(used_metric: UsageMetric, limit_metric: UsageMetric | None, fraction: float) -> Risk:
    percent = f"{fraction:.0%}"
    provider = used_metric.provider
    window = used_metric.window
    used = used_metric.value.value

    evidence = [
        f"provider={provider} window={window} account={used_metric.account or '-'} scope={used_metric.scope or 'account-wide'}",
        f"{used_metric.name}={used} {used_metric.unit} "
        f"provenance={used_metric.value.provenance.value} source={used_metric.value.source}",
    ]
    if limit_metric is not None:
        evidence.append(
            f"{limit_metric.name}={limit_metric.value.value} {limit_metric.unit} "
            f"provenance={limit_metric.value.provenance.value} source={limit_metric.value.source}"
        )
    else:
        evidence.append(
            f"{used_metric.name} is reported directly as a {used_metric.unit} of its window"
        )
    evidence.append(f"used/limit = {percent} (threshold {QUOTA_PRESSURE_FRACTION:.0%})")
    if used_metric.resets_at is not None and used_metric.resets_at.is_available:
        evidence.append(f"window resets at {used_metric.resets_at.render()}")
    evidence.append("derived from provider-reported usage only, never from a session count")

    subjects = [f"{provider}:{window}"]
    if used_metric.scope:
        subjects.append(used_metric.scope)

    limit_text = (
        f"{used} of {limit_metric.value.value} {used_metric.unit}"
        if limit_metric is not None
        else f"{percent} of the window"
    )
    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{provider} {window} quota is {percent} used",
        explanation=(
            f"The provider reports {limit_text} consumed in the {window} window ({percent}). "
            "This comes from provider-reported usage; it is not inferred from how many agents "
            "are running."
        ),
        subjects=tuple(subjects),
        evidence=tuple(evidence),
        suggested_action=(
            "Plan the rest of the window around this. For usage tracking proper, "
            "Claude-Code-Usage-Monitor and token-monitor do it far better than rollcall does."
        ),
    )
