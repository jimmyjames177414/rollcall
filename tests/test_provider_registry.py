"""The provider table and the aggregation over it.

Two invariants are load-bearing enough to be asserted for every adapter rather than for one
of them: no adapter may declare every capability True, and an adapter that blows up must
cost the user that provider and nothing else.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import make_process, make_session
from rollcall import discovery
from rollcall.config import Config
from rollcall.discovery.providers import registry
from rollcall.discovery.providers.base import ProviderAdapter, UnverifiedAdapter
from rollcall.model import (
    AgentProcess,
    CollectionNote,
    ProviderCapabilities,
    Session,
    SessionState,
    UsageMetric,
)
from rollcall.provenance import Provenance

EXPECTED_PROVIDERS = ["claude", "codex", "gemini", "copilot", "opencode"]


def nothing_on_path(name: str) -> str | None:
    """Availability must not depend on what the developer happens to have installed."""
    return None


CAPABILITY_FLAGS = [
    f.name for f in dataclasses.fields(ProviderCapabilities) if f.name not in {"provider", "notes"}
]
"""Read off the dataclass so a capability added later is covered without editing this."""


# --------------------------------------------------------------------------- the table


def test_every_provider_is_registered_once() -> None:
    assert registry.provider_names() == EXPECTED_PROVIDERS


def test_built_adapters_are_all_adapters(tmp_path: Path) -> None:
    built = registry.build_adapters(home=tmp_path, which=nothing_on_path)
    assert len(built) == len(EXPECTED_PROVIDERS)
    assert all(isinstance(a, ProviderAdapter) for a in built)


def test_no_adapter_claims_every_capability(tmp_path: Path) -> None:
    """A capability set with everything True is a bug, not an achievement."""
    for adapter in registry.build_adapters(home=tmp_path, which=nothing_on_path):
        caps = adapter.capabilities()
        flags = [getattr(caps, name) for name in CAPABILITY_FLAGS]
        assert not all(flags), f"{adapter.name} declares every capability True"
        assert caps.notes, f"{adapter.name} declares capabilities with no explanation"


def test_unverified_adapters_declare_nothing(tmp_path: Path) -> None:
    for adapter in registry.build_adapters(home=tmp_path, which=nothing_on_path):
        if not isinstance(adapter, UnverifiedAdapter):
            continue
        caps = adapter.capabilities()
        assert not any(getattr(caps, name) for name in CAPABILITY_FLAGS)
        assert "Declared unsupported" in caps.notes
        assert "pull request" in caps.notes


def test_unverified_adapter_reports_presence_only(tmp_path: Path) -> None:
    (tmp_path / ".gemini").mkdir()
    adapter = next(
        a
        for a in registry.build_adapters(home=tmp_path, which=nothing_on_path)
        if a.name == "gemini"
    )
    sessions, notes = adapter.discover(Config(), [])
    assert sessions == []
    assert len(notes) == 1
    assert notes[0].level == "limitation"
    assert "no verified way to list its sessions" in notes[0].message


def test_unverified_adapter_mentions_a_running_process_it_cannot_explain(tmp_path: Path) -> None:
    (tmp_path / ".copilot").mkdir()
    adapter = next(
        a
        for a in registry.build_adapters(home=tmp_path, which=nothing_on_path)
        if a.name == "copilot"
    )
    proc = make_process(99, provider_hint="copilot", name="copilot")
    _, notes = adapter.discover(Config(), [proc])
    assert "1 matching process(es) are running" in notes[0].message


def test_absent_provider_is_silent(tmp_path: Path) -> None:
    adapter = next(
        a
        for a in registry.build_adapters(home=tmp_path, which=nothing_on_path)
        if a.name == "opencode"
    )
    assert adapter.is_available() is False
    assert adapter.discover(Config(), []) == ([], [])


# --------------------------------------------------------------------------- selection


def test_default_selection_is_what_this_machine_has(tmp_path: Path) -> None:
    (tmp_path / ".codex").mkdir()
    chosen = [a.name for a in registry.adapters_for(Config(), home=tmp_path, which=nothing_on_path)]
    assert chosen == ["codex"]


def test_an_explicit_provider_list_wins_over_availability(tmp_path: Path) -> None:
    """Asking for a provider that is not installed should produce its declared limits, not
    an empty answer with no explanation."""
    chosen = [a.name for a in registry.adapters_for(Config(providers=("gemini",)), home=tmp_path)]
    assert chosen == ["gemini"]


def test_unknown_provider_names_select_nothing(tmp_path: Path) -> None:
    assert registry.adapters_for(Config(providers=("nonesuch",)), home=tmp_path) == []


def test_nothing_installed_selects_nothing(tmp_path: Path) -> None:
    assert registry.adapters_for(Config(), home=tmp_path, which=nothing_on_path) == []


def test_a_provider_on_path_but_with_no_home_is_still_available(tmp_path: Path) -> None:
    chosen = registry.adapters_for(Config(), home=tmp_path, which=lambda name: "/fake/bin/claude")
    assert [a.name for a in chosen] == ["claude"]


# --------------------------------------------------------------------------- aggregation


class StubAdapter(ProviderAdapter):
    def __init__(
        self,
        name: str,
        *,
        sessions: Sequence[Session] = (),
        notes: Sequence[CollectionNote] = (),
        explode: bool = False,
        caps: ProviderCapabilities | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self._sessions = list(sessions)
        self._notes = list(notes)
        self._explode = explode
        self._caps = caps or ProviderCapabilities(provider=name, notes="stub")
        self.saw_processes: list[AgentProcess] = []

    def is_available(self) -> bool:
        return True

    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    def discover(
        self, config: Config, processes: Sequence[AgentProcess]
    ) -> tuple[list[Session], list[CollectionNote]]:
        self.saw_processes = list(processes)
        if self._explode:
            raise RuntimeError("provider went sideways")
        return list(self._sessions), list(self._notes)


def use(monkeypatch: pytest.MonkeyPatch, *adapters: ProviderAdapter) -> None:
    monkeypatch.setattr(discovery, "adapters_for", lambda config: list(adapters))


def test_sessions_and_capabilities_are_aggregated(monkeypatch: pytest.MonkeyPatch) -> None:
    one = StubAdapter("one", sessions=[make_session("s1")])
    two = StubAdapter("two", sessions=[make_session("s2", provider="two")])
    use(monkeypatch, one, two)
    sessions, caps, notes = discovery.discover_sessions(Config(), [])
    assert [s.session_id for s in sessions] == ["s1", "s2"]
    assert [c.provider for c in caps] == ["one", "two"]
    assert notes == []


def test_a_failing_adapter_costs_only_its_own_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = StubAdapter("broken", explode=True)
    working = StubAdapter("working", sessions=[make_session("s2", provider="working")])
    use(monkeypatch, broken, working)
    sessions, caps, notes = discovery.discover_sessions(Config(), [])
    assert [s.session_id for s in sessions] == ["s2"]
    assert [c.provider for c in caps] == ["broken", "working"]
    assert len(notes) == 1
    assert notes[0].level == "error"
    assert notes[0].scope == "provider:broken"
    assert "RuntimeError" in notes[0].message


def test_adapter_notes_are_passed_through(monkeypatch: pytest.MonkeyPatch) -> None:
    note = CollectionNote("limitation", "provider:one", "cannot see much")
    use(monkeypatch, StubAdapter("one", notes=[note]))
    _, _, notes = discovery.discover_sessions(Config(), [])
    assert notes == [note]


def test_processes_are_handed_to_every_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = StubAdapter("one"), StubAdapter("two")
    use(monkeypatch, one, two)
    procs = [make_process(1), make_process(2)]
    discovery.discover_sessions(Config(), procs)
    assert one.saw_processes == procs
    assert two.saw_processes == procs


def test_no_adapters_is_a_valid_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch)
    assert discovery.discover_sessions(Config(), []) == ([], [], [])


def test_capabilities_reflect_the_run_that_just_happened(monkeypatch: pytest.MonkeyPatch) -> None:
    """capabilities() is read after discover(), so a provider that failed this run says so."""
    from rollcall.discovery.providers.base import CommandResult
    from rollcall.discovery.providers.claude import ClaudeAdapter

    adapter = ClaudeAdapter(
        home=Path("/nonexistent-home-for-tests"),
        runner=lambda argv, timeout: CommandResult(False, "", "timed out"),
        which=lambda name: "/fake/bin/claude",
    )
    use(monkeypatch, adapter)
    sessions, caps, notes = discovery.discover_sessions(Config(), [])
    assert sessions == []
    assert caps[0].session_discovery is False
    assert notes and notes[0].scope == "provider:claude"


def test_the_public_surface_is_stable() -> None:
    assert set(discovery.__all__) == {
        "claude_project_roots",
        "codex_recent_cwds",
        "discover_processes",
        "discover_sessions",
        "is_alive",
        "resolve_project_dir",
    }


# ------------------------------------------- the capability matrix, checked against the code

"""Below: the reason this file exists.

