"""Working-copy facts for one worktree.

Read with ``git status --porcelain=v2 --branch -z``. Three deliberate choices:

``--porcelain=v2``
    Version 1 collapses the index and working-tree columns in ways that make "staged" and
    "modified" hard to separate; version 2 states both explicitly and adds the branch
    header that carries ahead/behind.
``-z``
    Paths are emitted raw and NUL-terminated, so a filename containing a space, a quote or
    a newline parses correctly instead of quietly corrupting the file list.
``error``, never a silent zero
    If git cannot be read for a worktree, :class:`~rollcall.model.WorkingState` carries the
    reason. Reporting an unreadable worktree as having no changes would hide precisely the
    case this tool exists to find -- work sitting somewhere nobody is looking.

Ahead/behind comes from the branch header when an upstream is configured. Agent worktrees
frequently have no upstream, so there is a second path: count against the repository's
default branch with ``rev-list --left-right --count``. That answer is real but it is
measured against a different thing, so it is labelled ``DERIVED`` and carries a note saying
which branch it used.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Sequence
from datetime import datetime

from ..model import WorkingState
from ..provenance import SRC_GIT, Observed, derived, observed, unavailable
from .gitcmd import run_git
from .roots import is_strict_ancestor, path_key

_DETACHED = "(detached)"
_INITIAL = "(initial)"


@dataclasses.dataclass(frozen=True)
class StatusInfo:
    """The parsed content of one ``status --porcelain=v2 --branch`` stream."""

    branch: str | None = None
    oid: str | None = None
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    staged: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()
    unmerged: tuple[str, ...] = ()
    is_detached: bool = False
    is_initial: bool = False


def parse_status_porcelain_v2(text: str) -> StatusInfo:
    """Parse the NUL-separated v2 stream.

    Entry kinds: ``1`` ordinary change, ``2`` rename or copy (which carries a second path),
    ``u`` unmerged, ``?`` untracked, ``!`` ignored. The ``XY`` field is two characters: X is
    the index against HEAD (staged), Y is the working tree against the index (modified).
    ``.`` means unchanged in that column.
    """
    fields = text.split("\x00")
    branch: str | None = None
    oid: str | None = None
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    is_detached = False
    is_initial = False
    staged: list[str] = []
    modified: list[str] = []
    untracked: list[str] = []
    unmerged: list[str] = []

    index = 0
    while index < len(fields):
        record = fields[index]
        index += 1
        if not record:
            continue
        if record.startswith("# "):
            key, _, value = record[2:].partition(" ")
            value = value.strip()
            if key == "branch.head":
                if value == _DETACHED:
                    is_detached = True
                else:
                    branch = value or None
            elif key == "branch.oid":
                if value == _INITIAL:
                    is_initial = True
                else:
                    oid = value or None
            elif key == "branch.upstream":
                upstream = value or None
            elif key == "branch.ab":
                ahead, behind = _parse_ab(value)
            continue

        kind = record[0]
        if kind == "?":
            untracked.append(record[2:])
        elif kind == "!":
            continue
        elif kind in ("1", "2"):
            parts = record.split(" ", 8)
            if len(parts) < 9:
                continue
            xy, path = parts[1], parts[8]
            if kind == "2":
                # The rename score is glued to the front of the path field, and the source
                # path follows as its own NUL-terminated field.
                _, _, path = path.partition(" ")
                if index < len(fields):
                    index += 1
            if not path:
                continue
            if xy[0] not in (".", "?"):
                staged.append(path)
            if len(xy) > 1 and xy[1] not in (".", "?"):
                modified.append(path)
        elif kind == "u":
            parts = record.split(" ", 10)
            if len(parts) >= 11 and parts[10]:
                unmerged.append(parts[10])

    return StatusInfo(
        branch=branch,
        oid=oid,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        staged=tuple(staged),
        modified=tuple(modified),
        untracked=tuple(untracked),
        unmerged=tuple(unmerged),
        is_detached=is_detached,
        is_initial=is_initial,
    )


def _without_nested(
    path: str, untracked: tuple[str, ...], nested: Sequence[str], timeout_s: float
) -> tuple[str, ...]:
    """Drop untracked entries that are only the repository's other worktrees.

    git shows a worktree inside this one as an untracked directory, and collapses it into the
    topmost one: ``.claude/`` for ``.claude/worktrees/x``. Each worktree is reported on its own,
    so here it is not work that somebody left. A collapsed directory is opened to see whether it
    holds anything else, and stays when it does or when that cannot be told.
    """
    inside = {path_key(other) for other in nested}
    kept: list[str] = []
    for entry in untracked:
        key = path_key(os.path.join(path, entry))
        if key in inside:
            continue
        if entry.endswith("/") and any(is_strict_ancestor(key, other) for other in inside):
            listed = run_git(
                [
                    "status",
                    "--porcelain=v2",
                    "-z",
                    "--untracked-files=all",
                    "--",
                    f":(literal){entry}",
                ],
                cwd=path,
                timeout_s=timeout_s,
            )
            files = parse_status_porcelain_v2(listed.stdout).untracked if listed.ok else (entry,)
            if all(path_key(os.path.join(path, file)) in inside for file in files):
                continue
        kept.append(entry)
    return tuple(kept)


def read_working_state(
    path: str,
    *,
    default_branch: str | None,
    timeout_s: float,
    exists: bool | None = None,
    nested: Sequence[str] = (),
) -> WorkingState:
    """Read one worktree's working state, or say why it could not be read.

    ``nested`` names the repository's other worktrees, which are not changes in this one.
    """
    on_disk = _is_dir(path) if exists is None else exists
    if not on_disk:
        return WorkingState(
            error=f"worktree directory is not on disk: {path}",
            ahead=unavailable(SRC_GIT, "worktree directory is missing"),
            behind=unavailable(SRC_GIT, "worktree directory is missing"),
            base_branch=unavailable(SRC_GIT, "worktree directory is missing"),
            last_commit_at=unavailable(SRC_GIT, "worktree directory is missing"),
        )

    result = run_git(["status", "--porcelain=v2", "--branch", "-z"], cwd=path, timeout_s=timeout_s)
    if not result.ok:
        reason = result.error or "git status failed"
        return WorkingState(
            error=reason,
            ahead=unavailable(SRC_GIT, reason),
            behind=unavailable(SRC_GIT, reason),
            base_branch=unavailable(SRC_GIT, reason),
            last_commit_at=unavailable(SRC_GIT, reason),
        )

    info = parse_status_porcelain_v2(result.stdout)
    modified = tuple(dict.fromkeys((*info.modified, *info.unmerged)))
    ahead, behind, base = _distance(path, info, default_branch, timeout_s)
    return WorkingState(
        dirty_files=modified,
        staged_files=info.staged,
        untracked_files=_without_nested(path, info.untracked, nested, timeout_s),
        ahead=ahead,
        behind=behind,
        base_branch=base,
        last_commit_at=_last_commit_at(path, info, timeout_s),
    )


def _distance(
    path: str, info: StatusInfo, default_branch: str | None, timeout_s: float
) -> tuple[Observed[int], Observed[int], Observed[str]]:
    """Ahead/behind plus the branch it was measured against."""
    if info.upstream and info.ahead is not None and info.behind is not None:
        note = f"relative to upstream {info.upstream}"
        return (
            observed(info.ahead, SRC_GIT, note),
            observed(info.behind, SRC_GIT, note),
            observed(info.upstream, SRC_GIT, "tracking branch"),
        )

    if (
        default_branch
        and not default_branch.startswith("-")
        and info.branch
        and default_branch != info.branch
        and not info.is_initial
    ):
        counted = run_git(
            ["rev-list", "--left-right", "--count", f"{default_branch}...HEAD"],
            cwd=path,
            timeout_s=timeout_s,
        )
        if counted.ok:
            parts = counted.stdout.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                note = f"no upstream configured; counted against the local branch {default_branch}"
                return (
                    derived(int(parts[1]), SRC_GIT, note),
                    derived(int(parts[0]), SRC_GIT, note),
                    derived(default_branch, SRC_GIT, note),
                )

    reason = "no upstream branch is configured for this worktree"
    return (
        unavailable(SRC_GIT, reason),
        unavailable(SRC_GIT, reason),
        unavailable(SRC_GIT, reason),
    )


def _last_commit_at(path: str, info: StatusInfo, timeout_s: float) -> Observed[datetime]:
    if info.is_initial:
        return unavailable(SRC_GIT, "branch has no commits yet")
    result = run_git(["log", "-1", "--format=%cI"], cwd=path, timeout_s=timeout_s)
    stamp = result.stdout.strip()
    if not result.ok or not stamp:
        return unavailable(SRC_GIT, result.error or "no commit date available")
    try:
        # Newer git writes UTC as "Z", which Python 3.10 cannot parse.
        text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
        return observed(datetime.fromisoformat(text), SRC_GIT)
    except ValueError:
        return unavailable(SRC_GIT, f"unparseable commit date {stamp!r}")


def _parse_ab(value: str) -> tuple[int | None, int | None]:
    """``+2 -1`` -> ``(2, 1)``."""
    ahead: int | None = None
    behind: int | None = None
    for token in value.split():
        if token.startswith("+") and token[1:].isdigit():
            ahead = int(token[1:])
        elif token.startswith("-") and token[1:].isdigit():
            behind = int(token[1:])
    return ahead, behind


def _is_dir(path: str) -> bool:
    try:
        return os.path.isdir(path)
    except OSError:
        return False
