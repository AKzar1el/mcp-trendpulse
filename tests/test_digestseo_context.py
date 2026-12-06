import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from starlette.requests import Request

from mcp_trendpulse import digestseo
from mcp_trendpulse.providers import get_provider_set, use_provider_set


class FakeResponse:
    def __init__(self, payload, *, headers=None):
        self.body = json.dumps(payload).encode("utf-8")
        self.headers = headers or {"content-length": str(len(self.body))}

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_digestseo_context_url_requires_https_and_rejects_credential_like_parts():
    assert digestseo.get_digestseo_context_url({}) == digestseo.DEFAULT_DIGESTSEO_CONTEXT_URL
    assert (
        digestseo.get_digestseo_context_url(
            {"TRENDPULSE_DIGESTSEO_CONTEXT_URL": "https://staging.example.test/context"}
        )
        == "https://staging.example.test/context"
    )

    with pytest.raises(ValueError, match="absolute HTTPS"):
        digestseo.get_digestseo_context_url(
            {"TRENDPULSE_DIGESTSEO_CONTEXT_URL": "http://digestseo.com/api/trendpulse/context"}
        )
    with pytest.raises(ValueError, match="must not include"):
        digestseo.get_digestseo_context_url(
            {"TRENDPULSE_DIGESTSEO_CONTEXT_URL": "https://user@digestseo.com/api/trendpulse/context"}
        )
    with pytest.raises(ValueError, match="must not include"):
        digestseo.get_digestseo_context_url(
            {"TRENDPULSE_DIGESTSEO_CONTEXT_URL": "https://digestseo.com/api/trendpulse/context?next=x"}
        )


def _request_with_bearer(headers, *, verified=None, expires_at=None):
    scope = {
        "type": "http",
        "headers": [(b"authorization", value.encode("ascii")) for value in headers],
    }
    if verified is not None:
        scope["user"] = AuthenticatedUser(AccessToken(
            token=verified, client_id="synthetic-client", scopes=["openid"], expires_at=expires_at,
        ))
    return Request(scope)


@pytest.mark.parametrize("headers,verified,expired", [
    ([], None, False),
    (["Bearer unverified"], None, False),
    (["Bearer different"], "verified", False),
    (["Bearer verified", "Bearer different"], "verified", False),
    (["Bearer verified", "Bearer verified"], "verified", False),
    ([], "verified", False),
    (["Bearer verified"], "verified", True),
])
def test_current_bearer_header_requires_authenticated_http_context(monkeypatch, headers, verified, expired):
    request = _request_with_bearer(
        headers, verified=verified, expires_at=int(time.time()) - 60 if expired else None,
    )
    monkeypatch.setattr(digestseo, "get_http_request", lambda: request)
    with pytest.raises(digestseo.DigestSeoContextError, match="authenticated hosted MCP") as exc:
        digestseo._current_bearer_header()
    assert exc.value.code == "digestseo_auth_required"
    assert exc.value.status == 401


def test_current_bearer_header_uses_verified_current_request_only(monkeypatch):
    request = _request_with_bearer(["bEaReR verified"], verified="verified", expires_at=int(time.time()) + 60)
    monkeypatch.setattr(digestseo, "get_http_request", lambda: request)
    assert digestseo._current_bearer_header() == "Bearer verified"

    def absent():
        raise RuntimeError("no request")

    monkeypatch.setattr(digestseo, "get_http_request", absent)
    with pytest.raises(digestseo.DigestSeoContextError, match="authenticated hosted MCP"):
        digestseo._current_bearer_header()


