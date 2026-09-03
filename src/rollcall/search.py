"""Cross-entity search. OWNER: implementation agent 5. Pure function of a Snapshot."""

from __future__ import annotations

import dataclasses

from .model import Snapshot

__all__ = ["SearchHit", "search"]


@dataclasses.dataclass(frozen=True)
class SearchHit:
    kind: str
    """session | worktree | repository | branch | file | risk"""
    label: str
    path: str | None
    detail: str
    score: float
    matched_on: str


def search(snapshot: Snapshot, query: str, *, limit: int = 20) -> list[SearchHit]:
    """Search session names, repos, branches, worktree paths, changed files and risks.

    Never reads transcript contents: session *titles* are metadata, session *bodies* are the
    user's private conversation and are out of scope.
    """
    raise NotImplementedError
