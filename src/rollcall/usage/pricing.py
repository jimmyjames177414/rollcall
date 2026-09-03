"""A static, dated price table. The only source of ESTIMATED dollar figures.

**This table is a snapshot taken on 2026-09-03 and it will drift.** Vendors change list
prices, introduce tiers, and ship models faster than a pinned table can follow. Nothing
here is fetched at runtime -- rollcall makes no network request -- so a price that changed
yesterday is still the price this module reports. That is why every dollar value derived
from it is labelled ``ESTIMATED`` and carries a note naming the assumption and its date.

**Overriding it.** Point ``ROLLCALL_PRICES`` at a JSON file::

    { "claude-sonnet-9": { "input_per_mtok": 3.0, "output_per_mtok": 15.0 } }

Entries merge over the built-in table: a matching key replaces the built-in price, a new
key adds one. ``cache_write_multiplier`` and ``cache_read_multiplier`` are optional and
default to the values below.

**Deliberate omissions.** A model absent from this table produces no cost figure at all --
the metric comes back ``UNAVAILABLE``, which is a correct answer. Guessing a price to avoid
an empty cell would put a fabricated number next to provider-reported token counts, and the
whole provenance model exists to prevent exactly that. Models are listed here only where
the public list price is not in doubt; several current model ids are knowingly absent.

**Known limitations, stated rather than papered over:**

- Long-context tiers are not modelled. Anthropic prices requests above a context threshold
  higher than the standard rate; this table applies the standard rate to every token.
- Only the 5-minute cache-write multiplier is modelled. Longer cache TTLs cost more.
- Batch, priority-tier and enterprise-negotiated pricing are not modelled.
- Subscription plans (Claude Pro/Max, ChatGPT Plus) are not per-token billed at all. On a
  subscription, a dollar figure derived from list prices answers "what would this have cost
  on the API", which is a different question from "what did this cost you".
- No OpenAI/Codex prices are listed, so Codex cost is always ``UNAVAILABLE``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from pathlib import Path

PRICES_AS_OF = "2026-09-03"
"""The date the built-in table was written. Quoted in every estimate's note."""

PRICE_OVERRIDE_ENV = "ROLLCALL_PRICES"

DEFAULT_CACHE_WRITE_MULTIPLIER = 1.25
"""Anthropic prices a 5-minute cache write at 1.25x the model's input rate."""

DEFAULT_CACHE_READ_MULTIPLIER = 0.1
"""Anthropic prices a cache read at 0.1x the model's input rate."""


