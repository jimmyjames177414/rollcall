"""``git worktree list --porcelain``: parsed as the machine format it is.

The human-readable form of ``git worktree list`` is column-aligned prose and annotates
worktrees with bracketed suffixes; parsing it with a regular expression breaks on a branch
name containing a space and silently loses the annotations. The porcelain form is a
record-per-worktree key/value stream and is the only form read here.

The annotations matter individually:

``bare``
    No working tree at all. Nothing can be dirty and nobody can own it.
``detached``
    HEAD points at a commit, not a branch. ``branch`` is unavailable, not empty.
``locked``
    A human or a tool asked git not to remove this worktree automatically.
``prunable``
    **git itself has lost the directory.** This is a cheap orphan signal and it is *not*
    ownership: prunable means git cannot find the working tree, UNCLAIMED means no live
    agent holds it. The two are independent and a worktree can be either, both or neither.
"""

from __future__ import annotations

import dataclasses
import os

from ..model import WorkingState, Worktree
from ..provenance import SRC_GIT, observed, unavailable
from .gitcmd import GitResult, run_git

_BRANCH_PREFIX = "refs/heads/"


@dataclasses.dataclass(frozen=True)
class WorktreeRecord:
    """One record of ``git worktree list --porcelain``, before any git state is read."""

    path: str
    head: str | None = None
    branch: str | None = None
    is_bare: bool = False
    is_detached: bool = False
    is_locked: bool = False
    lock_reason: str | None = None
    is_prunable: bool = False
    prune_reason: str | None = None
    is_primary: bool = False


def parse_worktree_porcelain(text: str) -> list[WorktreeRecord]:
    """Parse the porcelain stream into records, in the order git emitted them.

    git lists the main worktree first, which is how ``is_primary`` is decided.
    """
    records: list[WorktreeRecord] = []
    current: dict[str, object] | None = None

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        path = str(current.get("path", ""))
        if path:
            records.append(
                WorktreeRecord(
                    path=path,
                    head=_opt_str(current.get("head")),
                    branch=_opt_str(current.get("branch")),
                    is_bare=bool(current.get("bare")),
                    is_detached=bool(current.get("detached")),
                    is_locked=bool(current.get("locked")),
                    lock_reason=_opt_str(current.get("lock_reason")),
                    is_prunable=bool(current.get("prunable")),
                    prune_reason=_opt_str(current.get("prune_reason")),
                    is_primary=not records,
                )
            )
        current = None

    for raw in text.replace("\x00", "\n").splitlines():
        line = raw.rstrip("\r")
        if not line.strip():
            flush()
            continue
        key, _, value = line.partition(" ")
        value = value.strip()
        if key == "worktree":
            flush()
            current = {"path": value}
        elif current is None:
            continue
        elif key == "HEAD":
            current["head"] = value or None
        elif key == "branch":
            current["branch"] = (
                value[len(_BRANCH_PREFIX) :] if value.startswith(_BRANCH_PREFIX) else value
            )
        elif key == "bare":
            current["bare"] = True
        elif key == "detached":
            current["detached"] = True
        elif key == "locked":
            current["locked"] = True
            current["lock_reason"] = value or None
        elif key == "prunable":
            current["prunable"] = True
            current["prune_reason"] = value or None
    flush()
    return records


def list_worktrees(probe_dir: str, timeout_s: float) -> tuple[list[WorktreeRecord], GitResult]:
    """Ask git for every worktree of the repository containing ``probe_dir``."""
    result = run_git(["worktree", "list", "--porcelain"], cwd=probe_dir, timeout_s=timeout_s)
    if not result.ok:
        return [], result
    # git writes "/" on Windows too. Everything else here, and the reader, has "\\".
    records = [
        dataclasses.replace(r, path=r.path.replace("/", os.sep))
        for r in parse_worktree_porcelain(result.stdout)
    ]
    return records, result


def build_worktree(record: WorktreeRecord, repo_root: str, state: WorkingState) -> Worktree:
    """Turn one porcelain record plus its working state into the shared model type."""
    exists = _is_dir(record.path)
    if record.branch:
        branch = observed(record.branch, SRC_GIT)
    elif record.is_detached:
        branch = unavailable(SRC_GIT, "detached HEAD")
    elif record.is_bare:
        branch = unavailable(SRC_GIT, "bare repository")
    else:
        branch = unavailable(SRC_GIT, "git reported no branch for this worktree")

    head = (
        observed(record.head, SRC_GIT)
        if record.head
        else unavailable(SRC_GIT, "no commit checked out")
    )
    return Worktree(
        path=record.path,
        repo_root=repo_root,
        branch=branch,
        head=head,
        is_primary=record.is_primary,
        is_detached=record.is_detached,
        is_locked=record.is_locked,
        is_prunable=record.is_prunable,
        exists_on_disk=exists,
        state=state,
    )


def _is_dir(path: str) -> bool:
    try:
        return os.path.isdir(path)
    except OSError:
        return False


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)
