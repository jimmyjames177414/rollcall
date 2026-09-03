"""The single place in rollcall where a git subprocess is started.

Centralised for one reason, and it is the most important line in the codebase: **every
invocation carries ``--no-optional-locks``**. rollcall reads working directories that live
agents are actively using. A plain ``git status`` may take ``index.lock`` and refresh the
on-disk index, which would make this tool actively harmful to a running agent rather than
merely useless. A call site cannot forget the flag because a call site never builds the
argv -- :func:`run_git` does.

The second job of this module is a runtime allowlist. ``git`` is one binary with both read
and write subcommands, so "read-only" is a property of the invocation, not of the
executable. :func:`run_git` refuses anything not on :data:`ALLOWED_INVOCATIONS`, so a
write-capable invocation raises here instead of running. That is defence in depth behind
``tests/test_readonly_guarantee.py``, which greps the source; the source grep can be fooled
by a computed argument, this cannot.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from ..errors import ContractError

NO_OPTIONAL_LOCKS = "--no-optional-locks"
"""Never remove. See the module docstring."""

ALLOWED_INVOCATIONS: dict[str, frozenset[str] | None] = {
    # subcommand -> None (every form is read-only) | the set the next argument must be in
    "rev-parse": None,
    "rev-list": None,
    "status": None,
    "log": None,
    "for-each-ref": None,
    "worktree": frozenset({"list"}),
    "config": frozenset({"--get", "--get-all", "--get-regexp", "--list"}),
}
"""Read-only invocations rollcall is permitted to make.

``worktree`` and ``config`` are on the list with a required second argument because both
subcommands have write forms (``worktree add``, ``config --replace-all``). Anything absent
from this table is refused, so adding a new git call is a deliberate, reviewable act.
"""


@dataclasses.dataclass(frozen=True)
class GitResult:
    """Outcome of one git invocation. Failure is data, never an exception: an unreadable
    repository is a ``CollectionNote``, not a traceback."""

    ok: bool
    stdout: str
    stderr: str
    returncode: int
    error: str | None = None
    """Human-readable reason, set exactly when ``ok`` is False."""

    timed_out: bool = False
    """True when the wall-clock budget was spent. Distinct from a git failure: a repository
    that is slow to read is a limitation worth reporting, while a directory that is simply
    not a repository is the ordinary case and worth nothing."""

    def lines(self) -> list[str]:
        return [ln for ln in self.stdout.splitlines() if ln]


def git_executable() -> str | None:
    """Absolute path to git, or None when it is not installed."""
    return shutil.which("git")


def run_git(
    args: Sequence[str], *, cwd: str | Path | None = None, timeout_s: float = 10.0
) -> GitResult:
    """Run one read-only git invocation.

    ``args`` starts with the subcommand; global flags are this function's business, not the
    caller's. ``timeout_s`` is a hard wall-clock budget -- exceeding it yields a failed
    ``GitResult`` so the caller can raise a note, never a hang.
    """
    assert_read_only(args)
    exe = git_executable()
    if exe is None:
        return GitResult(False, "", "", -1, "git is not installed or not on PATH")

    argv: list[str] = [exe, NO_OPTIONAL_LOCKS]
    if cwd is not None:
        argv += ["-C", str(cwd)]
    argv += [str(a) for a in args]

    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return GitResult(
            False, "", "", -1, f"git {args[0]} exceeded {timeout_s:g}s in {cwd}", timed_out=True
        )
    except OSError as exc:
        return GitResult(False, "", "", -1, f"git {args[0]} could not start: {exc}")

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    if proc.returncode != 0:
        first = next((ln.strip() for ln in stderr.splitlines() if ln.strip()), "")
        return GitResult(
            False, stdout, stderr, proc.returncode, first or f"git exited {proc.returncode}"
        )
    return GitResult(True, stdout, stderr, 0, None)


def assert_read_only(args: Sequence[str]) -> None:
    """Raise unless ``args`` is an allowlisted read-only invocation.

    Raising is correct here: a write-capable invocation reaching this point is a programming
    error in rollcall, not a condition the user can be in.
    """
    items = [str(a) for a in args]
    if not items:
        raise ContractError("git invocation with no subcommand")
    sub = items[0]
    if sub.startswith("-"):
        raise ContractError(
            f"git invocation must begin with a subcommand, got the flag {sub!r}; "
            "global flags are owned by run_git"
        )
    if sub not in ALLOWED_INVOCATIONS:
        raise ContractError(f"git subcommand {sub!r} is not on the read-only allowlist")
    required = ALLOWED_INVOCATIONS[sub]
    if required is None:
        return
    following = items[1] if len(items) > 1 else ""
    if following not in required:
        raise ContractError(
            f"git {sub} {following!r} is not a read-only form; expected one of {sorted(required)}"
        )


def _env() -> dict[str, str]:
    env = os.environ.copy()
    # The environment twin of --no-optional-locks, in case a future git grows a path that
    # honours only one of them.
    env["GIT_OPTIONAL_LOCKS"] = "0"
    # Never block waiting for a credential or a pager. rollcall makes no network call, but
    # a repository can be configured in ways that would try to.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_ASKPASS"] = ""
    return env