A capability matrix that nothing checks is decoration, and it drifted once already -- the
provider table said Claude token counts were unobtainable while the same run printed them.
So every flag is pinned here to the layer that actually satisfies it, by building a
synthetic machine, running discovery and the usage layer over it, and asserting the flag
matches what came out. A flag that is True with nothing behind it fails, and so does a flag
that is False while a value is on screen.
"""

CLAUDE_SESSION_ID = "b7c1d2e3-0000-4000-8000-000000000002"
CODEX_SESSION_ID = "01ab0000-0000-7000-8000-000000000001"
UNPRICED_MODEL = "test-model-with-no-price-on-file"
"""Deliberately absent from the price table, so cost is UNAVAILABLE for a stated reason
rather than by accident."""

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "discovery"
MACHINE_CWD = "/home/dev/repos/widget"
CODEX_STARTED = datetime(2026, 8, 18, 22, 42, 0, 423000, tzinfo=timezone.utc)


@dataclasses.dataclass(frozen=True)
class Machine:
    """One synthetic machine, read by both layers."""

    sessions: list[Session]
    metrics: list[UsageMetric]
    capabilities: dict[str, ProviderCapabilities]


def _write_claude_transcript(home: Path) -> None:
    project = home / ".claude" / "projects" / "-home-dev-repos-widget"
    project.mkdir(parents=True)
    turn = {
        "type": "assistant",
        "cwd": MACHINE_CWD,
        "message": {
            "id": "msg_0001",
            "model": UNPRICED_MODEL,
            "usage": {
                "input_tokens": 1200,
                "output_tokens": 340,
                "cache_creation_input_tokens": 60,
                "cache_read_input_tokens": 900,
            },
        },
    }
    lines = [json.dumps(turn), json.dumps(turn)]  # the duplicate Claude really writes
    (project / f"{CLAUDE_SESSION_ID}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_codex_rollout(home: Path) -> None:
    meta = json.loads((FIXTURE_DIR / "codex_rollout_session_meta.json").read_text())
    meta["payload"]["session_id"] = CODEX_SESSION_ID
    meta["payload"]["id"] = CODEX_SESSION_ID
    meta["payload"]["cwd"] = MACHINE_CWD
    meta["payload"]["timestamp"] = CODEX_STARTED.isoformat().replace("+00:00", "Z")
    turn_context = {
        "timestamp": CODEX_STARTED.isoformat().replace("+00:00", "Z"),
        "type": "turn_context",
        "payload": {"cwd": MACHINE_CWD, "model": UNPRICED_MODEL},
    }
    token_count = {
        "timestamp": "2026-08-18T22:45:00.000Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": 5000,
                    "cached_input_tokens": 1000,
                    "output_tokens": 800,
                    "reasoning_output_tokens": 200,
                    "total_tokens": 5800,
                }
            },
            "rate_limits": {
                "primary": {
                    "used_percent": 12.5,
                    "window_minutes": 300,
                    "resets_at": 1789000000,
                },
                "secondary": {
                    "used_percent": 3.25,
                    "window_minutes": 10080,
                    "resets_at": 1789600000,
                },
            },
        },
    }
    folder = home / ".codex" / "sessions" / "2026" / "08" / "18"
    folder.mkdir(parents=True)
    path = folder / f"rollout-2026-08-18T22-42-00-{CODEX_SESSION_ID}.jsonl"
    path.write_text(
        "\n".join(json.dumps(r) for r in (meta, turn_context, token_count)) + "\n",
        encoding="utf-8",
    )


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    from rollcall import usage
    from rollcall.discovery.providers.base import CommandResult
    from rollcall.discovery.providers.claude import CLAUDE_HOME_ENV, ClaudeAdapter
    from rollcall.discovery.providers.codex import CODEX_HOME_ENV, CodexAdapter

    _write_claude_transcript(tmp_path)
    _write_codex_rollout(tmp_path)
    # The usage layer resolves provider homes from these; discovery is given the same roots
    # explicitly, so the two layers cannot be reading different machines.
    monkeypatch.setenv(CLAUDE_HOME_ENV, str(tmp_path / ".claude"))
    monkeypatch.setenv(CODEX_HOME_ENV, str(tmp_path / ".codex"))
    monkeypatch.delenv("ROLLCALL_PRICES", raising=False)

    agents_json = json.dumps(
        [
            {
                "pid": 4242,
                "cwd": MACHINE_CWD,
                "kind": "interactive",
                "startedAt": 1788447878842,
                "sessionId": CLAUDE_SESSION_ID,
                "name": "widget-main",
                "status": "busy",
            }
        ]
    )
    claude = ClaudeAdapter(
        home=tmp_path,
        runner=lambda argv, timeout: CommandResult(True, agents_json),
        which=lambda name: "/fake/bin/claude",
    )
    codex = CodexAdapter(home=tmp_path)
    codex_proc = make_process(
        5000,
        cwd=MACHINE_CWD,
        name="codex",
        cmdline=("codex",),
        provider_hint="codex",
        create_time=CODEX_STARTED.timestamp(),
    )

    sessions: list[Session] = []
    capabilities: dict[str, ProviderCapabilities] = {}
    for adapter in (claude, codex):
        found, _ = adapter.discover(Config(), [codex_proc])
        sessions.extend(found)
        capabilities[adapter.name] = adapter.capabilities()

    metrics, _ = usage.collect_usage(Config(), sessions, [])
    return Machine(sessions=sessions, metrics=metrics, capabilities=capabilities)


def _token_metric_available(metrics: list[UsageMetric]) -> bool:
    from rollcall.usage.attribution import COUNTER_NAMES

    for metric in metrics:
        base = metric.name.removesuffix("_total").removesuffix("_unattributed")
        if base in COUNTER_NAMES and metric.value.is_available:
            return True
    return False


def _cost_reported_by_provider(metrics: list[UsageMetric]) -> bool:
    """Cost is a *provider* capability only when the provider states a figure. A dollar
    value derived from rollcall's own price table is ESTIMATED and is not one."""
    return any(
        metric.name.startswith("cost_usd")
        and metric.value.provenance is Provenance.PROVIDER_REPORTED
        for metric in metrics
    )


