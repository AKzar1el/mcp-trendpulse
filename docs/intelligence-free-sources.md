# Free intelligence: three opt-in source waves

This module supports **opportunity discovery now and validated product development
later**. It is not an additional research-only agent, not a background scheduler,
and not a production/hosted MCP deployment.

Default behavior is offline; all network requests require explicit opt-in and
are strictly limited to approved public providers. No paid subscriptions,
commercial vendor APIs, external language-model APIs, proxies, or cloud
compute are required.

## Commands

Use the existing TrendPulse installation and Python 3.11.5+:

    mcp-trendpulse-cli intelligence sources
    mcp-trendpulse-cli intelligence sources --wave 2
    mcp-trendpulse-cli intelligence query --source gdelt_latest
    mcp-trendpulse-cli intelligence query --source greenhouse --company public-board-slug
    mcp-trendpulse-cli intelligence query --source eurostat --dataset nama_10_gdp --country SI
    mcp-trendpulse-cli intelligence query --source ecb --identifier EXR/D.USD.EUR.SP00.A
    mcp-trendpulse-cli intelligence query --source federal_register --keyword "data privacy"

The preceding commands only print request plans. They do not contact providers.
Add the explicit flag to make one bounded request:

    mcp-trendpulse-cli intelligence query --source gleif --keyword "Example AG" --execute

Analyzing an existing public job-board export is fully offline:

    mcp-trendpulse-cli intelligence jobs-analyze --source greenhouse --company example \
      --input-json board-export.json

The job-board file must be UTF-8 JSON of at most 512 KiB. Data is not uploaded
or used for marketing outreach. It identifies source-backed *possible* tasks
and frustrations, not verified buying intent.

## Secure provider setup and RSSHub self-hosting

See [Optional intelligence provider settings](intelligence-provider-settings.md)
for the Windows Credential Manager wizard, cross-platform secrets injection,
read-only MCP settings tools, ChatGPT connection boundaries and the pinned
loopback-only RSSHub Compose service. Credentials are added only by the human
user, not by tool calls or chat prompts.

## Optional dedicated local MCP

You can run a separate, strictly local, stdio MCP entry point:

    python -m mcp_trendpulse.intelligence_mcp

A client can configure that module with executable 'python' and arguments
'-m', 'mcp_trendpulse.intelligence_mcp'. It offers read-only catalogue, plan,
explicit collection and job-posting-analysis tools. The existing 16-tool
TrendPulse community surface and hosted surface are intentionally unchanged.
Do not expose the standalone MCP as an unauthenticated public HTTP server.

## Source status and measured reality

There are 26 distinct source families, including a dedicated one-job detail
adapter. A request builder alone is **not** proof of live provider support.
Only the current GitHub Actions "Free intelligence live contract smoke" run
can establish which representative public requests returned valid data.

| Wave | Source IDs | Free access and behavior |
|---|---|---|
| 1 | gdelt_latest | Keyless GDELT raw 15-minute event manifest; **not** DOC keyword search or news article data |
| 1 | eurostat, ted, cellar, github_issues, worldbank | Keyless official indicators, notices, laws, public issues |
| 1 | federal_register | Explicit-only U.S. published regulatory document references, not verification of legal effect |
| 2 | greenhouse, greenhouse_job, lever, ashby, smartrecruiters | Public job indices; `greenhouse_job` fetches one detailed description by ID |
| 2 | sec_companyfacts, sec_companyconcept | Public, requires an attributable descriptive SEC User-Agent |
| 2 | openalex | **Keyless basic queries supported**, 20 local queries/day; optional registered free key ($1/day allowance), 300 local searches/day; no paid fallback |
| 2 | companies_house | **Requires free UK Companies House key** (600 requests per 5 minutes upstream) |
| 2 | usaspending, cfpb | Keyless public contract awards and structured complaint records |
| 2 | cordis | Official EURIO project titles via the free public SPARQL query interface |
| 3 | gleif, ecb | Keyless legal entities and official economic time series |
| 3 | entsoe | Requires freely approved transparency API token (upstream policy applies) |
| 3 | rsshub_local, changedetection_local | Your **own self-hosted** services only; no hosted subscriptions |
| 3 | copernicus | Keyless **satellite collection metadata**; not climate projections or ERA5 reanalysis |
| 3 | epo | Registered free EPO OPS OAuth key/secret; 4 GB/week free data allowance |

No data source requires a credit-card trial or a paid vendor contract. The
public research key sources only become available after **you** configure
the free credentials locally. Sensitive environment variables are described
below; do not paste them into chat or commit them to GitHub.

