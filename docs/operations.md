# Hosted TrendPulse operations runbook

This runbook covers the remote **TrendPulse by DigestSEO** MCP service. It does not change the Community stdio server's operational model.

## Runtime invariants

- Run the hosted service from the hardened container image.
- Keep `TRENDPULSE_BROWSER_SANDBOX=true`.
- Run one Uvicorn worker per container and scale with replicas.
- Use the dedicated container launcher (`python -m mcp_trendpulse.remote`), which disables raw access logs and applies the [transport log privacy policy](intelligence-transport-log-privacy.md). External ASGI hosting requires separate log configuration.
- Public deployments use `TRENDPULSE_AUTH_MODE=clerk`; `disabled` is only for controlled local/private testing.
- Keep Host and Origin allowlists explicit.
- Dedicated hosted MCP ingress has a 1 MiB POST body cap, ten-second body receive deadline and 32 in-flight requests per application. Optional DigestSEO context has four physical worker slots and a 12-second caller/start deadline. See [resource and egress boundaries](intelligence-resource-egress.md). HTTP 503 admission is not a provider quota event; do not bypass it with retries or extra workers.
- Do not make the current unofficial Trends/news providers public until the provider-authorization gate in issue #22 is resolved.

## Probes

### `/health`

Liveness only. A healthy response means the ASGI process can answer HTTP.

Expected body:

```json
{"status":"ok","service":"trendpulse-by-digestseo"}
```

### `/ready`

Readiness/configuration signal. It reports the service identity, Streamable HTTP transport, stateless mode, and active auth mode.

A public deployment is not considered ready for traffic if the endpoint reports `auth=disabled`, even if it returns HTTP 200.

Both probe responses include an opaque `x-request-id` header for incident correlation.

## Privacy-safe log events

The hosted runtime emits privacy-minimized TrendPulse-specific operational events. Dependency diagnostics are minimized by the dedicated launcher; proxy logs, tracing and custom handlers require separate review.

### `mcp_http_request`

Fields:

- `request_id`
- `method`
- `status`
- `duration_ms`
- `auth`

The event must not contain request bodies, keywords, prompts, URLs, user IDs, cookies, bearer tokens, response bodies, or Search Console data.

### `provider_failure`

Fields:

- `request_id`
- `provider`
- `operation`
- `code`
- `retryable`

Expected codes are `provider_timeout`, `provider_rate_limited`, and `provider_unavailable`.

Do not add raw upstream exception text to this event unless it has been explicitly reviewed for credentials, URLs, user data, and third-party response content.

### `provider_metrics`

The Community and Hosted Google Trends provider share bounded, **process-local**
aggregate counters. Every 128 recorded events, the provider logs a JSON snapshot
under `provider_metrics` with only approved counter names and latency buckets
(milliseconds: 250, 1000, 5000, 20000, >20000). These logs never contain
keywords, URLs, user identities, or provider payloads.

- `trends_http_request` and `trends_http_429` count outbound TrendSpy HTTP calls and rejected responses, including batch POST operations.
- `trends_cooldown_open` and `trends_cooldown_block` show throttling pressure.
- `trends_cache_hit`, `trends_cache_miss`, `trends_cache_wait`, and `trends_cache_eviction` show local cache effectiveness.
- `trends_shared_cache_hit`, `trends_shared_cache_miss`, `trends_shared_cache_write`, and `trends_shared_queue_reject` describe the optional same-host coordination layer. `trends_shared_state_reject` records fail-closed admission, `trends_shared_cooldown_persist_failed` and `trends_shared_cooldown_reconciled` distinguish a failed durable cooldown write from a later successful reconciliation. The legacy `trends_shared_state_fallback` event is retained only for post-result cache publication/lease cleanup failures, never authorization to start uncoordinated provider traffic. See [shared-state recovery boundaries](intelligence-shared-rate-control.md) and the [durable operation guard](intelligence-durable-operation-guard.md). The fixed `trends_shared_operation_finalize_failed` and `trends_shared_operation_uncertain` counters identify a retained guard; `trends_shared_operation_reconciled` records successful exact-owner finalization retry by the original process. None authorizes automatic takeover.
- `news_feed_request`, `news_feed_error`, `news_feed_429`, and `news_feed_timeout` describe GNews lookups. **These are logical feed operations**, not a claim to count all HTTP retries or subsequent publisher/article fetches.

