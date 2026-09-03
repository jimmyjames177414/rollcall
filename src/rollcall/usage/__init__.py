"""Layer 3 -- usage and quota, thin by design. OWNER: implementation agent 3.

Scope discipline: incumbent usage dashboards have 8,673 and 1,920 stars and cover more
providers than this ever will. The only thing they cannot do is attribute consumption to a
worktree, because they have no worktree model. That attribution is this layer's reason to
exist; everything else here is a courtesy and the README says so.
"""

from __future__ import annotations

from ..config import Config
from ..model import CollectionNote, Ownership, Session, UsageMetric

__all__ = ["collect_usage"]


def collect_usage(
    config: Config, sessions: list[Session], ownerships: list[Ownership]
) -> tuple[list[UsageMetric], list[CollectionNote]]:
    """Read what each provider genuinely exposes and label every value with its provenance.

    A metric a provider does not expose is emitted as UNAVAILABLE, never omitted and never
    defaulted to zero.
    """
    raise NotImplementedError
