import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier, RSAKeyPair
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import AnyHttpUrl
from starlette.testclient import TestClient

import mcp_trendpulse.asgi as asgi_module
from mcp_trendpulse import digestseo, hosted
from mcp_trendpulse.asgi import create_app
from mcp_trendpulse.auth import build_remote_auth_provider
from mcp_trendpulse.config import (
    CLERK_OAUTH_SCOPES,
    RemoteAuthSettings,
    RemoteHttpSettings,
    get_remote_auth_settings,
)


ISSUER = "https://issuer.example.test"
PUBLIC_BASE_URL = "https://allowed.test"
AUDIENCE = "trendpulse-client"


def remote_http_settings() -> RemoteHttpSettings:
    return RemoteHttpSettings(
        path="/mcp",
        allowed_hosts=("allowed.test",),
        allowed_origins=("https://allowed.test",),
    )


def clerk_settings() -> RemoteAuthSettings:
    return RemoteAuthSettings(
        mode="clerk",
        issuer=ISSUER,
        jwks_uri=f"{ISSUER}/.well-known/jwks.json",
        audience=(AUDIENCE,),
        public_base_url=PUBLIC_BASE_URL,
    )


def initialize_payload() -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": LATEST_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "oauth-test", "version": "1.0"},
        },
    }


def decode_initialize_response(response) -> dict:
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        return response.json()
    assert content_type.startswith("text/event-stream")
    data_lines = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert data_lines
    return json.loads(data_lines[-1])


def static_remote_auth(key_pair: RSAKeyPair) -> RemoteAuthProvider:
    verifier = JWTVerifier(
        public_key=key_pair.public_key,
        issuer=ISSUER,
        audience=AUDIENCE,
        algorithm="RS256",
        required_scopes=["openid"],
        base_url=PUBLIC_BASE_URL,
    )
    return RemoteAuthProvider(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(ISSUER)],
        base_url=PUBLIC_BASE_URL,
        scopes_supported=list(CLERK_OAUTH_SCOPES),
        resource_name="TrendPulse by DigestSEO",
    )


def test_remote_auth_settings_default_disabled_for_local_development():
    assert get_remote_auth_settings({}) == RemoteAuthSettings(mode="disabled")


def test_remote_auth_settings_require_complete_https_clerk_configuration():
    complete = get_remote_auth_settings(
        {
            "TRENDPULSE_AUTH_MODE": "clerk",
            "TRENDPULSE_CLERK_ISSUER": "https://clerk.example.test/",
            "TRENDPULSE_PUBLIC_BASE_URL": "https://trendpulse.example.test/",
            "TRENDPULSE_CLERK_AUDIENCE": "client-a, client-b",
        }
    )
    assert complete.mode == "clerk"
    assert complete.issuer == "https://clerk.example.test"
    assert complete.jwks_uri == "https://clerk.example.test/.well-known/jwks.json"
    assert complete.public_base_url == "https://trendpulse.example.test"
    assert complete.audience == ("client-a", "client-b")

    with pytest.raises(ValueError, match="AUTH_MODE"):
        get_remote_auth_settings({"TRENDPULSE_AUTH_MODE": "maybe"})
    with pytest.raises(ValueError, match="CLERK_ISSUER"):
        get_remote_auth_settings(
            {
                "TRENDPULSE_AUTH_MODE": "clerk",
                "TRENDPULSE_PUBLIC_BASE_URL": "https://trendpulse.example.test",
                "TRENDPULSE_CLERK_AUDIENCE": "client-a",
            }
        )
    with pytest.raises(ValueError, match="PUBLIC_BASE_URL"):
        get_remote_auth_settings(
            {
                "TRENDPULSE_AUTH_MODE": "clerk",
                "TRENDPULSE_CLERK_ISSUER": "https://clerk.example.test",
                "TRENDPULSE_CLERK_AUDIENCE": "client-a",
            }
        )
    with pytest.raises(ValueError, match="absolute HTTPS"):
        get_remote_auth_settings(
            {
                "TRENDPULSE_AUTH_MODE": "clerk",
                "TRENDPULSE_CLERK_ISSUER": "http://clerk.example.test",
                "TRENDPULSE_PUBLIC_BASE_URL": "https://trendpulse.example.test",
                "TRENDPULSE_CLERK_AUDIENCE": "client-a",
            }
        )
    with pytest.raises(ValueError, match="without a path"):
        get_remote_auth_settings(
            {
                "TRENDPULSE_AUTH_MODE": "clerk",
                "TRENDPULSE_CLERK_ISSUER": "https://clerk.example.test",
                "TRENDPULSE_PUBLIC_BASE_URL": "https://trendpulse.example.test/mcp",
                "TRENDPULSE_CLERK_AUDIENCE": "client-a",
            }
        )
    with pytest.raises(ValueError, match="AUDIENCE"):
        get_remote_auth_settings(
            {
                "TRENDPULSE_AUTH_MODE": "clerk",
                "TRENDPULSE_CLERK_ISSUER": "https://clerk.example.test",
                "TRENDPULSE_PUBLIC_BASE_URL": "https://trendpulse.example.test",
            }
        )


