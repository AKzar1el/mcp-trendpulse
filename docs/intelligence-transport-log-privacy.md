# V8.04j — Dependency and transport log privacy

## Pinned-source audit

The development branch locks FastMCP 3.4.11, MCP Python SDK 1.30.0,
HTTPX 0.28.1 and Uvicorn 0.42.0. The following specific leak paths were
confirmed in the tagged dependency sources, even with MCP payload logging
and traceback inclusion disabled:

- [FastMCP error middleware](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/server/middleware/error_handling.py)
  and [logging middleware](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/server/middleware/logging.py)
  emit raw exception strings; the latter also formats protocol metadata.
- [FastMCP logging configuration](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/utilities/logging.py)
  owns and can replace its handlers, making root-logger-only filters insufficient.
- [MCP transport security](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/transport_security.py)
  logs rejected Host, Origin and Content-Type values.
- [MCP Streamable HTTP](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/streamable_http.py)
  logs session IDs, message metadata and exceptions.
- [MCP low-level server](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/lowlevel/server.py)
  can log full message representations at DEBUG. Its [shared session](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/shared/session.py)
  also uses the root logger for validation failures and invalid message representations.
- [FastMCP JWT verifier](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/server/auth/providers/jwt.py)
  can emit detailed JWKS and token validation exceptions.
- [HTTPX client](https://github.com/encode/httpx/blob/0.28.1/httpx/_client.py)
  logs outbound request URLs, which may contain private research queries.
- [Uvicorn HTTP protocol](https://github.com/Kludex/uvicorn/blob/0.42.0/uvicorn/protocols/http/h11_impl.py)
  logs request targets; its [formatters](https://github.com/Kludex/uvicorn/blob/0.42.0/uvicorn/logging.py)
  can use a separate color_message field or require a specific access-log tuple.

## Dedicated process defaults

The community, intelligence and source-only MJAU stdio launchers now
scope a standard-library LogRecordFactory around their server runs.
The container uses the dedicated remote launcher:

```sh
python -m mcp_trendpulse.remote --host 0.0.0.0 --port 8000
```

The standalone remote command defaults to loopback; the container
explicitly retains its existing interface, port and one-worker setting.
Raw Uvicorn access logging and colored message overrides are disabled.
A root-logger record or record from a selected dependency namespace retains its level and
normal source metadata, but the original message, formatting arguments,
exception and stack information are replaced before handler formatting.
This deliberately sacrifices verbose third-party and unnamed root diagnostics to avoid
guessing which fragments are safe. Existing TrendPulse operational
events and aggregate counters remain available; the ASGI request event
maps unrecognized HTTP methods to OTHER. No request/response semantics,
provider budgets or authentication settings are changed.

The factory wraps the previous factory, handles child loggers including
ones configured later, and restores the previous factory on normal exit
or failure if it still owns the installed factory. Importing the module
or constructing a server does not install a global policy.

## Scope and verification

This is a process-wide policy for dedicated launchers, not a per-request
context manager for concurrent applications. Direct FastMCP embedding,
external ASGI launch commands, CLI commands, arbitrary logging extra
fields, third-party custom record factories or handlers, direct stderr /
stdout writes, subprocess diagnostics, tracing and telemetry exporters,
reverse proxies, other logger namespaces and already-collected logs are
not certified by this change. Operators must separately configure those
surfaces and avoid enabling raw access logs; do not treat the policy as
a complete deployed-privacy guarantee. Intentionally client-visible MCP
responses and notifications are not transformed.

Regression fixtures use synthetic sentinels, offline HTTPX mock transport,
the locked SDK middleware, rejected headers, root logger and actual Uvicorn
logging configuration in an isolated subprocess.
No real credentials, provider requests, production changes, new
dependencies or paid services are required. Full locked-matrix and
container smoke verification must be established before marking the
checkpoint verified.
