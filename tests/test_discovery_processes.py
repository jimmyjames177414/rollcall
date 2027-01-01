"""Process discovery: matching, tree context, redaction, and the failures that are normal.

Nothing here touches the real process table except the one test marked ``live``. A roll
call is taken while agents are starting and exiting, so the interesting cases are all
failure cases, and they have to be reproducible.
"""

from __future__ import annotations

from typing import Any

import psutil
import pytest

from rollcall.config import Config
from rollcall.discovery import processes as mod
from rollcall.redact import REDACTED

WIDGET = "/home/dev/repos/widget"


class FakeProcess:
    """Stands in for ``psutil.Process``: only the three members discovery actually uses."""

    def __init__(
        self,
        pid: int,
        *,
        ppid: int | None = 1,
        name: str = "claude",
        exe: str | None = "/usr/bin/claude",
        cmdline: tuple[str, ...] = ("claude",),
        cwd: str | None = WIDGET,
        create_time: float | None = 1_780_000_000.0,
        username: str | None = "dev",
        terminal: str | None = "/dev/pts/1",
        status: str = psutil.STATUS_SLEEPING,
        as_dict_error: BaseException | None = None,
        cwd_error: BaseException | None = None,
        create_time_error: BaseException | None = None,
    ) -> None:
        self.pid = pid
        self._fields: dict[str, Any] = {
            "pid": pid,
            "ppid": ppid,
            "name": name,
            "exe": exe,
            "cmdline": list(cmdline),
            "cwd": cwd,
            "create_time": create_time,
            "username": username,
            "terminal": terminal,
            "status": status,
        }
        self._as_dict_error = as_dict_error
        self._cwd_error = cwd_error
        self._create_time_error = create_time_error

    def as_dict(self, attrs: Any = None, ad_value: Any = None) -> dict[str, Any]:
        if self._as_dict_error is not None:
            raise self._as_dict_error
        keys = list(attrs) if attrs else list(self._fields)
        return {key: self._fields.get(key, ad_value) for key in keys}

    def cwd(self) -> str:
        if self._cwd_error is not None:
            raise self._cwd_error
        value = self._fields["cwd"]
        if value is None:
            raise psutil.NoSuchProcess(self.pid)
        return str(value)

    def create_time(self) -> float:
        if self._create_time_error is not None:
            raise self._create_time_error
        value = self._fields["create_time"]
        if value is None:
            raise psutil.AccessDenied(self.pid)
        return float(value)


@pytest.fixture(autouse=True)
def _not_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    """WSL is a property of the developer's machine, not of the code under test."""
    monkeypatch.setattr(mod, "is_wsl", lambda: False)


def install(monkeypatch: pytest.MonkeyPatch, *procs: FakeProcess) -> None:
    monkeypatch.setattr(mod, "_iter_processes", lambda: iter(procs))


def by_pid(found: list[Any]) -> dict[int, Any]:
    return {p.pid: p for p in found}


# --------------------------------------------------------------------------- matching


@pytest.mark.parametrize(
    ("name", "exe", "cmdline", "expected"),
    [
        ("claude", "/home/dev/.local/bin/claude", ("claude", "-c"), "claude"),
        ("codex", "/opt/codex/bin/codex", ("codex", "app-server"), "codex"),
        ("node", "/usr/bin/node", ("node", "/opt/n/bin/opencode"), "opencode"),
        ("MainThread", "/usr/bin/node", ("node", "/n/@github/copilot/index.js"), "copilot"),
        ("node", "/usr/bin/node", ("node", "/n/@anthropic-ai/claude-code/cli.js"), "claude"),
        ("claude.exe", "C:\\Users\\dev\\bin\\claude.exe", ("claude.exe",), "claude"),
        ("python3", "/usr/bin/python3", ("python3", "-m", "aider.main"), "aider"),
        ("cursor-agent", None, ("cursor-agent", "--headless"), "cursor-agent"),
        # negatives: a mention is not a match
        ("grep", "/usr/bin/grep", ("grep", "-r", "claude", "src/"), None),
        ("bash", "/bin/bash", ("bash", "-lc", "echo codex"), None),
        ("node", "/usr/bin/node", ("node", "server.js"), None),
    ],
)
def test_match_provider(
    name: str, exe: str | None, cmdline: tuple[str, ...], expected: str | None
) -> None:
    assert mod.match_provider(name, exe, cmdline) == expected


def test_config_providers_narrows_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10, name="claude"),
        FakeProcess(11, name="codex", exe="/usr/bin/codex", cmdline=("codex",)),
    )
    found, _ = mod.discover_processes(Config(providers=("codex",)))
    assert [p.provider_hint for p in found] == ["codex"]


def test_results_are_sorted_by_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeProcess(30), FakeProcess(10), FakeProcess(20))
    found, _ = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10, 20, 30]


# ------------------------------------------------------------------ failures that are normal


