"""Cross-entity search. OWNER: implementation agent 5. Pure function of a Snapshot."""

from __future__ import annotations

import dataclasses
import os

from .model import OwnershipState, Snapshot

__all__ = ["SearchHit", "search"]

# Explainable by construction: four relations, one boost, nothing learned or tuned.
EXACT = 1.0
PREFIX = 0.75
SUBSTRING = 0.5
PARTIAL = 0.35
LIVE_BOOST = 0.2

_KIND_RANK: dict[str, int] = {
    "worktree": 0,
    "session": 1,
    "branch": 2,
    "file": 3,
    "repository": 4,
    "risk": 5,
}


@dataclasses.dataclass(frozen=True)
class SearchHit:
    kind: str
    """session | worktree | repository | branch | file | risk"""
    label: str
    path: str | None
    detail: str
    score: float
    matched_on: str


def _score(query: str, text: str | None) -> float:
    """exact > prefix > substring > some-terms. No stemming, no fuzzy distance: a hit the
    user cannot explain to themselves is worse than a miss."""
    if not text:
        return 0.0
    haystack = text.lower()
    if haystack == query:
        return EXACT
    if haystack.startswith(query):
        return PREFIX
    if query in haystack:
        return SUBSTRING
    terms = query.split()
    if len(terms) > 1:
        matched = sum(1 for term in terms if term in haystack)
        if matched:
            return PARTIAL * (matched / len(terms))
    return 0.0


def _best(query: str, fields: list[tuple[str, str | None]]) -> tuple[float, str, str]:
    """Highest-scoring field, with its name and the text that matched."""
    best = (0.0, "", "")
    for name, text in fields:
        score = _score(query, text)
        if score > best[0]:
            best = (score, name, text or "")
    return best


def search(snapshot: Snapshot, query: str, *, limit: int = 20) -> list[SearchHit]:
    """Search session names, repos, branches, worktree paths, changed files and risks.

    Never reads transcript contents: session *titles* are metadata, session *bodies* are the
    user's private conversation and are out of scope.
    """
    normalised = " ".join(query.lower().split())
    if not normalised:
        return []

    live_worktrees = {
        o.worktree_path
        for o in snapshot.ownerships
        if o.state in (OwnershipState.ACTIVE, OwnershipState.IDLE, OwnershipState.SHARED)
    }
    hits: dict[tuple[str, str, str | None], SearchHit] = {}

    def add(
        kind: str,
        label: str,
        path: str | None,
        detail: str,
        score: float,
        matched_on: str,
        *,
        live: bool = False,
    ) -> None:
        if score <= 0.0:
            return
        if live:
            score += LIVE_BOOST
        key = (kind, label, path)
        existing = hits.get(key)
        if existing is None or score > existing.score:
            hits[key] = SearchHit(kind, label, path, detail, round(score, 4), matched_on)

    for session in snapshot.sessions:
        score, field, _ = _best(
            normalised,
            [
                ("session name", session.name.value),
                ("session id", session.session_id),
                ("provider", session.provider),
                ("model", session.model.value),
                ("session working directory", session.cwd.value),
            ],
        )
        add(
            "session",
            session.name.render() if session.name.is_available else session.session_id,
            session.cwd.value,
            f"{session.provider}/{session.kind.value} {session.state.value} "
            f"pid {session.pid.render()}",
            score,
            field,
            live=session.pid.is_available,
        )

    for repository in snapshot.repositories:
        remotes = [(f"remote {name}", url) for name, url in repository.remotes]
        score, field, _ = _best(
            normalised,
            [("repo name", repository.name), ("repo path", repository.root), *remotes],
        )
        add(
            "repository",
            repository.name,
            repository.root,
            f"default branch {repository.default_branch.render()}",
            score,
            field,
        )

    for worktree in snapshot.worktrees:
        ownership = snapshot.ownership_for(worktree.path)
        state = ownership.state.value if ownership else OwnershipState.UNKNOWN.value
        live = worktree.path in live_worktrees
        basename = os.path.basename(worktree.path.rstrip("/\\"))
        detail = f"{state} {worktree.branch.render()} {_changes(worktree.state.change_count)}"

        score, field, _ = _best(
            normalised,
            [("worktree path", worktree.path), ("worktree name", basename)],
        )
        add("worktree", basename or worktree.path, worktree.path, detail, score, field, live=live)

        branch_score = _score(normalised, worktree.branch.value)
        add(
            "branch",
            worktree.branch.render(),
            worktree.path,
            f"{state} in {basename}",
            branch_score,
            "branch",
            live=live,
        )

        changed = (
            *worktree.state.dirty_files,
            *worktree.state.staged_files,
            *worktree.state.untracked_files,
        )
        for name in dict.fromkeys(changed):
            add(
                "file",
                name,
                worktree.path,
                f"changed in {basename} ({worktree.branch.render()}, {state})",
                _score(normalised, name),
                "changed file",
                live=live,
            )

    for risk in snapshot.risks:
        subjects = [("risk subject", subject) for subject in risk.subjects]
        score, field, _ = _best(
            normalised,
            [("risk title", risk.title), ("risk kind", risk.kind.value), *subjects],
        )
        add(
            "risk",
            risk.title,
            risk.subjects[0] if risk.subjects else None,
            f"{risk.severity.value} {risk.kind.value}",
            score,
            field,
        )

    ordered = sorted(hits.values(), key=lambda h: (-h.score, _KIND_RANK.get(h.kind, 9), h.label))
    return ordered[:limit]


def _changes(count: int) -> str:
    if count == 0:
        return "clean"
    return "1 file" if count == 1 else f"{count} files"
