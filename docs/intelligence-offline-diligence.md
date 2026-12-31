# Offline research diligence

`review_devpost_candidates` reviews a bounded, caller-supplied evidence list for candidate projects. It groups gaps in award, demo, license, independent test, problem, competition, cost and buyer evidence. Links and supplied observations are not independently validated; missing information remains unknown. No website crawling, external API calls, code copying or business success prediction occurs. The maximum is 20 candidates, 200 evidence records and 128 KiB of input JSON.

`canonical_doi` normalizes a bounded common DOI syntax for later exact matching. It does not resolve links, merge fuzzy matches or verify the source publication.

Both internal functions are available for local composition. They do not register new hosted tools or change default collection behavior. Public interfaces and provider permissions require their own verification.

The optional local intelligence MCP exposes `intelligence_review_devpost_candidates`; the hosted tool catalog is unchanged.
