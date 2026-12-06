# V8.04l — Hosted ingress, context workers and resource/egress inventory

## Confirmed gaps and narrow fixes

The stateless SDK previously received POST bodies without an application
size or receive-time limit. A downstream rate limiter cannot prevent
body buffering or authentication work before tool dispatch. The dedicated
hosted ASGI wrapper now admits at most 32 concurrent MCP requests per
application instance, without waiting in an application queue. It rejects
new arrivals with HTTP 503 while full; liveness/readiness remain separate.
For POST, the wrapper allows at most 1 MiB of received body and ten seconds
to receive it, checks declared length before allocation, rejects duplicate
or conflicting framing, and counts actual bytes regardless of headers.
Complete bounded bytes are replayed once to the SDK; subsequent receive
events still come from the original transport. HTTP 400, 408, 413 and
503 errors contain fixed text, opaque request IDs and no-store.
Disconnect and cancellation release admission in finally. A 499 log
label denotes a client disconnect before completion, not a sent response.
The cap leaves space for JSON escaping of the existing 128 KiB offline
evidence prompt and is not a new tool or an expanded provider budget.

The optional private DigestSEO context operation bypassed the existing
physical worker lease used by other blocking providers. It now reuses
that helper with four process-local slots and a 12-second caller/start
deadline, including queue time. Abandoned queued work cannot reach the
downstream service. A running operation retains its slot until physical
completion, even if the caller cancels or times out. Excess requests
receive a typed temporary-unavailable result; no automatic retry.
Recheck the request-bound bearer immediately before dispatch so a token
that expired while queued is not forwarded. Existing project-identity
checks remain mandatory.

The control-plane client validates both configured and explicit internal
endpoint arguments before bearer dispatch, requiring an absolute HTTPS
URL without userinfo, control characters, ambiguous authority/port or
query/fragment delimiters. Environment proxy inheritance and redirects
are disabled. The endpoint remains operator-controlled; this is not DNS
pinning of the configured control plane. Bound outgoing JSON to 32,000
bytes and at most five nonempty keywords of 1,024 characters each.
Responses retain the existing 256,000-byte ceiling and reject duplicate
JSON fields, invalid/nonfinite numbers, excessive nesting and malformed
encoding. HTTP errors are closed without reading their bodies; codes and
messages come only from the HTTP status, not upstream error strings.
Partial transport reads and timeouts are classified without private
payload text. No new dependency or public tool, provider call, scheduler,
cache/quota reset, billing or production deployment.

## Existing regression inventory

| Boundary | Representative existing offline coverage |
| --- | --- |
| Physical worker admission, queue cancellation, article batch fan-out | `test_worker_queue_backpressure.py`, `test_trends_worker_limits.py`, article worker lifetime suites |
| Publisher URL parsing, public IP resolution and connection-time pinning; TLS, proxy and redirect guards | `test_article_url_validation.py`, `test_article_egress_pinning.py`, `test_google_news_safe_decode.py` |
| Source-specific fixed host/redirect/proxy/size restrictions and typed query validation | `test_mjau_bing_keywords.py`, `test_mjau_hn_algolia.py`, `test_mjau_stackexchange.py`, `test_mjau_package_downloads.py`, `test_mjau_v2_depsdev_graph.py`, `test_mjau_v2_endoflife_release.py`, `test_mjau_v2_github_stars.py`, `test_mjau_v2_hf_catalog.py` |
| SQL/query injection and source-evidence validation | `test_mjau_bigquery_sandbox.py`, `test_bigquery_trends.py`, `test_mjau_github_issues.py`, `test_intelligence_corroboration.py`, `test_mjau_integration_security.py` |
| Export and durable quota/cooldown/recovery | `test_safe_export.py`, `test_operational_recovery.py`, `test_shared_rate_failure.py`, `test_durable_operation_guard.py` |
| Auth, transport isolation and logging | `test_remote_auth.py`, `test_remote_asgi.py`, `test_digestseo_context.py`, `test_transport_log_privacy.py`, `test_operational_log_privacy.py` |

This is a representative test inventory, not an exhaustive proof of all
egress, injection or resource paths. Provider terms/rights and public
release eligibility are independent gates.

## Sustained synthetic exercises and limits

The ASGI admission test runs 32 waves at capacity four (128 admissions,
384 overload rejections) and 16 waves at the default capacity 32 (512
admissions, 1,536 overload rejections). Each wave holds the admitted
operations at a deterministic barrier, checks overload before reading
bodies, confirms health remains responsive, then drains and repeats.
Additional cases cover dishonest content lengths, chunked overrun,
stalled bodies, disconnect, cancellation and exact byte replay. Context
regressions exercise a real occupied executor, cancelled and timed-out
queued work, running cancellation, credential expiry while queued, proxy
and redirect denial, size limits and malformed/private error responses.
All provider work is synthetic; the separate authenticated loopback
subprocess tests from V8.04k are retained.

The first full Windows unit run also exposed an existing independent
process singleflight test that could not import the test package under
pytest importlib mode. Scope the checkout path to that test with
`monkeypatch.syspath_prepend`; real Windows spawn then exercises the
same shared SQLite cache and one-fetch accounting assertions as POSIX
fork. Include that test module in the locked Windows recovery job.
No production multiprocessing or quota policy change.

The limits are per application instance/process, not distributed,
per-tenant fairness, an end-to-end hard request deadline, or a connection
or header limit. A slow sender can occupy one ingress slot for the body
deadline; a blocked event loop, hung synchronous call, DNS, TLS or socket
read can retain resources beyond the caller deadline. Do not equate
semaphore admission with RSS/heap limits, Uvicorn/proxy connection
limits, actual simultaneous production load, a measured throughput SLA,
or a timed soak. Reverse-proxy/TLS/header/connection configuration,
network-layer egress policy, live Clerk/JWKS recovery, actual DigestSEO
ownership authorization, container smoke and production load acceptance
remain separate. No claim of semantic prompt-injection immunity: source
validation and structural/query guards are not a guarantee about a
downstream model's behavior. V8.05 conformance/reproducibility and prior
independent evaluation, rights, hosted and release gates remain open.