@dataclasses.dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens, plus the cache multipliers applied to the input rate."""

    input_per_mtok: float
    output_per_mtok: float
    cache_write_multiplier: float = DEFAULT_CACHE_WRITE_MULTIPLIER
    cache_read_multiplier: float = DEFAULT_CACHE_READ_MULTIPLIER


# Public Anthropic list prices, USD per million tokens, as of PRICES_AS_OF. Keyed by the
# model id with its release-date suffix stripped; see _matches for how ids are resolved.
#
# Models whose price is not certain are deliberately absent. Adding one to fill a gap in
# the output would be the single worst change anyone could make to this file.
PRICE_TABLE: dict[str, ModelPrice] = {
    "claude-opus-4-1": ModelPrice(15.0, 75.0),
    "claude-opus-4": ModelPrice(15.0, 75.0),
    "claude-sonnet-4-5": ModelPrice(3.0, 15.0),
    "claude-sonnet-4": ModelPrice(3.0, 15.0),
    "claude-haiku-4-5": ModelPrice(1.0, 5.0),
    "claude-3-7-sonnet": ModelPrice(3.0, 15.0),
    "claude-3-5-sonnet": ModelPrice(3.0, 15.0),
    "claude-3-5-haiku": ModelPrice(0.8, 4.0),
    "claude-3-opus": ModelPrice(15.0, 75.0),
    "claude-3-haiku": ModelPrice(0.25, 1.25),
}

# What may follow a table key in a real model id: a release date, "latest", or a Bedrock
# version tag. A bare version digit must NOT match -- "claude-opus-4-8" is a different
# model from "claude-opus-4", and prefix-matching it onto the wrong row would mis-price it
# silently, which is worse than reporting nothing.
_SUFFIX_RE = re.compile(r"^(?:latest|\d{8}|v\d+)(?:[-.:@].*)?$")

# Bedrock and Vertex prefix the model id with a region and/or a vendor namespace.
_VENDOR_PREFIX_RE = re.compile(r"^(?:[a-z]{2}(?:-[a-z]+)*\.)?(?:anthropic\.)")


def normalise_model(model: str) -> str:
    """Strip provider routing prefixes so ``us.anthropic.claude-x`` resolves like ``claude-x``."""
    return _VENDOR_PREFIX_RE.sub("", model.strip().lower())


def _matches(key: str, model: str) -> bool:
    if model == key:
        return True
    if not model.startswith(key + "-"):
        return False
    return bool(_SUFFIX_RE.match(model[len(key) + 1 :]))


def lookup(model: str, table: dict[str, ModelPrice] | None = None) -> ModelPrice | None:
    """Resolve a model id to a price, or ``None`` when the table does not cover it.

    Longest key wins, so ``claude-sonnet-4-5-20250929`` resolves to ``claude-sonnet-4-5``
    rather than ``claude-sonnet-4``.
    """
    prices = PRICE_TABLE if table is None else table
    normalised = normalise_model(model)
    best: tuple[int, ModelPrice] | None = None
    for key, price in prices.items():
        if _matches(key, normalised) and (best is None or len(key) > best[0]):
            best = (len(key), price)
    return None if best is None else best[1]


def estimate_cost_usd(
    model: str,
    counts: dict[str, int],
    table: dict[str, ModelPrice] | None = None,
) -> float | None:
    """Dollars for one model's token counts, or ``None`` if the model is not priced.

    ``counts`` uses the provider's own counter names: ``input_tokens``, ``output_tokens``,
    ``cache_creation_input_tokens``, ``cache_read_input_tokens``. Absent keys count as zero
    tokens, which is a statement about the tokens, not about the price.
    """
    price = lookup(model, table)
    if price is None:
        return None
    per_token_in = price.input_per_mtok / 1_000_000.0
    per_token_out = price.output_per_mtok / 1_000_000.0
    return (
        counts.get("input_tokens", 0) * per_token_in
        + counts.get("output_tokens", 0) * per_token_out
        + counts.get("cache_creation_input_tokens", 0) * per_token_in * price.cache_write_multiplier
        + counts.get("cache_read_input_tokens", 0) * per_token_in * price.cache_read_multiplier
    )


def price_note(models: list[str], overridden: bool = False) -> str:
    """The note that must accompany every ESTIMATED dollar value."""
    source = (
        f"{PRICE_OVERRIDE_ENV} override table"
        if overridden
        else f"rollcall static list-price table as of {PRICES_AS_OF}"
    )
    named = ", ".join(sorted(set(models))) or "unknown model"
    return (
        f"estimated from {source} for {named}; list prices drift and subscription plans are "
        f"not per-token billed, so this is 'what this would cost on the API', not a bill"
    )


def load_price_table() -> tuple[dict[str, ModelPrice], bool, str | None]:
    """Return ``(table, overridden, error)``.

    An unreadable or malformed override is never fatal: the built-in table is returned and
    the error string is handed back so the caller can raise it as a ``CollectionNote``
    rather than swallowing it.
    """
    raw_path = os.environ.get(PRICE_OVERRIDE_ENV)
    if not raw_path:
        return dict(PRICE_TABLE), False, None
    path = Path(raw_path)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return dict(PRICE_TABLE), False, f"{PRICE_OVERRIDE_ENV}={raw_path} unreadable: {exc}"
    if not isinstance(parsed, dict):
        return dict(PRICE_TABLE), False, f"{PRICE_OVERRIDE_ENV}={raw_path} is not a JSON object"

    table = dict(PRICE_TABLE)
    bad: list[str] = []
    for key, value in parsed.items():
        if not isinstance(value, dict) or not isinstance(key, str):
            bad.append(str(key))
            continue
        try:
            table[normalise_model(key)] = ModelPrice(
                input_per_mtok=float(value["input_per_mtok"]),
                output_per_mtok=float(value["output_per_mtok"]),
                cache_write_multiplier=float(
                    value.get("cache_write_multiplier", DEFAULT_CACHE_WRITE_MULTIPLIER)
                ),
                cache_read_multiplier=float(
                    value.get("cache_read_multiplier", DEFAULT_CACHE_READ_MULTIPLIER)
                ),
            )
        except (KeyError, TypeError, ValueError):
            bad.append(key)
    error = (
        f"{PRICE_OVERRIDE_ENV}={raw_path} skipped {len(bad)} malformed entr"
        f"{'y' if len(bad) == 1 else 'ies'}: {', '.join(sorted(bad))}"
        if bad
        else None
    )
    return table, True, error
