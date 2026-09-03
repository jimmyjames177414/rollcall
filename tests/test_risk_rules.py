"""One positive and at least one near-miss negative for every rule.

The negatives are the point. A rule that always fires is indistinguishable from a rule that
works, and the specific near-misses tested here -- unreadable git read as dirty, UNKNOWN
ownership read as UNCLAIMED, a same-named file in two unrelated repositories, an estimated
number read as a provider-reported one, quota inferred from a session count -- are the false
positives that would make a developer stop believing the table.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta

from conftest import (
    T0,
    make_ownership,
    make_session,
    make_snapshot,
    make_usage,
    make_working_state,
    make_worktree,
)
from rollcall.model import (
    CollectionNote,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    Risk,
    RiskKind,
    RiskSeverity,
    SessionState,
    WorkingState,
)
from rollcall.provenance import estimated, observed, reported, unavailable
from rollcall.risk import evaluate
from rollcall.risk.rules import abandoned_branch, high_context, quota_pressure, stale_base

REPO = "/home/dev/proj"
WT_A = "/home/dev/proj/.claude/worktrees/alpha"
WT_B = "/home/dev/proj/.claude/worktrees/beta"


# ------------------------------------------------------------------ helpers


def of_kind(risks: list[Risk], kind: RiskKind) -> list[Risk]:
    return [risk for risk in risks if risk.kind is kind]


def live_owner(path: str, *, session_id: str = "sess-1", pid: int = 4000) -> Ownership:
    return make_ownership(
        path,
        state=OwnershipState.ACTIVE,
        session_id=session_id,
        pid=pid,
        owner_alive=True,
    )


def no_owner(path: str) -> Ownership:
    return make_ownership(
        path,
        state=OwnershipState.UNCLAIMED,
        provider=None,
        session_id=None,
        pid=None,
        basis=OwnershipBasis.NONE,
        owner_alive=False,
        confidence=0.0,
    )


def unknown_owner(path: str) -> Ownership:
    return make_ownership(
        path,
        state=OwnershipState.UNKNOWN,
        provider=None,
        session_id=None,
        pid=None,
        basis=OwnershipBasis.NONE,
        owner_alive=None,
        confidence=0.0,
    )


def with_last_commit(state: WorkingState, when: datetime) -> WorkingState:
    """conftest's ``make_working_state`` does not expose ``last_commit_at``; add it without
    hand-building the dataclass so the rest of the object still comes from the builder."""
    return dataclasses.replace(state, last_commit_at=observed(when, "git"))


# ------------------------------------------------------------ SHARED_WORKTREE


def test_shared_worktree_fires_for_two_live_sessions() -> None:
    snapshot = make_snapshot(
        sessions=[
            make_session("sess-1", pid=4000, cwd=WT_A),
            make_session("sess-2", pid=4001, cwd=WT_A),
        ],
        worktrees=[make_worktree(WT_A, repo_root=REPO, branch="feat/alpha", is_primary=False)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.SHARED,
                session_id="sess-1",
                pid=4000,
                owner_alive=True,
                competing=["sess-2"],
            )
        ],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.SHARED_WORKTREE)

    assert len(risks) == 1
    assert risks[0].severity is RiskSeverity.CRITICAL
    assert WT_A in risks[0].subjects
    evidence = "\n".join(risks[0].evidence)
    assert "sess-1" in evidence
    assert "sess-2" in evidence
    assert "pid=4001" in evidence


def test_shared_worktree_names_a_claimant_it_cannot_resolve() -> None:
    """The correlator writes labels, not bare ids, into ``competing``; both must read well."""
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, cwd=WT_A)],
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.SHARED,
                session_id="sess-1",
                pid=4000,
                owner_alive=True,
                competing=["claude session 9f2c (pid 4242)"],
            )
        ],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.SHARED_WORKTREE)

    assert len(risks) == 1
    evidence = "\n".join(risks[0].evidence)
    assert "claimant: claude session 9f2c (pid 4242)" in evidence
    assert "no session record" not in evidence


def test_shared_worktree_silent_for_a_single_live_owner() -> None:
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, cwd=WT_A)],
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.SHARED_WORKTREE) == []


def test_shared_worktree_silent_when_competing_claims_are_stale() -> None:
    """A competing list left behind by a session that has exited is not a live collision."""
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.UNCLAIMED,
                session_id="sess-1",
                pid=4000,
                owner_alive=False,
                competing=["sess-2"],
            )
        ],
    )

    assert of_kind(evaluate(snapshot), RiskKind.SHARED_WORKTREE) == []


# ------------------------------------------------------------ DIRTY_UNCLAIMED


def test_dirty_unclaimed_fires_and_states_the_file_count() -> None:
    state = make_working_state(dirty=["src/a.py", "src/b.py"], untracked=["notes.md"])
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(WT_A, repo_root=REPO, branch="feat/alpha", is_primary=False, state=state)
        ],
        ownerships=[no_owner(WT_A)],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.DIRTY_UNCLAIMED)

    assert len(risks) == 1
    risk = risks[0]
    assert risk.severity is RiskSeverity.HIGH
    assert risk.subjects == (WT_A,)
    assert "3" in risk.explanation
    assert "no live process" in risk.explanation
    evidence = "\n".join(risk.evidence)
    assert "src/a.py" in evidence
    assert "notes.md" in evidence


def test_dirty_unclaimed_silent_when_git_could_not_be_read() -> None:
    """The false positive that would discredit the whole tool.

    ``error`` set means cleanliness is unknown, so a dirty file list left on the object is
    not evidence of uncommitted work. Nothing is raised for it.
    """
    state = make_working_state(dirty=["src/a.py"], error="fatal: not a git repository")
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.DIRTY_UNCLAIMED) == []


def test_dirty_unclaimed_silent_when_ownership_is_unknown() -> None:
    """UNKNOWN is not UNCLAIMED. 'We could not tell' is not 'nobody owns this'."""
    state = make_working_state(dirty=["src/a.py"])
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[unknown_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.DIRTY_UNCLAIMED) == []


def test_dirty_unclaimed_silent_for_a_clean_unclaimed_worktree() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.DIRTY_UNCLAIMED) == []


def test_dirty_unclaimed_silent_when_the_record_says_the_owner_is_alive() -> None:
    state = make_working_state(dirty=["src/a.py"])
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[make_ownership(WT_A, state=OwnershipState.UNCLAIMED, owner_alive=True)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.DIRTY_UNCLAIMED) == []


# ------------------------------------------------------------- FILE_COLLISION


def test_file_collision_compares_repo_relative_paths() -> None:
    """One side reports a relative path and the other an absolute one; they must still meet."""
    snapshot = make_snapshot(
        sessions=[
            make_session("sess-1", pid=4000, cwd=WT_A),
            make_session("sess-2", pid=4001, cwd=WT_B),
        ],
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                branch="feat/alpha",
                is_primary=False,
                state=make_working_state(dirty=["src/app.py", "src/only-a.py"]),
            ),
            make_worktree(
                WT_B,
                repo_root=REPO,
                branch="feat/beta",
                is_primary=False,
                state=make_working_state(dirty=[f"{WT_B}/src/app.py"]),
            ),
        ],
        ownerships=[
            live_owner(WT_A, session_id="sess-1", pid=4000),
            live_owner(WT_B, session_id="sess-2", pid=4001),
        ],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.FILE_COLLISION)

    assert len(risks) == 1
    risk = risks[0]
    assert risk.severity is RiskSeverity.HIGH
    assert risk.subjects == tuple(sorted((WT_A, WT_B)))
    evidence = "\n".join(risk.evidence)
    assert "src/app.py" in evidence
    assert "src/only-a.py" not in evidence
    assert "no merge was simulated" in evidence


def test_file_collision_silent_across_different_repositories() -> None:
    """Two projects both holding a modified README.md is not a collision."""
    other = "/home/dev/other/wt"
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["README.md"]),
            ),
            make_worktree(
                other,
                repo_root="/home/dev/other",
                is_primary=False,
                state=make_working_state(dirty=["README.md"]),
            ),
        ],
        ownerships=[live_owner(WT_A), live_owner(other, session_id="sess-2", pid=4001)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.FILE_COLLISION) == []


def test_file_collision_needs_a_live_owner_on_both_sides() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/app.py"]),
            ),
            make_worktree(
                WT_B,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/app.py"]),
            ),
        ],
        ownerships=[live_owner(WT_A), no_owner(WT_B)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.FILE_COLLISION) == []


def test_file_collision_silent_for_different_files() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/a.py"]),
            ),
            make_worktree(
                WT_B,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/b.py"]),
            ),
        ],
        ownerships=[live_owner(WT_A), live_owner(WT_B, session_id="sess-2", pid=4001)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.FILE_COLLISION) == []


# ----------------------------------------------------------------- STALE_BASE


def test_stale_base_fires_past_the_threshold() -> None:
    behind = stale_base.STALE_BASE_MIN_COMMITS_BEHIND + 5
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                branch="feat/alpha",
                is_primary=False,
                state=make_working_state(behind=behind, ahead=2, base="main"),
            )
        ],
        ownerships=[live_owner(WT_A)],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.STALE_BASE)

    assert len(risks) == 1
    assert risks[0].severity is RiskSeverity.MEDIUM
    assert f"behind={behind}" in "\n".join(risks[0].evidence)


def test_stale_base_silent_one_commit_below_the_threshold() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(behind=stale_base.STALE_BASE_MIN_COMMITS_BEHIND - 1),
            )
        ],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.STALE_BASE) == []


def test_stale_base_silent_without_a_live_owner() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(behind=500),
            )
        ],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.STALE_BASE) == []


def test_stale_base_silent_when_behind_is_unavailable() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(behind=None),
            )
        ],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.STALE_BASE) == []


# ---------------------------------------------------------- PRUNABLE_WORKTREE


def test_prunable_worktree_fires_and_only_advises() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, is_prunable=True)],
        ownerships=[no_owner(WT_A)],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.PRUNABLE_WORKTREE)

    assert len(risks) == 1
    action = risks[0].suggested_action or ""
    assert "git worktree remove" in action
    assert "git worktree prune" in action
    assert "never runs either command" in action


def test_prunable_worktree_fires_when_the_directory_is_missing() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, exists_on_disk=False)],
        ownerships=[no_owner(WT_A)],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.PRUNABLE_WORKTREE)

    assert len(risks) == 1
    assert "exists_on_disk=False" in "\n".join(risks[0].evidence)


def test_prunable_worktree_silent_for_a_worktree_that_is_present() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.PRUNABLE_WORKTREE) == []


# ----------------------------------------------------------- ABANDONED_BRANCH


def test_abandoned_branch_fires_relative_to_the_snapshot_timestamp() -> None:
    old = T0 - timedelta(days=abandoned_branch.ABANDONED_MIN_AGE_DAYS + 16)
    state = with_last_commit(make_working_state(), old)
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(WT_A, repo_root=REPO, branch="feat/alpha", is_primary=False, state=state)
        ],
        ownerships=[no_owner(WT_A)],
    )

    risks = of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH)

    assert len(risks) == 1
    assert risks[0].severity is RiskSeverity.INFO
    assert "30 days" in risks[0].title


def test_abandoned_branch_silent_for_a_recent_commit() -> None:
    recent = T0 - timedelta(days=abandoned_branch.ABANDONED_MIN_AGE_DAYS - 1)
    state = with_last_commit(make_working_state(), recent)
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH) == []


def test_abandoned_branch_silent_for_a_dirty_worktree() -> None:
    old = T0 - timedelta(days=90)
    state = with_last_commit(make_working_state(dirty=["src/a.py"]), old)
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH) == []


def test_abandoned_branch_silent_for_the_primary_checkout() -> None:
    """A repository's own checkout sitting clean and old is its normal resting state."""
    old = T0 - timedelta(days=120)
    state = with_last_commit(make_working_state(), old)
    snapshot = make_snapshot(
        worktrees=[make_worktree(REPO, repo_root=REPO, is_primary=True, state=state)],
        ownerships=[no_owner(REPO)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH) == []


def test_abandoned_branch_silent_when_the_last_commit_is_unknown() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[no_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH) == []


def test_abandoned_branch_silent_when_a_live_session_owns_it() -> None:
    old = T0 - timedelta(days=120)
    state = with_last_commit(make_working_state(), old)
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.ABANDONED_BRANCH) == []


