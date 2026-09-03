"""Liveness, and specifically its pid-reuse guard.

An orphan check that trusts a bare pid reports dead agents as alive, which hides the exact
finding this tool exists to produce. So the test that matters most here is the fabricated
one: a pid that is real, and a start time that is not the one it was recorded with.
"""

from __future__ import annotations

import os
from typing import Any

import psutil
import pytest

from rollcall.discovery import is_alive
from rollcall.discovery import processes as mod
from rollcall.discovery.processes import CREATE_TIME_TOLERANCE_S


class FakeLiveProcess:
    def __init__(
        self,
        create_time: float = 1_780_000_000.0,
        *,
        status: str = psutil.STATUS_RUNNING,
        running: bool = True,
        status_error: BaseException | None = None,
        create_time_error: BaseException | None = None,
    ) -> None:
        self._create_time = create_time
        self._status = status
        self._running = running
        self._status_error = status_error
        self._create_time_error = create_time_error

    def status(self) -> str:
        if self._status_error is not None:
            raise self._status_error
        return self._status

    def is_running(self) -> bool:
        return self._running

    def create_time(self) -> float:
        if self._create_time_error is not None:
            raise self._create_time_error
        return self._create_time


def patch_process(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    def factory(pid: int) -> Any:
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(mod.psutil, "Process", factory)


# --------------------------------------------------------------------------- pid reuse


def test_matching_create_time_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, FakeLiveProcess(create_time=1_780_000_000.0))
    assert is_alive(4242, 1_780_000_000.0) is True


def test_fabricated_create_time_is_not_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pid is live, but it is not the process that was recorded: something inherited
    the number. Reporting True here would resurrect a dead agent."""
    patch_process(monkeypatch, FakeLiveProcess(create_time=1_790_000_000.0))
    assert is_alive(4242, 1_780_000_000.0) is False


@pytest.mark.parametrize("skew", [0.0, 0.5, CREATE_TIME_TOLERANCE_S, -CREATE_TIME_TOLERANCE_S])
def test_rounding_skew_within_tolerance_is_still_alive(
    monkeypatch: pytest.MonkeyPatch, skew: float
) -> None:
    patch_process(monkeypatch, FakeLiveProcess(create_time=1_780_000_000.0 + skew))
    assert is_alive(4242, 1_780_000_000.0) is True


@pytest.mark.parametrize(
    "skew", [CREATE_TIME_TOLERANCE_S + 0.01, -(CREATE_TIME_TOLERANCE_S + 0.01)]
)
def test_skew_beyond_tolerance_is_dead(monkeypatch: pytest.MonkeyPatch, skew: float) -> None:
    patch_process(monkeypatch, FakeLiveProcess(create_time=1_780_000_000.0 + skew))
    assert is_alive(4242, 1_780_000_000.0) is False


def test_without_a_create_time_a_live_pid_is_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, FakeLiveProcess())
    assert is_alive(4242) is True


# --------------------------------------------------------------------------- absence


def test_missing_process_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, psutil.NoSuchProcess(4242))
    assert is_alive(4242, 1_780_000_000.0) is False
    assert is_alive(4242) is False


def test_zombie_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, FakeLiveProcess(status=psutil.STATUS_ZOMBIE))
    assert is_alive(4242, 1_780_000_000.0) is False


def test_unverifiable_create_time_is_reported_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    """AccessDenied on the start time means identity cannot be confirmed. The architecture
    chose the visible, auditable error over the silent one."""
    patch_process(monkeypatch, FakeLiveProcess(create_time_error=psutil.AccessDenied(4242)))
    assert is_alive(4242, 1_780_000_000.0) is False


def test_denied_status_does_not_block_an_identity_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """status() is a courtesy; the create_time match is the real answer."""
    patch_process(
        monkeypatch,
        FakeLiveProcess(create_time=1_780_000_000.0, status_error=psutil.AccessDenied(4242)),
    )
    assert is_alive(4242, 1_780_000_000.0) is True


def test_stopped_running_flag_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, FakeLiveProcess(running=False))
    assert is_alive(4242) is False


@pytest.mark.parametrize("pid", [0, -1, -4242])
def test_non_positive_pids_are_never_alive(pid: int) -> None:
    assert is_alive(pid) is False


def test_os_error_is_dead_not_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_process(monkeypatch, OSError("procfs went away"))
    assert is_alive(4242, 1_780_000_000.0) is False


# --------------------------------------------------------------------------- self check


def test_this_interpreter_is_alive_by_its_own_start_time() -> None:
    """No agent required and no flakiness available: the process is this test run."""
    pid = os.getpid()
    create_time = psutil.Process(pid).create_time()
    assert is_alive(pid) is True
    assert is_alive(pid, create_time) is True
    assert is_alive(pid, create_time + 3600.0) is False
    assert is_alive(pid, create_time - 3600.0) is False
