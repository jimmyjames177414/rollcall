"""Where to look, and the path arithmetic everything else depends on.

Two jobs:

1. **Candidate roots.** rollcall takes no arguments, so the directories it examines have to
   come from somewhere. In priority order: the current directory, explicitly configured
   roots, the working directory of every discovered process and session (an agent is by
   definition *somewhere*), and provider history.
2. **Path keys.** Deciding whether a process is "in" a worktree is a string comparison, and
   the naive version of that comparison is wrong: ``"/repo/feature".startswith("/repo/feat")``
   is True and must not be treated as containment. :func:`is_inside` exists so that trap is
   coded once and tested once.

Provider history decoding is deliberately conservative. Claude records a project directory
as its path with the separators flattened -- ``/home/dev/repos/Thing`` becomes
``-home-dev-repos-Thing`` -- and that transformation is **not invertible**, because a real
path segment may itself contain ``-``. Every decode here is therefore a *candidate*
resolved against the filesystem: the walk descends only into directories that actually
exist, so the disk disambiguates what the encoding lost. A name that resolves to nothing is
dropped rather than guessed at.
"""

from __future__ import annotations

import dataclasses
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from ..config import Config
from ..model import AgentProcess, CollectionNote, Session

MAX_CANDIDATE_ROOTS = 512
"""Upper bound on directories handed to the repository probe. A machine with thousands of
recorded project directories must produce a truncated answer plus a note, never a hang."""

MAX_PROJECT_DIRS = 400
"""Upper bound on provider-history entries decoded per scan."""

SCANDIR_BUDGET = 4000
"""Upper bound on directory listings across all provider-history decoding."""

NESTED_SCAN_BUDGET = 3000
"""Upper bound on directory listings while looking for nested repositories."""

SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".cache",
        "site-packages",
    }
)

_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


# ------------------------------------------------------------------ path arithmetic


def path_key(path: str | os.PathLike[str]) -> str:
    """Canonical comparison key for a filesystem path.

    Resolves symlinks, drops a trailing separator, and applies the platform's case rule --
    Windows and macOS compare case-insensitively, Linux does not. Paths that do not exist
    still normalise, because a worktree git remembers may have been deleted and still needs
    to be compared.
    """
    raw = os.fspath(path)
    try:
        resolved = os.path.realpath(raw)
    except OSError:
        resolved = os.path.abspath(raw)
    normalised = os.path.normcase(os.path.normpath(resolved))
    if len(normalised) > 1:
        normalised = normalised.rstrip("\\/") or normalised[0]
    return normalised


def is_inside(child: str, parent: str) -> bool:
    """True when ``child`` is ``parent`` or lies beneath it.

    Both arguments must already be :func:`path_key` output. The separator test is the whole
    point: ``/repo/feature`` is not inside ``/repo/feat``.
    """
    if child == parent:
        return True
    prefix = parent if parent.endswith(("/", "\\")) else parent + os.sep
    if child.startswith(prefix):
        return True
    # normcase leaves forward slashes alone on POSIX and folds them to backslashes on
    # Windows; accept either separator so a path that arrived from a different API still
    # compares correctly.
    return child.startswith(parent + "/")


def is_strict_ancestor(ancestor: str, descendant: str) -> bool:
    """True when ``ancestor`` strictly contains ``descendant``. Keys, not raw paths."""
    return ancestor != descendant and is_inside(descendant, ancestor)


# ------------------------------------------------------------------ candidate roots


@dataclasses.dataclass(frozen=True)
class RootCandidate:
    """A directory worth asking git about, and why it is worth asking."""

    path: str
    origin: str
    """cwd | config | process | session | provider-history | nested"""