# --------------------------------------------------------------- HIGH_CONTEXT


def test_high_context_fires_only_on_provider_reported_numbers() -> None:
    snapshot = make_snapshot(
        sessions=[
            make_session("sess-1", pid=4000, cwd=WT_A, context_used=190_000, context_limit=200_000)
        ]
    )

    risks = of_kind(evaluate(snapshot), RiskKind.HIGH_CONTEXT)

    assert len(risks) == 1
    assert risks[0].severity is RiskSeverity.MEDIUM
    assert risks[0].subjects == ("sess-1",)
    assert "PROVIDER_REPORTED" in "\n".join(risks[0].evidence)


def test_high_context_emits_nothing_when_the_provider_does_not_expose_context() -> None:
    """No estimate, no warning. A provider that says nothing produces nothing."""
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, cwd=WT_A)],
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[live_owner(WT_A)],
    )

    assert of_kind(evaluate(snapshot), RiskKind.HIGH_CONTEXT) == []


def test_high_context_silent_below_the_threshold() -> None:
    below = int(200_000 * high_context.HIGH_CONTEXT_FRACTION) - 1_000
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, context_used=below, context_limit=200_000)]
    )

    assert of_kind(evaluate(snapshot), RiskKind.HIGH_CONTEXT) == []


def test_high_context_silent_for_a_finished_session() -> None:
    snapshot = make_snapshot(
        sessions=[
            make_session(
                "sess-1",
                pid=4000,
                state=SessionState.COMPLETED,
                context_used=199_000,
                context_limit=200_000,
            )
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.HIGH_CONTEXT) == []


# ------------------------------------------------------------- QUOTA_PRESSURE


def test_quota_pressure_fires_from_a_reported_used_and_limit_pair() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "messages", value=reported(90.0, "claude:usage"), unit="messages", window="5h"
            ),
            make_usage(
                "messages_limit",
                value=reported(100.0, "claude:usage"),
                unit="messages",
                window="5h",
            ),
        ]
    )

    risks = of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE)

    assert len(risks) == 1
    assert risks[0].severity is RiskSeverity.MEDIUM
    assert "90%" in risks[0].title
    assert "messages_limit=100.0" in "\n".join(risks[0].evidence)