Operators can inspect an in-process snapshot without exposing a new public HTTP
endpoint: `from mcp_trendpulse.provider_metrics import provider_metrics; print(provider_metrics.snapshot())`.
The snapshot resets on process restart and is not aggregated across replicas.
Use the configured log collector for cross-instance trends; do not enable
per-request query or URL logging to troubleshoot quotas.

### Optional same-host coordination

Set `TRENDPULSE_SHARED_STATE_DIR` to an **absolute directory on private local storage**
for every TrendPulse process you intend to coordinate. If unset, no SQLite
state or cache files are created. A fresh per-directory 32-byte HMAC key
protects cached query identities against casual dictionary inspection; only
numeric search-interest series and timestamps are stored, never raw keywords,
user IDs, URLs, or publisher content. Restrict the directory and backups to
the account running the MCP. The SQLite cache holds at most 256 series with
freshness bounds of 2 minutes, 30 minutes, 90 minutes, or two hours depending
on the requested Trends window. Request scheduling allows at most 12 seconds
of queueing before failing fast rather than exhausting hosted request timeouts.
If configured coordination is unavailable, new provider work fails closed.
Valid in-memory cached series remain usable. Quiesce older clients before
upgrading; use the linked recovery guides for any retained operation guard.

SQLite WAL is designed here for one trusted host on local disk. **Do not**
point independent Kubernetes nodes or containers at an unsafe network
filesystem and assume it is a distributed rate limiter. This feature also
does not authorize provider access for the still-gated public hosted edition.

## Initial monitoring signals

These are starting operational thresholds, not contractual SLOs. Re-baseline them after real production traffic exists.

### Availability

Investigate immediately when:

- `/health` fails for two consecutive probe intervals;
- `/ready` fails or reports an unexpected auth mode;
- container restart/OOM frequency increases; or
- MCP HTTP 5xx responses exceed 2% over a five-minute window with meaningful traffic.

### Authentication

See [authenticated stateless HTTP recovery and isolation](intelligence-authenticated-http-recovery.md). Every private-context request requires its own verified bearer; reconnect or refresh credentials after rejection, never replay a previous user's token. MCP responses use `Cache-Control: no-store`; do not override it at a reverse proxy.

Investigate a sustained increase in 401 responses separately from provider failures. Common causes:

- Clerk issuer/JWKS configuration drift;
- wrong OAuth audience;
- expired or invalid reviewer/client tokens;
- key rotation/JWKS reachability problems.

Do not log or request bearer tokens for diagnosis.

### Provider health

Group `provider_failure` by provider, operation, and code. A spike across many request IDs usually indicates an upstream problem rather than a single user request.

- `provider_rate_limited`: reduce pressure and inspect provider quota/policy before retrying aggressively.
- `provider_timeout`: inspect upstream latency/network conditions.
- `provider_unavailable`: inspect provider status/parser/API compatibility.

TrendPulse currently marks these failures retryable for clients but does not perform an unbounded automatic retry loop.

### Standing Google Trends availability expectation (Community and hosted)

**Known, expected limitation — record once and apply in future audits.** The Community Google Trends integration uses unofficial TrendSpy-backed endpoints with externally controlled, unpublished effective quotas. Frequent or intermittent `provider_rate_limited`, `provider_cooldown`, `provider_timeout`, or `provider_unavailable` outcomes may be normal. They are **not automatically evidence of a bug in TrendPulse, broken Codexify tool registration, an unsuccessful release, or zero user search interest**. No stable upstream uptime or quota-reset time is promised.