def candidate_roots(
    config: Config, processes: Iterable[AgentProcess], sessions: Iterable[Session]
) -> tuple[list[RootCandidate], list[CollectionNote]]:
    """Ordered, de-duplicated directories to probe. Strongest origin first."""
    notes: list[CollectionNote] = []
    out: list[RootCandidate] = []
    seen: set[str] = set()

    def offer(raw: str | None, origin: str) -> None:
        if not raw or len(out) >= MAX_CANDIDATE_ROOTS:
            return
        try:
            if not os.path.isdir(raw):
                return
        except OSError:
            return
        key = path_key(raw)
        if key in seen:
            return
        seen.add(key)
        out.append(RootCandidate(path=key, origin=origin))

    if config.scan_cwd:
        try:
            offer(os.getcwd(), "cwd")
        except OSError as exc:
            notes.append(CollectionNote("limitation", "gitscan.roots", f"cwd unreadable: {exc}"))

    for root in config.roots:
        offer(root, "config")

    if config.scan_process_cwds:
        for proc in processes:
            offer(proc.cwd, "process")
        for session in sessions:
            offer(session.cwd.value, "session")

    if config.scan_provider_history:
        history, history_notes = provider_history_roots()
        notes.extend(history_notes)
        for path in history:
            offer(path, "provider-history")

    nested, nested_notes = _nested_roots(out, config.max_depth, seen)
    notes.extend(nested_notes)
    out.extend(nested)

    if len(out) >= MAX_CANDIDATE_ROOTS:
        notes.append(
            CollectionNote(
                "limitation",
                "gitscan.roots",
                f"candidate directories capped at {MAX_CANDIDATE_ROOTS}; some repositories "
                "on this machine were not examined",
            )
        )
    return out, notes


def _nested_roots(
    parents: list[RootCandidate], max_depth: int, seen: set[str]
) -> tuple[list[RootCandidate], list[CollectionNote]]:
    """Directories below a candidate that look like repositories of their own.

    Bounded twice over: ``max_depth`` levels, and a global listing budget. Symlinked
    directories are never descended into, so a link pointing outside the root cannot drag
    the scan somewhere the user did not ask about.
    """
    notes: list[CollectionNote] = []
    found: list[RootCandidate] = []
    if max_depth <= 0:
        return found, notes
    budget = _Budget(NESTED_SCAN_BUDGET)

    for parent in parents:
        frontier = [(parent.path, 0)]
        while frontier:
            current, depth = frontier.pop(0)
            if depth >= max_depth or len(seen) >= MAX_CANDIDATE_ROOTS:
                continue
            for entry in _list_dirs(current, budget):
                if entry.name in SKIP_DIR_NAMES or entry.name.startswith("."):
                    continue
                key = path_key(entry.path)
                if key in seen:
                    continue
                if os.path.exists(os.path.join(entry.path, ".git")):
                    seen.add(key)
                    found.append(RootCandidate(path=key, origin="nested"))
                frontier.append((entry.path, depth + 1))

    if budget.exhausted:
        notes.append(
            CollectionNote(
                "limitation",
                "gitscan.roots",
                f"nested-repository scan stopped after {NESTED_SCAN_BUDGET} directory "
                "listings; deeper repositories were not examined",
            )
        )
    return found, notes


# ------------------------------------------------------------------ provider history


def provider_history_roots(home: Path | None = None) -> tuple[list[str], list[CollectionNote]]:
    """Directories Claude has recorded working in, decoded and validated on disk.

    Layer 1 owns the Claude adapter and publishes ``claude_project_roots`` for exactly this
    purpose, so it is the authority when it is present. The local decoder below is the
    fallback for a build where the adapter is absent, and the two agree on the important
    part: a decode is a candidate until the filesystem confirms it.
    """
    candidates = _adapter_history_candidates(home)
    notes: list[CollectionNote] = []
    if candidates is None:
        candidates, notes = _local_history_candidates(home)

    out: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = path_key(candidate)
        if key not in seen and os.path.isdir(key):
            seen.add(key)
            out.append(key)
    return out, notes


def _adapter_history_candidates(home: Path | None) -> list[str] | None:
    """Ask layer 1's Claude adapter, or None when it is not available."""
    try:
        from ..discovery.providers import claude as claude_provider
    except Exception:
        return None
    resolver = getattr(claude_provider, "claude_project_roots", None)
    if not callable(resolver):
        return None
    try:
        results = resolver(home) if home is not None else resolver()
    except Exception:
        return None
    out: list[str] = []
    for item in list(results)[:MAX_PROJECT_DIRS]:
        out.extend(_as_paths(item))
    return out