def test_build_remote_auth_provider_uses_clerk_jwt_contract():
    provider = build_remote_auth_provider(clerk_settings())
    assert isinstance(provider, RemoteAuthProvider)
    assert [str(url).rstrip("/") for url in provider.authorization_servers] == [ISSUER]
    assert provider.required_scopes == ["openid"]
    verifier = provider.token_verifier
    assert isinstance(verifier, JWTVerifier)
    assert verifier.issuer == ISSUER
    assert verifier.audience == [AUDIENCE]
    assert verifier.jwks_uri == f"{ISSUER}/.well-known/jwks.json"
    assert verifier.algorithm == "RS256"


def test_clerk_mode_publishes_protected_resource_metadata_and_requires_bearer(monkeypatch):
    key_pair = RSAKeyPair.generate()
    provider = static_remote_auth(key_pair)
    monkeypatch.setattr(asgi_module, "build_remote_auth_provider", lambda _: provider)
    app = create_app(remote_http_settings(), clerk_settings())

    with TestClient(app, base_url=PUBLIC_BASE_URL) as client:
        metadata = client.get("/.well-known/oauth-protected-resource/mcp")
        unauthenticated = client.post(
            "/mcp",
            json=initialize_payload(),
            headers={"accept": "application/json, text/event-stream"},
        )

    assert metadata.status_code == 200
    payload = metadata.json()
    assert payload["resource"] == f"{PUBLIC_BASE_URL}/mcp"
    assert payload["authorization_servers"] == [f"{ISSUER}/"]
    assert set(CLERK_OAUTH_SCOPES).issubset(set(payload["scopes_supported"]))

    assert unauthenticated.status_code == 401
    challenge = unauthenticated.headers.get("www-authenticate", "")
    assert challenge.startswith("Bearer")
    assert "resource_metadata=" in challenge


def test_clerk_mode_accepts_correct_signed_audienced_scoped_token(monkeypatch):
    key_pair = RSAKeyPair.generate()
    provider = static_remote_auth(key_pair)
    monkeypatch.setattr(asgi_module, "build_remote_auth_provider", lambda _: provider)
    app = create_app(remote_http_settings(), clerk_settings())
    token = key_pair.create_token(
        subject="user_test",
        issuer=ISSUER,
        audience=AUDIENCE,
        scopes=["openid", "profile"],
        additional_claims={"client_id": AUDIENCE},
    )

    with TestClient(app, base_url=PUBLIC_BASE_URL) as client:
        response = client.post(
            "/mcp",
            json=initialize_payload(),
            headers={
                "accept": "application/json, text/event-stream",
                "authorization": f"Bearer {token}",
            },
        )

    assert response.status_code == 200
    payload = decode_initialize_response(response)
    assert payload["id"] == 1
    assert payload["result"]["serverInfo"]["name"] == "trendpulse-by-digestseo"