- `get_trending_terms` and the RSS-backed `get_top_trends` path can work while the separate 24-hour `get_ranked_trends` / `trending_now` endpoint is unavailable. TrendSpy Explore, interest-over-time, related-query, and category operations have their own provider failure modes. Do not treat a working RSS result as proof the other endpoints must work, and do not treat them as interchangeable metrics.
- On **2026-11-22/23**, the 24-hour ranking endpoint returned a provider-side JSON/NoneType failure while Slovenia's Trending Now RSS worked. The local error-handling defect was subsequently fixed: the user-facing result is now a sanitized `provider_unavailable` rather than a raw Python exception. Recurrence of a properly classified upstream error alone does not re-open that resolved code defect. See `tests/test_trends_provider_failure_classification_20261122.py`.
- Continue to enforce bounded retries, cooling, caching, and existing budgets; allow repeated queries to use an already valid cache when permitted. Never solve availability complaints by adding more automated requests, rotating proxies, bypassing protections or switching to paid access without separate review. The 24-hour local lockout described in `docs/google-trends-explore.md` is a project safeguard, **not** Google's published quota-reset schedule.
- **Escalate with reproducible evidence** if the MCP itself fails to initialize, inputs are forwarded before validation, raw upstream exceptions or sensitive content leak, classified rate limits fail to open the intended cooldown, caches return incorrect data, deterministic provider-injection tests regress, or an upstream API format change demonstrably breaks the adapter. A transient, correctly classified upstream failure by itself calls for an availability note, not code changes.
- For a research workflow blocked by Google, explicitly mark Google evidence unavailable and continue with suitable independent public sources or verified existing RSS/cache observations where useful. Preserve source provenance, sampling scope and normalized-index caveats; do not claim substitution is equivalent or invent search volumes.

**Default triage:** check MCP health and the error classification once; distinguish the requested endpoint from RSS; inspect aggregate cooldown/cache metrics and a bounded control case; record "expected upstream limitation" when local contracts pass. Avoid repeated probe storms. This applies to both future engineering agents and user-facing incident reports; escalate only new supporting evidence.

### Latency

Track `duration_ms` percentiles for `/mcp` requests by status. Do not set an aggressive latency SLO before the final hosted provider is selected.

As a provisional incident signal, investigate sustained p95 latency above 45 seconds because hosted tool timeouts are currently bounded around 60–75 seconds.

## Incident triage

1. Check `/health` and `/ready` from the same network path as the client.
2. Use the reported `x-request-id` to locate the matching `mcp_http_request` event.
3. Classify by HTTP status:
   - 401: OAuth/token configuration.
   - 403/421/400 before MCP handling: Origin/Host/content-type transport protection.
   - 5xx: runtime/infrastructure failure.
   - successful HTTP with tool error: inspect correlated `provider_failure` events.
4. Check container restarts, memory pressure, and Chromium launch failures.
5. Check upstream provider status/quota only after the local runtime is healthy.
6. If the incident began immediately after a deployment or configuration change, use `docs/rollback.md`.

## Deployment smoke checks

A candidate image should pass, in order:

1. container starts as UID 10001;
2. `/health` returns 200;
3. `/ready` returns 200 and the expected auth mode;
4. packaged NLTK data is available without runtime download;
5. sandboxed Chromium launches with the pinned seccomp profile;
6. Streamable HTTP MCP initialize succeeds in the intended auth mode;
7. tool catalog is exactly the six hosted tools;
8. no new warning/error burst appears during smoke traffic.

The repository's `Container` workflow automates the first six checks in controlled private mode.
Its separate [offline authenticated acceptance gate](intelligence-hosted-acceptance.md)
also exercises synthetic TLS/JWKS, tenant context isolation and restart recovery
with network isolation. Neither mode establishes production readiness or provider authorization.

## Secret/configuration handling

Never write these values to logs, issues, test fixtures, or repository files:

- Clerk secrets or bearer tokens;
- OAuth client secrets;
- Google/Search Console access tokens;
- reviewer credentials;
- future official Google Trends API credentials.

Configuration changes to issuer, audience, public base URL, allowlists, or provider credentials should be treated as deployable changes with a rollback record.

## Escalation information to capture

For an incident report, capture only:

- deployment commit/image digest;
- UTC start/end time;
- affected endpoint/tool name;
- status/error code counts;
- sanitized provider/operation codes;
- request IDs;
- container restart/resource information;
- configuration version/change identifier.

Do not paste user inputs, article content, OAuth tokens, or private Search Console data into the incident report.
