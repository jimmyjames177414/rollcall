"""The local web UI, driven with httpx against the ASGI app.

The snapshot provider is injected, so nothing in this file reads the machine. The asset
tests are the ones that matter most: a page that quietly loads a font or a script from the
internet would break the offline promise and leak the fact that this tool ran.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from conftest import make_ownership, make_session, make_snapshot, make_worktree
from rollcall import web
from rollcall.model import OwnershipState, Snapshot
from rollcall.serde import validate_snapshot_json
from rollcall.web import STATIC_DIR, create_app, serve

BASE = "http://rollcall.invalid"  # ASGITransport never opens a socket for this


def fixture_snapshot(*, demo: bool = False) -> Snapshot:
    return make_snapshot(
        sessions=[make_session("sess-1")],
        worktrees=[make_worktree("/repo"), make_worktree("/repo/wt/a", is_primary=False)],
        ownerships=[
            make_ownership("/repo"),
            make_ownership(
                "/repo/wt/a",
                state=OwnershipState.UNCLAIMED,
                provider=None,
                session_id=None,
                pid=None,
                owner_alive=False,
            ),
        ],
        is_demo=demo,
    )


def get(app: Any, url: str, method: str = "GET") -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            return await client.request(method, url)

    return asyncio.run(go())


def stream(app: Any, url: str) -> str:
    async def go() -> str:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url=BASE, timeout=10) as client,
            client.stream("GET", url) as response,
        ):
            assert response.status_code == 200
            return "".join([chunk async for chunk in response.aiter_text()])

    return asyncio.run(go())


@pytest.fixture
def app() -> Any:
    return create_app(fixture_snapshot)


def counting_app() -> tuple[Any, list[int]]:
    calls: list[int] = []

    def provider() -> Snapshot:
        calls.append(1)
        return fixture_snapshot()

    return create_app(provider), calls


# -------------------------------------------------------------------------- api


def test_health_does_not_need_a_snapshot() -> None:
    app, calls = counting_app()
    response = get(app, "/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["tool_version"]
    assert calls == [], "a health check must not read the machine"


def test_snapshot_serves_the_injected_fixture(app: Any) -> None:
    response = get(app, "/api/snapshot")
    assert response.status_code == 200
    payload = response.json()
    assert payload["host"] == "test-host"
    assert len(payload["worktrees"]) == 2


def test_served_snapshot_matches_the_published_schema(app: Any) -> None:
    assert validate_snapshot_json(get(app, "/api/snapshot").json()) == []


def test_every_request_re_reads_rather_than_caching() -> None:
    app, calls = counting_app()
    get(app, "/api/snapshot")
    get(app, "/api/snapshot")
    assert len(calls) == 2


def test_a_failing_collector_becomes_a_message_not_a_traceback() -> None:
    def explode() -> Snapshot:
        raise RuntimeError("psutil said no")

    response = get(create_app(explode), "/api/snapshot")
    assert response.status_code == 500
    assert response.json()["error"] == "RuntimeError: psutil said no"


def test_the_api_is_read_only(app: Any) -> None:
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert get(app, "/api/snapshot", method).status_code == 405


def test_unknown_routes_404(app: Any) -> None:
    assert get(app, "/../etc/passwd").status_code == 404
    assert get(app, "/static/anything").status_code == 404


# ----------------------------------------------------------------------- assets


@pytest.mark.parametrize(
    ("path", "media_type"),
    [("/", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css")],
)
def test_assets_are_served_locally(app: Any, path: str, media_type: str) -> None:
    response = get(app, path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(media_type)
    assert response.text.strip()


@pytest.mark.parametrize("name", ["index.html", "app.js", "style.css"])
def test_no_asset_reaches_out_to_the_internet(name: str) -> None:
    text = (STATIC_DIR / name).read_text(encoding="utf-8")
    for forbidden in ("http://", "https://", "//cdn", "@import", "integrity="):
        assert forbidden not in text, f"{name} must work offline"


def test_the_page_loads_only_same_origin_assets(app: Any) -> None:
    html = get(app, "/").text
    assert 'href="/style.css"' in html
    assert 'src="/app.js"' in html
    assert html.count("src=") == 1


def test_responses_forbid_remote_content(app: Any) -> None:
    for path in ("/", "/app.js", "/style.css", "/api/health", "/api/snapshot"):
        headers = get(app, path).headers
        assert "default-src 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["cache-control"] == "no-store"


def test_the_page_declares_the_demo_banner_and_the_provenance_legend(app: Any) -> None:
    html = get(app, "/").text
    assert "DEMO DATA" in html
    assert 'id="demo-banner"' in html
    assert "hidden" in html.split("demo-banner")[1][:60], "hidden until the data says otherwise"
    assert "estimated" in html


def test_demo_snapshots_are_flagged_in_the_payload() -> None:
    app = create_app(lambda: fixture_snapshot(demo=True))
    assert get(app, "/api/snapshot").json()["is_demo"] is True


# -------------------------------------------------------------------------- sse


def test_events_stream_emits_a_snapshot_event(app: Any) -> None:
    body = stream(app, "/api/events?limit=1")
    assert body.startswith("event: snapshot\ndata: ")
    payload = json.loads(body.split("data: ", 1)[1].strip())
    assert payload["host"] == "test-host"
    assert body.endswith("\n\n")


def test_events_stream_reports_collector_failure_as_an_event() -> None:
    def explode() -> Snapshot:
        raise RuntimeError("nope")

    body = stream(create_app(explode), "/api/events?limit=1")
    assert body.startswith("event: error\n")
    assert "RuntimeError: nope" in body


def test_events_stream_honours_the_limit() -> None:
    app, calls = counting_app()
    stream(app, "/api/events?limit=2&interval=1")
    assert len(calls) == 2


# ------------------------------------------------------------------------ serve


def test_loopback_check() -> None:
    for host in ("127.0.0.1", "localhost", "::1", "127.5.5.5"):
        assert web._is_loopback(host) is True
    for host in ("0.0.0.0", "192.168.1.10", "example.invalid"):
        assert web._is_loopback(host) is False


def test_serve_refuses_a_public_bind_and_reports_a_busy_port(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One call covers both guards: the host is rewritten to loopback, and the port it then
    tries is already taken, so it must return quietly instead of raising."""
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        called: list[Callable[[], Snapshot]] = []
        result = serve(
            host="0.0.0.0",
            port=port,
            snapshot_provider=lambda: (called.append(fixture_snapshot), fixture_snapshot())[1],
            open_browser=False,
        )
    finally:
        holder.close()
    out = capsys.readouterr().out
    assert result is None
    assert "not a loopback address" in out
    assert f"cannot bind 127.0.0.1:{port}" in out
    assert "--port" in out, "the message has to say what to do next"
