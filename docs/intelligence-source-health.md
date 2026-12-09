# V8.04d — Privacy-safe source-completion recency

The existing fixed-label provider metrics remain unchanged in format.
The new internal `provider_health.source_health.snapshot()` is a
read-only in-process diagnostic, not a new MCP tool, hosted endpoint,
scheduler or external telemetry destination. It covers the 28 named
catalog adapters and the existing TrendSpy HTTP and GNews operation
paths (30 labels total). Exact catalog coverage is tested. Other V4/V6,
experimental and independent collection paths are not implicitly covered.

- Catalog accepted projections count as observed, not independently
  authenticated source evidence. HTTP, decoding/transport, malformed
  shape and collection-contract failures are distinguished. Local
  cache hits (including cached failures), exhausted budgets, cooldown
  and identical-request lock contention do not refresh completion age.
- TrendSpy HTTP 2xx is only transport-level completion, not successful
  payload validation. GNews returning from a library call (including
  empty results) is not proof of an HTTP response or valid data.
- Records have fixed source/outcome labels, bounded counters and
  process-local monotonic completion ages. They contain no queries,
  URLs, payloads, account IDs, error text or wall-clock timestamps.
  No source probing, filesystem persistence or new log emission.
- The default one-hour recency threshold is an operator design choice,
  not a source-specific data freshness SLA. It can be adjusted for
  inspection within 1–86400 seconds. The age of the last positive
  completion and last completion outcome are separate. No observation
  means unknown, not zero failure or healthy; stale completion is
  distinct from a recent negative outcome. Restart discards observations.
- Existing provider latency histogram rejects negative, nonfinite,
  boolean and nonnumeric measurements instead of misbucketing them.

No quota, cooldown, caching, response-contract or outbound policy
change. Diagnostics are aggregate across requests in the current
process; they must remain operator-side and are not tenant-isolated.
A completion recorded before cache persistence may not reach the
caller; a previously abandoned worker can finish later. Health snapshot
is not current provider availability, source content freshness, historical
coverage, license clearance, or deployed readiness. Full application/SDK
logging privacy, persistent transport recovery, safe export and
backup/restore, sustained load and hosted authorization remain open.