def test_an_agent_that_ended_but_was_not_collected_is_not_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Common in containers, where nothing reaps orphans. Counted as live, it turned every
    folder of a dead agent into UNKNOWN."""
    install(monkeypatch, FakeProcess(10), FakeProcess(11, status=psutil.STATUS_ZOMBIE))
    found, notes = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]
    assert notes == []


def test_a_process_that_vanishes_mid_scan_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10),
        FakeProcess(11, as_dict_error=psutil.NoSuchProcess(11)),
        FakeProcess(12, name="codex", exe="/usr/bin/codex", cmdline=("codex",)),
    )
    found, notes = mod.discover_processes(Config())
    assert sorted(p.pid for p in found) == [10, 12]
    assert notes == []  # a process exiting during the scan is the normal case


def test_zombie_during_scan_is_skipped_silently(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeProcess(10), FakeProcess(11, as_dict_error=psutil.ZombieProcess(11)))
    found, notes = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]
    assert notes == []


def test_access_denied_is_noted_and_the_scan_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10),
        FakeProcess(11, as_dict_error=psutil.AccessDenied(11)),
    )
    found, notes = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]
    assert len(notes) == 1
    assert notes[0].level == "limitation"
    assert "permission denied" in notes[0].message
    assert "11" in notes[0].message


def test_denied_cwd_keeps_the_process_and_adds_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeProcess(10, cwd=None, cwd_error=psutil.AccessDenied(10)))
    found, notes = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]
    assert found[0].cwd is None
    assert any("Working directory denied" in n.message for n in notes)


def test_absent_cwd_without_denial_produces_no_note(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeProcess(10, cwd=None))
    found, notes = mod.discover_processes(Config())
    assert found[0].cwd is None
    assert notes == []


def test_process_without_a_start_time_is_skipped_not_faked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_time is the pid-reuse guard, so a process without one cannot be reported."""
    install(
        monkeypatch,
        FakeProcess(10),
        FakeProcess(11, create_time=None, create_time_error=psutil.AccessDenied(11)),
    )
    found, notes = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]
    assert any("no start time" in n.message and "11" in n.message for n in notes)


def test_start_time_is_refetched_when_the_bulk_read_omits_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    class Refetchable(FakeProcess):
        """psutil returns None for an attribute it could not read in bulk."""

        def as_dict(self, attrs: Any = None, ad_value: Any = None) -> dict[str, Any]:
            data = super().as_dict(attrs=attrs, ad_value=ad_value)
            data["create_time"] = None
            return data

        def create_time(self) -> float:
            return 1_780_000_123.0

    install(monkeypatch, Refetchable(10))
    found, notes = mod.discover_processes(Config())
    assert found[0].create_time == 1_780_000_123.0
    assert notes == []


# --------------------------------------------------------------------------- redaction


def test_command_lines_are_redacted_before_they_reach_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-ant-api03-NOTAREALKEY0000000000000000"
    install(
        monkeypatch,
        FakeProcess(10, cmdline=("claude", "--api-key", secret, "--verbose")),
    )
    found, _ = mod.discover_processes(Config())
    assert secret not in " ".join(found[0].cmdline)
    assert REDACTED in found[0].cmdline
    assert secret not in repr(found[0])


def test_inline_secret_shapes_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(
            10, cmdline=("claude", "--resume", "ANTHROPIC_API_KEY=sk-ant-0123456789abcdefghij")
        ),
    )
    found, _ = mod.discover_processes(Config())
    assert "sk-ant-0123456789abcdefghij" not in " ".join(found[0].cmdline)


# --------------------------------------------------------------------------- tree context


def test_mcp_helper_child_is_kept_but_is_not_a_root(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10, name="claude", cmdline=("claude",)),
        FakeProcess(
            11,
            ppid=10,
            name="node",
            exe="/usr/bin/node",
            cmdline=("node", "/home/dev/.claude/mcp-servers/people/server.mjs"),
        ),
    )
    found = by_pid(mod.discover_processes(Config())[0])
    assert found[10].is_agent_root is True
    assert found[11].is_agent_root is False
    assert found[11].provider_hint == "claude"


def test_ordinary_child_of_an_agent_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10, name="claude", cmdline=("claude",)),
        FakeProcess(11, ppid=10, name="git", exe="/usr/bin/git", cmdline=("git", "status")),
    )
    found, _ = mod.discover_processes(Config())
    assert [p.pid for p in found] == [10]


def test_helper_with_no_agent_ancestor_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(
            11,
            ppid=1,
            name="node",
            exe="/usr/bin/node",
            cmdline=("node", "/opt/some/mcp-server.js"),
        ),
    )
    found, _ = mod.discover_processes(Config())
    assert found == []


def test_nested_agent_is_not_reported_as_a_root(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        FakeProcess(10, name="claude", cmdline=("claude",)),
        FakeProcess(11, ppid=10, name="claude", cmdline=("claude", "-p", "sub-task")),
    )
    found = by_pid(mod.discover_processes(Config())[0])
    assert found[10].is_agent_root is True
    assert found[11].is_agent_root is False


def test_a_pid_cycle_does_not_hang_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process table read piecemeal can contain a parent loop; it must terminate."""
    install(
        monkeypatch,
        FakeProcess(10, ppid=11, name="claude", cmdline=("claude",)),
        FakeProcess(11, ppid=10, name="claude", cmdline=("claude",)),
    )
    found, _ = mod.discover_processes(Config())
    assert sorted(p.pid for p in found) == [10, 11]


# --------------------------------------------------------------------------- platform


def test_wsl_emits_a_visibility_limitation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "is_wsl", lambda: True)
    install(monkeypatch, FakeProcess(10))
    _, notes = mod.discover_processes(Config())
    assert notes[0].level == "limitation"
    assert notes[0].scope == "processes"
    assert "WSL" in notes[0].message
    assert "Windows" in notes[0].message


def test_no_wsl_note_off_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeProcess(10))
    _, notes = mod.discover_processes(Config())
    assert not any("WSL" in n.message for n in notes)


def test_empty_machine_is_a_valid_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch)
    found, notes = mod.discover_processes(Config())
    assert found == []
    assert notes == []


@pytest.mark.live
def test_real_process_table_can_be_scanned() -> None:
    found, notes = mod.discover_processes(Config())
    assert isinstance(found, list)
    assert all(p.create_time > 0 for p in found)
    assert all(isinstance(n.level, str) for n in notes)
