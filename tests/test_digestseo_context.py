import json
import time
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
            SimpleNamespace(read=lambda size=-1: error_body),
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
            SimpleNamespace(read=lambda size=-1: body),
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
