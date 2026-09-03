"""Repository identity and metadata.

The hard part is not finding repositories, it is deciding when two directories are the same
one. A linked worktree looks like an independent repository from the outside: it has a
``.git`` entry, ``rev-parse`` works inside it, and its branch differs. Grouping by working
directory would therefore report one repository per worktree, which is precisely the
confusion rollcall exists to remove.

``git rev-parse --path-format=absolute --git-common-dir`` is the correct grouping key.
Every worktree of a repository -- main and linked alike -- resolves to the *same* common
directory, because that is where the shared object store and refs live. Two paths agree on
their common directory exactly when they belong to the same repository.
"""

from __future__ import annotations

import dataclasses
import os

from ..model import Repository
from ..provenance import SRC_GIT, Observed, estimated, observed, unavailable
from ..redact import redact
from .gitcmd import run_git
from .roots import path_key


@dataclasses.dataclass(frozen=True)
class RepoIdentity:
    """A repository, keyed by the thing all of its worktrees share."""

    common_dir: str
    """Canonicalised ``--git-common-dir``. The de-duplication key."""

    probe_dir: str
    """A directory git is known to work from, used for subsequent invocations."""


def resolve_repo(path: str, timeout_s: float) -> tuple[RepoIdentity | None, str | None]:
    """Identify the repository containing ``path``.

    Returns ``(identity, limitation)``. A directory that is simply not a repository is the
    ordinary case and yields ``(None, None)``: most candidates are not repositories and
    saying so about each would be noise. A directory that could not be *read* in the time
    allowed yields a reason, because silently dropping a repository the scan ran out of
    budget on would look identical to that repository not existing.
    """
    result = run_git(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path, timeout_s=timeout_s
    )
    if result.ok:
        common = result.stdout.strip()
        if common:
            return RepoIdentity(common_dir=path_key(common), probe_dir=path), None
    if result.timed_out:
        return None, f"{path} could not be read within {timeout_s:g}s"

    # --path-format arrived in git 2.31. On anything older the same query returns a path
    # that may be relative to the current directory, so resolve it here instead.
    legacy = run_git(["rev-parse", "--git-common-dir"], cwd=path, timeout_s=timeout_s)
    if not legacy.ok:
        return None, f"{path} could not be read within {timeout_s:g}s" if legacy.timed_out else None
    common = legacy.stdout.strip()
    if not common:
        return None, None
    if not os.path.isabs(common):
        common = os.path.join(path, common)
    return RepoIdentity(common_dir=path_key(common), probe_dir=path), None


def build_repository(root: str, probe_dir: str, timeout_s: float) -> Repository:
    """Assemble the shared model type for one repository."""
    return Repository(
        root=root,
        name=os.path.basename(root.rstrip("\\/")) or root,
        default_branch=default_branch(probe_dir, timeout_s),
        remotes=remotes(probe_dir, timeout_s),
    )


def default_branch(probe_dir: str, timeout_s: float) -> Observed[str]:
    """The repository's default branch.

    Authoritative when a remote publishes its HEAD. When no remote does -- which is the
    normal case for a repository an agent created locally -- fall back to the conventional
    names, labelled ``ESTIMATED`` with the assumption stated, because a convention is not a
    fact.
    """
    for remote in (*_remote_names(probe_dir, timeout_s), "origin"):
        result = run_git(
            ["rev-parse", "--abbrev-ref", f"{remote}/HEAD"], cwd=probe_dir, timeout_s=timeout_s
        )
        if not result.ok:
            continue
        value = result.stdout.strip()
        prefix = f"{remote}/"
        if value.startswith(prefix) and value != f"{remote}/HEAD":
            return observed(value[len(prefix) :], SRC_GIT, f"published by remote {remote}")

    branches = local_branches(probe_dir, timeout_s)
    for name in ("main", "master"):
        if name in branches:
            return estimated(
                name,
                SRC_GIT,
                "no remote publishes a default branch; assumed from the conventional name",
            )
    if len(branches) == 1:
        return estimated(
            branches[0],
            SRC_GIT,
            "no remote publishes a default branch; assumed because it is the only branch",
        )
    return unavailable(SRC_GIT, "no remote HEAD and no conventional branch name")


def local_branches(probe_dir: str, timeout_s: float) -> list[str]:
    result = run_git(
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/"],
        cwd=probe_dir,
        timeout_s=timeout_s,
    )
    return result.lines() if result.ok else []


def remotes(probe_dir: str, timeout_s: float) -> tuple[tuple[str, str], ...]:
    """``(name, url)`` pairs with any embedded credentials removed.

    Read through ``config --get-regexp`` rather than ``git remote -v`` because that form
    cannot be spelled as a write and returns one line per remote instead of two.
    """
    result = run_git(
        ["config", "--get-regexp", r"^remote\..*\.url$"], cwd=probe_dir, timeout_s=timeout_s
    )
    if not result.ok:
        return ()
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in result.lines():
        key, _, url = line.partition(" ")
        name = key[len("remote.") : -len(".url")] if key.startswith("remote.") else key
        if not name or not url or name in seen:
            continue
        seen.add(name)
        out.append((name, redact(url.strip())))
    return tuple(out)


def _remote_names(probe_dir: str, timeout_s: float) -> tuple[str, ...]:
    return tuple(name for name, _ in remotes(probe_dir, timeout_s))
