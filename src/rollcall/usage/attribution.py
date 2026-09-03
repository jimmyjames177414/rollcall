"""Attribution: consumption joined to the worktree that produced it.

This is the only part of the usage layer that justifies its existence. Incumbent usage
dashboards read the same transcript files far more thoroughly than rollcall ever will, and
the README names them. What they cannot do is say *which worktree* the tokens went to,
because they have no worktree model. rollcall has one, so the join is free.

Three rules govern everything below.

**A total that does not reconcile is a lie by omission.** Usage that cannot be tied to a
worktree is emitted as an explicit unattributed bucket. It is never dropped, and it is
never spread proportionally across worktrees to make the columns add up -- a proportional
spread invents an attribution the evidence does not support and is indistinguishable in the
output from a real one. ``attributed + unattributed == total`` is asserted by a test.

**The strength of an attribution is the strength of the ownership claim behind it.** The
ownership layer already did the process-table/git/session join and recorded *how* it
reached each claim. Attribution inherits that basis rather than re-deriving it: through
``PROVIDER_REPORTED_CWD`` or ``PROCESS_CWD`` the result is ``DERIVED``; through
``PROCESS_CWD_ANCESTOR`` or ``PATH_CONVENTION`` it is ``ESTIMATED`` with a note naming the
basis, because an agent whose cwd merely sits above a worktree may never have touched it.

**Dollars are always ESTIMATED.** Token counts come from the provider. Prices come from a
static table that drifts. Those are not the same kind of number and the output never
implies they are.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterable, Mapping

from ..model import BASIS_CONFIDENCE, CollectionNote, Ownership, OwnershipBasis, UsageMetric
from ..provenance import Provenance, derived, estimated, unavailable
from . import pricing

__all__ = [
    "COUNTER_NAMES",
    "UNKNOWN_MODEL",
    "SessionUsage",
    "TokenCounts",
    "attribute",
    "total_name",
    "unattributed_name",
]

COUNTER_NAMES: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "total_tokens",
)
"""The counters emitted per worktree. Provider counter names are kept verbatim: renaming
them to something tidier would make it harder to check a number against the source file."""

COST_NAME = "cost_usd"

UNKNOWN_MODEL = "unknown"
"""Stand-in used by a provider reader when a record carries usage but names no model.

It is a real key in ``by_model`` rather than a dropped record, because the tokens were
genuinely consumed. It resolves to no price, which makes any bucket containing it
unpriceable -- that is the intended behaviour, not a gap."""

_UNATTRIBUTED_SUFFIX = "_unattributed"
_TOTAL_SUFFIX = "_total"


def unattributed_name(counter: str) -> str:
    """The name of the bucket holding consumption no worktree could be found for."""
    return counter + _UNATTRIBUTED_SUFFIX


def total_name(counter: str) -> str:
    """The name of the reconciling total: attributed + unattributed."""
    return counter + _TOTAL_SUFFIX


# How an ownership basis translates into the provenance of a metric attributed through it.
# The confidence numbers live in model.BASIS_CONFIDENCE and are quoted in the note so a
# reader can see the strength without looking the basis up.
_BASIS_PROVENANCE: dict[OwnershipBasis, Provenance] = {
    OwnershipBasis.PROVIDER_REPORTED_CWD: Provenance.DERIVED,
    OwnershipBasis.PROCESS_CWD: Provenance.DERIVED,
    OwnershipBasis.PROCESS_CWD_ANCESTOR: Provenance.ESTIMATED,
    OwnershipBasis.PATH_CONVENTION: Provenance.ESTIMATED,
    OwnershipBasis.NONE: Provenance.ESTIMATED,
}


@dataclasses.dataclass(frozen=True)
class TokenCounts:
    """Token counters for one model. ``total_tokens`` is derived, never read from a file."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
        )

    def __add__(self, other: TokenCounts) -> TokenCounts:
        return TokenCounts(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + other.cache_creation_input_tokens
            ),
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclasses.dataclass(frozen=True)
class SessionUsage:
    """What one provider session consumed, split by model.

    ``recorded_cwd`` is the working directory the *provider* wrote into its own session
    file. It is the fallback attribution path when the ownership layer produced no claim
    for the session -- a session that has since exited still recorded where it ran.

    ``unavailable_counters`` names counters this provider does not report at all. They are
    emitted as ``UNAVAILABLE``, never as zero: ``TokenCounts`` has an ``int`` for every
    field, so a provider that does not break out cache writes would otherwise contribute a
    fabricated ``0`` indistinguishable from a real one.
    """

    provider: str
    session_id: str
    by_model: Mapping[str, TokenCounts]
    source: str
    recorded_cwd: str | None = None
    unavailable_counters: frozenset[str] = frozenset()
    unavailable_note: str = ""

    @property
    def totals(self) -> TokenCounts:
        out = TokenCounts()
        for counts in self.by_model.values():
            out = out + counts
        return out


