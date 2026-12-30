# V6.01 — Bounded multi-source trend investigation

## Reuse inventory (M00–M14)

| Milestone | Existing contract/module | V6.01 treatment |
|---|---|---|
| M00 | intelligence_signal.TrendSignal | Revalidate and retain complete source representation, exact receipt hash |
| M01 | Google Trending Now RSS / intelligence_rss | Import saved signals; no RSS traffic-bucket-to-volume conversion |
| M02 | intelligence_keywords | Reused by M14 lexical clustering; no semantic entity equivalence |
| M03 | bigquery_trends | Import typed rank records; billing/dry-run/authentication gates unchanged |
| M04 | intelligence_explore | Import normalized records; live availability blocked historically; do not retry or bypass |
| M05 | intelligence_bing_keywords | Import typed impressions; live credentials/access gate unchanged |
| M06 | intelligence_wikimedia | Explicit keyless canonical article, two equal-length windows, two requests max |
| M07 | intelligence_hn_algolia | Explicit story-only bounded first page; all daily counts partial |
| M08 | intelligence_github_issues | Import existing signals; do not automatically resolve credentials or expand source quota |
| M09 | intelligence_package_downloads (npm) | Explicit package; existing 7/30-day source windows |
| M10 | intelligence_package_downloads (PyPI) | Explicit package; mirror-exclusion basis retained, separate ecosystem |
| M11 | intelligence_stackexchange | Explicit tag/optional phrase, first-page question signals partial |
| M12 | intelligence_phrases | Import generated unmeasured hypotheses; never auto-dispatch |
| M13 | intelligence_lifecycle.analyze_lifecycle | Existing scope-aligned lifecycle; original 16-series cap, explicit abstention if exceeded |
| M14 | intelligence_research.synthesize_public_research | Existing source-specific report, original 120 records/128 KiB input cap |

Historical implementation/live receipts are in .planning/mjau-plan.md and docs/cross-source-research-report.md; they are not current source-health guarantees.

## Internal workflow

`investigate_trend_signals(requests=(), imported_signals=(), execute=False, as_of=None, cache=None)` uses typed `SignalRequest` entries. Default no network, no cache access. Select at most four distinct source types from wikimedia, hn, npm, pypi, stackoverflow. The worst-case record budget (Wiki two daily windows, packages 7/30, discussions capped first page) plus imports must fit M14's 120 records before any source operation. Validate all plans before executing any. Existing adapter bounds, fixed URLs, cache, pacing and durable quotas reused. Explicit execute only; fixed current UTC observation anchor, no historical live claim. At most five adapter HTTP requests for four selected operations (Wikimedia needs two); actual attempts/unknown are recorded. No retry, implicit topic matching, credentials, alternate transport, paid access, MCP tool or scheduler changes.

Each receipt carries request identity, exact source URL and original scope, provider status, attempts, cache hit, observation anchor, source window, missing periods, bounded source-specific coverage metadata (including discussion pagination/total-match reports) and accepted signal IDs. Malformed or out-of-scope signals/receipts are rejected. Provider unavailability is preserved; no imputed zeros. Over-byte-budget new batches are explicitly omitted, never presented as complete. Exact full signal hashes preserve all M00 fields including publication timestamps; origin IDs distinguish caller import from selected collection. The existing M14 summary retains its older source identity (which omits publication time) and bounded previews; the orchestration retains the exact distinct inputs separately. Source status is not a full population guarantee; first-page discussion metrics remain partial even if adapter fetch succeeds. Imported source identities and source attestation fields are structural declarations, not authenticated by this workflow.

M13 and M14 receive the same retained records. No shared cross-unit denominator, demand score, or verified source independence. Google normalized-interest cohort proxy is the original observed_at with source and scope, not a new globally comparable scale. Keep country/language unknown as null. No cross-batch normalization or new analytic method. V6.02 handles extended temporal comparison methodology. Public inputs only; recognizable sensitive strings rejected with existing M14 patterns plus simple percent decoding (not comprehensive DLP). No raw adapter bodies in report. Caller must respect source retention rights.

References: Google Trends official normalization and sampling FAQ https://support.google.com/trends/answer/4365533 ; SDMX statistical metadata/comparability principles https://sdmx.org/wp-content/uploads/SDMX_Glossary_Version_2_1_December_2020.htm . No formal conformance or live acceptance implied.

Tests replay the existing 42-record seven-source fixture and exercise real adapter parsing for Wikimedia, npm, PyPI failure, Hacker News and Stack Overflow with mocked transports, plan-first validation, original source scopes, missingness, normalization, exact revision identity and lifecycle limits. Integrated live smoke and independently labeled trend quality remain open.
