"""Layer 2 -- repositories, worktrees, and the ownership join. OWNER: implementation agent 2.

Every git invocation must use ``--no-optional-locks``. This tool reads working directories
that live agents are actively using, and a read that contends for ``index.lock`` would make
it harmful rather than merely useless.
"""

from __future__ import annotations

from ..config import Config
from ..model import AgentProcess, CollectionNote, Ownership, Repository, Session, Worktree

__all__ = ["correlate_ownership", "discover_repositories"]


def discover_repositories(
    config: Config, processes: list[AgentProcess], sessions: list[Session]
) -> tuple[list[Repository], list[Worktree], list[CollectionNote]]:
    """Find repositories and every worktree of each, with working state.

    Candidate roots come from the config: the cwd, the working directory of every discovered
    process and session, and provider history. Each candidate is validated on disk before it
    is reported.
    """
    raise NotImplementedError


def correlate_ownership(
    worktrees: list[Worktree], sessions: list[Session], processes: list[AgentProcess]
) -> tuple[list[Ownership], list[CollectionNote]]:
    """The join. For every worktree, decide who owns it and whether they are alive.

    An ownership claim without a basis is forbidden. ``UNKNOWN`` is a correct answer and
    must be produced rather than guessed around.
    """
    raise NotImplementedError
