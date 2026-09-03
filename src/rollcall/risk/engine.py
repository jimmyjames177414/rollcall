"""Rule registry execution and deterministic ordering.

``evaluate`` is a pure function of a Snapshot. Same snapshot in, same risks out, in the same
order -- no clock, no filesystem, no network, no subprocess. Anything time-relative is
measured against ``Snapshot.created_at``, so a snapshot read back from disk months later
reports what was true when it was taken.

Ordering is by severity and then by content, never by the order the collectors happened to
produce worktrees or sessions in. A warning list that reshuffles between two runs of the same
machine reads as noise, and the user stops trusting the ordering at all.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..model import Risk, Snapshot
from .rules import ALL_RULES

__all__ = ["evaluate", "order", "sort_key"]


def evaluate(snapshot: Snapshot) -> list[Risk]:
    """Run every rule and return the findings, most severe first.

    Rules are not wrapped in try/except here on purpose. A rule raising on a well-formed
    snapshot is a bug in this package, and swallowing it would hide the bug behind an empty
    risk list -- which looks exactly like a clean machine. The caller
    (``snapshot.collect``) is the layer that degrades a failure into a CollectionNote.
    """
    found: list[Risk] = []
    for rule in ALL_RULES:
        found.extend(rule(snapshot))
    return order(found)


def sort_key(risk: Risk) -> tuple[int, str, str, str, str]:
    """Severity first, then pure content. No identity, no input position, no timestamps."""
    return (
        risk.severity.rank,
        risk.kind.value,
        risk.id,
        risk.title,
        risk.explanation,
    )


def order(risks: Iterable[Risk]) -> list[Risk]:
    """Sort deterministically and drop exact duplicates.

    Risks are frozen dataclasses of hashable fields, so ``dict.fromkeys`` after the sort
    removes an identical finding produced twice without disturbing the order of the rest.
    """
    return list(dict.fromkeys(sorted(risks, key=sort_key)))
