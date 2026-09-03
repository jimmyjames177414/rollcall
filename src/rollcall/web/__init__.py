"""Layer 5 -- the local web UI. OWNER: implementation agent 5.

Binds to 127.0.0.1 only. No account, no telemetry, no outbound request, ever.
Optional dependency: ``pip install rollcall[web]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..model import Snapshot

__all__ = ["create_app", "serve"]


def create_app(snapshot_provider: Callable[[], Snapshot]) -> Any:
    """Build the ASGI app. ``snapshot_provider`` is injected so tests can serve a fixture."""
    raise NotImplementedError


def serve(
    host: str = "127.0.0.1",
    port: int = 8787,
    *,
    snapshot_provider: Callable[[], Snapshot] | None = None,
    open_browser: bool = True,
) -> None:
    raise NotImplementedError
