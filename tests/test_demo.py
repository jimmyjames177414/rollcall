"""The bundled demo fixture.

A screenshot of fabricated agent activity presented as real would be the most dishonest
thing this project could ship, so the labelling is tested, not trusted.

The privacy tests below are written as positive assertions -- paths match a documented
placeholder root, names come from a closed neutral vocabulary -- rather than as a blocklist
of words. A blocklist has to spell out the very identifiers it exists to keep out of a
public repository, and it only catches the leaks its author happened to anticipate.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

import pytest

from rollcall.cli import main
from rollcall.demo import DEMO_PATH, demo_created_at, load_demo_snapshot
from rollcall.discovery.providers.registry import build_adapters
from rollcall.model import OwnershipState, ProviderCapabilities, RiskSeverity, Snapshot
from rollcall.provenance import Provenance
from rollcall.render import (
    render_capabilities,
    render_risks,
    render_sessions,
    render_table,
)
from rollcall.serde import snapshot_from_json, validate_snapshot_json

SRC = Path(__file__).resolve().parents[1] / "src" / "rollcall"

SHIPPED_FILES = [
    SRC / "data" / "demo-snapshot.json",
    SRC / "render.py",
    SRC / "search.py",
    SRC / "serde.py",
    SRC / "web" / "static" / "index.html",
    SRC / "web" / "static" / "app.js",
    SRC / "web" / "static" / "style.css",
]

# What a synthetic fixture is allowed to contain, stated as a specification rather than as a
# list of words to keep out. A contributor can read this and know what to write; a blocklist
# only tells them what one particular author had to avoid, and misses every leak nobody
# thought of. Extend these sets deliberately when the fixture grows.
PLACEHOLDER_ROOTS = ("/home/dev/", "/Users/dev/", "C:\\Users\\dev\\")
SYSTEM_ROOTS = (
    "/usr/",
    "/bin/",
    "/sbin/",
    "/lib/",
    "/opt/",
    "/etc/",
    "/var/",
    "/dev/",
    "/proc/",
    "/tmp/",
)
NEUTRAL_VOCABULARY = frozenset(
    {
        "web-api",
        "payments",
        "docs-site",  # the three fake projects
        "main",
        "feat",
        "fix",
        "chore",  # branch prefixes
        "search-v2",
        "rate-limit",
        "old-import",
        "ledger-rounding",
        "ledger-fix",
        "redesign",
        "nightly",
        "docs",
        "sweep",
        "audit",
        "rewrite",  # session-title words
    }
)
# Derived from the dataclass rather than listed, so a capability added to the model is
# covered by this comparison the day it appears instead of being silently skipped.
CAPABILITY_FLAGS = tuple(
    field.name
    for field in dataclasses.fields(ProviderCapabilities)
    if field.name not in ("provider", "notes")
)


def shipped_capabilities() -> dict[str, ProviderCapabilities]:
    """What the real adapters declare, with provider presence pinned.

    ``which`` is injected because the Claude adapter gates session discovery on finding its
    binary on PATH: left to the machine, this would assert one thing on a developer's box
    and another in CI. The demo depicts a machine with agents running on it, so the
    binary-present answer is the one it has to match.
    """
    return {c.provider: c for c in (a.capabilities() for a in build_adapters(which=_on_path))}


def _on_path(binary: str) -> str:
    return f"/usr/bin/{binary}"


PLACEHOLDER_HOST = "demo-host"
PLACEHOLDER_USER = "dev"

# A home directory belonging to a real person is neither a placeholder root nor a system
# path, which is what makes this shape the one worth searching for.
HOME_SHAPED = re.compile(
    r"(?:[A-Za-z]:\\+Users\\+[^\s\"',)]+|/(?:home|Users|mnt|root)/[^\s\"',)]+)"
)


def absolute_strings(node: Any) -> list[str]:
    """Every string in the document that names an absolute filesystem path."""
    if isinstance(node, dict):
        return [p for value in node.values() for p in absolute_strings(value)]
    if isinstance(node, list):
        return [p for value in node for p in absolute_strings(value)]
    if isinstance(node, str) and (node.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", node)):
        return [node]
    return []


def tokens(text: str) -> list[str]:
    return [token for token in re.split(r"[\s/]+", text.lower()) if token]


@pytest.fixture
def demo() -> Snapshot:
    return load_demo_snapshot()


def test_it_loads_and_says_it_is_synthetic(demo: Snapshot) -> None:
    assert demo.is_demo is True
    assert demo.host == "demo-host"
    assert demo_created_at() == demo.created_at


def test_it_validates_against_the_schema() -> None:
    raw = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
    assert validate_snapshot_json(raw) == []


def test_the_file_round_trips_byte_for_byte() -> None:
    raw = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(snapshot_from_json(raw).to_json())) == raw


def test_it_exercises_every_ownership_state(demo: Snapshot) -> None:
    assert {o.state for o in demo.ownerships} == set(OwnershipState)


def test_it_has_two_providers(demo: Snapshot) -> None:
    assert {s.provider for s in demo.sessions} == {"claude", "codex"}
    assert len({c.provider for c in demo.capabilities}) >= 3


def test_it_has_a_background_session_with_no_pid(demo: Snapshot) -> None:
    background = [s for s in demo.sessions if not s.pid.is_available]
    assert len(background) == 1
    assert background[0].pid.provenance is Provenance.UNAVAILABLE
    assert background[0].pid.note


def test_it_has_an_unavailable_and_an_estimated_metric(demo: Snapshot) -> None:
    provenances = {u.value.provenance for u in demo.usage}
    assert Provenance.UNAVAILABLE in provenances
    assert Provenance.ESTIMATED in provenances
    for metric in demo.usage:
        if metric.value.provenance is Provenance.ESTIMATED:
            assert metric.value.note, "an estimate without its assumption is not reportable"


def test_it_has_the_flagship_finding(demo: Snapshot) -> None:
    unclaimed_dirty = [
        w
        for w in demo.worktrees
        if (o := demo.ownership_for(w.path))
        and o.state is OwnershipState.UNCLAIMED
        and w.state.is_dirty
    ]
    assert unclaimed_dirty, "the demo must show a dirty worktree nobody owns"


def test_it_has_four_or_more_risks_across_severities(demo: Snapshot) -> None:
    assert len(demo.risks) >= 4
    assert len({r.severity for r in demo.risks}) >= 4
    assert {r.severity for r in demo.risks} >= {RiskSeverity.CRITICAL, RiskSeverity.INFO}
    for risk in demo.risks:
        assert risk.evidence, "a warning the user cannot audit is not shippable"


def test_it_carries_a_worktree_git_could_not_read(demo: Snapshot) -> None:
    unreadable = [w for w in demo.worktrees if not w.state.is_known]
    assert unreadable, "the demo must show what an unreadable worktree looks like"
    assert "-" in render_table(demo, color=False)


def test_fixture_paths_use_a_documented_placeholder_root(demo: Snapshot) -> None:
    """Structural paths first: every one is either a placeholder home or a system path."""
    paths = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
    found = absolute_strings(paths)
    assert found
    for path in found:
        assert path.startswith(PLACEHOLDER_ROOTS + SYSTEM_ROOTS), path


def test_fixture_prose_names_no_real_home_directory() -> None:
    """And the prose: a path quoted inside an explanation is just as much a leak."""
    text = DEMO_PATH.read_text(encoding="utf-8")
    found = HOME_SHAPED.findall(text)
    assert found, "the fixture is supposed to contain placeholder home paths"
    for path in found:
        assert path.startswith(PLACEHOLDER_ROOTS), path


def test_fixture_host_and_user_are_placeholders(demo: Snapshot) -> None:
    assert demo.host == PLACEHOLDER_HOST
    for process in demo.processes:
        assert process.username == PLACEHOLDER_USER


def test_fixture_names_come_from_the_neutral_vocabulary(demo: Snapshot) -> None:
    """Repositories, branches and session titles are drawn from a closed set of invented
    words. A real project name pasted in fails here and names the word it objected to."""
    named: list[tuple[str, str]] = [("repository", r.name) for r in demo.repositories]
    named += [("branch", w.branch.value) for w in demo.worktrees if w.branch.value]
    named += [("session", s.name.value) for s in demo.sessions if s.name.value]
    assert len(named) >= 10
    for kind, value in named:
        for token in tokens(value):
            assert token in NEUTRAL_VOCABULARY, f"{kind} {value!r} uses {token!r}"


@pytest.mark.parametrize("path", SHIPPED_FILES, ids=lambda p: p.name)
def test_no_shipped_file_embeds_a_real_home_directory(path: Path) -> None:
    """Source and static assets too: a docstring example using this machine's layout ships
    that layout to everyone who reads the code."""
    for found in HOME_SHAPED.findall(path.read_text(encoding="utf-8")):
        assert found.startswith(PLACEHOLDER_ROOTS), f"{path.name}: {found}"


def test_every_shipped_adapter_appears_in_the_demo(demo: Snapshot) -> None:
    """A provider that ships without a row here would be invisible in the shop window."""
    assert {c.provider for c in demo.capabilities} == set(shipped_capabilities())


@pytest.mark.parametrize("provider", sorted(shipped_capabilities()))
def test_demo_capabilities_match_the_shipped_adapter(demo: Snapshot, provider: str) -> None:
    """The fixture duplicates a fact that lives in the adapters, so something has to hold
    the two together. The demo is the first thing a visitor sees and the source of the
    README screenshot: a capability it claims that the shipped adapter lacks is the exact
    thing this project's rules forbid, arrived at by drift rather than by intent.

    Only the flags are compared, not ``notes``: the flags are what renders as a tick and
    what "advertising a capability" means, while the notes are deliberately shorter here
    than the adapter's own prose.
    """
    expected = shipped_capabilities()[provider]
    actual = next(c for c in demo.capabilities if c.provider == provider)
    assert {f: getattr(actual, f) for f in CAPABILITY_FLAGS} == {
        f: getattr(expected, f) for f in CAPABILITY_FLAGS
    }


def test_a_declared_capability_is_backed_by_data(demo: Snapshot) -> None:
    """A tick over an empty column is the same contradiction as a cross over a full one."""
    for capability in demo.capabilities:
        sessions = [s for s in demo.sessions if s.provider == capability.provider]
        if not sessions:
            continue
        assert any(s.model.is_available for s in sessions) is capability.model_identification
        assert any(s.context_used_tokens.is_available for s in sessions) is capability.context_usage

        quota = [
            u
            for u in demo.usage
            if u.provider == capability.provider and u.name == "rate_limit_used_percent"
        ]
        assert quota, f"{capability.provider} should say something about its allowance"
        assert any(u.value.is_available for u in quota) is capability.quota

        tokens = [u for u in demo.usage if u.provider == capability.provider and u.unit == "tokens"]
        assert bool(tokens) is capability.token_usage


def test_every_renderer_labels_it(demo: Snapshot) -> None:
    for rendered in (
        render_table(demo, color=False),
        render_table(demo, color=False, wide=True),
        render_sessions(demo, color=False),
        render_risks(demo, color=False),
        render_capabilities(demo, color=False),
    ):
        assert "DEMO DATA" in rendered.splitlines()[1]


def test_rollcall_demo_runs_end_to_end(capsys: pytest.CaptureFixture[str]) -> None:
    """`rollcall --demo` is the command in the README, so it is a test."""
    code = main(["--demo", "--no-color"])
    out = capsys.readouterr().out
    assert "DEMO DATA" in out
    assert "no live process owns" in out
    assert code == 2, "critical and high findings must make the exit code non-zero"


def test_rollcall_demo_json_is_valid(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--demo", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["is_demo"] is True
    assert validate_snapshot_json(payload) == []