@pytest.mark.asyncio
async def test_context_client_forwards_bearer_only_as_header_and_bounds_payload(monkeypatch):
    captured = {}
    payload = {
        "project": {"id": "project_1", "name": "Example", "origin": "https://example.com"},
        "gsc": {"available": True, "metrics": []},
    }

    def fake_open(request, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["content_type"] = request.get_header("Content-type")
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse(payload)

    monkeypatch.setattr(digestseo, "_open_no_redirects", fake_open)
    result = await digestseo.fetch_digestseo_project_context(
        project_id="project_1",
        keywords=[f"keyword {index}" for index in range(8)],
        days=200,
        authorization_header="Bearer secret-clerk-token",
        context_url="https://digestseo.example.test/api/trendpulse/context",
    )

    assert result == payload
    assert captured["url"] == "https://digestseo.example.test/api/trendpulse/context"
    assert captured["authorization"] == "Bearer secret-clerk-token"
    assert captured["content_type"] == "application/json"
    assert captured["body"] == {
        "projectId": "project_1",
        "keywords": [f"keyword {index}" for index in range(5)],
        "days": 90,
    }
    assert "secret-clerk-token" not in json.dumps(captured["body"])
    assert captured["timeout"] == digestseo.CONTEXT_TIMEOUT_SECONDS


def test_context_client_blocks_redirects_instead_of_forwarding_bearer(monkeypatch):
    error_body = json.dumps({"error": "redirect", "message": "Moved"}).encode("utf-8")

    def fake_open(request, timeout):
        raise HTTPError(
            request.full_url,
            302,
            "Found",
            {"location": "https://evil.example.test/context"},
            SimpleNamespace(read=lambda size=-1: error_body, close=lambda: None),
        )

    monkeypatch.setattr(digestseo, "_open_no_redirects", fake_open)
    with pytest.raises(digestseo.DigestSeoContextError, match="redirects are not allowed") as exc:
        digestseo._post_context_sync(
            url="https://digestseo.example.test/api/trendpulse/context",
            authorization="Bearer secret",
            project_id="project_1",
            keywords=["seo"],
            days=28,
        )
    assert exc.value.code == "digestseo_redirect_blocked"
    assert exc.value.status == 302


def test_context_client_bounds_response_size(monkeypatch):
    oversized = b"x" * (digestseo.MAX_CONTEXT_RESPONSE_BYTES + 1)

    class OversizedResponse:
        headers = {}

        def read(self, size=-1):
            return oversized if size < 0 else oversized[:size]

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(digestseo, "_open_no_redirects", lambda request, timeout: OversizedResponse())
    with pytest.raises(digestseo.DigestSeoContextError, match="larger than the allowed limit") as exc:
        digestseo._post_context_sync(
            url="https://digestseo.example.test/api/trendpulse/context",
            authorization="Bearer secret",
            project_id="project_1",
            keywords=["seo"],
            days=28,
        )
    assert exc.value.code == "digestseo_response_too_large"


def test_context_client_maps_project_not_found_without_echoing_remote_details(monkeypatch):
    body = json.dumps({"error": "project_not_found", "message": "internal project detail"}).encode("utf-8")

    def fake_open(request, timeout):
        raise HTTPError(
            request.full_url,
            404,
            "Not Found",
            {},
            SimpleNamespace(read=lambda size=-1: body, close=lambda: None),
        )

    monkeypatch.setattr(digestseo, "_open_no_redirects", fake_open)
    with pytest.raises(digestseo.DigestSeoContextError, match="not found for this account") as exc:
        digestseo._post_context_sync(
            url="https://digestseo.example.test/api/trendpulse/context",
            authorization="Bearer secret",
            project_id="project_1",
            keywords=["seo"],
            days=28,
        )
    assert exc.value.code == "project_not_found"
    assert exc.value.status == 404
    assert "internal project detail" not in str(exc.value)


def test_context_client_preserves_auth_error_through_generator_provider_scope(monkeypatch):
    body = json.dumps({"error": "forbidden", "message": "private account details"}).encode()

    def fake_open(request, timeout):
        raise HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            SimpleNamespace(read=lambda size=-1: body, close=lambda: None),
        )

    monkeypatch.setattr(digestseo, "_open_no_redirects", fake_open)
    with pytest.raises(digestseo.DigestSeoContextError, match="denied access") as exc:
        with use_provider_set(get_provider_set()):
            digestseo._post_context_sync(
                url="https://digestseo.example.test/api/trendpulse/context",
                authorization="Bearer secret",
                project_id="project_1",
                keywords=["seo"],
                days=28,
            )

    assert exc.value.code == "forbidden"
    assert exc.value.status == 403
    assert "private account details" not in str(exc.value)


@pytest.mark.parametrize("project", [None, {}, {"id": 123}, {"id": "other_project"}, {"id": " project_1 "}])
async def test_context_client_refuses_mismatched_response_identity(monkeypatch, project):
    monkeypatch.setattr(
        digestseo, "_open_no_redirects",
        lambda request, timeout: FakeResponse({"project": project, "gsc": {"private": "SYNTHETIC_OTHER_PROJECT"}}),
    )
    with pytest.raises(digestseo.DigestSeoContextError) as exc:
        await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=["seo"], authorization_header="Bearer synthetic",
        )
    assert exc.value.code == "digestseo_project_mismatch"
    assert "SYNTHETIC_OTHER_PROJECT" not in str(exc.value)
    assert "other_project" not in str(exc.value)


