# V8.04k — Authenticated stateless HTTP recovery and isolation

TrendPulse's hosted transport remains stateless. Each request is authenticated
independently, and no server-side MCP session ID or replay/event store is enabled.
Do not enable stateful resume as a workaround for an expired OAuth session.

## Confirmed source findings and changes

- The pinned [MCP 1.30.0 bearer backend](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/auth/middleware/bearer_auth.py)
  authenticates a header independently of FastMCP's
  [flattened header helper](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/server/dependencies.py).
  That helper overwrites duplicate header names; using it for token
  forwarding could select a credential different from the one authenticated.
  Reject multiple Authorization headers at the MCP boundary. The optional
  DigestSEO client now requires an AuthenticatedUser in the current request
  scope, one matching raw header and a nonexpired verified token. Never use
  a stale session/task fallback or a raw credential in disabled-auth mode.
- The [FastMCP 3.4.11 HTTP app factory](https://github.com/PrefectHQ/fastmcp/blob/v3.4.11/fastmcp_slim/fastmcp/server/http.py)
  takes explicit authentication configuration. Use that factory without
  temporarily changing the global hosted server's auth property; preserve
  its existing settings and stateless transport semantics.
- Every MCP HTTP response includes Cache-Control: no-store (including
  authentication failures). A private context response must contain the
  exact requested project identifier, both before returning from the
  context client and before projecting tool results. A mismatch is a
  fatal sanitized contract error, not a successful or retryable fallback.
- Explicit credentials remain an internal injection seam, not a public MCP
  parameter. Missing explicit credentials use the current request; an
  explicitly empty/invalid credential fails rather than falling back.
  No new provider retries or public tools.

## Recovery and evidence

Use fresh credentials after an expired/invalid token, initialize when
required by the client, and explicitly reissue only intended read-only
operations. The application does not promise transparent replay, exactly
once execution or quota resets on reconnect. No change to prior shared
rate control, provider budgets or storage.

Regression tests use locally generated RSA credentials, the actual pinned
FastMCP/MCP auth and ASGI stack, synthetic provider data and an isolated
DigestSEO transport. They exercise overlapping requests from two identities
with the same project and JSON-RPC IDs, invalid/expired/missing and duplicate
headers, a refreshed bearer, reconstruction of the ASGI lifespan/session
manager, exact project matching and the disabled-auth boundary. The focused auth/context suite is available for Windows verification.

The additional loopback regression launches disposable Uvicorn children
with synthetic RSA credentials and independently validates the forwarded
bearer in a fake downstream operation. It checks TCP keep-alive by comparing
the actual client port across different authenticated users, kills a child
inside an in-flight operation, and requires a transport failure rather
than silent success or automatic replay. A fresh process on an isolated
endpoint refuses unauthenticated, forged-session and expired requests,
then accepts a refreshed credential. Children are killed and reaped in
finally blocks.

This is an isolated development checkpoint, not a same-address failover,
proxy/load-balancer or live Clerk/JWKS rotation test. DigestSEO remains the authority for project ownership and
authorization; matching project IDs does not independently prove ownership.
No real provider, Clerk or DigestSEO calls, production deployment, paid
services or new dependencies. Full locked-matrix verification remains required.
