# Experimental news evidence contract

The internal `mcp_trendpulse.news_intelligence_schema` module provides the first offline V4 news foundation. It is not a new MCP tool, hosted service, live source integration, or claim-verification system.

- `parse_news_capture` projects caller-supplied Google News headline records or GDELT DOC article JSON. `parse_nasa_rss_capture` reads a bounded NASA RSS 2.0 capture. Each returns a frozen, source-attributed `NewsBatch` with distinct observed, partial, empty, invalid and unavailable states.
- `NewsArticle` preserves the reported URL, source and capture time, separates publication from provider-seen time, and derives stable article and observation fingerprints. It retains metadata only; article bodies and images are not stored.
- `gdelt_doc_request` and `nasa_rss_request` build plans without contacting providers. `parse_gdelt_raw_timeline` keeps matched and monitored counts separate and rejects malformed coverage rather than inventing zeros.

Inputs are limited to 256 KiB and at most 20 article observations or 500 timeline points. An accepted citation is not a network authorization, a verified publisher identity, proof of independent reporting, or evidence that a claim is true. Source rights and provider access must be revalidated before live collection or redistribution. Independent evaluation and deployment acceptance remain separate gates.

Historical implementation: V4 development commit `9d8aa846cbe09286f475fd5cb692eaab23a63104`. This migration imports only offline models, request planning and projections; it does not restore the development branch's other runtime behavior.
