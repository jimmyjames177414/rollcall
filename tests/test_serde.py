"""Serialisation contract: ``snapshot_from_json`` must be the exact inverse of
``Snapshot.to_json()``, and the hand-written schema must actually reject bad documents.

Risk, ProviderCapabilities, CollectionNote and ActivityEvent are constructed directly here
rather than through conftest builders because conftest does not provide one for them.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import (
    T0,
    make_ownership,
    make_process,
    make_repository,
    make_session,
    make_snapshot,
    make_usage,
    make_working_state,
    make_worktree,
)
from rollcall.demo import load_demo_snapshot
from rollcall.model import (
    ActivityEvent,
    CollectionNote,
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Risk,
    RiskKind,
    RiskSeverity,
    SessionKind,
    SessionState,
    Snapshot,
)
from rollcall.provenance import Provenance, estimated, observed, unavailable
from rollcall.serde import (
    load_schema,
    snapshot_from_json,
    snapshot_to_json,
    validate_snapshot_json,
)


def rich_snapshot() -> Snapshot:
    """Every shape the round trip has to survive, in one object."""
    dirty = make_working_state(dirty=("a.py", "b.py"), staged=("c.py",), untracked=("d.py",))
    estimated_ahead = dataclasses.replace(
        make_working_state(),
        ahead=estimated(3, "git", "no upstream configured; counted against origin/main"),
        last_commit_at=observed(T0, "git"),
    )
    unreadable = dataclasses.replace(
        make_working_state(ahead=None, behind=None, base=None),
        error="permission denied",
    )
    snapshot = make_snapshot(
        processes=[
            make_process(1000),
            make_process(1001, cwd=None, name="codex", provider_hint="codex"),
            make_process(1002, is_agent_root=False, cmdline=("node", "mcp-server")),
        ],
        sessions=[
            make_session("sess-1", context_used=1000, context_limit=200000, model="m-1"),
            make_session("sess-2", pid=None, kind=SessionKind.BACKGROUND, cwd=None),
            make_session("sess-3", provider="codex", state=SessionState.IDLE, started_at=None),
        ],
        repositories=[make_repository(), make_repository("/other", name="other")],
        worktrees=[
            make_worktree(),
            make_worktree("/repo/wt/dirty", is_primary=False, state=dirty),
            make_worktree("/repo/wt/est", is_primary=False, state=estimated_ahead),
            make_worktree(
                "/repo/wt/gone",
                is_primary=False,
                branch=None,
                state=unreadable,
                is_prunable=True,
                exists_on_disk=False,
            ),
        ],
        ownerships=[
            make_ownership(),
            make_ownership(
                "/repo/wt/dirty",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.PATH_CONVENTION,
                owner_alive=False,
                confidence=0.25,
                explanation="no live owner",
            ),
            make_ownership("/repo/wt/est", state=OwnershipState.SHARED, competing=("sess-3",)),
            make_ownership(
                "/repo/wt/gone",
                state=OwnershipState.UNKNOWN,
                provider=None,
                session_id=None,
                pid=None,
                basis=OwnershipBasis.NONE,
                owner_alive=None,
                confidence=0.0,
            ),
        ],
        usage=[
            make_usage(),
            make_usage(
                "cost_usd",
                value=estimated(1.5, "assumption:price-table", "price table"),
                unit="usd",
                scope="/repo/wt/dirty",
            ),
            make_usage(
                "quota",
                value=unavailable("codex:session-index", "not exposed"),
                provider="codex",
                window="weekly",
            ),
        ],
        risks=[
            Risk(
                RiskKind.DIRTY_UNCLAIMED,
                RiskSeverity.HIGH,
                "uncommitted work, no owner",
                "nobody is working on this",
                ("/repo/wt/dirty",),
                ("4 changed files",),
                "review it",
            ),
            Risk(
                RiskKind.SHARED_WORKTREE,
                RiskSeverity.CRITICAL,
                "two owners",
                "collision",
                ("/repo/wt/est",),
            ),
        ],
        capabilities=[
            ProviderCapabilities(
                "claude", True, True, True, True, True, True, False, False, "cost not reported"
            ),
            ProviderCapabilities("gemini", notes="declared unsupported"),
        ],
        notes=[
            CollectionNote("limitation", "platform", "WSL cannot see Windows processes"),
            CollectionNote("error", "gitscan", "PermissionError: /root"),
            CollectionNote("info", "discovery", "1 provider CLI not installed"),
        ],
    )
    return dataclasses.replace(
        snapshot,
        events=(ActivityEvent(T0, "session_started", "sess-1", "detail", "os:process"),),
        collect_ms=1234,
    )


SNAPSHOTS: dict[str, Any] = {
    "empty": make_snapshot,
    "rich": rich_snapshot,
    "demo": load_demo_snapshot,
}


@pytest.fixture(params=sorted(SNAPSHOTS))
def snapshot(request: pytest.FixtureRequest) -> Snapshot:
    factory: Any = SNAPSHOTS[request.param]
    result: Snapshot = factory()
    return result


# ------------------------------------------------------------------- round trip


def test_round_trip_is_exact(snapshot: Snapshot) -> None:
    assert snapshot_from_json(snapshot.to_json()).to_json() == snapshot.to_json()


def test_round_trip_survives_real_json_text(snapshot: Snapshot) -> None:
    text = json.dumps(snapshot.to_json())
    assert json.dumps(snapshot_from_json(json.loads(text)).to_json()) == text


def test_round_trip_preserves_unavailable_invariant() -> None:
    back = snapshot_from_json(rich_snapshot().to_json())
    background = back.session_by_id("sess-2")
    assert background is not None
    assert background.pid.value is None
    assert background.pid.provenance is Provenance.UNAVAILABLE
    assert background.pid.render() == "-"
    assert background.pid.note == "background session"


def test_round_trip_preserves_estimated_marker() -> None:
    back = snapshot_from_json(rich_snapshot().to_json())
    worktree = next(w for w in back.worktrees if w.path == "/repo/wt/est")
    assert worktree.state.ahead is not None
    assert worktree.state.ahead.provenance is Provenance.ESTIMATED
    assert worktree.state.ahead.render() == "~3"
    assert worktree.state.ahead.note


def test_round_trip_returns_aware_datetimes() -> None:
    back = snapshot_from_json(rich_snapshot().to_json())
    assert isinstance(back.created_at, datetime)
    assert back.created_at.tzinfo is not None
    assert back.created_at == T0
    session = back.session_by_id("sess-1")
    assert session is not None
    assert isinstance(session.started_at.value, datetime)
    assert session.started_at.value.tzinfo is not None
    assert back.events[0].at == T0


def test_round_trip_keeps_none_working_state_fields() -> None:
    back = snapshot_from_json(rich_snapshot().to_json())
    gone = next(w for w in back.worktrees if w.path == "/repo/wt/gone")
    assert gone.state.error == "permission denied"
    assert gone.state.is_known is False
    assert gone.branch.render() == "-"


def test_zulu_suffix_is_accepted() -> None:
    data = make_snapshot().to_json()
    data["created_at"] = "2026-09-03T12:00:00Z"
    assert snapshot_from_json(data).created_at == datetime(2026, 9, 3, 12, tzinfo=timezone.utc)


def test_parsing_rejects_a_value_that_claims_to_be_unavailable() -> None:
    data = rich_snapshot().to_json()
    data["sessions"][0]["pid"]["provenance"] = "UNAVAILABLE"
    with pytest.raises(ValueError, match="UNAVAILABLE must carry value=None"):
        snapshot_from_json(data)


def test_snapshot_to_json_delegates_to_the_model() -> None:
    snap = rich_snapshot()
    assert snapshot_to_json(snap) == snap.to_json()


# ----------------------------------------------------------------------- schema


def test_schema_is_draft_2020_12() -> None:
    schema = load_schema()
    assert schema["$schema"].endswith("draft/2020-12/schema")
    assert schema["type"] == "object"


def test_fixtures_validate(snapshot: Snapshot) -> None:
    assert validate_snapshot_json(json.loads(json.dumps(snapshot.to_json()))) == []


def _demo_json() -> dict[str, Any]:
    return json.loads(json.dumps(load_demo_snapshot().to_json()))


def test_schema_catches_a_missing_required_property() -> None:
    data = _demo_json()
    del data["host"]
    assert any("missing required property 'host'" in v for v in validate_snapshot_json(data))


def test_schema_catches_a_bad_enum_value() -> None:
    data = _demo_json()
    data["ownerships"][0]["state"] = "PROBABLY_FINE"
    assert any("PROBABLY_FINE" in v for v in validate_snapshot_json(data))


def test_schema_catches_a_wrong_type() -> None:
    data = _demo_json()
    data["processes"][0]["pid"] = "48213"
    assert any("expected integer" in v for v in validate_snapshot_json(data))


def test_schema_rejects_a_boolean_where_a_number_belongs() -> None:
    data = _demo_json()
    data["collect_ms"] = True
    assert any("expected integer" in v for v in validate_snapshot_json(data))


def test_schema_catches_an_unexpected_property() -> None:
    data = _demo_json()
    data["totally_new_field"] = 1
    assert any("unexpected property" in v for v in validate_snapshot_json(data))


def test_schema_enforces_the_unavailable_invariant() -> None:
    data = _demo_json()
    data["sessions"][0]["pid"]["provenance"] = "UNAVAILABLE"
    assert any("permitted shapes" in v for v in validate_snapshot_json(data))


def test_schema_enforces_the_inverse_invariant() -> None:
    """A null value that does not admit to being unavailable is just as wrong."""
    data = _demo_json()
    data["sessions"][0]["pid"]["value"] = None
    assert any("permitted shapes" in v for v in validate_snapshot_json(data))


def test_schema_checks_confidence_bounds() -> None:
    data = _demo_json()
    data["ownerships"][0]["confidence"] = 1.4
    assert any("above the maximum" in v for v in validate_snapshot_json(data))


def test_schema_reports_the_path_of_the_violation() -> None:
    data = _demo_json()
    data["worktrees"][2]["state"]["dirty_files"] = [1, 2]
    violations = validate_snapshot_json(data)
    assert any("$.worktrees[2].state.dirty_files[0]" in v for v in violations)
