import asyncio
import logging
import re

import pytest
from starlette.testclient import TestClient

from mcp_trendpulse import asgi
from mcp_trendpulse.asgi import REMOTE_SERVICE_NAME, create_app
from mcp_trendpulse.config import (
    DEFAULT_HTTP_ALLOWED_HOSTS,
    DEFAULT_HTTP_ALLOWED_ORIGINS,
    DEFAULT_HTTP_PATH,
    RemoteAuthSettings,
    RemoteHttpSettings,
    get_remote_http_settings,
)


REQUEST_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def remote_settings() -> RemoteHttpSettings:
    return RemoteHttpSettings(
        path="/mcp",
        allowed_hosts=("allowed.test",),
        allowed_origins=("https://allowed.test",),
    )


def disabled_auth_settings() -> RemoteAuthSettings:
    return RemoteAuthSettings(mode="disabled")


def test_remote_http_settings_are_fail_closed_and_normalized():
    defaults = get_remote_http_settings({})
    assert defaults.path == DEFAULT_HTTP_PATH
    assert defaults.allowed_hosts == DEFAULT_HTTP_ALLOWED_HOSTS
    assert defaults.allowed_origins == DEFAULT_HTTP_ALLOWED_ORIGINS

    custom = get_remote_http_settings(
        {
            "TRENDPULSE_HTTP_PATH": "/remote/mcp/",
            "TRENDPULSE_HTTP_ALLOWED_HOSTS": "trendpulse.example.com, trendpulse.example.com:*",
            "TRENDPULSE_HTTP_ALLOWED_ORIGINS": "https://digestseo.com, https://app.digestseo.com",
        }
    )
    assert custom.path == "/remote/mcp"
    assert custom.allowed_hosts == (
        "trendpulse.example.com",
        "trendpulse.example.com:*",
    )
    assert custom.allowed_origins == (
        "https://digestseo.com",
        "https://app.digestseo.com",
    )

    with pytest.raises(ValueError, match="must start"):
        get_remote_http_settings({"TRENDPULSE_HTTP_PATH": "mcp"})

    with pytest.raises(ValueError, match="at least one host"):
        get_remote_http_settings({"TRENDPULSE_HTTP_ALLOWED_HOSTS": " , "})


@pytest.mark.parametrize("path", [
    "/health", "/ready/", "/.well-known", "/.well-known/oauth-protected-resource/mcp",
    "/mcp?x", "/mcp#", "/%6dcp", "/a/../mcp", "/a/./mcp", "//mcp",
    "/mcp//", "/m\ncp", "/a\\mcp", "/a b",
])
def test_remote_http_settings_reject_reserved_or_ambiguous_paths(path):
    with pytest.raises(ValueError, match="TRENDPULSE_HTTP_PATH"):
        get_remote_http_settings({"TRENDPULSE_HTTP_PATH": path})


def test_health_and_readiness_endpoints_have_unique_server_request_ids():
    app = create_app(remote_settings(), disabled_auth_settings())
    with TestClient(app, base_url="http://allowed.test") as client:
        health = client.get("/health")
        ready = client.get("/ready")

    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": REMOTE_SERVICE_NAME}
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "service": REMOTE_SERVICE_NAME,
        "transport": "streamable-http",
        "stateless": True,
        "auth": "disabled",
    }

    health_request_id = health.headers["x-request-id"]
    ready_request_id = ready.headers["x-request-id"]
    assert REQUEST_ID_PATTERN.fullmatch(health_request_id)
    assert REQUEST_ID_PATTERN.fullmatch(ready_request_id)
    assert health_request_id != ready_request_id


def test_remote_mcp_rejects_invalid_host_origin_and_content_type():
    app = create_app(remote_settings(), disabled_auth_settings())
    with TestClient(app, base_url="http://allowed.test") as client:
        invalid_host = client.post(
            "/mcp",
            content="{}",
            headers={"host": "evil.test", "content-type": "application/json"},
        )
        invalid_origin = client.post(
            "/mcp",
            content="{}",
            headers={
                "host": "allowed.test",
                "origin": "https://evil.test",
                "content-type": "application/json",
            },
        )
        invalid_content_type = client.post(
            "/mcp",
            content="{}",
            headers={"host": "allowed.test", "content-type": "text/plain"},
        )

    assert invalid_host.status_code == 421
    assert invalid_origin.status_code == 403
    assert invalid_content_type.status_code == 400
    assert REQUEST_ID_PATTERN.fullmatch(invalid_host.headers["x-request-id"])
    assert REQUEST_ID_PATTERN.fullmatch(invalid_origin.headers["x-request-id"])
    assert REQUEST_ID_PATTERN.fullmatch(invalid_content_type.headers["x-request-id"])