# --------------------------------------------------------------------------- path helpers


def _norm(path: str) -> str:
    """Comparable form. ``normcase`` matters on Windows, where paths are case-insensitive."""
    return os.path.normcase(os.path.normpath(path))


def _is_within(child: str, parent: str) -> bool:
    """True when ``child`` is ``parent`` or sits underneath it.

    Only ever consulted downwards. A cwd *above* a worktree says nothing about whether the
    session touched it, which is exactly why ``PROCESS_CWD_ANCESTOR`` is a weak basis.
    """
    c, p = _norm(child), _norm(parent)
    if c == p:
        return True
    return c.startswith(p.rstrip(os.sep) + os.sep)


# --------------------------------------------------------------------------- the join


@dataclasses.dataclass(frozen=True)
class _Attribution:
    worktree_path: str
    provenance: Provenance
    note: str


def _by_session_id(usage: SessionUsage, ownerships: Iterable[Ownership]) -> _Attribution | None:
    for own in ownerships:
        if own.session_id is None or own.session_id != usage.session_id:
            continue
        if own.basis is OwnershipBasis.NONE:
            continue
        provenance = _BASIS_PROVENANCE.get(own.basis, Provenance.ESTIMATED)
        confidence = BASIS_CONFIDENCE.get(own.basis, 0.0)
        return _Attribution(
            worktree_path=own.worktree_path,
            provenance=provenance,
            note=(
                f"attributed to {own.worktree_path} through the ownership claim for session "
                f"{usage.session_id}, basis {own.basis.value} (confidence {confidence})"
            ),
        )
    return None


def _by_recorded_cwd(usage: SessionUsage, ownerships: Iterable[Ownership]) -> _Attribution | None:
    """Fall back to the working directory the provider recorded for the session.

    Longest match wins, so a session inside ``/repo/.claude/worktrees/x`` lands on that
    worktree rather than on the ``/repo`` that contains it on disk. The containment test
    has no free parameters, so a match is ``DERIVED``; but the cwd is a historical record
    and the worktree may have been reused since, which the note says.
    """
    if not usage.recorded_cwd:
        return None
    best: tuple[int, str] | None = None
    for own in ownerships:
        if not own.worktree_path or not _is_within(usage.recorded_cwd, own.worktree_path):
            continue
        length = len(_norm(own.worktree_path))
        if best is None or length > best[0]:
            best = (length, own.worktree_path)
    if best is None:
        return None
    return _Attribution(
        worktree_path=best[1],
        provenance=Provenance.DERIVED,
        note=(
            f"attributed to {best[1]} because the provider recorded the session's working "
            f"directory as {usage.recorded_cwd}, which is inside it"
        ),
    )


def _resolve(usage: SessionUsage, ownerships: list[Ownership]) -> _Attribution | None:
    """Ownership claim first, recorded cwd second.

    The ownership layer saw the process table; this module did not. Preferring its answer
    keeps one ownership model in the codebase instead of two that can disagree.
    """
    return _by_session_id(usage, ownerships) or _by_recorded_cwd(usage, ownerships)


# --------------------------------------------------------------------------- emission


def _metric(
    provider: str,
    name: str,
    value: float,
    unit: str,
    scope: str | None,
    provenance: Provenance,
    source: str,
    note: str,
) -> UsageMetric:
    if provenance is Provenance.ESTIMATED:
        observed = estimated(value, source, note)
    else:
        observed = derived(value, source, note)
    return UsageMetric(
        provider=provider,
        name=name,
        value=observed,
        unit=unit,
        window="session",
        scope=scope,
    )


def _unavailable_metric(
    provider: str, name: str, unit: str, scope: str | None, source: str, note: str
) -> UsageMetric:
    return UsageMetric(
        provider=provider,
        name=name,
        value=unavailable(source, note),
        unit=unit,
        window="session",
        scope=scope,
    )