@pytest.mark.parametrize("header", ["", "Bearer ", "Bearer a b", "Basic secret", "Bearer a,b", "Bearer a\r\nb"])
async def test_invalid_explicit_credential_does_not_fall_back_to_request_or_transport(monkeypatch, header):
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid explicit credential must not fall back or send")

    monkeypatch.setattr(digestseo, "get_http_request", forbidden)
    monkeypatch.setattr(digestseo, "_open_no_redirects", forbidden)
    with pytest.raises(digestseo.DigestSeoContextError) as exc:
        await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=["seo"], authorization_header=header,
        )
    assert exc.value.status == 401


@pytest.mark.parametrize("abandon", ["timeout", "cancel"])
def test_context_queued_abandonment_never_starts_transport(monkeypatch, abandon):
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(digestseo, "_CONTEXT_WORKER_SLOTS", slot, raising=False)
    monkeypatch.setattr(digestseo, "CONTEXT_TIMEOUT_SECONDS", 0.05 if abandon == "timeout" else 10)
    calls = []

    def fake_post(**kwargs):
        calls.append(kwargs["project_id"])
        return {"project": {"id": kwargs["project_id"]}}

    monkeypatch.setattr(digestseo, "_post_context_sync", fake_post)

    async def call():
        return await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=["seo"], authorization_header="Bearer synthetic",
        )

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        entered = asyncio.Event()
        release = threading.Event()

        def occupy():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)

        blocker = loop.run_in_executor(None, occupy)
        task = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task = asyncio.create_task(call())
            await asyncio.sleep(0)
            assert not slot.acquire(blocking=False), "Queued context must own a physical slot"
            if abandon == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(digestseo.DigestSeoContextError) as caught:
                    await task
                assert caught.value.code == "digestseo_timeout"
            for _ in range(20):
                with pytest.raises(digestseo.DigestSeoContextError) as caught:
                    await call()
                assert caught.value.code == "digestseo_context_busy"
            assert not calls
        finally:
            release.set()
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await blocker
        async def drained():
            while not slot.acquire(blocking=False):
                await asyncio.sleep(0.005)
            slot.release()
        await asyncio.wait_for(drained(), 3)
        assert not calls
        monkeypatch.setattr(digestseo, "CONTEXT_TIMEOUT_SECONDS", 2)
        assert await call() == {"project": {"id": "project_1"}}
        assert calls == ["project_1"]

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 429, 500, 503])
def test_context_http_errors_never_read_or_expose_untrusted_error_bodies(status):
    closed = []

    def forbidden_read(*args):
        raise AssertionError("Private downstream error payload must not be read")

    error = HTTPError(
        "https://example.test/context", status, "SYNTHETIC_PRIVATE_MESSAGE", {},
        SimpleNamespace(read=forbidden_read, close=lambda: closed.append(True)),
    )
    result = digestseo._http_error(error)
    assert result.status == status
    assert "SYNTHETIC" not in str(result) + result.code
    assert closed == [True]


@pytest.mark.parametrize("url", [
    "http://example.test/context", "https://user@example.test/context",
    "https://example.test:/context", "https://example.test:99999/context",
    "https://example.test/context?", "https://example.test/context#",
    "https://example.test/a\nb", "https://example.test\\@other.test/context",
    "https://example%2etest/context",
])
async def test_context_override_is_validated_before_bearer_dispatch(monkeypatch, url):
    def forbidden(**kwargs):
        raise AssertionError("Unsafe context endpoint must not receive credentials")

    monkeypatch.setattr(digestseo, "_post_context_sync", forbidden)
    with pytest.raises(ValueError):
        await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=["seo"], authorization_header="Bearer synthetic",
            context_url=url,
        )


@pytest.mark.parametrize("body", [
    b'{"project":{"id":"a","id":"b"}}',
    b'{"project":{},"project":{}}',
    b'{"value":NaN}',
    b'{"value":1e999}',
    b"[" * 1500 + b"]" * 1500,
    b'{"value":' + b"9" * 5000 + b"}",
])
def test_context_rejects_ambiguous_or_malformed_json(body):
    with pytest.raises(digestseo.DigestSeoContextError) as caught:
        digestseo._decode_json(body)
    assert caught.value.code == "digestseo_invalid_response"


