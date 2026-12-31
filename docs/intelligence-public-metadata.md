# Explicit public metadata sources

The catalogue offers bounded public repository search, dataset card metadata and exact Crossref DOI metadata alongside existing sources. These are explicit plans; no new default enrichment or background collection is enabled.

- [GitHub REST search](https://docs.github.com/en/rest/search/search) supports repository search and issue search modes. Public-only visibility is required, and authenticated results without visibility proof are rejected. Descriptions and stars are not feature equivalence or purchase evidence. [Rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) apply.
- [Hugging Face Hub APIs](https://huggingface.co/docs/hub/api) expose dataset metadata. The collector requests a short list of metadata fields rather than files or data rows. Public or gated availability does not grant content reuse rights; respect [Hub rate limits](https://huggingface.co/docs/hub/rate-limits).
- [Crossref REST metadata](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) is keyless for public use. Exact DOI matching requests one record and selected bibliographic fields, omits abstracts and author details, and refuses mismatches. Missing records do not invalidate a DOI or prove no retraction. The collector serializes Crossref calls and preserves explicit retry windows.

`validate_concept` composes bounded repository, issue, Hacker News and Stack Overflow research with optional dataset metadata. Planning is offline. The result is a research queue, not proof of buyer intent, market size or licensing. Source rights and production authorization remain independent questions.

Use `mcp-trendpulse-cli intelligence concept-validate --concept "browser agent prompt injection"` for a plan, or the optional local intelligence MCP tool `intelligence_validate_concept`. Execute only when source requests are intended.
