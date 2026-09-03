"""Search ranking, and the boundary it must not cross.

Session *titles* are metadata; session *bodies* are the user's private conversation. The
last test in this file proves the search never opens a file at all, which is the only way
to demonstrate a negative like that.
"""

from __future__ import annotations

import builtins
import pathlib
from typing import Any

import pytest

from conftest import (
    make_ownership,
    make_repository,
    make_session,
    make_snapshot,
    make_working_state,
    make_worktree,
)
from rollcall.model import OwnershipState, Risk, RiskKind, RiskSeverity, Snapshot
from rollcall.search import EXACT, LIVE_BOOST, PREFIX, SUBSTRING, SearchHit, search


def snapshot() -> Snapshot:
    dirty = make_working_state(dirty=("src/api/routes.ts", "src/api/search.ts"))
    return make_snapshot(
        sessions=[
            make_session("sess-auth", name="auth-tests", cwd="/repo/wt/auth", model="m-1"),
            make_session("sess-dead", name="old-migration", cwd="/repo/wt/old", pid=None),
        ],
        repositories=[make_repository("/repo", name="web-api")],
        worktrees=[
            make_worktree("/repo", branch="main"),
            make_worktree("/repo/wt/auth", is_primary=False, branch="feat/auth", state=dirty),
            make_worktree("/repo/wt/old", is_primary=False, branch="chore/old-migration"),
        ],
        ownerships=[
            make_ownership("/repo", state=OwnershipState.ACTIVE),
            make_ownership("/repo/wt/auth", state=OwnershipState.ACTIVE, session_id="sess-auth"),
            make_ownership(
                "/repo/wt/old",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                owner_alive=False,
            ),
        ],
        risks=[
            Risk(
                RiskKind.DIRTY_UNCLAIMED,
                RiskSeverity.HIGH,
                "uncommitted work in old-migration",
                "nobody owns it",
                ("/repo/wt/old",),
                ("2 files",),
            ),
        ],
    )


def kinds(hits: list[SearchHit]) -> set[str]:
    return {hit.kind for hit in hits}


def by_kind(hits: list[SearchHit], kind: str) -> list[SearchHit]:
    return [hit for hit in hits if hit.kind == kind]


def test_empty_query_finds_nothing() -> None:
    assert search(snapshot(), "") == []
    assert search(snapshot(), "   ") == []


def test_no_match_is_an_empty_list_not_an_error() -> None:
    assert search(snapshot(), "nothing-here-at-all") == []


def test_exact_beats_prefix_beats_substring() -> None:
    hits = search(snapshot(), "auth")
    scores = {hit.kind: hit.score for hit in hits}
    # "auth" is the whole worktree directory name, the start of "auth-tests", and only a
    # fragment of "feat/auth".
    assert scores["worktree"] > scores["session"] > scores["branch"]
    assert scores["worktree"] == pytest.approx(EXACT + LIVE_BOOST)
    assert scores["session"] == pytest.approx(PREFIX + LIVE_BOOST)
    assert scores["branch"] == pytest.approx(SUBSTRING + LIVE_BOOST)


def test_results_are_sorted_by_score() -> None:
    hits = search(snapshot(), "auth")
    assert [hit.score for hit in hits] == sorted((h.score for h in hits), reverse=True)


def test_live_sessions_are_boosted_over_dead_ones() -> None:
    hits = search(snapshot(), "migration")
    live = search(snapshot(), "auth-tests")
    assert live[0].score > hits[0].score
    dead = next(hit for hit in hits if hit.kind == "session")
    assert dead.score == pytest.approx(SUBSTRING), "a session with no live process gets no boost"


def test_every_hit_says_why_it_matched() -> None:
    for query in ("auth", "web-api", "routes.ts", "main", "uncommitted"):
        for hit in search(snapshot(), query):
            assert hit.matched_on
            assert hit.detail


def test_it_searches_all_six_kinds() -> None:
    found = set()
    for query in ("auth-tests", "web-api", "feat/auth", "routes.ts", "uncommitted work", "/repo"):
        found |= kinds(search(snapshot(), query))
    assert found == {"session", "repository", "branch", "file", "worktree", "risk"}


def test_changed_files_are_findable_with_their_worktree() -> None:
    hits = by_kind(search(snapshot(), "routes.ts"), "file")
    assert len(hits) == 1
    assert hits[0].label == "src/api/routes.ts"
    assert hits[0].path == "/repo/wt/auth"
    assert hits[0].matched_on == "changed file"


def test_branch_hits_carry_the_worktree_path() -> None:
    hit = next(h for h in search(snapshot(), "chore/old-migration") if h.kind == "branch")
    assert hit.label == "chore/old-migration"
    assert hit.path == "/repo/wt/old"
    assert hit.score == pytest.approx(EXACT)


def test_risks_are_searchable_by_title_and_subject() -> None:
    assert by_kind(search(snapshot(), "uncommitted"), "risk")
    subject_hit = next(h for h in search(snapshot(), "/repo/wt/old") if h.kind == "risk")
    assert subject_hit.matched_on == "risk subject"


def test_search_is_case_insensitive() -> None:
    assert search(snapshot(), "AUTH-TESTS")[0].score == pytest.approx(
        search(snapshot(), "auth-tests")[0].score
    )


def test_multi_word_queries_score_below_a_contiguous_match() -> None:
    partial = search(snapshot(), "old migration")
    contiguous = search(snapshot(), "old-migration")
    assert partial, "both words appear in the same branch name"
    assert partial[0].score < contiguous[0].score


def test_limit_is_respected() -> None:
    assert len(search(snapshot(), "repo", limit=2)) == 2
    assert len(search(snapshot(), "repo", limit=0)) == 0


def test_duplicate_hits_collapse_to_the_best_score() -> None:
    hits = search(snapshot(), "/repo/wt/auth")
    keys = [(hit.kind, hit.label, hit.path) for hit in hits]
    assert len(keys) == len(set(keys))


def test_search_never_touches_the_filesystem(monkeypatch: pytest.MonkeyPatch) -> None:
    """Transcripts are out of scope, and the cheapest proof is that no file is opened."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("search must not read files")

    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(pathlib.Path, "open", refuse)
    monkeypatch.setattr(pathlib.Path, "read_text", refuse)
    monkeypatch.setattr(pathlib.Path, "read_bytes", refuse)
    assert search(snapshot(), "auth")