def test_clerk_mode_rejects_wrong_audience_and_missing_scope(monkeypatch):
    key_pair = RSAKeyPair.generate()
    provider = static_remote_auth(key_pair)
    monkeypatch.setattr(asgi_module, "build_remote_auth_provider", lambda _: provider)
    app = create_app(remote_http_settings(), clerk_settings())

    wrong_audience = key_pair.create_token(
        subject="user_test",
        issuer=ISSUER,
        audience="other-client",
        scopes=["openid"],
        additional_claims={"client_id": "other-client"},
    )
    missing_scope = key_pair.create_token(
        subject="user_test",
        issuer=ISSUER,
        audience=AUDIENCE,
        scopes=["profile"],
        additional_claims={"client_id": AUDIENCE},
    )

    with TestClient(app, base_url=PUBLIC_BASE_URL) as client:
        audience_response = client.post(
            "/mcp",
            json=initialize_payload(),
            headers={
                "accept": "application/json, text/event-stream",
                "authorization": f"Bearer {wrong_audience}",
            },
        )
        scope_response = client.post(
            "/mcp",
            json=initialize_payload(),
            headers={
                "accept": "application/json, text/event-stream",
                "authorization": f"Bearer {missing_scope}",
            },
        )

    assert audience_response.status_code == 401
    assert scope_response.status_code == 401


def _signed_token(key_pair, subject, *, expires_in_seconds=3600):
    return key_pair.create_token(
        subject=subject, issuer=ISSUER, audience=AUDIENCE, scopes=["openid"],
        expires_in_seconds=expires_in_seconds, additional_claims={"client_id": AUDIENCE},
    )


def _rpc(client, method, params, *, token=None, extra_headers=()):
    headers = [
        ("accept", "application/json, text/event-stream"),
        ("mcp-protocol-version", LATEST_PROTOCOL_VERSION),
    ]
    if token is not None:
        headers.append(("authorization", f"Bearer {token}"))
    headers.extend(extra_headers)
    return client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=headers,
    )


def _call_context(client, token, *, extra_headers=()):
    return _rpc(
        client, "tools/call",
        {"name": "find_seo_opportunities", "arguments": {"seed_keyword": "seo", "project_id": "project_same"}},
        token=token, extra_headers=extra_headers,
    )


def _assert_private_success(response, expected, other):
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "mcp-session-id" not in response.headers
    payload = decode_initialize_response(response)
    assert not payload.get("error")
    assert not payload["result"].get("isError")
    serialized = json.dumps(payload)
    assert expected in serialized
    assert other not in serialized


def test_app_construction_passes_explicit_auth_without_mutating_shared_server(monkeypatch):
    key_pair = RSAKeyPair.generate()
    provider = static_remote_auth(key_pair)
    original_auth = hosted.hosted_mcp.auth
    actual_factory = asgi_module.create_streamable_http_app
    seen = []

    def spy(**kwargs):
        assert hosted.hosted_mcp.auth is original_auth
        seen.append(kwargs["auth"])
        return actual_factory(**kwargs)

    monkeypatch.setattr(asgi_module, "create_streamable_http_app", spy)
    monkeypatch.setattr(
        asgi_module, "build_remote_auth_provider", lambda settings: provider if settings.mode == "clerk" else None,
    )
    protected = create_app(remote_http_settings(), clerk_settings())
    unprotected = create_app(remote_http_settings(), RemoteAuthSettings(mode="disabled"))
    assert seen == [provider, None]
    assert protected.inner_app.state.fastmcp_auth is provider
    assert unprotected.inner_app.state.fastmcp_auth is None
    assert hosted.hosted_mcp.auth is original_auth