def _cost_for(
    by_model: Mapping[str, TokenCounts],
    table: dict[str, pricing.ModelPrice],
) -> tuple[float | None, list[str], list[str]]:
    """Return ``(dollars, priced_models, unpriced_models)``.

    ``dollars`` is ``None`` when any contributing model is unpriced. A partial sum would be
    an undercount presented as a total, which is the failure this whole module is built to
    avoid.
    """
    total = 0.0
    priced: list[str] = []
    unpriced: list[str] = []
    for model, counts in by_model.items():
        # Every model present is resolved, including ones with a zero token count. Skipping
        # those was a real bug: a bucket holding a single unpriceable record reported an
        # available ~0.00 instead of UNAVAILABLE, because the model was dropped from the
        # audit before it could be recorded as unpriced. A zero *is* a value, and "this
        # bucket cost nothing" is a different claim from "we could not price this bucket".
        dollars = pricing.estimate_cost_usd(model, counts.as_dict(), table)
        if dollars is None:
            unpriced.append(model)
        else:
            priced.append(model)
            total += dollars
    if unpriced:
        return None, priced, unpriced
    return total, priced, unpriced


def _emit_cost(
    provider: str,
    name: str,
    scope: str | None,
    by_model: Mapping[str, TokenCounts],
    table: dict[str, pricing.ModelPrice],
    overridden: bool,
    attribution_note: str,
) -> UsageMetric:
    dollars, priced, unpriced = _cost_for(by_model, table)
    if dollars is None:
        named = sorted(set(unpriced) - {UNKNOWN_MODEL})
        reasons: list[str] = []
        if named:
            reasons.append(f"no list price on file for {', '.join(named)}")
        if UNKNOWN_MODEL in unpriced:
            reasons.append(
                "at least one record carried usage but named no model, so it cannot be priced"
            )
        return _unavailable_metric(
            provider,
            name,
            "usd",
            scope,
            pricing.PRICE_OVERRIDE_ENV if overridden else "assumption:price-table",
            (
                f"{'; '.join(reasons)}. A partial cost would understate the total, so none is "
                f"reported. Add a price via {pricing.PRICE_OVERRIDE_ENV}."
            ),
        )
    return UsageMetric(
        provider=provider,
        name=name,
        value=estimated(
            round(dollars, 6),
            "assumption:price-table",
            f"{pricing.price_note(priced, overridden)}. {attribution_note}",
        ),
        unit="usd",
        window="session",
        scope=scope,
    )


def attribute(
    usages: Iterable[SessionUsage],
    ownerships: Iterable[Ownership],
    table: dict[str, pricing.ModelPrice] | None = None,
    overridden: bool = False,
) -> tuple[list[UsageMetric], list[CollectionNote]]:
    """Join session consumption onto worktrees and emit reconciling metrics.

    For every provider present in ``usages`` this emits, for each counter in
    ``COUNTER_NAMES``: one metric per worktree that consumption could be tied to, one
    ``*_unattributed`` bucket, and one ``*_total``. The three always reconcile.
    """
    prices = pricing.PRICE_TABLE if table is None else table
    own_list = list(ownerships)
    notes: list[CollectionNote] = []

    # provider -> worktree path -> model -> counts
    attributed: dict[str, dict[str, dict[str, TokenCounts]]] = {}
    # provider -> worktree path -> (provenance, note)
    basis: dict[str, dict[str, tuple[Provenance, str]]] = {}
    unattributed: dict[str, dict[str, TokenCounts]] = {}
    unattributed_sessions: dict[str, list[str]] = {}
    # Counters the provider does not report, unioned across its sessions. A counter one
    # session cannot supply cannot be summed with counters another session can.
    unreported: dict[str, set[str]] = {}
    unreported_notes: dict[str, str] = {}

    for usage in usages:
        provider = usage.provider
        attributed.setdefault(provider, {})
        basis.setdefault(provider, {})
        unattributed.setdefault(provider, {})
        unattributed_sessions.setdefault(provider, [])
        unreported.setdefault(provider, set()).update(usage.unavailable_counters)
        if usage.unavailable_note:
            unreported_notes[provider] = usage.unavailable_note

        resolved = _resolve(usage, own_list)
        if resolved is None:
            bucket = unattributed[provider]
            for model, counts in usage.by_model.items():
                bucket[model] = bucket.get(model, TokenCounts()) + counts
            unattributed_sessions[provider].append(usage.session_id)
            continue

        path_bucket = attributed[provider].setdefault(resolved.worktree_path, {})
        for model, counts in usage.by_model.items():
            path_bucket[model] = path_bucket.get(model, TokenCounts()) + counts

        # A worktree fed by several sessions takes the weakest basis among them: the
        # combined figure is only as trustworthy as its shakiest contributor.
        previous = basis[provider].get(resolved.worktree_path)
        if previous is None or (
            previous[0] is Provenance.DERIVED and resolved.provenance is Provenance.ESTIMATED
        ):
            basis[provider][resolved.worktree_path] = (resolved.provenance, resolved.note)

    metrics: list[UsageMetric] = []
    for provider in sorted(attributed):
        metrics.extend(
            _emit_provider(
                provider,
                attributed[provider],
                basis[provider],
                unattributed[provider],
                prices,
                overridden,
                unreported[provider],
                unreported_notes.get(provider, ""),
            )
        )
        stranded = unattributed_sessions[provider]
        if stranded:
            notes.append(
                CollectionNote(
                    "limitation",
                    f"usage:{provider}",
                    (
                        f"{len(stranded)} session(s) consumed tokens that could not be tied to a "
                        f"worktree; reported in the *{_UNATTRIBUTED_SUFFIX} bucket rather than "
                        f"spread across worktrees"
                    ),
                )
            )
    return metrics, notes