def test_mcp_http_log_is_bounded_and_does_not_log_request_body(caplog):
    app = create_app(remote_settings(), disabled_auth_settings())
    secret = "do-not-log-this-keyword-or-token"

    with caplog.at_level(logging.INFO, logger="mcp_trendpulse.asgi"):
        with TestClient(app, base_url="http://allowed.test") as client:
            response = client.post(
                "/mcp",
                content=secret,
                headers={"host": "allowed.test", "content-type": "text/plain"},
            )

    assert response.status_code == 400
    records = [record.getMessage() for record in caplog.records if "mcp_http_request" in record.getMessage()]
    assert len(records) == 1
    log_line = records[0]
    assert f"request_id={response.headers['x-request-id']}" in log_line
    assert "method=POST" in log_line
    assert "status=400" in log_line
    assert "auth=disabled" in log_line
    assert "duration_ms=" in log_line
    assert secret not in log_line


def test_unknown_http_method_is_not_logged_verbatim(caplog):
    app = create_app(remote_settings(), disabled_auth_settings())
    secret = "PRIVATELOGMETHOD"
    with caplog.at_level(logging.INFO, logger="mcp_trendpulse.asgi"):
        with TestClient(app, base_url="http://allowed.test") as client:
            client.request(secret, "/mcp")
    records = [record.getMessage() for record in caplog.records if "mcp_http_request" in record.getMessage()]
    assert len(records) == 1
    assert "method=OTHER" in records[0]
    assert secret not in records[0]


def test_remote_mcp_is_stateless_and_sampling_disabled():
    app = create_app(remote_settings(), disabled_auth_settings())
    mcp_route = next(
        route
        for route in app.inner_app.routes
        if getattr(route, "path", None) == "/mcp"
    )

    assert mcp_route.methods == {"POST", "DELETE"}
    assert app.inner_app.state.trendpulse_sampling_enabled is False
    assert app.inner_app.state.trendpulse_auth_settings.mode == "disabled"


def _scope(headers=(), path="/mcp"):
    return {
        "type": "http", "method": "POST", "path": path,
        "headers": [(b"host", b"allowed.test"), (b"content-type", b"application/json"), *headers],
    }


async def _invoke(app, messages, *, headers=(), path="/mcp"):
    queue = iter(messages)
    responses = []

    async def receive():
        return next(queue)

    async def send(message):
        responses.append(message)

    await app(_scope(headers, path), receive, send)
    return responses


def _body(data, more=False):
    return {"type": "http.request", "body": data, "more_body": more}


