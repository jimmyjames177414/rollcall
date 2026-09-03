"""The engine's contract: pure, deterministic, ordered by severity, and orderable at all.

``evaluate`` is the one function in rollcall that must be reproducible from data alone. If
it reads a clock or the filesystem, then a snapshot serialised to disk stops meaning what it
said, and every risk in the web UI becomes a claim about the moment it was rendered rather
than the moment the machine was read.
"""

from __future__ import annotations

import ast
import dataclasses
from datetime import datetime, timedelta
from pathlib import Path

import rollcall.risk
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
    Ownership,
    OwnershipBasis,
    OwnershipState,
    RiskKind,
    RiskSeverity,
    Snapshot,
    WorkingState,
)
from rollcall.provenance import observed, reported
from rollcall.risk import evaluate
from rollcall.risk.engine import order, sort_key

RISK_PACKAGE = Path(rollcall.risk.__file__).parent

REPO = "/home/dev/proj"
WT_A = "/home/dev/proj/.claude/worktrees/alpha"
WT_B = "/home/dev/proj/.claude/worktrees/beta"
WT_C = "/home/dev/proj/.claude/worktrees/gamma"
WT_D = "/home/dev/proj/.claude/worktrees/delta"
WT_E = "/home/dev/proj/.claude/worktrees/epsilon"

FORBIDDEN_CLOCKS = (
    "datetime.now",
    "datetime.utcnow",
    "utcnow(",
    "time.time(",
    "time.monotonic",
    "time.perf_counter",
    "date.today",
)

ALLOWED_IMPORTS = frozenset({"__future__", "collections", "datetime", "typing"})


def clean_state_committed_at(when: datetime) -> WorkingState:
    """conftest's ``make_working_state`` does not expose ``last_commit_at``; add just that."""
    return dataclasses.replace(make_working_state(), last_commit_at=observed(when, "git"))


def busy_snapshot(*, reverse: bool = False) -> Snapshot:
    """One snapshot that trips every rule at once, optionally built back to front."""
    old = T0 - timedelta(days=45)
    worktrees = [
        make_worktree(
            WT_A,
            repo_root=REPO,
            branch="feat/alpha",
            is_primary=False,
            state=make_working_state(dirty=["src/app.py", "src/util.py"], behind=60),
        ),
        make_worktree(
            WT_B,
            repo_root=REPO,
            branch="feat/beta",
            is_primary=False,
            state=make_working_state(dirty=["src/app.py"], behind=1),
        ),
        make_worktree(
            WT_C,
            repo_root=REPO,
            branch="feat/gamma",
            is_primary=False,
            is_prunable=True,
        ),
        make_worktree(
            WT_D,
            repo_root=REPO,
            branch="feat/delta",
            is_primary=False,
            state=make_working_state(dirty=["docs/notes.md"], untracked=["scratch.py"]),
        ),
        make_worktree(
            WT_E,
            repo_root=REPO,
            branch="feat/epsilon",
            is_primary=False,
            state=clean_state_committed_at(old),
        ),
    ]
    ownerships = [
        make_ownership(WT_A, state=OwnershipState.ACTIVE, session_id="sess-1", pid=4000),
        make_ownership(
            WT_B,
            state=OwnershipState.SHARED,
            session_id="sess-2",
            pid=4001,
            competing=["sess-3"],
        ),
        abandoned(WT_C),
        abandoned(WT_D),
        abandoned(WT_E),
    ]
    sessions = [
        make_session("sess-1", pid=4000, cwd=WT_A, context_used=195_000, context_limit=200_000),
        make_session("sess-2", pid=4001, cwd=WT_B),
        make_session("sess-3", pid=4002, cwd=WT_B),
    ]
    usage = [
        make_usage("messages", value=reported(92.0, "claude:usage"), window="5h"),
        make_usage("messages_limit", value=reported(100.0, "claude:usage"), window="5h"),
    ]
    if reverse:
        worktrees.reverse()
        ownerships.reverse()
        sessions.reverse()
        usage.reverse()
    return make_snapshot(sessions=sessions, worktrees=worktrees, ownerships=ownerships, usage=usage)


def abandoned(path: str) -> Ownership:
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


# ------------------------------------------------------------------ purity


def test_no_module_in_the_risk_package_reads_a_clock() -> None:
    offenders = []
    for path in sorted(RISK_PACKAGE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        offenders.extend(
            f"{path.name}: {needle}" for needle in FORBIDDEN_CLOCKS if needle in source
        )
    assert offenders == [], f"the risk engine must be time-free: {offenders}"


def test_the_risk_package_imports_nothing_that_touches_the_machine() -> None:
    """Structural proof of purity: only relative imports and a stdlib typing allowlist.

    No os, no pathlib, no subprocess, no socket, no psutil. The package must import cleanly
    with the filesystem unavailable, so it may not reach for one.
    """
    offenders = []
    for path in sorted(RISK_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders.extend(
                    f"{path.name}: import {alias.name}"
                    for alias in node.names
                    if alias.name.split(".")[0] not in ALLOWED_IMPORTS
                )
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 or node.module is None:
                    continue
                if node.module.split(".")[0] not in ALLOWED_IMPORTS:
                    offenders.append(f"{path.name}: from {node.module} import ...")
    assert offenders == [], f"the risk engine must stay pure: {offenders}"


# ------------------------------------------------------------- determinism


def test_evaluate_is_deterministic_across_calls() -> None:
    snapshot = busy_snapshot()
    assert evaluate(snapshot) == evaluate(snapshot)


def test_evaluate_does_not_depend_on_collector_ordering() -> None:
    """Same machine, collectors reporting in the opposite order: identical output."""
    assert evaluate(busy_snapshot()) == evaluate(busy_snapshot(reverse=True))


def test_risks_are_sorted_most_severe_first() -> None:
    risks = evaluate(busy_snapshot())
    ranks = [risk.severity.rank for risk in risks]
    assert ranks == sorted(ranks)
    assert risks[0].severity in {RiskSeverity.CRITICAL, RiskSeverity.HIGH}


def test_ties_are_broken_by_content_not_by_position() -> None:
    risks = evaluate(busy_snapshot())
    keys = [sort_key(risk) for risk in risks]
    assert keys == sorted(keys)


def test_order_drops_exact_duplicates() -> None:
    risks = evaluate(busy_snapshot())
    assert order([*risks, *risks]) == risks


# ------------------------------------------------------------ empty machine


def test_an_empty_snapshot_produces_no_risks_and_does_not_crash() -> None:
    assert evaluate(make_snapshot()) == []


def test_a_quiet_machine_produces_no_risks() -> None:
    """One clean worktree with one live owner is the boring case, and it stays boring."""
    snapshot = make_snapshot(
        sessions=[make_session("sess-1", pid=4000, cwd=REPO)],
        worktrees=[make_worktree(REPO, repo_root=REPO)],
        ownerships=[make_ownership(REPO, state=OwnershipState.ACTIVE)],
    )

    assert evaluate(snapshot) == []


def test_every_rule_can_be_reached_from_one_snapshot() -> None:
    """Guards the registry: a rule that is never wired in is a rule that never fires."""
    from rollcall.risk.rules import ALL_RULES

    assert len(ALL_RULES) == len(RiskKind)
    kinds = {risk.kind for risk in evaluate(busy_snapshot())}
    assert kinds == set(RiskKind)
