"""Dedicated remote ASGI entry point for TrendPulse Streamable HTTP."""

from __future__ import annotations

import asyncio
import logging
import threading
from time import perf_counter

import fastmcp
from fastmcp.server.http import create_streamable_http_app

from mcp.server.transport_security import (
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_trendpulse.auth import build_remote_auth_provider
from mcp_trendpulse.config import (
    RemoteAuthSettings,
    RemoteHttpSettings,
    get_remote_auth_settings,
    get_remote_http_settings,
    load_environment,
)
from mcp_trendpulse.hosted import hosted_mcp
from mcp_trendpulse.observability import (
    new_request_id,
    reset_request_id,
    set_request_id,
)


logger = logging.getLogger(__name__)
REMOTE_SERVICE_NAME = "trendpulse-by-digestseo"
MAX_MCP_REQUEST_BYTES = 1024 * 1024
MAX_IN_FLIGHT_MCP_REQUESTS = 32
MCP_BODY_TIMEOUT_SECONDS = 10


class _IngressRejected(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


def _oversized_body() -> _IngressRejected:
    return _IngressRejected(413, "request_too_large", "MCP request exceeds the allowed size.")


def _invalid_body() -> _IngressRejected:
    return _IngressRejected(400, "invalid_request", "Invalid MCP request body framing.")


async def _read_mcp_body(request: Request, receive: Receive) -> bytes | None:
    lengths = request.headers.getlist("content-length")
    declared = None
    if lengths:
        if len(lengths) != 1 or request.headers.getlist("transfer-encoding"):
            raise _invalid_body()
        length = lengths[0]
        if not length.isascii() or not length.isdecimal():
            raise _invalid_body()
        # Compare as bounded decimal text before converting to an integer.
        digits = length.lstrip("0") or "0"
        maximum = str(MAX_MCP_REQUEST_BYTES)
        if len(digits) > len(maximum) or (len(digits) == len(maximum) and digits > maximum):
            raise _oversized_body()
        declared = int(digits)

    body = bytearray()
    deadline = asyncio.get_running_loop().time() + MCP_BODY_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            while True:
                # The explicit check also covers a receive implementation that
                # returns immediately without yielding on a sequence of frames.
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                message = await receive()
                if message["type"] == "http.disconnect":
                    return None
                if message["type"] != "http.request":
                    raise _invalid_body()
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > MAX_MCP_REQUEST_BYTES:
                    raise _oversized_body()
                if declared is not None and len(body) + len(chunk) > declared:
                    raise _invalid_body()
                body.extend(chunk)
                if not message.get("more_body", False):
                    if declared is not None and len(body) != declared:
                        raise _invalid_body()
                    return bytes(body)
    except TimeoutError:
        raise _IngressRejected(408, "request_timeout", "MCP request body did not arrive in time.") from None


class TrendPulseRemoteASGI:
    """Add health endpoints, request telemetry, and DNS-rebinding protection."""

    def __init__(
        self,
        inner_app: ASGIApp,
        settings: RemoteHttpSettings,
        auth_settings: RemoteAuthSettings,
    ):
        self.inner_app = inner_app
        self.settings = settings
        self.auth_settings = auth_settings
        self._request_slots = threading.BoundedSemaphore(MAX_IN_FLIGHT_MCP_REQUESTS)
        self.security = TransportSecurityMiddleware(
            TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=list(settings.allowed_hosts),
                allowed_origins=list(settings.allowed_origins),
            )
        )

    def _is_mcp_path(self, path: str) -> bool:
        if self.settings.path == "/":
            return path == "/"
        return path.rstrip("/") == self.settings.path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.inner_app(scope, receive, send)
            return

        path = scope.get("path", "")
        request_id = new_request_id()
        request_token = set_request_id(request_id)
        started = perf_counter()
        status_code = 500
        admitted = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = list(message.get("headers", []))
                if self._is_mcp_path(path):
                    # Never permit shared HTTP caches to retain authenticated MCP
                    # results, protocol messages or error bodies.
                    headers = [(name, value) for name, value in headers if name.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                if not any(name.lower() == b"x-request-id" for name, _ in headers):
                    headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            if path == "/health":
                response = JSONResponse({"status": "ok", "service": REMOTE_SERVICE_NAME})
                await response(scope, receive, send_with_request_id)
                return

            if path == "/ready":
                response = JSONResponse(
                    {
                        "status": "ready",
                        "service": REMOTE_SERVICE_NAME,
                        "transport": "streamable-http",
                        "stateless": True,
                        "auth": self.auth_settings.mode,
                    }
                )
                await response(scope, receive, send_with_request_id)
                return

            if self._is_mcp_path(path):
                request = Request(scope, receive=receive)
                validation_error = await self.security.validate_request(
                    request,
                    is_post=scope.get("method") == "POST",
                )
                if validation_error is not None:
                    await validation_error(scope, receive, send_with_request_id)
                    return
                if len(request.headers.getlist("authorization")) > 1:
                    response = JSONResponse(
                        {"error": "invalid_request", "error_description": "Multiple Authorization headers are not allowed."},
                        status_code=400,
                    )
                    await response(scope, receive, send_with_request_id)
                    return
                admitted = self._request_slots.acquire(blocking=False)
                if not admitted:
                    response = JSONResponse(
                        {"error": "server_busy", "error_description": "MCP request capacity is full; retry later."},
                        status_code=503,
                    )
                    await response(scope, receive, send_with_request_id)
                    return

                if scope.get("method") == "POST":
                    try:
                        body = await _read_mcp_body(request, receive)
                    except _IngressRejected as exc:
                        response = JSONResponse(
                            {"error": exc.code, "error_description": exc.message},
                            status_code=exc.status,
                        )
                        await response(scope, receive, send_with_request_id)
                        return
                    if body is None:
                        # The peer disconnected before sending a complete body.
                        # 499 is an internal telemetry label, not a response.
                        status_code = 499
                        return

                    replayed = False

                    async def replay_receive() -> Message:
                        nonlocal replayed
                        if not replayed:
                            replayed = True
                            return {"type": "http.request", "body": body, "more_body": False}
                        return await receive()

                    await self.inner_app(scope, replay_receive, send_with_request_id)
                    return

            await self.inner_app(scope, receive, send_with_request_id)
        finally:
            if admitted:
                self._request_slots.release()
            if self._is_mcp_path(path):
                method = scope.get("method", "")
                if method not in ("GET", "POST", "DELETE", "HEAD", "OPTIONS", "PUT", "PATCH", "CONNECT", "TRACE"):
                    method = "OTHER"
                logger.info(
                    "mcp_http_request request_id=%s method=%s status=%s duration_ms=%.1f auth=%s",
                    request_id,
                    method,
                    status_code,
                    (perf_counter() - started) * 1000,
                    self.auth_settings.mode,
                )
            reset_request_id(request_token)


def create_app(
    settings: RemoteHttpSettings | None = None,
    auth_settings: RemoteAuthSettings | None = None,
) -> TrendPulseRemoteASGI:
    """Create the stateless hosted MCP application without changing local stdio."""
    if settings is None or auth_settings is None:
        load_environment()
    if settings is None:
        settings = get_remote_http_settings()
    if auth_settings is None:
        auth_settings = get_remote_auth_settings()

    auth_provider = build_remote_auth_provider(auth_settings)
    # http_app() reads server.auth. Pass the provider directly to the same
    # SDK factory instead of temporarily mutating a shared server object;
    # concurrent application construction must not swap auth policies.
    # FastMCP 3.4.18 makes the unset setting None, but its direct factory
    # requires a concrete bool/"auto". Keep the outer guard and configure
    # the inner guard with the same explicit allowlists when unset.
    protection = fastmcp.settings.http_host_origin_protection
    allowed_hosts = fastmcp.settings.http_allowed_hosts
    allowed_origins = fastmcp.settings.http_allowed_origins
    if protection is None:
        protection = True
        allowed_hosts = list(settings.allowed_hosts)
        allowed_origins = list(settings.allowed_origins)
    mcp_app = create_streamable_http_app(
        server=hosted_mcp,
        streamable_http_path=settings.path,
        auth=auth_provider,
        stateless_http=True,
        json_response=fastmcp.settings.json_response,
        debug=fastmcp.settings.debug,
        host_origin_protection=protection,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )

    mcp_app.state.trendpulse_sampling_enabled = False
    mcp_app.state.trendpulse_remote_settings = settings
    mcp_app.state.trendpulse_auth_settings = auth_settings
    return TrendPulseRemoteASGI(mcp_app, settings, auth_settings)


app = create_app()
