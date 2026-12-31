"""Authenticated client for optional DigestSEO project/Search Console context."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from itertools import islice
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from fastmcp.server.dependencies import get_http_request
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from mcp_trendpulse._blocking_workers import run_worker_with_slot


DEFAULT_DIGESTSEO_CONTEXT_URL = "https://digestseo.com/api/trendpulse/context"
MAX_CONTEXT_RESPONSE_BYTES = 256_000
MAX_CONTEXT_REQUEST_BYTES = 32_000
MAX_CONTEXT_KEYWORD_CHARS = 1024
CONTEXT_TIMEOUT_SECONDS = 12
MAX_CONTEXT_WORKERS = 4
_CONTEXT_WORKER_SLOTS = threading.BoundedSemaphore(MAX_CONTEXT_WORKERS)


@dataclass
class DigestSeoContextError(RuntimeError):
    """Safe context error; generator context managers must be able to update its traceback."""

    message: str
    code: str = "digestseo_context_error"
    status: int | None = None

    def __str__(self) -> str:
        return self.message


class _NoRedirectHandler(HTTPRedirectHandler):
    """Do not follow redirects while carrying an end-user bearer token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


def get_digestseo_context_url(env: Mapping[str, str] | None = None) -> str:
    """Return the fixed HTTPS control-plane endpoint used for project enrichment."""
    source = os.environ if env is None else env
    return _validate_context_url(source.get("TRENDPULSE_DIGESTSEO_CONTEXT_URL", DEFAULT_DIGESTSEO_CONTEXT_URL).strip())


