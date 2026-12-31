# Official Google Trends BigQuery: SQL preview and opt-in sandbox discovery

The existing **no-network SQL generator** remains available. MJAU M03 adds
one **explicitly opted-in** public-dataset discovery command. It can execute
only after Google's Cloud Billing API independently verifies that the
operator-selected project has **no billing account attached**. A missing
permission, unsupported account, transport error, or ambiguous billing
response blocks execution instead of falling back to a billed project.
No account, project, credential, schedule, or subscription is created.

## What is supported

- US Top 25: `bigquery-public-data.google_trends.top_terms`
- US Top 25 Rising: `bigquery-public-data.google_trends.top_rising_terms`
- International Top 25: `bigquery-public-data.google_trends.international_top_terms`
- International Top 25 Rising: `bigquery-public-data.google_trends.international_top_rising_terms`

These are curated *trending discoveries*, not arbitrary-keyword Trends API
results. International country availability is provider-dependent; a valid
ISO two-letter code does not guarantee that Google publishes that market.
The historical weekly rows repeat terms and ranks; `MIN(rank)` over one
filtered daily snapshot deduplicates a day's leaderboard.

Generate a query without contacting Google:

```powershell
uv run mcp-trendpulse-cli bigquery-sql --country GB --kind rising --limit 10
uv run mcp-trendpulse-cli bigquery-sql --country US --kind top --dma-id 501
uv run mcp-trendpulse-cli bigquery-sql --country SI --kind top --snapshot-date 2026-10-25
```

This prints SQL only; it is useful with **no account or network**. Never
paste and execute it in a billed project to bypass the safeguards below.

## Optional live discovery — billing-free project only

