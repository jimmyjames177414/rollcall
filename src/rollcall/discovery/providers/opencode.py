"""OpenCode adapter -- declared unsupported.

OpenCode was not present on the machine this project was developed against, so even the
storage location is unconfirmed; the directories below are candidates, not verified facts.
The adapter therefore detects presence only.
"""

from __future__ import annotations

from .base import UnverifiedAdapter

__all__ = ["OpenCodeAdapter"]


class OpenCodeAdapter(UnverifiedAdapter):
    name = "opencode"
    marker_dirs = (".opencode", ".config/opencode", ".local/share/opencode")
    missing = (
        "OpenCode was not available to verify against, so neither its session storage "
        "layout nor a way to list live sessions has been confirmed. The directories probed "
        "here are candidates rather than a documented location."
    )
