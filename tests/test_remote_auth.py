import json
import os
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
import uvicorn
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier, RSAKeyPair
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import AnyHttpUrl
from starlette.testclient import TestClient

import mcp_trendpulse.asgi as asgi_module
from mcp_trendpulse import digestseo, hosted
from mcp_trendpulse._transport_log_privacy import transport_log_privacy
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


@pytest.mark.parametrize("variable", [
    "TRENDPULSE_CLERK_ISSUER", "TRENDPULSE_CLERK_JWKS_URI", "TRENDPULSE_PUBLIC_BASE_URL",
])
@pytest.mark.parametrize("value", [
    "https://@example.test", "https://example.test?", "https://example.test#",
    "https://example.test:0", "https://example.test:", "https://example.test:99999",
    "https://example%2etest", "https://exam\nple.test", "https://example.test\\@other.test",
])
def test_clerk_endpoints_reject_ambiguous_authorities(variable, value):
    env = {
        "TRENDPULSE_AUTH_MODE": "clerk",
        "TRENDPULSE_CLERK_ISSUER": ISSUER,
        "TRENDPULSE_CLERK_AUDIENCE": AUDIENCE,
        "TRENDPULSE_PUBLIC_BASE_URL": PUBLIC_BASE_URL,
        variable: value,
    }
    with pytest.raises(ValueError, match=variable):
        get_remote_auth_settings(env)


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


def _run_loopback_auth_child(public_key_file, port_file, interrupted_file):
    """Test-only child: real HTTP and auth, entirely synthetic provider work."""
    public_key = Path(public_key_file).read_text(encoding="utf-8")
    provider = static_remote_auth(SimpleNamespace(public_key=public_key))
    asgi_module.build_remote_auth_provider = lambda settings: provider if settings.mode == "clerk" else None
    trends = SimpleNamespace(provider_id="offline", get_related_queries=AsyncMock(return_value={}))
    hosted.get_provider_set = lambda: SimpleNamespace(trends=trends)

    def fake_context(*, url, authorization, project_id, keywords, days):
        # Independently validate the forwarded credential as the downstream
        # service would. Never make a real DigestSEO or Clerk request.
        claims = jwt.decode(
            authorization.removeprefix("Bearer "), public_key,
            algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER,
        )
        if project_id == "project_interrupt":
            Path(interrupted_file).write_text("started", encoding="utf-8")
            time.sleep(60)
            raise AssertionError("Interrupted test request should not finish")
        connection = digestseo.get_http_request().client
        assert connection is not None
        return {
            "project": {
                "id": project_id,
                "name": "SYNTHETIC_CONTEXT_" + claims["sub"],
                "origin": f"https://example.test/fixture-port-{connection.port}",
            },
            "gsc": {"available": False, "metrics": []},
        }

    digestseo._post_context_sync = fake_context
    settings = RemoteHttpSettings(path="/mcp", allowed_hosts=("127.0.0.1:*",), allowed_origins=())
    app = create_app(settings, clerk_settings())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        Path(port_file).write_text(str(port), encoding="utf-8")
        with transport_log_privacy():
            uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=port, http="h11",
                access_log=False, use_colors=False, log_level="warning",
            )).run(sockets=[listener])


@contextmanager
def _loopback_auth_process(tmp_path, public_key_file, suffix):
    root = Path(__file__).resolve().parents[1]
    port_file = tmp_path / f"port-{suffix}"
    interrupted_file = tmp_path / f"interrupted-{suffix}"
    stderr = tmp_path / f"stderr-{suffix}.log"
    program = (
        "import runpy,sys; "
        "runpy.run_path(sys.argv[1])['_run_loopback_auth_child'](sys.argv[2],sys.argv[3],sys.argv[4])"
    )
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(root / "src"),
        "TRENDPULSE_AUTH_MODE": "disabled",
        "TRENDPULSE_DIGESTSEO_CONTEXT_URL": "https://example.test/synthetic-context",
    })
    with stderr.open("wb") as error_log:
        child = subprocess.Popen(
            [sys.executable, "-u", "-c", program, str(Path(__file__).resolve()),
             str(public_key_file), str(port_file), str(interrupted_file)],
            cwd=root, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=error_log,
        )
        try:
            base_url = None
            deadline = time.monotonic() + 60
            with httpx.Client(trust_env=False, timeout=1) as probe:
                while time.monotonic() < deadline and child.poll() is None:
                    if port_file.exists():
                        value = port_file.read_text(encoding="utf-8")
                        if value.isdigit():
                            candidate = f"http://127.0.0.1:{value}"
                            try:
                                if probe.get(candidate + "/health").status_code == 200:
                                    base_url = candidate
                                    break
                            except httpx.TransportError:
                                pass
                    time.sleep(0.1)
            assert base_url is not None, (
                f"Test-only HTTP child failed to start (exit={child.poll()}): "
                + stderr.read_text(encoding="utf-8", errors="replace")[-1500:]
            )
            yield child, base_url, interrupted_file
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


def test_real_authenticated_http_connection_reuse_and_abrupt_recovery(tmp_path):
    key_pair = RSAKeyPair.generate()
    public_key_file = tmp_path / "synthetic-public.pem"
    public_key_file.write_text(key_pair.public_key, encoding="utf-8")
    alice = _signed_token(key_pair, "alice")
    bob = _signed_token(key_pair, "bob")
    refreshed = _signed_token(key_pair, "alice", expires_in_seconds=7200)
    expired = _signed_token(key_pair, "alice", expires_in_seconds=-3600)

    with _loopback_auth_process(tmp_path, public_key_file, "first") as (child, url, interrupted):
        with httpx.Client(
            base_url=url, trust_env=False, timeout=20,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        ) as client:
            first = _call_context(client, alice)
            second = _call_context(client, bob)
            _assert_private_success(first, "SYNTHETIC_CONTEXT_alice", "SYNTHETIC_CONTEXT_bob")
            _assert_private_success(second, "SYNTHETIC_CONTEXT_bob", "SYNTHETIC_CONTEXT_alice")
            first_port = re.search(r"fixture-port-(\d+)", first.text)
            second_port = re.search(r"fixture-port-(\d+)", second.text)
            assert first_port and second_port and first_port.group(1) == second_port.group(1)
            assert _call_context(client, None).status_code == 401
            assert _call_context(client, expired).status_code == 401
            # Interrupt one authenticated request inside the synthetic downstream
            # operation. The caller must observe failure rather than a replay.
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    _rpc, client, "tools/call",
                    {"name": "find_seo_opportunities", "arguments": {
                        "seed_keyword": "seo", "project_id": "project_interrupt",
                    }},
                    token=alice,
                )
                deadline = time.monotonic() + 12
                while not interrupted.exists() and not future.done() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert interrupted.exists(), "Synthetic downstream operation did not start"
                child.kill()
                assert child.wait(timeout=10) != 0
                with pytest.raises(httpx.TransportError):
                    future.result(timeout=10)

    # A new process on a fresh isolated endpoint starts without any previous
    # session/connection state. A forged session ID cannot replace credentials.
    with _loopback_auth_process(tmp_path, public_key_file, "second") as (_, url, interrupted):
        with httpx.Client(base_url=url, trust_env=False, timeout=15) as client:
            assert _call_context(
                client, None, extra_headers=[("mcp-session-id", "synthetic-stale-session")],
            ).status_code == 401
            assert _call_context(client, expired).status_code == 401
            _assert_private_success(
                _call_context(client, refreshed), "SYNTHETIC_CONTEXT_alice", "SYNTHETIC_CONTEXT_bob",
            )
            assert not interrupted.exists()
