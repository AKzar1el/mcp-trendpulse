# V6.06 — Official Google Trends API alpha feasibility

**Reviewed 2026-12-01. Decision: external access/cost/rights gate BLOCKED.**
Public feasibility review complete; live integration, empirical comparisons and
provider acceptance remain open. No account/application, credential setup,
authenticated API request, billing setup or new provider implementation was
performed. Public evidence does not establish this project's admission status.

## Public primary-source evidence

- [Google Trends API alpha](https://developers.google.com/search/apis/trends):
  limited application-based access; rolling five-year history; daily, weekly,
  monthly and yearly aggregation; regions/subregions; consistently scaled
  relative interest across requests.
- [Google announcement, 2025-07-24](https://developers.google.com/search/blog/2025/07/trends-api):
  1,800-day rolling window and data through two days ago were announced.
  This is a described feature, not a measured SLA or live latency guarantee.
  The values are search interest, not absolute search counts.
- [Documentation access help](https://developers.google.com/search/apis/trends/help/cant-access-docs):
  documentation access is tied to the accepted account; a 404 alone is
  insufficient to diagnose the account or credentials.
- [Alpha support](https://developers.google.com/search/apis/trends/help):
  alpha feedback and limited support; not a production availability promise.

The reviewed public pages do not establish a guaranteed free plan, a hard
zero-cost ceiling, request limits, authenticated request/response contract,
project admission, retention or redistribution permission. No claim is made
about unpublished terms. Do not use unofficial third-party descriptions as
authorization.

## Reuse and compatibility inventory

| Existing component | Decision |
| --- | --- |
| `providers.TrendsProvider` / `ProviderSet` | Reuse the injection boundary after the approved contract is known; do not make a partial provider silently impersonate the Community implementation. |
| M04 `intelligence_explore` | Its report and cache explicitly describe the unofficial TrendSpy source; never route alpha data through it unchanged. |
| M00 `intelligence_signal.TrendSignal` | Current normalized metric requires 0–100 values, country-only scope and daily/weekly/monthly or point-in-time periods. New official-scale semantics, subdivision and annual observations need separately reviewed representation; no clipping or relabeling. |
| V6.01–V6.04 investigation/comparison/history | Retain source-specific scope, scale, original capture, missingness and rights; no cross-provider pooling or silent cache aliasing. |
| V6.05 spike explanations | Compare timing only when scope, periods and scale semantics warrant it; no causal claims. |
| M01 RSS / M03 BigQuery | Independent sources, not substitutes for alpha historical series; original quota/rights and billing gates unchanged. |

Public documentation advertises interest history and geographical breakdowns,
not the full ten-method Community provider contract. Related queries/topics,
suggestions, categories, real-time ranks, growth shortcuts and alternate
search properties are unverified. Do not infer their availability. Official
and Community relative interest differ in normalization; even same-term
same-market observations must not be interpreted as equal numeric units.
Use aligned periods and descriptive shape/rank or direction comparisons only
after verifying the documented basis; no assumed conversion, calibrated
equivalence or absolute volume.

## Activation checklist (all must pass before live implementation)

1. Owner authorizes application/account, exact use scope and read-only testing;
   confirm acceptance and obtain the official documentation through that account.
2. Confirm written pricing/quotas and an enforceable zero-cost path with no
   paid overage, payment instrument, chargeable trial or billable fallback.
   Unknown cost or insufficient protection keeps network access disabled.
3. Review authentication, permitted use, provenance, attribution, local
   retention, cache and separate hosted/redistribution rights; record public
   references or redacted conclusions only, never private docs/credentials.
4. Map exact supported operations, source identity, scaling, units, complete
   period boundaries, geographic scope, publication/availability semantics and
   missing-value codes. Reuse existing interfaces where compatible; version
   changed contracts explicitly. No guessed endpoints or generic URL proxy.
5. Predeclare a small, approved call budget with explicit opt-in, no automatic
   retries, sanitized errors and no hidden fallback. Isolate credentials and
   cache keys by provider/scope; no network on planning or offline replay.
6. Run deterministic contract and failure tests, then an authorized bounded
   live smoke; measure actual calls, coverage and current source status.
   Check 401/403, 429, timeout, malformed/oversized payload, missing periods,
   normalization and unavailable scope without fabricating response codes or
   retry times. Compare matched observations only if both providers are
   available within their existing budgets. Report unavailable comparisons.
7. Keep production, MCP tool counts, schedules and publication unchanged
   pending separate release authorization and existing empirical gates.

## Degraded operation today

Existing Community controls remain in effect. M04 shares its two-operation
UTC-day local budget with the older keyword probe, and persists at least
24 hours of local lockout after 429. These are local safety limits, not
Google-published quotas/reset times. Previously validated cache hits retain
original capture timestamps; unavailable is not measured zero. Existing
`tests/test_mjau_explore.py`, `tests/test_provider_boundary.py` and
`tests/test_trends_provider_failure_classification_20261122.py` cover plan-only,
shared budgets, cooldown, unavailable data, sanitized failures and provider
identity at the boundary. They do not test the official alpha.

Independent V6.07 integrated trend validation may proceed using approved
existing signals, saved fixtures and explicit unavailable sources without
waiting for alpha access. Keep V6.06 live acceptance open and preserve all
other empirical, rights and release gates.