Federal Register lookup is explicit only: the source is never automatically added to discovery or hunt. Its default 30-day recent-first search returns at most 20 publication references; add `--execute` to fetch once. The existing local budget is 20 requests per UTC day, not an upstream quota. The [API is keyless](https://www.federalregister.gov/developers/documentation/api/v1); verify legal effect using the official edition on GovInfo and current eCFR. No document bodies or personal submissions are retained. The provider searches document text, so a returned title alone does not demonstrate topical relevance. Empty samples do not prove regulatory absence or lack of demand.

The latest live smoke verifies global and cross-border public sources. Provider outages and empty results are preserved as evidence limitations rather than counted as demand.

Responses exceeding 256 KiB fail rather than silently download or truncate.
A job-index listing may omit descriptions; fetch one individual job with
`greenhouse_job` and then use the offline analysis tool.

### Real provider smoke workflow

The repository includes
.github/workflows/intelligence-live-smoke.yml and
scripts/intelligence_live_smoke.py. On changes to this feature,
GitHub Actions invokes bounded, read-only public source requests without
secrets and uploads a JSON diagnostic report. One failure fails the smoke
check; "200 OK but empty" is not treated as verified market demand.
Verified CORDIS authentication redirects are reported as
`access_gate: authentication_required` without disclosing the redirect target.
They remain unavailable and fail the required check. The [2026-12-27 live
run](https://github.com/AKzar1el/mcp-trendpulse/actions/runs/52169630990)
observed 14 of 15 required sources; CORDIS alone returned HTTP 302 with
`authentication_required`. A 2026-12-28 local bounded POST to
`https://cordis.europa.eu/datalab/sparql/query` reproduced the same login
gate without following redirects. The public documentation still
describes [EURIO/SPARQL](https://cordis.europa.eu/about/sparql). On
2026-12-30 the [public query interface](https://cordis.europa.eu/datalab/sparql-endpoint/en)
was verified to use `https://cordis.europa.eu/datalab/sparql-api`. A bounded,
unauthenticated POST using the same EURIO projects-graph query returned HTTP
200 with two matching project IDs and titles. The adapter now uses that
current public route; no authentication, redirect following, or quota changes.
An unavailable or non-evidence response continues to fail the live check.
The separate [free CORDIS Data Extraction REST API](https://cordis.europa.eu/about/dataextractions-api)
requires a registered user's API key. [Official bulk project datasets](https://cordis.europa.eu/projects)
are another source for independent offline research. Neither is used as a
silent fallback by this adapter; the keyless smoke continues to report
the real provider outcome. Exception diagnostics retain the error class rather
than copying raw exception messages.
Credential-only sources are covered by offline contract tests until real
free keys are provided. Check the *latest* PR run, not an older passing run.

## Why reverse-engineer job openings?

Published postings expose responsibilities that employers are already
assigning and sometimes paying salaries to perform. That is a useful pain
signal but **does not demonstrate willingness to buy an external product**.
A firm recruiting an internal developer might prefer to build in-house.

A disciplined process:

1. Define the narrow buyer group, geographic coverage, time window and
   sampling method *before* collecting postings.
2. Read actual job responsibilities (not only role titles). Extract specific
   recurring manual work, integration tasks, compliance, incident response,
   cost management and customer operations.
3. Attribute each example to its employer, posting URL and posting date.
4. Check recurrence across **independent companies** and source vendors;
   one duplicated vacancy is not multiple votes.
5. Compare the implied workflow against existing commercial alternatives.
   Explicitly test build-versus-buy and who controls purchasing decisions.
6. Triangulate with customer discussions, current vendor pricing, contracts,
   disclosed spending, procurement, or observed paid pilots.
7. Interview potential buyers about **the last actual occurrence**, cost,
   frequency, workaround and purchase process, not a hypothetical wish list.
8. Choose the smallest experiment that can **disprove** the proposition.
   Never substitute endless reports for a real-world behavioral test.
9. For forecasts, preserve the publication and discovery dates to avoid
   hindsight leakage when backtesting.

The analyzer keeps excerpts and posting URLs; each category is a heuristic
*problem hypothesis*, never an automatically validated business.

Y Combinator's customer-interview guidance emphasizes asking about actual
past behavior: https://www.ycombinator.com/library/6g-how-to-talk-to-users
Strategyzer's evidence scale distinguishes statements, low-stakes action,
and meaningful commitments:
https://www.strategyzer.com/library/business-project-succcess

## Eighteen source-aware investigation lenses

Eighteen explicit source combinations, provider-classifications, buyer and
temporal validity gates, reliability failure tests, and historical ranking
criteria are documented in [opportunity evaluation](intelligence-opportunity-evaluation.md).
They are **investigation templates**, not automatically verified winners.

## The research and decision discipline

Use a hypothesis-first, evidence-first approach:

- **Observe:** Establish what changed and when: employer responsibilities,
  real customer complaints, procurement, regulation or behavior.
- **Triangulate:** Require at least two independent *evidence classes*. Two
  articles quoting the same press release are one original source.
- **Buyer:** Name the organization/person with purchasing authority and
  the current cost of the problem. An affected user is not necessarily
  the paying customer.
- **Timing:** Explain why demand increases within a specific 2027–2030
  horizon; distinguish proposals from adopted and effective laws.
- **Alternatives:** Identify how the job is solved now, including internal
  staff, spreadsheets, consultants, general-purpose software, and incumbents.
- **Disprove:** Record an alternative explanation and the cheapest
  experiment that would show the idea is wrong.
- **Behavior:** Treat actual user/financial commitment as stronger evidence
  than survey opinions or normalized search-interest scores.
- **Reachability:** Market size must be calculated from reachable buyers
  and reasonable adoption assumptions, not a population headline.

A tool returning a record is evidence *of that record*, not evidence of
causality or successful market prediction. No source-mix accuracy has been
independently backtested yet.

## Free-only operational guardrails

- No paid tiers, credits, billable compute, hosted services or proxy services.
- Request plans use fixed host allowlists, exact typed parameters, short
  timeouts, 256-KiB response ceilings, no redirects/proxies and no automatic
  retries. Raw source URLs are not user-configurable arbitrary fetch targets.
- Explicit --execute or execute=true is needed to contact a provider.
- Optional free credentials live in environment variables (never in URL or
  returned logs): TRENDPULSE_INTEL_SEC_USER_AGENT,
  TRENDPULSE_INTEL_COMPANIES_HOUSE_KEY,
  TRENDPULSE_INTEL_ENTSOE_TOKEN.
- SQLite budgets and a 60-minute cache reside under
  ~/.mcp-trendpulse/intelligence (or TRENDPULSE_INTEL_CACHE_DIR).
  Deleting state can reset local budgets; do not use that to evade rate limits.
- Use one owner for shared cache management and avoid concurrent canonical
  repository writers. Logs and source records may include personal details
  present in public sources; retain and share only what is necessary.
- Do not infer demand or revenue from normalized Google Trends scores,
  press mentions, patents, vacancies or legislation alone.
- Publication, customer contact, payment, deployment and production changes
  all require separate authorized workflows.

## Known follow-up tasks

Before production rollout: exercise adapters against real public endpoints,
test provider-specific error and pagination variants, check jurisdictional
data licenses, benchmark memory/network demand, and verify no live worker
or scheduler behavior changed. Only then consider promoting this optional
module into an agreed long-term architecture.


## Keyless multi-lane compatibility smoke

The opt-in `intelligence-multi-lane.yml` workflow probes six combinations
using only fixed public endpoints and small 2-record requests. It reports
technical observation/coverage, not joined buyer budgets or market winners.
It is not scheduled and cannot mutate production. A keyless OpenAlex query
is included to exercise its anonymous API allowance.

## Free credentials (configure only after provider validation)

Use local environment variables, not chat, GitHub issues, PR descriptions,
source files or command-line arguments:

- `TRENDPULSE_INTEL_COMPANIES_HOUSE_KEY`: free Companies House key, 600 requests per five minutes upstream.
- `TRENDPULSE_INTEL_OPENALEX_KEY`: **optional** free account key. Basic queries work keylessly under a smaller local budget. Authenticated queries use a header, never a URL query-string key.
- `TRENDPULSE_INTEL_EPO_CONSUMER_KEY` and `TRENDPULSE_INTEL_EPO_CONSUMER_SECRET`: registered EPO OPS OAuth credentials, automatically exchanged for short-lived Bearer token when a read-only search executes.
- `TRENDPULSE_INTEL_ENTSOE_TOKEN`: free approved ENTSO-E transparency token.
- `TRENDPULSE_INTEL_CHANGEDETECTION_KEY`: API key of your **self-hosted, local** change monitor only.

No paid trial credentials, payment information or premium plans are needed.
The EPO free threshold is 4 GB per calendar week, but far lower request
budgets are enforced by this module. You must not provision a paid OPS tier.
