"""Offline privacy regressions for dependency diagnostics and launchers."""

import logging
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from mcp_trendpulse._transport_log_privacy import transport_log_privacy


SECRET = "PRIVATE_TRANSPORT_FIXTURE_SENTINEL"


@contextmanager
def capture(name):
    logger = logging.getLogger(name)
    previous_level = logger.level
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        handler.close()
        logger.setLevel(previous_level)


def assert_private(records):
    assert records
    formatter = logging.Formatter("%(levelname)s %(name)s %(message)s")
    for record in records:
        assert "Dependency diagnostic details withheld" in record.getMessage()
        assert SECRET not in formatter.format(record)
        assert record.args == ()
        assert record.exc_info is None
        assert record.stack_info is None


@pytest.mark.parametrize("name", [
    "fastmcp.errors", "fastmcp.middleware.logging", "mcp.server.transport_security",
    "mcp.server.streamable_http", "httpx", "httpcore.connection", "urllib3.connectionpool",
    "uvicorn.error", "uvicorn.asgi", "google.auth.transport.requests", "asyncio",
])
def test_private_records_keep_severity_without_message_or_traceback(name):
    with capture(name) as records, transport_log_privacy():
        try:
            raise RuntimeError(SECRET)
        except RuntimeError:
            logging.getLogger(name).exception("failure %s", SECRET, stack_info=True)
    assert_private(records)
    assert records[0].levelno == logging.ERROR


def test_namespace_boundary_and_application_diagnostics_are_unchanged():
    for name in ("mcp_trendpulse.asgi", "httpx_other", "unrelated"):
        with capture(name) as records, transport_log_privacy():
            logging.getLogger(name).info("safe %s", "value")
        assert records[0].getMessage() == "safe value"


def test_nested_scope_restores_existing_factory_after_failure():
    original = logging.getLogRecordFactory()
    custom = Mock(side_effect=original)
    logging.setLogRecordFactory(custom)
    try:
        with pytest.raises(RuntimeError), transport_log_privacy():
            outer = logging.getLogRecordFactory()
            with transport_log_privacy():
                with capture("httpx") as records:
                    logging.getLogger("httpx").warning(SECRET)
                assert_private(records)
            assert logging.getLogRecordFactory() is outer
            raise RuntimeError("synthetic failure")
        assert logging.getLogRecordFactory() is custom
        assert all(SECRET not in str(call.args) for call in custom.call_args_list)
    finally:
        logging.setLogRecordFactory(original)


def test_httpx_mock_transport_does_not_log_private_query_or_change_response():
    url = "https://example.test/search?q=" + SECRET
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    with capture("httpx") as records, transport_log_privacy():
        with httpx.Client(transport=transport) as client:
            response = client.get(url)
    assert response.json() == {"ok": True}
    assert str(response.request.url) == url
    assert_private(records)


def test_hosted_launcher_uses_private_scope_and_disables_raw_access_logs(monkeypatch):
    from mcp_trendpulse import remote

    def run(*args, **kwargs):
        assert args == ("mcp_trendpulse.asgi:app",)
        assert kwargs == {"host": "127.0.0.1", "port": 8123, "workers": 1,
                          "access_log": False, "use_colors": False}
        logging.getLogger("uvicorn.error").error(SECRET)

    original = logging.getLogRecordFactory()
    monkeypatch.setattr(sys, "argv", ["remote", "--port", "8123"])
    monkeypatch.setattr(remote.uvicorn, "run", run)
    with capture("uvicorn.error") as records:
        remote.main()
    assert_private(records)
    assert logging.getLogRecordFactory() is original


async def test_fastmcp_error_middleware_does_not_log_exception_text():
    from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
    from mcp.shared.exceptions import McpError

    async def fail(context):
        raise ValueError(SECRET)

    middleware = ErrorHandlingMiddleware(include_traceback=False)
    context = SimpleNamespace(method="tools/call")
    with capture(middleware.logger.name) as records, transport_log_privacy():
        with pytest.raises(McpError) as error:
            await middleware.on_message(context, fail)
    assert error.value.error.code == -32602
    assert_private(records)


async def test_fastmcp_logging_middleware_does_not_log_exception_text():
    from fastmcp.server.middleware.logging import LoggingMiddleware

    async def fail(context):
        raise ValueError(SECRET)

    middleware = LoggingMiddleware(include_payloads=False)
    context = SimpleNamespace(method="tools/call", type="request", source="client", message={})
    with capture(middleware.logger.name) as records, transport_log_privacy():
        with pytest.raises(ValueError, match=SECRET):
            await middleware.on_message(context, fail)
    assert_private(records)


@pytest.mark.parametrize("header,value,status", [
    ("host", SECRET + ".test", 421),
    ("origin", "https://" + SECRET + ".test", 403),
    ("content-type", "text/" + SECRET, 400),
])
async def test_mcp_sdk_rejected_headers_remain_private(header, value, status):
    from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
    from starlette.requests import Request

    headers = {"host": "allowed.test", "origin": "https://allowed.test", "content-type": "application/json"}
    headers[header] = value
    request = Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in headers.items()]})
    middleware = TransportSecurityMiddleware(TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["allowed.test"], allowed_origins=["https://allowed.test"],
    ))
    with capture("mcp.server.transport_security") as records, transport_log_privacy():
        response = await middleware.validate_request(request, is_post=True)
    assert response.status_code == status
    assert_private(records)


def test_module_level_root_logging_is_private():
    with capture("root") as records, transport_log_privacy():
        logging.warning("Failed to validate request: %s", SECRET)
    assert_private(records)
    assert records[0].levelno == logging.WARNING


def test_uvicorn_actual_configuration_disables_access_and_colored_message():
    script = """
import logging
import uvicorn
from mcp_trendpulse._transport_log_privacy import transport_log_privacy
with transport_log_privacy():
    uvicorn.Config("unused:app", access_log=False, use_colors=False)
    assert not logging.getLogger("uvicorn.access").hasHandlers()
    logging.getLogger("uvicorn.error").error(
        "PRIVATE_TRANSPORT_FIXTURE_SENTINEL", extra={"color_message": "PRIVATE_TRANSPORT_FIXTURE_SENTINEL"}
    )
"""
    # Allow cold Windows interpreter/import startup on a busy CI runner.
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert SECRET not in result.stdout + result.stderr
    assert "Dependency diagnostic details withheld (uvicorn)" in result.stderr
