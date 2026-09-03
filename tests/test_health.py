"""Categorical health, and the one thing it must never do: report unknown as fine.

A numeric score out of a hundred was cut in the product thesis because the inputs do not
support that precision. These tests hold that line and the more important one behind it: a
worktree whose git state could not be read comes back UNKNOWN, not OK. Silently rendering an
unreadable worktree as healthy is the failure that would cost a developer real work, because
it is the row they would scroll past.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_type_hints

import rollcall.risk
from conftest import (
    make_ownership,
    make_session,
    make_snapshot,
    make_working_state,
    make_worktree,
)
from rollcall.model import (
    CollectionNote,
    Health,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    Risk,
    RiskKind,
    RiskSeverity,
)
from rollcall.risk import health_for_worktree, overall_health

HEALTH_SOURCE = Path(rollcall.risk.__file__).parent / "health.py"

REPO = "/home/dev/proj"
WT_A = "/home/dev/proj/.claude/worktrees/alpha"
WT_B = "/home/dev/proj/.claude/worktrees/beta"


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


# ------------------------------------------------------- health_for_worktree


def test_a_worktree_that_is_not_in_the_snapshot_is_unknown() -> None:
    assert health_for_worktree(make_snapshot(), WT_A) is Health.UNKNOWN


def test_a_clean_owned_worktree_is_ok() -> None:
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, cwd=WT_A)],
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[make_ownership(WT_A, state=OwnershipState.ACTIVE)],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.OK


def test_an_unreadable_worktree_is_unknown_not_ok() -> None:
    """The failure mode that matters: git could not be read, so nothing is known."""
    state = make_working_state(error="fatal: could not read index")
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.UNKNOWN


def test_unknown_ownership_is_unknown_not_ok() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.UNKNOWN,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.NONE,
                owner_alive=None,
                confidence=0.0,
            )
        ],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.UNKNOWN


def test_a_worktree_with_no_ownership_record_at_all_is_unknown() -> None:
    snapshot = make_snapshot(worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)])

    assert health_for_worktree(snapshot, WT_A) is Health.UNKNOWN


def test_dirty_and_unclaimed_is_at_risk() -> None:
    state = make_working_state(dirty=["src/a.py", "src/b.py"])
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.AT_RISK


def test_a_shared_worktree_is_at_risk() -> None:
    snapshot = make_snapshot(
        sessions=[
            make_session("sess-1", pid=4000, cwd=WT_A),
            make_session("sess-2", pid=4001, cwd=WT_A),
        ],
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.SHARED,
                session_id="sess-1",
                competing=["sess-2"],
                owner_alive=True,
            )
        ],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.AT_RISK


def test_a_known_critical_outranks_an_unreadable_working_state() -> None:
    """Saying UNKNOWN here would bury the more serious, and fully known, fact."""
    state = make_working_state(error="fatal: could not read index")
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[
            make_ownership(
                WT_A,
                state=OwnershipState.SHARED,
                session_id="sess-1",
                competing=["sess-2"],
                owner_alive=True,
            )
        ],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.AT_RISK


def test_a_medium_risk_is_attention() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, is_prunable=True)],
        ownerships=[no_owner(WT_A)],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.ATTENTION


def test_an_info_only_finding_leaves_a_worktree_ok() -> None:
    """ATTENTION has to keep meaning something, so INFO does not consume it."""
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[no_owner(WT_A)],
        risks=[
            Risk(
                kind=RiskKind.ABANDONED_BRANCH,
                severity=RiskSeverity.INFO,
                title="idle",
                explanation="idle",
                subjects=(WT_A,),
                evidence=("fixture",),
            )
        ],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.OK


def test_health_uses_the_risks_already_on_the_snapshot() -> None:
    """Health cannot disagree with the risk table rendered beside it."""
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False)],
        ownerships=[make_ownership(WT_A, state=OwnershipState.ACTIVE)],
        risks=[
            Risk(
                kind=RiskKind.SHARED_WORKTREE,
                severity=RiskSeverity.CRITICAL,
                title="shared",
                explanation="shared",
                subjects=(WT_A,),
                evidence=("fixture",),
            )
        ],
    )

    assert health_for_worktree(snapshot, WT_A) is Health.AT_RISK


def test_a_risk_naming_another_worktree_does_not_infect_this_one() -> None:
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(WT_A, repo_root=REPO, is_primary=False),
            make_worktree(
                WT_B,
                repo_root=REPO,
                is_primary=False,
                state=make_working_state(dirty=["src/a.py"]),
            ),
        ],
        ownerships=[make_ownership(WT_A, state=OwnershipState.ACTIVE), no_owner(WT_B)],
    )

    assert health_for_worktree(snapshot, WT_B) is Health.AT_RISK
    assert health_for_worktree(snapshot, WT_A) is Health.OK


# ------------------------------------------------------------ overall_health


def test_an_empty_machine_is_ok() -> None:
    assert overall_health(make_snapshot()) is Health.OK


def test_overall_is_at_risk_when_anything_is() -> None:
    state = make_working_state(dirty=["src/a.py"])
    snapshot = make_snapshot(
        worktrees=[
            make_worktree(WT_A, repo_root=REPO, is_primary=False),
            make_worktree(WT_B, repo_root=REPO, is_primary=False, state=state),
        ],
        ownerships=[make_ownership(WT_A, state=OwnershipState.ACTIVE), no_owner(WT_B)],
    )

    assert overall_health(snapshot) is Health.AT_RISK


def test_overall_is_attention_for_medium_findings_only() -> None:
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, is_prunable=True)],
        ownerships=[no_owner(WT_A)],
    )

    assert overall_health(snapshot) is Health.ATTENTION


def test_overall_is_unknown_when_a_collector_failed() -> None:
    """No findings is not the same as nothing wrong when part of the read did not happen."""
    snapshot = make_snapshot(
        notes=[CollectionNote(level="error", scope="git", message="git binary not found")]
    )

    assert overall_health(snapshot) is Health.UNKNOWN


def test_overall_ignores_a_declared_limitation() -> None:
    """WSL visibility is a declared limitation surfaced as a note, not a broken read."""
    snapshot = make_snapshot(
        notes=[
            CollectionNote(
                level="limitation",
                scope="processes",
                message="Windows-side processes are not visible from this side of WSL",
            )
        ]
    )

    assert overall_health(snapshot) is Health.OK


def test_overall_is_unknown_when_a_worktree_could_not_be_read() -> None:
    state = make_working_state(error="fatal: could not read index")
    snapshot = make_snapshot(
        worktrees=[make_worktree(WT_A, repo_root=REPO, is_primary=False, state=state)],
        ownerships=[no_owner(WT_A)],
    )

    assert overall_health(snapshot) is Health.UNKNOWN


# ------------------------------------------------------------ no numeric score


def test_health_is_only_ever_one_of_four_categorical_answers() -> None:
    assert [member.value for member in Health] == ["OK", "ATTENTION", "AT_RISK", "UNKNOWN"]

    state = make_working_state(dirty=["src/a.py"])
    snapshots = [
        make_snapshot(),
        make_snapshot(
            worktrees=[make_worktree(WT_A, repo_root=REPO)],
            ownerships=[make_ownership(WT_A)],
        ),
        make_snapshot(
            worktrees=[make_worktree(WT_A, repo_root=REPO, state=state)],
            ownerships=[no_owner(WT_A)],
        ),
        make_snapshot(worktrees=[make_worktree(WT_A, repo_root=REPO)]),
    ]
    for snapshot in snapshots:
        assert overall_health(snapshot) in set(Health)
        assert health_for_worktree(snapshot, WT_A) in set(Health)


def test_no_numeric_scale_was_reintroduced() -> None:
    """The thesis cut a score out of a hundred, internal ones included.

    Structural rather than a word search: health.py holds no numeric literal and does no
    arithmetic at all, so there is nowhere for a score to live even privately.
    """
    tree = ast.parse(HEALTH_SOURCE.read_text(encoding="utf-8"), filename=str(HEALTH_SOURCE))
    numbers = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ]
    arithmetic = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Mult, ast.Add))
    ]
    assert numbers == [], f"health is categorical; found numeric literals {numbers}"
    assert arithmetic == [], "health is categorical; found arithmetic in health.py"


def test_the_public_health_functions_return_the_enum() -> None:
    assert get_type_hints(health_for_worktree)["return"] is Health
    assert get_type_hints(overall_health)["return"] is Health
