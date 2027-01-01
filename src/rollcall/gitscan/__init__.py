"""Layer 2 -- repositories, worktrees, and the ownership join. OWNER: implementation agent 2.

Every git invocation must use ``--no-optional-locks``. This tool reads working directories
that live agents are actively using, and a read that contends for ``index.lock`` would make
it harmful rather than merely useless.

The flag is not the responsibility of any call site here: :mod:`rollcall.gitscan.gitcmd` is
the only module that starts a git process, it prepends the flag itself, and it refuses any
invocation that is not on its read-only allowlist.
"""

from __future__ import annotations

import os

from ..config import Config
from ..model import (
    AgentProcess,
    CollectionNote,
    Ownership,
    Repository,
    Session,
    WorkingState,
    Worktree,
)
from ..provenance import SRC_GIT, unavailable
from .gitcmd import git_executable
from .ownership import correlate_ownership as _correlate_ownership
from .repos import RepoIdentity, build_repository, resolve_repo
from .roots import candidate_roots
from .status import read_working_state
from .worktrees import build_worktree, list_worktrees

__all__ = ["correlate_ownership", "discover_repositories"]

MAX_REPOSITORIES = 128
"""Upper bound on repositories examined in one scan. A machine with hundreds of checkouts
should produce a truncated answer plus a note, never an unbounded run."""


def discover_repositories(
    config: Config, processes: list[AgentProcess], sessions: list[Session]
) -> tuple[list[Repository], list[Worktree], list[CollectionNote]]:
    """Find repositories and every worktree of each, with working state.

    Candidate roots come from the config: the cwd, the working directory of every discovered
    process and session, and provider history. Each candidate is validated on disk before it
    is reported.
    """
    notes: list[CollectionNote] = []
    if git_executable() is None:
        return (
            [],
            [],
            [
                CollectionNote(
                    "limitation", "gitscan", "git is not installed, so no repository was examined"
                )
            ],
        )

    candidates, root_notes = candidate_roots(config, processes, sessions)
    notes.extend(root_notes)

    identities: dict[str, RepoIdentity] = {}
    for candidate in candidates:
        if len(identities) >= MAX_REPOSITORIES:
            notes.append(
                CollectionNote(
                    "limitation",
                    "gitscan",
                    f"stopped after {MAX_REPOSITORIES} repositories; the rest of the "
                    "candidate directories were not examined",
                )
            )
            break
        identity, limitation = resolve_repo(candidate.path, config.timeout_s)
        if limitation is not None:
            notes.append(CollectionNote("limitation", "gitscan", limitation))
        if identity is not None:
            identities.setdefault(identity.common_dir, identity)

    repositories: list[Repository] = []
    worktrees: list[Worktree] = []
    for identity in identities.values():
        records, result = list_worktrees(identity.probe_dir, config.timeout_s)
        if not records:
            notes.append(
                CollectionNote(
                    "error",
                    "gitscan",
                    f"could not list worktrees in {identity.probe_dir}: "
                    f"{result.error or 'no worktree reported'}",
                )
            )
            continue
        root = records[0].path
        repository = build_repository(root, identity.probe_dir, config.timeout_s)
        repositories.append(repository)
        base = repository.default_branch.value
        for record in records:
            worktrees.append(
                build_worktree(
                    record,
                    root,
                    _bare_state()
                    if record.is_bare
                    else read_working_state(
                        record.path,
                        default_branch=base,
                        timeout_s=config.timeout_s,
                        nested=[other.path for other in records if other is not record],
                    ),
                )
            )

    repositories.sort(key=lambda r: r.root)
    # On Windows git may give the main folder in another letter case than the rest.
    worktrees.sort(key=lambda w: (os.path.normcase(w.repo_root), os.path.normcase(w.path)))
    return repositories, worktrees, notes


def correlate_ownership(
    worktrees: list[Worktree], sessions: list[Session], processes: list[AgentProcess]
) -> tuple[list[Ownership], list[CollectionNote]]:
    """The join. For every worktree, decide who owns it and whether they are alive.

    An ownership claim without a basis is forbidden. ``UNKNOWN`` is a correct answer and
    must be produced rather than guessed around.
    """
    return _correlate_ownership(worktrees, sessions, processes)


def _bare_state() -> WorkingState:
    """A bare repository has no working tree, so there is nothing to be modified.

    That is a fact rather than a failure, so ``error`` stays unset and the numeric fields
    say UNAVAILABLE with the reason attached.
    """
    reason = "bare repository has no working tree"
    return WorkingState(
        ahead=unavailable(SRC_GIT, reason),
        behind=unavailable(SRC_GIT, reason),
        base_branch=unavailable(SRC_GIT, reason),
        last_commit_at=unavailable(SRC_GIT, reason),
    )