def _validate_context_url(value: str) -> str:
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError("DigestSEO context URL contains invalid characters.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("DigestSEO context URL has an invalid authority.") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("TRENDPULSE_DIGESTSEO_CONTEXT_URL must be an absolute HTTPS URL.")
    if parsed.netloc.endswith(":") or port == 0 or "%" in parsed.netloc:
        raise ValueError("DigestSEO context URL has an invalid port.")
    if parsed.username is not None or parsed.password is not None or "?" in value or "#" in value:
        raise ValueError(
            "TRENDPULSE_DIGESTSEO_CONTEXT_URL must not include credentials, a query, or a fragment."
        )
    return value


def _auth_required() -> DigestSeoContextError:
    return DigestSeoContextError(
        "DigestSEO project context requires an authenticated hosted MCP request.",
        code="digestseo_auth_required",
        status=401,
    )


def _normalize_bearer(authorization: str) -> str:
    if authorization[:7].lower() != "bearer " or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", authorization[7:]):
        raise _auth_required()
    return f"Bearer {authorization[7:]}"


def _current_bearer_header() -> str:
    # Do not use the flattened raw header map or a session/task token fallback.
    # Require the SDK-verified user in this exact HTTP request's scope.
    try:
        request = get_http_request()
    except RuntimeError:
        raise _auth_required() from None
    user = request.scope.get("user")
    if not isinstance(user, AuthenticatedUser):
        raise _auth_required()
    token = user.access_token
    headers = request.headers.getlist("authorization")
    if (
        len(headers) != 1
        or headers[0][7:] != token.token
        or (token.expires_at is not None and token.expires_at <= time.time())
    ):
        raise _auth_required()
    return _normalize_bearer(headers[0])


def require_project_identity(payload: dict[str, Any], expected_project_id: str) -> None:
    """Reject missing or different project identity before exposing private data."""
    project = payload.get("project")
    if not isinstance(project, dict) or project.get("id") != expected_project_id:
        raise DigestSeoContextError(
            "DigestSEO returned context for an unexpected or missing project.",
            code="digestseo_project_mismatch",
            status=502,
        )


def _read_bounded(response, max_bytes: int) -> bytes:  # noqa: ANN001
    declared = response.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes:
                raise DigestSeoContextError(
                    "DigestSEO returned a response larger than the allowed limit.",
                    code="digestseo_response_too_large",
                    status=502,
                )
        except ValueError:
            pass
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise DigestSeoContextError(
            "DigestSEO returned a response larger than the allowed limit.",
            code="digestseo_response_too_large",
            status=502,
        )
    return body


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError("Invalid JSON numeric constant")


def _finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("Nonfinite JSON number")
    return parsed


def _decode_json(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant, parse_float=_finite_json_float,
        )
    except (ValueError, RecursionError):
        raise DigestSeoContextError(
            "DigestSEO returned an invalid context response.",
            code="digestseo_invalid_response",
            status=502,
        ) from None
    if not isinstance(payload, dict):
        raise DigestSeoContextError(
            "DigestSEO returned an invalid context response.",
            code="digestseo_invalid_response",
            status=502,
        )
    return payload


def _open_no_redirects(request: Request, timeout: int):
    return build_opener(ProxyHandler({}), _NoRedirectHandler()).open(request, timeout=timeout)


def _http_error(error: HTTPError) -> DigestSeoContextError:
    # Never read or echo an untrusted error body, even if it is valid JSON.
    # Close the response promptly rather than waiting on an error stream.
    with suppress(OSError):
        error.close()
    code = "digestseo_http_error"
    message = "DigestSEO could not resolve project context."
    if error.code == 401:
        code = "digestseo_auth_required"
        message = "DigestSEO did not accept the OAuth session. Reconnect the hosted integration."
    elif error.code == 403:
        code = "forbidden"
        message = "DigestSEO denied access to the requested project context."
    elif error.code == 404:
        code = "project_not_found"
        message = "The requested DigestSEO project was not found for this account."
    elif 300 <= error.code < 400:
        message = "DigestSEO context redirects are not allowed while forwarding an OAuth bearer token."
        code = "digestseo_redirect_blocked"
    elif error.code == 408:
        code = "digestseo_timeout"
        message = "DigestSEO project context timed out."
    elif error.code == 429:
        code = "digestseo_rate_limited"
        message = "DigestSEO project context is rate-limited."
    elif error.code >= 500:
        message = "DigestSEO project context is temporarily unavailable."
    return DigestSeoContextError(message, code=code, status=error.code)


def _post_context_sync(
    *,
    url: str,
    authorization: str,
    project_id: str,
    keywords: Sequence[str],
    days: int,
) -> dict[str, Any]:
    url = _validate_context_url(url)
    body = json.dumps(
        {
            "projectId": project_id,
            "keywords": list(keywords),
            "days": days,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_CONTEXT_REQUEST_BYTES:
        raise DigestSeoContextError(
            "DigestSEO context request exceeds the allowed size.",
            code="digestseo_request_too_large", status=400,
        )
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Accept": "application/json",
            "Authorization": authorization,
            "Content-Type": "application/json",
            "User-Agent": "TrendPulse-DigestSEO-Context/1.0",
        },
    )
    try:
        with _open_no_redirects(request, CONTEXT_TIMEOUT_SECONDS) as response:
            return _decode_json(_read_bounded(response, MAX_CONTEXT_RESPONSE_BYTES))
    except HTTPError as exc:
        raise _http_error(exc) from None
    except TimeoutError:
        raise DigestSeoContextError(
            "DigestSEO project context timed out.",
            code="digestseo_timeout",
            status=504,
        ) from None
    except (URLError, OSError, HTTPException):
        raise DigestSeoContextError(
            "DigestSEO project context could not be reached.",
            code="digestseo_unavailable",
            status=503,
        ) from None


async def fetch_digestseo_project_context(
    *,
    project_id: str,
    keywords: Sequence[str],
    days: int = 28,
    authorization_header: str | None = None,
    context_url: str | None = None,
) -> dict[str, Any]:
    """Fetch bounded project/GSC context using the caller's existing Clerk bearer."""
    normalized_project_id = project_id.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", normalized_project_id):
        raise ValueError("project_id must be a valid project identifier.")
    bounded_keywords = list(islice(filter(None, (keyword.strip() for keyword in keywords)), 5))
    if any(len(keyword) > MAX_CONTEXT_KEYWORD_CHARS for keyword in bounded_keywords):
        raise DigestSeoContextError(
            "DigestSEO context keyword exceeds the allowed size.",
            code="digestseo_request_too_large", status=400,
        )
    # Explicit credentials are an internal injection seam, not an MCP argument.
    authorization = (
        _current_bearer_header() if authorization_header is None else _normalize_bearer(authorization_header)
    )
    url = get_digestseo_context_url() if context_url is None else _validate_context_url(context_url)
    bounded_days = max(7, min(90, int(days)))
    slot = _CONTEXT_WORKER_SLOTS
    if not slot.acquire(blocking=False):
        raise DigestSeoContextError(
            "DigestSEO context workers are busy; retry later.",
            code="digestseo_context_busy", status=503,
        )

    def invoke() -> dict[str, Any]:
        # A queued credential can expire while waiting for the executor.
        if authorization_header is None and _current_bearer_header() != authorization:
            raise _auth_required()
        return _post_context_sync(
            url=url, authorization=authorization, project_id=normalized_project_id,
            keywords=bounded_keywords, days=bounded_days,
        )

    try:
        payload = await run_worker_with_slot(slot, invoke, timeout=CONTEXT_TIMEOUT_SECONDS)
    except TimeoutError:
        raise DigestSeoContextError(
            "DigestSEO project context timed out.",
            code="digestseo_timeout", status=504,
        ) from None
    require_project_identity(payload, normalized_project_id)
    return payload