def test_quota_pressure_reads_the_percent_metric_the_usage_layer_emits() -> None:
    """The shape that actually exists: rate_limit_used_percent, unit percent, window 5h."""
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "rate_limit_used_percent",
                provider="codex",
                value=reported(93.0, "codex:rollout-jsonl"),
                unit=quota_pressure.PERCENT_UNIT,
                window="weekly",
            )
        ]
    )

    risks = of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE)

    assert len(risks) == 1
    assert "93%" in risks[0].title
    assert "codex" in risks[0].subjects[0]


def test_quota_pressure_accepts_a_directly_reported_fraction() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "quota_used",
                value=reported(0.93, "claude:usage"),
                unit=quota_pressure.FRACTION_UNIT,
                window="weekly",
            )
        ]
    )

    risks = of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE)

    assert len(risks) == 1
    assert "93%" in risks[0].title


def test_quota_pressure_stays_silent_when_the_provider_does_not_expose_a_limit() -> None:
    """Claude emits rate_limit_used_percent as UNAVAILABLE; that must stay a note, not a risk."""
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "rate_limit_used_percent",
                value=unavailable("claude:session-file", "Claude does not expose allowances"),
                unit=quota_pressure.PERCENT_UNIT,
                window="5h",
            )
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


def test_quota_pressure_is_never_derived_from_a_session_count() -> None:
    """A dozen live agents and no usage data means no quota finding. Not one."""
    snapshot = make_snapshot(
        sessions=[make_session(f"sess-{i}", pid=4000 + i) for i in range(12)],
        processes=[],
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


def test_quota_pressure_ignores_estimated_numbers() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "messages",
                value=estimated(95.0, "assumption:price-table", "inferred from a price table"),
                window="5h",
            ),
            make_usage(
                "messages_limit",
                value=estimated(100.0, "assumption:price-table", "inferred from a price table"),
                window="5h",
            ),
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