1. Separately create or select a [Google BigQuery sandbox](https://docs.cloud.google.com/bigquery/docs/sandbox)
   project **without linking a Cloud Billing account**. Do not upgrade it.
   The project must have BigQuery and Cloud Billing API permissions needed to
   read data and query its own billing state. Account creation and permissions
   are operator-managed.
2. Install the optional dependency with **uv sync --extra bigquery**, leaving
   the default package untouched. Supply Application Default Credentials
   through Google's official [ADC workflow](https://cloud.google.com/docs/authentication/set-up-adc)
   in your own profile; keep tokens and key files outside the repository.
3. Preview without network; then explicitly opt in to live operation:

~~~powershell
uv run --locked mcp-trendpulse-cli bigquery-discover --country GB --kind rising --limit 5
uv run --extra bigquery --locked mcp-trendpulse-cli bigquery-discover --country GB --kind rising --limit 5 --project-id YOUR_UNBILLED_PROJECT --execute --format json
~~~

The runner validates the allowed table, country, optional subdivision, date
(last 30 days), and limit (1–25). It independently checks the live billing
configuration, **dry-runs first**, refuses estimates exceeding **100 MiB**,
passes BigQuery's server-side maximum_bytes_billed setting, uses the
repository's SQLite local cap of **3 attempted executions per UTC day**,
and avoids automatic job retries. A 15-minute cache can repeat successful
research without issuing additional cloud queries.

Successful JSON includes the source market, selected snapshot, query type,
BigQuery dry-run byte estimate and separate attributed google_bigquery_rank
signals. Their values are **curated ranks from the latest source week**,
not total query counts, search volume, market share, or all country searches.
If a country's snapshot is absent, an empty result is **unknown coverage**,
not zero popularity. Source data can be delayed and country coverage varies.
To reuse the ranked evidence in offline keyword clustering or the cross-source
research report, export the same typed signals without the discovery metadata:

```bash
uv run --extra bigquery --locked mcp-trendpulse-cli bigquery-discover --country GB --kind rising --limit 5 --project-id YOUR_UNBILLED_PROJECT --execute --format signals-json > bigquery-signals.json
uv run --locked mcp-trendpulse-cli intelligence research-report --input bigquery-signals.json --format text
```

Continue to offline analysis only if the export succeeds. Prefer UTF-8 stdout
redirection (Bash or PowerShell 7); see [local file encoding support](cross-source-research-report.md#run-with-genuine-previously-verified-source-evidence).
The export uses the same billing, scan and daily-budget checks as ordinary
discovery. Preview, unavailable and empty results exit nonzero without a signal
bundle; rejected rows in a partially observed result remain marked as partial
coverage on the exported records. Rank, source and snapshot provenance are
retained, including any requested subdivision or US DMA filter in the sampling
scope, not reinterpreted as search volume or individually observed queries.
Offline analysis consumes no additional provider quota. Use `--format json`
for the full original discovery report and rejection diagnostics.

Use a snapshot date that actually exists in the public table's published
partitions; yesterday is only a default, **not** a freshness guarantee.
The optional BigQuery SDK's read-only table metadata/partition listing can
help identify an available date before using a scarce daily query attempt.
International partitions can exceed the 100 MiB scan ceiling even with a
country filter and a small LIMIT; the client will refuse the data query in
that case rather than raise the cap.

Results such as no_sandbox_project, bigquery_extra_missing,
no_sandbox_credentials, sandbox_billing_unverified,
billing_account_attached, local_daily_budget_exhausted, and
estimated_bytes_exceeds_limit are refusals, **not** fallback modes.
The CLI deliberately does not print account credentials, tokens, raw
upstream errors, or inferred missing search metrics.

## Verified sandbox smoke, 2026-11-20

An operator-owned project with billing disabled and no attached billing
account successfully read five curated US rising terms for the
**2026-11-18** snapshot. The dry run estimated **61,072,200 bytes**
against a **104,857,600-byte** server-side maximum; the bounded live query
returned five observed source ranks (1–5), zero rejected records, and
source-country/snapshot provenance. No exact search volumes or market-growth
claims were inferred.

Two guardrail cases were observed before that successful query:
**2026-11-19** was not yet available in the international dataset
(no_data), and the **2026-11-18** GB international partition's dry-run
estimate was **309,018,782 bytes**, so the data job was refused.
These were separate, quota-counted attempts—not a license to remove the cap.
The shared local BigQuery budget reached **3/3 for 2026-11-20 UTC**,
so no additional same-day requests should be made. Do not assume that
today's or yesterday's partition exists without checking the provider.

## Opt-in local MCP connector

Each operator can connect their own billing-disabled sandbox project through a
separate local stdio server. The default TrendPulse MCP server and hosted
service do not expose this credential path. No new dependencies are installed
unless the optional `bigquery` extra is selected.

1. Select a billing-disabled Google Cloud project and enable the BigQuery API
   and Cloud Billing API required by the existing independent billing check.
2. Install Google's [CLI](https://cloud.google.com/sdk/docs/install), then run
   `gcloud auth application-default login` locally to configure Application
   Default Credentials. Do not paste credentials or API keys into the MCP
   client, a tool call, or the repository. The account must have permission to
   create query jobs and read the selected project's billing status.
3. Install `mcp-trendpulse[bigquery]` from a release containing the local MCP
   connector, or start it from the checkout with `uv run --extra bigquery --locked`.
   Add a separate MCP client configuration using this command:

```json
{
  "mcpServers": {
    "trendpulse-bigquery": {
      "command": "mcp-trendpulse-bigquery",
      "env": {
        "TRENDPULSE_BIGQUERY_PROJECT_ID": "YOUR_UNBILLED_PROJECT"
      }
    }
  }
}
```

If launching from the checkout, use `uv` as the command and `run`, `--extra`,
`bigquery`, `--locked`, `mcp-trendpulse-bigquery` as arguments; set the working
directory to the checkout. The client must launch the process in the same local
user profile containing ADC. This is not a remote endpoint or a shared API key.

Use `discover_bigquery_trends` with `country: "GB"`, `kind: "rising"`, and
`limit: 5` for an offline preview; only set `execute: true` when the user
explicitly wants a live lookup. A missing project or credentials refuses live
execution without paid fallback. The connector uses the same SQL, independent
billing check, dry-run, 100 MiB cap, three daily attempts and local cache as
`bigquery-discover`. It does not accept SQL, project IDs or credentials as tool
arguments and must never be exposed via HTTP. A consumer such as DigestSEO can
use the structured rank evidence from a user's local MCP session; a hosted
multi-tenant OAuth integration would require a separately reviewed design.

## Zero automatic paid usage

- The original SQL preview is completely offline. Normal TrendPulse flows do
  not load BigQuery credentials or install its optional SDK.
- Only an explicit BigQuery discovery execution flag (CLI or local connector) can create jobs, and only
  on a project verified as billing-free. A failed billing check refuses work.
- Even a no-billing sandbox can exhaust its free quota. Use explicit byte
  caps and local budgets; LIMIT alone does not restrict bytes scanned.
- If a sandbox's published allowance is exhausted, let the request fail.
  Do not attach billing, route through paid accounts, rotate projects to
  evade quotas, or retry unacknowledged jobs.
- Official BigQuery public-data access does **not** resolve issue #22's
  separate authorization review for a public hosted ChatGPT app; redistribution
  and public-service terms must still be reviewed before integration.

Official references:

- https://support.google.com/trends/answer/12764470
- https://codelabs.developers.google.com/ca-in-bigquery
- https://docs.cloud.google.com/bigquery/docs/sandbox
- https://docs.cloud.google.com/bigquery/docs/best-practices-costs
- https://docs.cloud.google.com/billing/docs/reference/rest/v1/projects/getBillingInfo
- https://docs.cloud.google.com/python/docs/reference/bigquery/latest/google.cloud.bigquery.job.QueryJobConfig
