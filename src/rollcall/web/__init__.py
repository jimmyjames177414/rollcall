"""Layer 5 -- the local web UI. OWNER: implementation agent 5.

Binds to 127.0.0.1 only. No account, no telemetry, no outbound request, ever.
Optional dependency: ``pip install rollcall[web]``.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..errors import RollcallError
from ..model import Snapshot

__all__ = ["STATIC_DIR", "create_app", "serve"]

STATIC_DIR = Path(__file__).parent / "static"

_LOOPBACK_ALIASES = {"localhost", ""}


def create_app(snapshot_provider: Callable[[], Snapshot]) -> Any:
    """Build the ASGI app. ``snapshot_provider`` is injected so tests can serve a fixture."""
    try:
        from .server import create_app as build
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RollcallError(
            "the web UI needs its optional extra: pip install 'rollcall[web]'"
        ) from exc
    return build(snapshot_provider)


def _is_loopback(host: str) -> bool:
    if host.lower() in _LOOPBACK_ALIASES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def serve(
    host: str = "127.0.0.1",
    port: int = 8787,
    *,
    snapshot_provider: Callable[[], Snapshot] | None = None,
    open_browser: bool = True,
) -> None:
    if not _is_loopback(host):
        print(
            f"rollcall: {host!r} is not a loopback address. This server is local-only by "
            "design; binding 127.0.0.1 instead.",
            flush=True,
        )
        host = "127.0.0.1"

    provider = snapshot_provider or _collect_from_machine
    app = create_app(provider)

    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RollcallError(
            "the web UI needs its optional extra: pip install 'rollcall[web]'"
        ) from exc

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        reason = exc.strerror or str(exc)
        print(
            f"rollcall: cannot bind {host}:{port} ({reason}). Something is already "
            f"listening there. Try: rollcall serve --port {port + 1}",
            flush=True,
        )
        return
    sock.listen(128)

    url = f"http://{host}:{port}/"
    # flush: the URL is the only thing the user needs from this process, and a redirected
    # stdout is block-buffered.
    print(f"rollcall: serving {url} (local only, read-only). Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.8, _open_quietly, args=[url]).start()

    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:  # pragma: no cover - interactive path
        pass
    finally:
        sock.close()


def _open_quietly(url: str) -> None:
    # A headless box has no browser, and that is not a reason to fail to serve.
    with contextlib.suppress(Exception):
        webbrowser.open(url)


def _collect_from_machine() -> Snapshot:
    from ..config import Config
    from ..snapshot import collect

    return collect(Config())