def _local_history_candidates(home: Path | None) -> tuple[list[str], list[CollectionNote]]:
    """Decode ``~/.claude/projects`` names without help from the discovery layer."""
    base = (home or Path.home()) / ".claude" / "projects"
    try:
        if not base.is_dir():
            return [], []
        names = sorted(e.name for e in os.scandir(base) if e.is_dir(follow_symlinks=False))
    except OSError as exc:
        return [], [CollectionNote("limitation", "gitscan.roots", f"{base} unreadable: {exc}")]

    notes: list[CollectionNote] = []
    if len(names) > MAX_PROJECT_DIRS:
        names = names[:MAX_PROJECT_DIRS]
        notes.append(
            CollectionNote(
                "limitation",
                "gitscan.roots",
                f"read the first {MAX_PROJECT_DIRS} entries under {base}; the rest were skipped",
            )
        )

    budget = _Budget(SCANDIR_BUDGET)
    out: list[str] = []
    for name in names:
        out.extend(decode_project_dir_name(name, budget=budget))
    if budget.exhausted:
        notes.append(
            CollectionNote(
                "limitation",
                "gitscan.roots",
                "provider-history decoding stopped at its directory-listing budget; some "
                "recorded project directories were not resolved",
            )
        )
    return out, notes


def decode_project_dir_name(
    name: str, *, start: Path | None = None, budget: _Budget | None = None
) -> list[str]:
    """Decode one ``~/.claude/projects`` directory name into existing paths.

    The encoding replaces every non-alphanumeric character of a path with ``-``, so it is
    lossy and the inverse is ambiguous. Rather than guess, this walks the filesystem: at
    each level it lists the real children and keeps only those whose own encoded form
    matches the next part of the name. Ambiguity that survives to the end is returned as
    multiple candidates -- the caller validates each as a repository -- and a name matching
    nothing on disk returns an empty list.
    """
    budget = budget if budget is not None else _Budget(SCANDIR_BUDGET)
    anchor = start if start is not None else Path(Path.home().anchor or os.sep)
    if not name.startswith(("-", "_")):
        return []
    rest = "-" + name[1:]
    out: list[str] = []
    _walk_encoded(str(anchor), rest, out, budget)
    return out


def _walk_encoded(directory: str, rest: str, out: list[str], budget: _Budget) -> None:
    if len(out) >= 8:
        return
    if rest == "":
        out.append(directory)
        return
    if rest[0] not in "-_":
        return
    body = rest[1:]
    if not body:
        out.append(directory)
        return
    for entry in _list_dirs(directory, budget):
        encoded = _NON_ALNUM.sub("-", entry.name)
        if not encoded:
            continue
        if _encoded_equal(body, encoded):
            _walk_encoded(entry.path, "", out, budget)
        elif (
            len(body) > len(encoded)
            and body[len(encoded)] in "-_"
            and _encoded_equal(body[: len(encoded)], encoded)
        ):
            _walk_encoded(entry.path, body[len(encoded) :], out, budget)


def _encoded_equal(left: str, right: str) -> bool:
    """Compare two encoded segments, treating ``-`` and ``_`` as the same filler.

    Providers have not been consistent about which character stands in for a separator, and
    the difference is not worth a missed repository.
    """
    if len(left) != len(right):
        return False
    for a, b in zip(left, right, strict=True):
        if a == b:
            continue
        if a in "-_" and b in "-_":
            continue
        return False
    return True


def _as_paths(value: object) -> list[str]:
    """Normalise whatever the adapter returned into plain paths.

    Layer 1 returns ``Observed[str]``, so its provenance is unwrapped here: an ESTIMATED
    decode is still worth offering as a candidate, because every candidate is checked
    against the filesystem and then against git before it reaches the output.
    """
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        return [os.fspath(value)]
    inner = getattr(value, "value", None)
    if isinstance(inner, (str, os.PathLike)):
        return [os.fspath(inner)]
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(_as_paths(item))
        return out
    return []


# ------------------------------------------------------------------ small helpers


@dataclasses.dataclass
class _Budget:
    """A countdown shared across a scan so no single input can spend the whole day."""

    remaining: int
    exhausted: bool = False

    def take(self) -> bool:
        if self.remaining <= 0:
            self.exhausted = True
            return False
        self.remaining -= 1
        return True


def _list_dirs(directory: str, budget: _Budget) -> Iterator[os.DirEntry[str]]:
    """Child directories of ``directory``, never following a symlink out of it."""
    if not budget.take():
        return
    try:
        with os.scandir(directory) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                yield entry
        except OSError:
            continue
