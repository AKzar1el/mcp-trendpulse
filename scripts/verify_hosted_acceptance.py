"""Offline hosted TLS/JWKS and tenant-context acceptance.

Run with the locked installed interpreter in isolated mode. The container
gate additionally disables network interfaces other than loopback. Only
the Trends provider is replaced; auth and context HTTP clients are real.
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import logging
import os
import runpy
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import jwt
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from mcp.types import LATEST_PROTOCOL_VERSION


AUDIENCE = "fixture-client"
TOOLS = {
    "discover_trends", "analyze_keyword_trend", "compare_keyword_trends",
    "discover_related_demand", "get_trend_context", "find_seo_opportunities",
}


def certificate_files(root):
    """Ephemeral local CA and IP-SAN leaf, never a production credential."""
    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Hosted acceptance fixture CA")])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])

    def builder(subject, issuer, key):
        return (
            x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=2))
        )

    ca = builder(ca_name, ca_name, ca_key).add_extension(
        x509.BasicConstraints(ca=True, path_length=0), critical=True,
    ).add_extension(
        x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False,
    ).add_extension(
        x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True,
    ).sign(ca_key, hashes.SHA256())
    leaf = builder(leaf_name, ca_name, leaf_key).add_extension(
        x509.BasicConstraints(ca=False, path_length=None), critical=True,
    ).add_extension(
        x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False,
    ).add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False,
    ).add_extension(
        x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False,
    ).add_extension(
        x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False,
    ).sign(ca_key, hashes.SHA256())
    ca_path, cert_path, key_path = (root / name for name in ("ca.pem", "leaf.pem", "leaf-key.pem"))
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(leaf_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    return ca_path, cert_path, key_path


class Fixture:
    def __init__(self):
        self.keys = {kid: rsa.generate_private_key(public_exponent=65537, key_size=2048) for kid in ("a", "b")}
        self.published = ("a",)
        self.available = True
        self.lock = threading.Lock()
        self.jwks_requests = 0
        self.context_calls = []
        self.redirect_calls = 0
        self.logs = []

    def token(self, subject, *, kid="a", signing_key=None, **claims):
        now = int(time.time())
        payload = {
            "iss": self.issuer, "aud": AUDIENCE, "sub": subject,
            "scope": "openid", "client_id": AUDIENCE, "iat": now, "exp": now + 600,
        }
        payload.update(claims)
        return jwt.encode(payload, signing_key or self.keys["a" if kid not in self.keys else kid],
                          algorithm="RS256", headers={"kid": kid})

    def jwks(self):
        keys = []
        for kid in self.published:
            row = jwt.algorithms.RSAAlgorithm.to_jwk(self.keys[kid].public_key(), as_dict=True)
            keys.append({**row, "kid": kid, "alg": "RS256", "use": "sig"})
        return {"keys": keys}


@contextmanager
def upstream(fixture, cert, key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, payload, headers=()):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != "/jwks":
                self.reply(404, {})
                return
            with fixture.lock:
                fixture.jwks_requests += 1
                available, data = fixture.available, fixture.jwks()
            self.reply(200 if available else 503, data if available else {})

        def do_POST(self):
            if self.path == "/redirect-target":
                with fixture.lock:
                    fixture.redirect_calls += 1
                self.reply(500, {})
                return
            if self.path != "/context":
                self.reply(404, {})
                return
            try:
                auth = self.headers.get_all("Authorization")
                if len(auth or []) != 1 or not auth[0].startswith("Bearer "):
                    raise ValueError("Missing or ambiguous credential")
                token = auth[0][7:]
                kid = jwt.get_unverified_header(token)["kid"]
                claims = jwt.decode(token, fixture.keys[kid].public_key(), algorithms=["RS256"],
                                    audience=AUDIENCE, issuer=fixture.issuer)
                assert claims["scope"] == "openid"
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                subject, project = claims["sub"], body["projectId"]
                assert subject in ("fixture-alpha", "fixture-beta") and body["days"] == 28
                assert body["keywords"] == []
            except (ValueError, KeyError, TypeError, jwt.PyJWTError, AssertionError):
                self.reply(401, {})
                return
            with fixture.lock:
                fixture.context_calls.append((subject, project))
            if project == "forbidden":
                self.reply(403, {"message": "PRIVATE_UPSTREAM_SENTINEL"})
            elif project == "rate_limit":
                self.reply(429, {"message": "PRIVATE_UPSTREAM_SENTINEL"})
            elif project == "redirect":
                self.reply(307, {}, [("Location", fixture.issuer + "/redirect-target")])
            else:
                self.reply(200, {
                    "project": {
                        "id": "wrong_project" if project == "mismatch" else project,
                        "name": f"PRIVATE_{subject}", "origin": "https://fixture.invalid",
                    },
                    "gsc": {"available": False, "metrics": []},
                })

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    fixture.issuer = f"https://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def server_child(root):
    """A fresh interpreter per replica, with the real environment-based app."""
    helpers = runpy.run_path(str(Path(__file__).with_name("verify_packaged_contracts.py")))
    helpers["install_egress_guard"]()

    class SyntheticTrends:
        provider_id = "offline"
        calls = 0

        async def get_related_queries(self, **_):
            self.calls += 1
            (root / "provider-count").write_text(str(self.calls), encoding="ascii")
            return {}

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        base = f"https://127.0.0.1:{port}"
        os.environ.update({
            "TRENDPULSE_PUBLIC_BASE_URL": base,
            "TRENDPULSE_HTTP_ALLOWED_HOSTS": f"127.0.0.1:{port}",
            "TRENDPULSE_HTTP_ALLOWED_ORIGINS": base,
        })
        from mcp_trendpulse._transport_log_privacy import transport_log_privacy

        with transport_log_privacy():
            from mcp_trendpulse import hosted
            from mcp_trendpulse.asgi import app

            trends = SyntheticTrends()
            hosted.get_provider_set = lambda: SimpleNamespace(trends=trends)
            server = uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=port, http="h11",
                ssl_certfile=os.environ["ACCEPTANCE_CERT"], ssl_keyfile=os.environ["ACCEPTANCE_KEY"], access_log=False,
                log_config=None, log_level="warning",
            ))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(30):
                    while not server.started:
                        if task.done():
                            await task
                            raise AssertionError("Hosted server exited before readiness")
                        await asyncio.sleep(.05)
                (root / "port").write_text(str(port), encoding="ascii")
                while not task.done():
                    if (root / "stop").exists():
                        break
                    await asyncio.sleep(.05)
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=15)


@asynccontextmanager
async def hosted_server(fixture, cert, key):
    # SSE-Starlette has process-wide shutdown state. A real rolling restart
    # starts a fresh process, not another server in an already stopped loop.
    with tempfile.TemporaryDirectory(prefix="replica-", dir=cert.parent) as directory:
        root = Path(directory)
        env = dict(os.environ, TRENDPULSE_AUTH_MODE="clerk", TRENDPULSE_CLERK_ISSUER=fixture.issuer,
                   TRENDPULSE_CLERK_JWKS_URI=fixture.issuer + "/jwks", TRENDPULSE_CLERK_AUDIENCE=AUDIENCE,
                   TRENDPULSE_DIGESTSEO_CONTEXT_URL=fixture.issuer + "/context",
                   ACCEPTANCE_CERT=str(cert), ACCEPTANCE_KEY=str(key))
        log_path = root / "replica.log"
        with log_path.open("wb") as stream:
            process = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).resolve()), "--child", str(root)],
                env=env, cwd=root, stdout=stream, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                async with asyncio.timeout(90):
                    while not (root / "port").exists() or not (root / "port").read_text().strip().isdigit():
                        if process.poll() is not None:
                            raise AssertionError(f"Replica exited during startup: {process.returncode}")
                        await asyncio.sleep(.1)
                yield f"https://127.0.0.1:{(root / 'port').read_text()}", root
            finally:
                (root / "stop").touch()
                try:
                    await asyncio.to_thread(process.wait, 20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait, 10)
                    raise AssertionError("Replica failed cooperative shutdown") from None
                assert process.returncode == 0, "Replica did not exit cleanly"
        fixture.logs.append(log_path.read_text(encoding="utf-8", errors="replace"))


async def rpc(client, method, params, token=None, extra=()):
    headers = [("accept", "application/json, text/event-stream"),
               ("mcp-protocol-version", LATEST_PROTOCOL_VERSION)]
    if token is not None:
        headers.append(("authorization", f"Bearer {token}"))
    response = await client.post("/mcp", headers=headers + list(extra),
                                 json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert response.headers["cache-control"] == "no-store"
    assert "mcp-session-id" not in response.headers and response.headers["x-request-id"]
    return response


def result(response):
    assert response.status_code == 200
    if response.headers["content-type"].startswith("application/json"):
        return response.json()
    return json.loads([line[6:] for line in response.text.splitlines() if line.startswith("data: ")][-1])


async def context(client, token, project="project_same"):
    return await rpc(client, "tools/call", {
        "name": "find_seo_opportunities",
        "arguments": {"seed_keyword": "synthetic seed", "project_id": project},
    }, token)


def assert_private(response, subject, other):
    payload = result(response)
    assert not payload.get("error") and not payload["result"].get("isError")
    text = json.dumps(payload)
    assert f"PRIVATE_{subject}" in text and f"PRIVATE_{other}" not in text


def assert_tool_error(response):
    payload = result(response)
    assert payload.get("error") or payload["result"].get("isError")
    assert "PRIVATE_UPSTREAM_SENTINEL" not in json.dumps(payload)


async def exercise(fixture, ca, cert, key):
    tls = ssl.create_default_context(cafile=str(ca))
    alice = fixture.token("fixture-alpha")
    bob = fixture.token("fixture-beta")
    rotated = fixture.token("fixture-alpha", kid="b")
    secrets = [alice, bob, rotated]
    async with hosted_server(fixture, cert, key) as (base, replica):
        async with httpx.AsyncClient(base_url=base, verify=tls, trust_env=False, timeout=20) as client:
            assert (await client.get("/health")).json()["status"] == "ok"
            ready = (await client.get("/ready")).json()
            assert ready["auth"] == "clerk" and ready["stateless"]
            metadata = (await client.get("/.well-known/oauth-protected-resource/mcp")).json()
            assert metadata["resource"] == base + "/mcp"
            assert metadata["authorization_servers"] == [fixture.issuer + "/"]
            unauth = await rpc(client, "tools/list", {})
            assert unauth.status_code == 401 and unauth.headers["www-authenticate"].startswith("Bearer")
            initialized = result(await rpc(client, "initialize", {
                "protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "offline-hosted-acceptance", "version": "1"},
            }, alice))
            assert initialized["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
            assert initialized["result"]["serverInfo"]["name"] == "trendpulse-by-digestseo"
            assert "error" not in result(await rpc(client, "ping", {}, alice))
            catalog = result(await rpc(client, "tools/list", {}, alice))
            assert {tool["name"] for tool in catalog["result"]["tools"]} == TOOLS
            assert len(catalog["result"]["tools"]) == 6 and fixture.jwks_requests == 1
            invalid = [
                fixture.token("fixture-alpha", aud="wrong"),
                fixture.token("fixture-alpha", iss="https://invalid.example"),
                fixture.token("fixture-alpha", scope="profile"),
                fixture.token("fixture-alpha", exp=int(time.time()) - 300),
                fixture.token("fixture-alpha", signing_key=fixture.keys["b"]),
                "malformed-synthetic-token",
            ]
            secrets.extend(invalid)
            for token in invalid:
                assert (await context(client, token)).status_code == 401
            assert not (replica / "provider-count").exists() and not fixture.context_calls
            assert (await rpc(client, "tools/list", {}, alice,
                              [("authorization", f"Bearer {bob}")])).status_code == 400
            for header in [("host", "bad.example"), ("origin", "https://bad.example")]:
                assert 400 <= (await rpc(client, "tools/list", {}, alice, [header])).status_code < 500
            responses = await asyncio.gather(context(client, alice), context(client, bob))
            assert_private(responses[0], "fixture-alpha", "fixture-beta")
            assert_private(responses[1], "fixture-beta", "fixture-alpha")
            assert sorted(fixture.context_calls) == [
                ("fixture-alpha", "project_same"), ("fixture-beta", "project_same"),
            ]
            assert_tool_error(await context(client, alice, "forbidden"))
            assert_tool_error(await context(client, alice, "mismatch"))
            assert_tool_error(await context(client, alice, "redirect"))
            limited = result(await context(client, alice, "rate_limit"))
            assert "digestseo_rate_limited" in json.dumps(limited) and not limited["result"].get("isError")
            assert fixture.redirect_calls == 0 and len(fixture.context_calls) == 6
            # Unknown-key requests must not cause a refresh storm.
            unknown = [fixture.token("fixture-alpha", kid=f"unknown-{index}") for index in range(16)]
            secrets.extend(unknown)
            responses = await asyncio.gather(*(rpc(client, "tools/list", {}, token) for token in unknown))
            assert all(response.status_code == 401 for response in responses)
            assert fixture.jwks_requests == 1
            # SDK defaults retain fresh cached keys during an issuer outage.
            # Do not advertise instantaneous revocation.
            fixture.available = False
            assert (await rpc(client, "tools/list", {}, alice)).status_code == 200
            assert (await rpc(client, "tools/list", {}, rotated)).status_code == 401

    # A cold instance must fail closed on the real TLS JWKS outage.
    async with hosted_server(fixture, cert, key) as (base, _):
        async with httpx.AsyncClient(base_url=base, verify=tls, trust_env=False, timeout=20) as client:
            assert (await rpc(client, "tools/list", {}, alice)).status_code == 401
            assert fixture.jwks_requests == 2
    fixture.available = True
    fixture.published = ("b",)
    # Fresh instance after issuer recovery/rotation: retired key rejected.
    async with hosted_server(fixture, cert, key) as (base, _):
        async with httpx.AsyncClient(base_url=base, verify=tls, trust_env=False, timeout=20) as client:
            assert (await rpc(client, "tools/list", {}, alice)).status_code == 401
            assert (await rpc(client, "tools/list", {}, rotated)).status_code == 200
            assert_private(await context(client, rotated), "fixture-alpha", "fixture-beta")
            assert fixture.jwks_requests == 3 and len(fixture.context_calls) == 7
    return secrets


def main():
    if not sys.flags.isolated or sys.flags.optimize:
        raise SystemExit("Use the locked interpreter with python -I")
    helpers = runpy.run_path(str(Path(__file__).with_name("verify_packaged_contracts.py")))
    helpers["install_egress_guard"]()
    fixture = Fixture()
    with tempfile.TemporaryDirectory(prefix="trendpulse-hosted-acceptance-") as directory:
        root = Path(directory)
        ca, cert, key = certificate_files(root)
        env = helpers["clean_environment"](root)
        env["SSL_CERT_FILE"] = str(ca)
        env["PYTHON_DOTENV_DISABLED"] = "1"
        previous = Path.cwd()
        logs = io.StringIO()
        handler = logging.StreamHandler(logs)
        logger = logging.getLogger()
        logger.addHandler(handler)
        try:
            os.chdir(root)
            with patch.dict(os.environ, env, clear=True), upstream(fixture, cert, key):
                from mcp_trendpulse._transport_log_privacy import transport_log_privacy

                with transport_log_privacy():
                    secrets = asyncio.run(exercise(fixture, ca, cert, key))
        finally:
            os.chdir(previous)
            logger.removeHandler(handler)
        all_logs = logs.getvalue() + "".join(fixture.logs)
        assert all(secret not in all_logs for secret in secrets)
        assert "PRIVATE_" not in all_logs
    print(json.dumps({
        "result": "PASS", "scope": "synthetic TLS/JWKS and private context",
        "hosted_tools": 6, "jwks_requests": fixture.jwks_requests,
        "unknown_keys_rejected": 16, "private_context_requests": len(fixture.context_calls),
        "tenant_isolation": True, "cold_outage_fail_closed": True,
        "cold_key_rotation": True, "warm_key_cache_retained": True,
        "provider_requests": 0, "production_accepted": False,
    }, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        asyncio.run(server_child(Path(sys.argv[2])))
    else:
        main()
