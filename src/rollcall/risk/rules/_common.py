"""Helpers shared by more than one rule.

Pure by construction, like everything else in this package: no clock, no filesystem, no
network, no subprocess. Anything time-relative is computed against ``Snapshot.created_at``,
which is the only "now" this layer is allowed to know about.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from ...model import Ownership, OwnershipState, Snapshot, Worktree

LIVE_OWNERSHIP_STATES = frozenset(
    {OwnershipState.ACTIVE, OwnershipState.IDLE, OwnershipState.SHARED}
)
"""States that assert a live owner. UNCLAIMED and UNKNOWN deliberately are not here:
UNKNOWN means the correlator could not tell, which is not the same as nobody being there."""

EVIDENCE_FILE_LIMIT = 6
"""How many file names a single evidence line will name before summarising the rest.
Evidence has to be auditable *and* readable; an evidence line with 400 paths in it is
neither."""


def has_live_owner(ownership: Ownership | None) -> bool:
    """True only when a live process is asserted to own the worktree.

    ``owner_alive is False`` overrides the state: a record that names a dead pid is not a
    live owner however the state field was filled in.
    """
    if ownership is None:
        return False
    if ownership.owner_alive is False:
        return False
    return ownership.state in LIVE_OWNERSHIP_STATES


def leaf(path: str) -> str:
    """The last path segment, for titles. Never used for comparison."""
    cleaned = path.replace("\\", "/").rstrip("/")
    return cleaned.rsplit("/", 1)[-1] or path


def repo_relative(worktree_path: str, file_path: str) -> str:
    """Normalise a changed-file path so two worktrees can be compared.

    Paths are compared repo-relative, never absolute: two worktrees of the same repository
    hold the same file at two different absolute paths, so comparing absolute paths would
    find no collisions at all.
    """
    path = file_path.replace("\\", "/").strip()
    root = worktree_path.replace("\\", "/").rstrip("/")
    if root and path.startswith(f"{root}/"):
        path = path[len(root) + 1 :]
    while path.startswith("./"):
        path = path[2:]
    return path


def changed_paths(worktree: Worktree) -> tuple[str, ...]:
    """Every uncommitted path in a worktree, repo-relative, deduplicated, sorted."""
    state = worktree.state
    raw = (*state.dirty_files, *state.staged_files, *state.untracked_files)
    return tuple(sorted({repo_relative(worktree.path, p) for p in raw if p.strip()}))


def bounded_list(paths: Sequence[str], limit: int = EVIDENCE_FILE_LIMIT) -> str:
    """A deterministic, length-capped rendering of a set of paths."""
    ordered = sorted(paths)
    shown = ordered[:limit]
    remaining = len(ordered) - len(shown)
    text = ", ".join(shown) if shown else "(none)"
    return f"{text} (+{remaining} more)" if remaining > 0 else text


def age_days(created_at: datetime, then: datetime) -> float | None:
    """Days between ``then`` and the snapshot's own timestamp.

    Returns None when the two timestamps cannot be compared (one aware, one naive) rather
    than raising: a mixed-awareness timestamp from a collector is a reason to say nothing,
    not a reason to crash the engine.
    """
    if (created_at.tzinfo is None) != (then.tzinfo is None):
        return None
    return (created_at - then).total_seconds() / 86400.0


def describe_claim(ownership: Ownership) -> str:
    """The ownership record itself, rendered as one auditable evidence line."""
    return (
        f"ownership: state={ownership.state.value} basis={ownership.basis.value} "
        f"confidence={ownership.confidence:.2f} owner_alive={ownership.owner_alive} "
        f"provider={ownership.provider} session={ownership.session_id} pid={ownership.pid}"
    )


def describe_session(snapshot: Snapshot, claimant: str) -> str:
    """A named claimant, resolved against the snapshot's own session list where possible.

    ``Ownership.competing`` is typed as session ids, but the correlator writes a
    human-readable label there for claimants it has already described. An entry that does not
    resolve is therefore passed through as written rather than wrapped in a second "session"
    prefix -- the claimant is still named, which is what the evidence is for.
    """
    session = snapshot.session_by_id(claimant)
    if session is None:
        return f"claimant: {claimant}"
    return (
        f"session {claimant}: provider={session.provider} kind={session.kind.value} "
        f"state={session.state.value} pid={session.pid.render()} cwd={session.cwd.render()}"
    )


def describe_worktree(worktree: Worktree) -> str:
    """Path plus branch, the two facts every worktree-scoped risk should cite."""
    return (
        f"worktree {worktree.path}: branch={worktree.branch.render()} head={worktree.head.render()}"
    )
