"""ASGI application for the local web UI. OWNER: implementation agent 5.

Starlette is an optional extra, so this module is imported lazily by ``web/__init__.py``.

Three properties are deliberate and tested:

* **No outbound anything.** Every asset is served from ``static/`` next to this file. The
  page has no CDN link, no font fetch, no analytics and no account. It works offline
  because it never had a network dependency to lose.
* **The snapshot provider is injected**, so a test serves a fixture and never touches the
  machine, and so ``serve()`` can hand over a real collector without this module knowing
  how one is built.
* **A response-hardening header set on every route**, including a CSP that forbids remote
  content outright. The page renders paths and command lines produced by other programs;
  that is untrusted input arriving in a browser, and the front end therefore builds DOM
  nodes with ``textContent`` rather than assembling HTML strings.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ..model import SNAPSHOT_VERSION, Snapshot
from ..version import __version__
from . import STATIC_DIR

SnapshotProvider = Callable[[], Snapshot]

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _asset(name: str, media_type: str) -> Callable[[Request], object]:
    async def handler(request: Request) -> Response:
        path = STATIC_DIR / name
        return Response(
            path.read_text(encoding="utf-8"),
            media_type=media_type,
            headers=dict(_SECURITY_HEADERS),
        )

    return handler


def create_app(snapshot_provider: SnapshotProvider) -> Starlette:
    """Build the ASGI app around an injected snapshot provider."""

    async def health(request: Request) -> Response:
        return JSONResponse(
            {
                "status": "ok",
                "tool_version": __version__,
                "snapshot_version": SNAPSHOT_VERSION,
            },
            headers=dict(_SECURITY_HEADERS),
        )

    async def snapshot(request: Request) -> Response:
        try:
            snap = await run_in_threadpool(snapshot_provider)
        except Exception as exc:  # a partial answer beats a traceback in the browser
            return JSONResponse(
                {"error": f"{type(exc).__name__}: {exc}"},
                status_code=500,
                headers=dict(_SECURITY_HEADERS),
            )
        return JSONResponse(snap.to_json(), headers=dict(_SECURITY_HEADERS))

    async def events(request: Request) -> Response:
        """Server-sent events. ``limit`` bounds the stream, which is what tests use and
        what makes a one-shot ``curl`` terminate."""
        interval = max(1.0, _float_param(request, "interval", 5.0))
        limit = int(_float_param(request, "limit", 0.0))

        async def stream() -> AsyncIterator[bytes]:
            sent = 0
            while True:
                try:
                    snap = await run_in_threadpool(snapshot_provider)
                    payload = json.dumps(snap.to_json(), default=str)
                    yield f"event: snapshot\ndata: {payload}\n\n".encode()
                except Exception as exc:
                    detail = json.dumps({"error": f"{type(exc).__name__}: {exc}"})
                    yield f"event: error\ndata: {detail}\n\n".encode()
                sent += 1
                if limit and sent >= limit:
                    return
                await asyncio.sleep(interval)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={**_SECURITY_HEADERS, "X-Accel-Buffering": "no"},
        )

    routes = [
        Route("/", _asset("index.html", "text/html; charset=utf-8")),
        Route("/app.js", _asset("app.js", "text/javascript; charset=utf-8")),
        Route("/style.css", _asset("style.css", "text/css; charset=utf-8")),
        Route("/api/health", health),
        Route("/api/snapshot", snapshot),
        Route("/api/events", events),
    ]
    return Starlette(routes=routes)


def _float_param(request: Request, name: str, default: float) -> float:
    raw = request.query_params.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default