async def test_running_context_retains_slot_until_physical_completion(monkeypatch):
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(digestseo, "_CONTEXT_WORKER_SLOTS", slot)
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    calls = []

    def fake_post(**kwargs):
        calls.append(kwargs["project_id"])
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {"project": {"id": kwargs["project_id"]}}

    monkeypatch.setattr(digestseo, "_post_context_sync", fake_post)

    async def call():
        return await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=["seo"], authorization_header="Bearer synthetic",
        )

    task = asyncio.create_task(call())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(20):
            with pytest.raises(digestseo.DigestSeoContextError) as caught:
                await call()
            assert caught.value.code == "digestseo_context_busy"
        assert calls == ["project_1"]
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def drained():
        while not slot.acquire(blocking=False):
            await asyncio.sleep(0.005)
        slot.release()

    await asyncio.wait_for(drained(), 3)
    assert await call() == {"project": {"id": "project_1"}}
    assert calls == ["project_1", "project_1"]


def test_context_queued_expired_credential_is_never_forwarded(monkeypatch):
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(digestseo, "_CONTEXT_WORKER_SLOTS", slot)
    clock = [1000]
    monkeypatch.setattr(digestseo, "time", SimpleNamespace(time=lambda: clock[0]))
    request = _request_with_bearer(["Bearer verified"], verified="verified", expires_at=1001)
    monkeypatch.setattr(digestseo, "get_http_request", lambda: request)

    def forbidden(**kwargs):
        raise AssertionError("Expired credential reached transport")

    monkeypatch.setattr(digestseo, "_post_context_sync", forbidden)

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        entered = asyncio.Event()
        release = threading.Event()

        def occupy():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)

        blocker = loop.run_in_executor(None, occupy)
        task = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task = asyncio.create_task(digestseo.fetch_digestseo_project_context(
                project_id="project_1", keywords=["seo"],
            ))
            await asyncio.sleep(0)
            assert not slot.acquire(blocking=False)
            clock[0] = 1002
            release.set()
            with pytest.raises(digestseo.DigestSeoContextError) as caught:
                await asyncio.wait_for(task, 3)
            assert caught.value.status == 401
        finally:
            release.set()
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await blocker

    asyncio.run(scenario())


def test_context_transport_disables_inherited_proxies_and_redirects(monkeypatch):
    sentinel = object()
    request = object()
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic-proxy.test:8080")

    def fake_builder(*handlers):
        assert len(handlers) == 2
        assert isinstance(handlers[0], digestseo.ProxyHandler)
        assert handlers[0].proxies == {}
        assert isinstance(handlers[1], digestseo._NoRedirectHandler)
        assert handlers[1].redirect_request(None, None, 302, "", {}, "https://other.test") is None

        def open_request(received, *, timeout):
            assert received is request
            assert timeout == 12
            return sentinel

        return SimpleNamespace(open=open_request)

    monkeypatch.setattr(digestseo, "build_opener", fake_builder)
    assert digestseo._open_no_redirects(request, 12) is sentinel


@pytest.mark.parametrize("keywords", [
    ["x" * 1025],
    [chr(0x1F600) * 1024] * 5,
])
async def test_context_rejects_overlong_keyword_or_encoded_request(monkeypatch, keywords):
    def forbidden(*args, **kwargs):
        raise AssertionError("Oversized context request must not reach network")

    monkeypatch.setattr(digestseo, "_open_no_redirects", forbidden)
    with pytest.raises(digestseo.DigestSeoContextError) as caught:
        await digestseo.fetch_digestseo_project_context(
            project_id="project_1", keywords=keywords, authorization_header="Bearer synthetic",
        )
    assert caught.value.code == "digestseo_request_too_large"
    assert caught.value.status == 400


def test_context_incomplete_read_is_sanitized(monkeypatch):
    class BrokenResponse(FakeResponse):
        def read(self, size=-1):
            raise IncompleteRead(b"SYNTHETIC_PRIVATE_RESPONSE")

    monkeypatch.setattr(digestseo, "_open_no_redirects", lambda *args: BrokenResponse({}))
    with pytest.raises(digestseo.DigestSeoContextError) as caught:
        digestseo._post_context_sync(
            url="https://example.test/context", authorization="Bearer synthetic",
            project_id="project_1", keywords=["seo"], days=28,
        )
    assert caught.value.status == 503
    assert "SYNTHETIC_PRIVATE_RESPONSE" not in str(caught.value)
