"""Collection configuration. Every field has a working default: the tool must do something
useful with no arguments and no config file, which is the whole zero-config promise."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence


@dataclasses.dataclass(frozen=True)
class Config:
    roots: tuple[str, ...] = ()
    """Explicit repository roots. Empty means derive them (see ``rootsource``)."""

    scan_cwd: bool = True
    """Include the current directory's repository, if any."""

    scan_process_cwds: bool = True
    """Include the working directory of every discovered agent process/session. This is the
    single highest-value zero-config source: an agent is, by definition, somewhere."""

    scan_provider_history: bool = True
    """Include repositories a provider has recorded working in (e.g. the directory names
    under ``~/.claude/projects``). Candidates only -- each is validated on disk."""

    max_depth: int = 2
    """How far below a root to look for nested repositories."""

    include_usage: bool = True
    include_risks: bool = True
    timeout_s: float = 10.0
    """Wall-clock budget for provider CLI subprocesses. Exceeding it is a CollectionNote,
    never a hang."""

    providers: tuple[str, ...] = ()
    """Empty means every registered provider that declares itself available."""

    demo: bool = False
    """Load the bundled demo snapshot instead of reading the machine."""

    def with_roots(self, roots: Sequence[str]) -> Config:
        return dataclasses.replace(self, roots=tuple(roots))