FULFILMENT: dict[str, Callable[[list[Session], list[UsageMetric]], bool]] = {
    "session_discovery": lambda sessions, metrics: bool(sessions),
    "process_mapping": lambda sessions, metrics: any(s.pid.is_available for s in sessions),
    "session_state": lambda sessions, metrics: any(
        s.state is not SessionState.UNKNOWN for s in sessions
    ),
    "model_identification": lambda sessions, metrics: any(s.model.is_available for s in sessions),
    "context_usage": lambda sessions, metrics: any(
        s.context_used_tokens.is_available or s.context_limit_tokens.is_available for s in sessions
    ),
    "token_usage": lambda sessions, metrics: _token_metric_available(metrics),
    "cost": lambda sessions, metrics: _cost_reported_by_provider(metrics),
    "quota": lambda sessions, metrics: any(
        m.name == "rate_limit_used_percent" and m.value.is_available for m in metrics
    ),
}
"""One predicate per capability, evaluated against what the layers actually produced."""


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("flag", sorted(FULFILMENT))
def test_each_capability_matches_what_the_layers_produce(
    machine: Machine, provider: str, flag: str
) -> None:
    sessions = [s for s in machine.sessions if s.provider == provider]
    metrics = [m for m in machine.metrics if m.provider == provider]
    declared = getattr(machine.capabilities[provider], flag)
    produced = FULFILMENT[flag](sessions, metrics)
    assert produced == declared, (
        f"{provider}.{flag} is declared {declared} but the layers produced {produced}; "
        "the capability matrix and the output must not disagree"
    )


def test_the_synthetic_machine_actually_produced_something(machine: Machine) -> None:
    """Guards the matrix test above: every predicate would pass vacuously against a machine
    where nothing was read, so the fixture has to be shown to work."""
    assert [s.provider for s in machine.sessions] == ["claude", "codex"]
    assert _token_metric_available([m for m in machine.metrics if m.provider == "claude"])
    assert _token_metric_available([m for m in machine.metrics if m.provider == "codex"])
    assert any(m.name == "rate_limit_used_percent" for m in machine.metrics)
