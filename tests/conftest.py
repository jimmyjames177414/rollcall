"""Shared fixtures. Owned by the principal architect.

Two kinds of thing live here:

1. **Builders** -- ``make_process``, ``make_session``, ``make_worktree`` ... Every model
   type has one, with defaults that produce a valid object. Implementation agents must use
   these rather than constructing model objects by hand, so that a change to the contract
   breaks one file instead of five.
2. **Deterministic git fixtures** -- real repositories built in ``tmp_path`` by real git
   commands. A tool whose entire job is reading git state cannot be tested against mocks.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rollcall.model import (
    SNAPSHOT_VERSION,
    AgentProcess,
    CollectionNote,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Repository,
    Session,
    SessionKind,
    SessionState,
    Snapshot,
    UsageMetric,
    WorkingState,
    Worktree,
)
from rollcall.provenance import Observed, Provenance, observed, reported, unavailable

T0 = datetime(2026, 9, 3, 12, 0, 0, tzinfo=timezone.utc)

# --------------------------------------------------------------------- builders


def make_process(
    pid: int = 1000,
    *,
    cwd: str | None = "/repo",
    name: str = "claude",
    create_time: float = 1_780_000_000.0,
    ppid: int | None = 999,
    cmdline: Sequence[str] = ("claude",),
    provider_hint: str | None = "claude",
    is_agent_root: bool = True,
) -> AgentProcess:
    return AgentProcess(
        pid=pid,
        ppid=ppid,
        name=name,
        exe=f"/usr/bin/{name}",
        cmdline=tuple(cmdline),
        cwd=cwd,
        create_time=create_time,
        provider_hint=provider_hint,
        is_agent_root=is_agent_root,
    )


def make_session(
    session_id: str = "sess-1",
    *,
    provider: str = "claude",
    cwd: str | None = "/repo",
    pid: int | None = 1000,
    kind: SessionKind = SessionKind.INTERACTIVE,
    state: SessionState = SessionState.WORKING,
    name: str = "demo-session",
    model: str | None = None,
    context_used: int | None = None,
    context_limit: int | None = None,
    started_at: datetime | None = T0,
) -> Session:
    src = "claude:agents-json"
    return Session(
        provider=provider,
        session_id=session_id,
        kind=kind,
        state=state,
        raw_state=state.value,
        name=reported(name, src),
        cwd=reported(cwd, src) if cwd is not None else unavailable(src),
        pid=reported(pid, src) if pid is not None else unavailable(src, "background session"),
        model=reported(model, src) if model is not None else unavailable(src),
        started_at=reported(started_at, src) if started_at else unavailable(src),
        last_activity=unavailable(src),
        context_used_tokens=(
            reported(context_used, src) if context_used is not None else unavailable(src)
        ),
        context_limit_tokens=(
            reported(context_limit, src) if context_limit is not None else unavailable(src)
        ),
        source=src,
    )


def make_working_state(
    *,
    dirty: Sequence[str] = (),
    staged: Sequence[str] = (),
    untracked: Sequence[str] = (),
    ahead: int | None = 0,
    behind: int | None = 0,
    base: str | None = "main",
    error: str | None = None,
) -> WorkingState:
    return WorkingState(
        dirty_files=tuple(dirty),
        staged_files=tuple(staged),
        untracked_files=tuple(untracked),
        ahead=observed(ahead, "git") if ahead is not None else unavailable("git"),
        behind=observed(behind, "git") if behind is not None else unavailable("git"),
        base_branch=observed(base, "git") if base else unavailable("git"),
        error=error,
    )


def make_worktree(
    path: str = "/repo",
    *,
    repo_root: str = "/repo",
    branch: str | None = "main",
    head: str = "a" * 40,
    is_primary: bool = True,
    state: WorkingState | None = None,
    is_prunable: bool = False,
    exists_on_disk: bool = True,
) -> Worktree:
    return Worktree(
        path=path,
        repo_root=repo_root,
        branch=observed(branch, "git") if branch else unavailable("git", "detached HEAD"),
        head=observed(head, "git"),
        is_primary=is_primary,
        is_prunable=is_prunable,
        exists_on_disk=exists_on_disk,
        state=state or make_working_state(),
    )


def make_repository(
    root: str = "/repo", *, name: str = "repo", default: str = "main"
) -> Repository:
    return Repository(root=root, name=name, default_branch=observed(default, "git"))


def make_ownership(
    worktree_path: str = "/repo",
    *,
    state: OwnershipState = OwnershipState.ACTIVE,
    provider: str | None = "claude",
    session_id: str | None = "sess-1",
    pid: int | None = 1000,
    basis: OwnershipBasis = OwnershipBasis.PROVIDER_REPORTED_CWD,
    owner_alive: bool | None = True,
    confidence: float = 0.95,
    competing: Sequence[str] = (),
    explanation: str = "",
) -> Ownership:
    return Ownership(
        worktree_path=worktree_path,
        state=state,
        provider=provider,
        session_id=session_id,
        pid=pid,
        basis=basis,
        owner_alive=owner_alive,
        confidence=confidence,
        competing=tuple(competing),
        explanation=explanation,
    )


def make_usage(
    name: str = "input_tokens",
    *,
    provider: str = "claude",
    value: Observed[float] | None = None,
    unit: str = "tokens",
    window: str = "session",
    scope: str | None = None,
) -> UsageMetric:
    return UsageMetric(
        provider=provider,
        name=name,
        value=value if value is not None else reported(1000.0, "claude:session-file"),
        unit=unit,
        window=window,
        scope=scope,
    )


def make_snapshot(
    *,
    processes: Sequence[AgentProcess] = (),
    sessions: Sequence[Session] = (),
    repositories: Sequence[Repository] = (),
    worktrees: Sequence[Worktree] = (),
    ownerships: Sequence[Ownership] = (),
    usage: Sequence[UsageMetric] = (),
    risks: Sequence[object] = (),
    capabilities: Sequence[ProviderCapabilities] = (),
    notes: Sequence[CollectionNote] = (),
    is_demo: bool = False,
    created_at: datetime = T0,
) -> Snapshot:
    return Snapshot(
        version=SNAPSHOT_VERSION,
        created_at=created_at,
        host="test-host",
        platform="linux-x86_64",
        tool_version="0.1.0",
        processes=tuple(processes),
        sessions=tuple(sessions),
        repositories=tuple(repositories),
        worktrees=tuple(worktrees),
        ownerships=tuple(ownerships),
        usage=tuple(usage),
        risks=tuple(risks),  # type: ignore[arg-type]
        capabilities=tuple(capabilities),
        notes=tuple(notes),
        is_demo=is_demo,
    )


@pytest.fixture
def builders() -> dict[str, Callable[..., object]]:
    return {
        "process": make_process,
        "session": make_session,
        "worktree": make_worktree,
        "working_state": make_working_state,
        "repository": make_repository,
        "ownership": make_ownership,
        "usage": make_usage,
        "snapshot": make_snapshot,
    }


# ------------------------------------------------------------ real git fixtures

GIT = shutil.which("git")
requires_git = pytest.mark.skipif(GIT is None, reason="git not installed")


def _git(cwd: Path, *args: str) -> str:
    assert GIT is not None
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "HOME": str(cwd),
        "PATH": "/usr/bin:/bin:/usr/local/bin",
    }
    return subprocess.run(
        [GIT, *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real repository with one commit on ``main``."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("hello\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial")
    return root


@pytest.fixture
def git_repo_with_worktrees(git_repo: Path) -> Path:
    """One repo, three worktrees: clean, dirty, and dirty-with-commits-ahead.

    This is the fixture the ownership and risk layers are tested against. It is built with
    real git so that ``git worktree list --porcelain`` output is genuine.
    """
    (git_repo / "src.txt").write_text("v1\n")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "add src")

    wt_root = git_repo.parent / "wt"
    wt_root.mkdir(exist_ok=True)

    _git(git_repo, "worktree", "add", "-q", "-b", "feature/clean", str(wt_root / "clean"))

    dirty = wt_root / "dirty"
    _git(git_repo, "worktree", "add", "-q", "-b", "feature/dirty", str(dirty))
    (dirty / "src.txt").write_text("v2-uncommitted\n")
    (dirty / "new.txt").write_text("untracked\n")

    ahead = wt_root / "ahead"
    _git(git_repo, "worktree", "add", "-q", "-b", "feature/ahead", str(ahead))
    (ahead / "src.txt").write_text("v3\n")
    _git(ahead, "add", "-A")
    _git(ahead, "commit", "-qm", "ahead by one")
    (ahead / "wip.txt").write_text("wip\n")
    return git_repo


@pytest.fixture
def stale_time() -> datetime:
    return T0 - timedelta(days=9)


__all__ = [
    "T0",
    "Provenance",
    "make_ownership",
    "make_process",
    "make_repository",
    "make_session",
    "make_snapshot",
    "make_usage",
    "make_working_state",
    "make_worktree",
    "requires_git",
]
