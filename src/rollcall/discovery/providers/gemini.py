"""Gemini CLI adapter -- declared unsupported.

``~/.gemini`` exists on the machine this project was developed against, so presence is
detectable. Nothing else is: no command was found that lists live Gemini sessions, and the
on-disk layout was not verified. Rather than ship an adapter that looks like it works, this
one says what is missing and returns nothing.
"""

from __future__ import annotations

from .base import UnverifiedAdapter

__all__ = ["GeminiAdapter"]


class GeminiAdapter(UnverifiedAdapter):
    name = "gemini"
    marker_dirs = (".gemini",)
    missing = (
        "No command equivalent to `claude agents --json` has been confirmed for the Gemini "
        "CLI, and the contents of ~/.gemini were never verified against a running session, "
        "so session ids, working directories, pids and live state are all unknown."
    )
