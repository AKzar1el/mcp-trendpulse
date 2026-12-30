# Experimental news evidence contract

The internal `mcp_trendpulse.news_intelligence_schema` module provides the first offline V4 news foundation. It is not a new MCP tool, hosted service, live source integration, or claim-verification system.

- `parse_news_capture` projects caller-supplied Google News headline records or GDELT DOC article JSON. `parse_nasa_rss_capture` reads a bounded NASA RSS 2.0 capture. Each returns a frozen, source-attributed `NewsBatch` with distinct observed, partial, empty, invalid and unavailable states.
- `NewsArticle` preserves the reported URL, source and capture time, separates publication from provider-seen time, and derives stable article and observation fingerprints. It retains metadata only; article bodies and images are not stored.
- `gdelt_doc_request` and `nasa_rss_request` build plans without contacting providers. `parse_gdelt_raw_timeline` keeps matched and monitored counts separate and rejects malformed coverage rather than inventing zeros.

Inputs are limited to 256 KiB and at most 20 article observations or 500 timeline points. An accepted citation is not a network authorization, a verified publisher identity, proof of independent reporting, or evidence that a claim is true. Source rights and provider access must be revalidated before live collection or redistribution. Independent evaluation and deployment acceptance remain separate gates.

Historical implementation: V4 development commit `9d8aa846cbe09286f475fd5cb692eaab23a63104`. This migration imports only offline models, request planning and projections; it does not restore the development branch's other runtime behavior.

## Explicit experimental collection

`python -m mcp_trendpulse.news_intelligence_collect nasa_rss --limit 2` prints a plan; add `--execute` to perform at most one read-only request. `gdelt_articles --phrase "renewable energy" --days 3 --limit 2` and `gdelt_timeline --phrase "renewable energy" --days 3` likewise default to plan-only. The module does not register MCP tools, schedule jobs or change existing providers. Its local budgets are six GDELT DOC and four NASA requests per UTC day, shared per source family, with persisted cooldowns and short metadata-only caching. No paid fallback or automatic retry.

The [NASA feed directory](https://www.nasa.gov/rss-feeds/) and [NASA media guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/) define source and reuse context; retain attribution and do not assume all third-party content is licensed. The [GDELT DOC API](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) provides search metadata, and [GDELT data terms](https://gdeltproject.org/about.html) require attribution. Neither establishes rights to redistribute publisher bodies or imagery. The [current GDELT data page](https://blog.gdeltproject.org/data-tools/) also warns of API errors during infrastructure transition.

Bounded verification on 2026-12-30 UTC: NASA returned HTTP 200 (10 feed entries, two accepted at the requested limit, identical cache replay without another request). GDELT DOC returned HTTP 429; this remains an unavailable-source observation, not zero news or verified live coverage. No retry or proxy fallback was attempted. Independent source-rights, accuracy and production acceptance gates remain open.