def test_quota_pressure_ignores_windows_that_are_not_rate_limits() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage("tokens", value=reported(99.0, "claude:usage"), window="session"),
            make_usage("tokens_limit", value=reported(100.0, "claude:usage"), window="session"),
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


def test_quota_pressure_ignores_a_raw_count_with_no_limit() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage(
                "messages",
                value=reported(9_000.0, "claude:usage"),
                unit="messages",
                window="weekly",
            )
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


def test_quota_pressure_silent_below_the_threshold() -> None:
    snapshot = make_snapshot(
        usage=[
            make_usage("messages", value=reported(10.0, "claude:usage"), window="daily"),
            make_usage("messages_limit", value=reported(100.0, "claude:usage"), window="daily"),
        ]
    )

    assert of_kind(evaluate(snapshot), RiskKind.QUOTA_PRESSURE) == []


# ------------------------------------------------------------------ evidence


def test_every_emitted_risk_carries_subjects_and_evidence() -> None:
    """A warning the user cannot audit is worse than no warning."""
    old = T0 - timedelta(days=60)
    snapshot = make_snapshot(
        sessions=[
            make_session("sess-1", pid=4000, cwd=WT_A, context_used=195_000, context_limit=200_000),
            make_session("sess-2", pid=4001, cwd=WT_A),
        ],
        worktrees=[
            make_worktree(
                WT_A,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/app.py"], behind=99),
            ),
            make_worktree(
                WT_B,
                repo_root=REPO,
                is_primary=False,
                is_prunable=True,
                state=with_last_commit(make_working_state(), old),
            ),
        ],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.SHARED,
                session_id="sess-1",
                competing=["sess-2"],
                owner_alive=True,
            ),
            no_owner(WT_B),
        ],
        usage=[
            make_usage("messages", value=reported(95.0, "claude:usage"), window="5h"),
            make_usage("messages_limit", value=reported(100.0, "claude:usage"), window="5h"),
        ],
        notes=[CollectionNote(level="info", scope="test", message="fixture")],
    )

    risks = evaluate(snapshot)

    assert risks
    for risk in risks:
        assert risk.subjects, risk.kind
        assert risk.evidence, risk.kind
        assert all(line.strip() for line in risk.evidence), risk.kind


def test_unavailable_context_never_reaches_a_risk_as_zero() -> None:
    session = make_session("sess-1", pid=4000, context_used=None, context_limit=None)
    assert session.context_used_tokens.value is None
    assert not session.context_used_tokens.is_available
    assert session.context_used_tokens.render() == "-"
    assert unavailable("claude:agents-json").value is None
    assert evaluate(make_snapshot(sessions=[session])) == []