async def _ok(send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.parametrize("headers,messages,status", [
    ([(b"content-length", b"9")], [], 413),
    ([(b"content-length", b"1"), (b"content-length", b"1")], [], 400),
    ([(b"content-length", b"invalid")], [], 400),
    ([(b"content-length", b"1"), (b"transfer-encoding", b"chunked")], [], 400),
    ([(b"content-length", b"9" * 5000)], [], 413),
    ([], [_body(b"12345", True), _body(b"6789")], 413),
    ([(b"content-length", b"3")], [_body(b"1234")], 400),
    ([(b"content-length", b"3")], [_body(b"12")], 400),
])
async def test_ingress_rejects_malformed_or_oversized_body_before_dispatch(monkeypatch, headers, messages, status):
    monkeypatch.setattr(asgi, "MAX_MCP_REQUEST_BYTES", 8, raising=False)

    async def forbidden(*args):
        raise AssertionError("Rejected request reached the MCP SDK")

    app = asgi.TrendPulseRemoteASGI(forbidden, remote_settings(), disabled_auth_settings())
    response = await _invoke(app, messages, headers=headers)
    assert response[0]["status"] == status
    assert (b"cache-control", b"no-store") in response[0]["headers"]
    assert b"12345" not in response[1]["body"]


async def test_ingress_replays_exact_bounded_body_and_preserves_disconnect(monkeypatch):
    monkeypatch.setattr(asgi, "MAX_MCP_REQUEST_BYTES", 8, raising=False)

    async def inner(scope, receive, send):
        assert await receive() == _body(b"12345678")
        assert await receive() == {"type": "http.disconnect"}
        await _ok(send)

    app = asgi.TrendPulseRemoteASGI(inner, remote_settings(), disabled_auth_settings())
    response = await _invoke(app, [
        _body(b"123", True), _body(b"45678"), {"type": "http.disconnect"},
    ], headers=[(b"content-length", b"8")])
    assert response[0]["status"] == 200


async def test_ingress_timeout_and_disconnect_release_admission(monkeypatch):
    monkeypatch.setattr(asgi, "MAX_IN_FLIGHT_MCP_REQUESTS", 1, raising=False)
    monkeypatch.setattr(asgi, "MCP_BODY_TIMEOUT_SECONDS", 0.05, raising=False)
    calls = []

    async def inner(scope, receive, send):
        calls.append(await receive())
        await _ok(send)

    app = asgi.TrendPulseRemoteASGI(inner, remote_settings(), disabled_auth_settings())
    responses = []

    async def stalled():
        await asyncio.Event().wait()

    async def send(message):
        responses.append(message)

    await asyncio.wait_for(app(_scope(), stalled, send), 2)
    assert responses[0]["status"] == 408
    assert await _invoke(app, [{"type": "http.disconnect"}]) == []
    assert (await _invoke(app, [_body(b"{}")]))[0]["status"] == 200
    assert calls == [_body(b"{}")]


@pytest.mark.parametrize("capacity,waves", [(4, 32), (32, 16)])
async def test_ingress_sustained_waves_have_bounded_admission_and_recover(monkeypatch, capacity, waves):
    monkeypatch.setattr(asgi, "MAX_IN_FLIGHT_MCP_REQUESTS", capacity, raising=False)
    active = peak = accepted = rejected = 0
    release = asyncio.Event()
    full = asyncio.Event()

    async def inner(scope, receive, send):
        nonlocal active, peak, accepted
        assert await receive() == _body(b"{}")
        active += 1
        accepted += 1
        peak = max(peak, active)
        if active == capacity:
            full.set()
        try:
            await release.wait()
            await _ok(send)
        finally:
            active -= 1

    app = asgi.TrendPulseRemoteASGI(inner, remote_settings(), disabled_auth_settings())
    for _ in range(waves):
        release.clear()
        full.clear()
        tasks = [asyncio.create_task(_invoke(app, [_body(b"{}")])) for _ in range(capacity)]
        try:
            await asyncio.wait_for(full.wait(), 2)
            # Rejected requests have no receive messages: they must not read bodies.
            overflow = await asyncio.wait_for(
                asyncio.gather(*(_invoke(app, []) for _ in range(capacity * 3))), 3,
            )
            assert all(response[0]["status"] == 503 for response in overflow)
            rejected += len(overflow)
            assert (await _invoke(app, [], path="/health"))[0]["status"] == 200
        finally:
            release.set()
            completed = await asyncio.wait_for(asyncio.gather(*tasks), 2)
        assert all(response[0]["status"] == 200 for response in completed)
        assert active == 0
    assert (accepted, rejected, peak) == (capacity * waves, capacity * waves * 3, capacity)


async def test_ingress_cancellation_does_not_strand_slot(monkeypatch):
    monkeypatch.setattr(asgi, "MAX_IN_FLIGHT_MCP_REQUESTS", 1, raising=False)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def inner(scope, receive, send):
        await receive()
        entered.set()
        await release.wait()
        await _ok(send)

    app = asgi.TrendPulseRemoteASGI(inner, remote_settings(), disabled_auth_settings())
    task = asyncio.create_task(_invoke(app, [_body(b"{}")]))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert (await _invoke(app, [_body(b"{}")]))[0]["status"] == 200


def test_new_fastmcp_unset_host_origin_default_keeps_both_guards(monkeypatch):
    from types import SimpleNamespace

    settings = SimpleNamespace(json_response=False, debug=False, http_host_origin_protection=None,
                               http_allowed_hosts=None, http_allowed_origins=None)
    monkeypatch.setattr(asgi, "fastmcp", SimpleNamespace(settings=settings))
    app = create_app(remote_settings(), disabled_auth_settings())
    headers = {"accept": "application/json, text/event-stream", "origin": "https://allowed.test"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"},
    }}
    with TestClient(app, base_url="http://allowed.test") as client:
        valid = client.post("/mcp", json=payload, headers=headers)
        wrong_host = client.post("/mcp", json=payload, headers={**headers, "host": "evil.test"})
        wrong_origin = client.post("/mcp", json=payload, headers={**headers, "origin": "https://evil.test"})
    assert valid.status_code == 200
    assert valid.headers["cache-control"] == "no-store"
    assert wrong_host.status_code == 421
    assert wrong_origin.status_code == 403
