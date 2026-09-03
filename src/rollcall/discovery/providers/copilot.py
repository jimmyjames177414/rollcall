"""GitHub Copilot CLI adapter -- declared unsupported.

``~/.copilot`` exists on the development machine and a Copilot process is recognisable in
the process table, but nothing maps that process to a session: no session listing command
was confirmed and the on-disk layout was not verified. Presence is reported; sessions are
not invented.
"""

from __future__ import annotations

from .base import UnverifiedAdapter

__all__ = ["CopilotAdapter"]


class CopilotAdapter(UnverifiedAdapter):
    name = "copilot"
    marker_dirs = (".copilot", ".config/github-copilot")
    missing = (
        "No session-listing command has been confirmed for the Copilot CLI, and neither "
        "~/.copilot nor ~/.config/github-copilot was verified to record session ids, "
        "working directories or live state."
    )