def test_authenticated_stateless_reconnect_and_context_isolation(monkeypatch):
    key_pair = RSAKeyPair.generate()
    provider = static_remote_auth(key_pair)
    monkeypatch.setattr(asgi_module, "build_remote_auth_provider", lambda _: provider)
    alice = _signed_token(key_pair, "synthetic-alice")
    bob = _signed_token(key_pair, "synthetic-bob")
    refreshed = _signed_token(key_pair, "synthetic-alice", expires_in_seconds=7200)
    expired = _signed_token(key_pair, "synthetic-alice", expires_in_seconds=-3600)
    identities = {
        f"Bearer {alice}": "SYNTHETIC_ALICE_CONTEXT",
        f"Bearer {refreshed}": "SYNTHETIC_ALICE_CONTEXT",
        f"Bearer {bob}": "SYNTHETIC_BOB_CONTEXT",
    }
    trends = SimpleNamespace(provider_id="offline", get_related_queries=AsyncMock(return_value={}))
    monkeypatch.setattr(hosted, "get_provider_set", lambda: SimpleNamespace(trends=trends))
    calls = []
    calls_lock = Lock()
    simultaneous = Barrier(2)

    def fake_context(*, url, authorization, project_id, keywords, days):
        assert project_id == "project_same"
        assert authorization in identities
        with calls_lock:
            calls.append(authorization)
        if authorization in (f"Bearer {alice}", f"Bearer {bob}"):
            simultaneous.wait(timeout=10)
        return {
            "project": {"id": project_id, "name": identities[authorization], "origin": "https://example.test"},
            "gsc": {"available": False, "metrics": []},
        }

    monkeypatch.setattr(digestseo, "_post_context_sync", fake_context)
    app = create_app(remote_http_settings(), clerk_settings())
    with TestClient(app, base_url=PUBLIC_BASE_URL) as client:
        init = client.post(
            "/mcp", json=initialize_payload(),
            headers={"accept": "application/json, text/event-stream", "authorization": f"Bearer {alice}"},
        )
        assert init.status_code == 200
        assert init.headers["cache-control"] == "no-store"
        assert "mcp-session-id" not in init.headers
        # Both signed users intentionally share the same JSON-RPC ID and project ID.
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(_call_context, client, alice)
            two = pool.submit(_call_context, client, bob)
            alice_response = one.result(timeout=20)
            bob_response = two.result(timeout=20)
        _assert_private_success(alice_response, identities[f"Bearer {alice}"], identities[f"Bearer {bob}"])
        _assert_private_success(bob_response, identities[f"Bearer {bob}"], identities[f"Bearer {alice}"])
        for bad in (None, expired, "invalid"):
            response = _call_context(client, bad)
            assert response.status_code == 401
            assert response.headers["cache-control"] == "no-store"
        duplicate = _call_context(client, alice, extra_headers=[("authorization", f"Bearer {bob}")])
        assert duplicate.status_code == 400
        assert duplicate.headers["cache-control"] == "no-store"
        assert alice not in duplicate.text and bob not in duplicate.text
        _assert_private_success(
            _call_context(client, refreshed), identities[f"Bearer {alice}"], identities[f"Bearer {bob}"],
        )

    # A new ASGI lifespan/session manager must not recover identity from any
    # previous initialize or connection; a valid fresh request is sufficient.
    restarted = create_app(remote_http_settings(), clerk_settings())
    with TestClient(restarted, base_url=PUBLIC_BASE_URL) as client:
        assert _call_context(client, None).status_code == 401
        _assert_private_success(
            _call_context(client, refreshed), identities[f"Bearer {alice}"], identities[f"Bearer {bob}"],
        )
    assert sorted(calls) == sorted([f"Bearer {alice}", f"Bearer {bob}", f"Bearer {refreshed}", f"Bearer {refreshed}"])


def test_disabled_auth_cannot_forward_raw_bearer_to_private_context(monkeypatch):
    trends = SimpleNamespace(provider_id="offline", get_related_queries=AsyncMock(return_value={}))
    monkeypatch.setattr(hosted, "get_provider_set", lambda: SimpleNamespace(trends=trends))
    calls = []

    def forbidden(**kwargs):
        calls.append(True)
        raise AssertionError("An unverified bearer must never reach DigestSEO")

    monkeypatch.setattr(digestseo, "_post_context_sync", forbidden)
    app = create_app(remote_http_settings(), RemoteAuthSettings(mode="disabled"))
    with TestClient(app, base_url=PUBLIC_BASE_URL) as client:
        response = _call_context(client, "synthetic-unverified")
    assert response.status_code == 200
    payload = decode_initialize_response(response)
    assert payload.get("error") or payload["result"].get("isError")
    assert not calls
    assert "synthetic-unverified" not in json.dumps(payload)