def _emit_counters(
    provider: str,
    prefix: str,
    scope: str | None,
    counts: TokenCounts,
    provenance: Provenance,
    note: str,
    unreported: set[str],
    unreported_note: str,
) -> list[UsageMetric]:
    """One metric per counter, with ``prefix`` applied to the name (``""`` for attributed)."""
    source = "usage:attribution"
    out: list[UsageMetric] = []
    for name, value in counts.as_dict().items():
        emitted = name + prefix
        if name in unreported:
            out.append(
                _unavailable_metric(
                    provider,
                    emitted,
                    "tokens",
                    scope,
                    source,
                    unreported_note or f"{provider} does not report {name}",
                )
            )
        else:
            out.append(
                _metric(provider, emitted, float(value), "tokens", scope, provenance, source, note)
            )
    return out


def _emit_provider(
    provider: str,
    attributed: dict[str, dict[str, TokenCounts]],
    basis: dict[str, tuple[Provenance, str]],
    unattributed: dict[str, TokenCounts],
    prices: dict[str, pricing.ModelPrice],
    overridden: bool,
    unreported: set[str],
    unreported_note: str,
) -> list[UsageMetric]:
    metrics: list[UsageMetric] = []
    totals_by_model: dict[str, TokenCounts] = {}

    # A missing counter that carries a price makes any dollar figure an undercount, so cost
    # is withheld entirely rather than reported low.
    priced_counters = set(COUNTER_NAMES) - {"total_tokens"}
    cost_blocked = sorted(unreported & priced_counters)

    def cost(name: str, scope: str | None, by_model: Mapping[str, TokenCounts], note: str) -> None:
        if cost_blocked:
            metrics.append(
                _unavailable_metric(
                    provider,
                    name,
                    "usd",
                    scope,
                    "usage:attribution",
                    (
                        f"{provider} does not report {', '.join(cost_blocked)}, so any dollar "
                        f"figure would understate the true cost"
                    ),
                )
            )
        else:
            metrics.append(_emit_cost(provider, name, scope, by_model, prices, overridden, note))

    for path in sorted(attributed):
        by_model = attributed[path]
        provenance, note = basis[path]
        counts = TokenCounts()
        for model, model_counts in by_model.items():
            counts = counts + model_counts
            totals_by_model[model] = totals_by_model.get(model, TokenCounts()) + model_counts
        metrics.extend(
            _emit_counters(
                provider, "", path, counts, provenance, note, unreported, unreported_note
            )
        )
        cost(COST_NAME, path, by_model, note)

    unattributed_counts = TokenCounts()
    for model, model_counts in unattributed.items():
        unattributed_counts = unattributed_counts + model_counts
        totals_by_model[model] = totals_by_model.get(model, TokenCounts()) + model_counts

    unattributed_note = (
        "consumption from sessions with no ownership claim and no recorded working directory "
        "inside a known worktree; held here rather than distributed, so the columns above are "
        "attributions and not shares"
    )
    metrics.extend(
        _emit_counters(
            provider,
            _UNATTRIBUTED_SUFFIX,
            None,
            unattributed_counts,
            Provenance.DERIVED,
            unattributed_note,
            unreported,
            unreported_note,
        )
    )
    cost(unattributed_name(COST_NAME), None, unattributed, unattributed_note)

    total_counts = TokenCounts()
    for model_counts in totals_by_model.values():
        total_counts = total_counts + model_counts
    total_note = (
        "sum over every session rollcall could read; sessions named in the collection notes "
        "as unreadable are not included in this figure"
    )
    metrics.extend(
        _emit_counters(
            provider,
            _TOTAL_SUFFIX,
            None,
            total_counts,
            Provenance.DERIVED,
            total_note,
            unreported,
            unreported_note,
        )
    )
    cost(total_name(COST_NAME), None, totals_by_model, total_note)
    return metrics
