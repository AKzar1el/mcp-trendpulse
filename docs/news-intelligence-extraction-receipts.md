# Experimental article extraction receipts

The internal `news_intelligence_extract.extract_article` function accepts a validated `NewsArticle`. By default it returns a plan without network access. Explicit execution reuses the existing connection-pinned article downloader and preserves the original discovery observation. This is not a new MCP tool or hosted endpoint.

A successful receipt records the actual transport response URL and HTTP 200 independently of parser-proposed origin or canonical URLs. Canonical and publisher metadata remain candidates; they are not followed or asserted as verified. Incomplete downloads, paywalls, access errors, rate limits, unsupported content, worker limits and timeouts retain the headline evidence instead of fabricating extracted content. The per-attempt trace is closed on return or cancellation, so late worker results cannot mutate another report.

No article body, image, summary, author list or arbitrary extraction metadata is returned or retained by this module. The optional exact body digest requires caller-established permission. No new transport, retry, browser fallback, worker changes, provider keys or dependencies are added. Source rights and independent evaluation of publisher extraction remain open; the automated tests use mock transports, not evidence of access to every publisher.
