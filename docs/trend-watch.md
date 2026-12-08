# Trend Watch — local evidence evaluation (opt in)

This is an intentionally **manual, local-only** alert-rule feature. It never
contacts Google, checks a website, creates a scheduler, sends notifications, or
enables TrendPulse's still-gated public hosted service. Only explicit
`watch evaluate` commands can cause an alert decision.

## Add a rule

```bash
uv run mcp-trendpulse-cli watch create --keyword "AI research" --market US --growth-pct 30 --minimum-interest 20 --window 4 --cooldown-days 7
uv run mcp-trendpulse-cli watch list
```

The returned ID identifies a watch rule. Its keyword is stored in the
current user's local SQLite database (not uploaded to TrendPulse). Override
the default directory `~/.mcp-trendpulse/watches` with the absolute private
`TRENDPULSE_WATCH_DIR` environment variable.

## Provide your own normalized interest evidence

Prepare a UTF-8 JSON file from an **authorized and reviewed** data source,
such as a manually exported trend series. This example is fabricated and
intended only to show the expected shape:

If you already use the local TrendPulse CLI's Google Trends provider, you can
prepare Watch-compatible evidence with **one explicit** Trends query, without
manually transforming a Demand Brief. The file is created only if its
destination does not exist:

```bash
uv run mcp-trendpulse-cli brief-pack --keyword "AI research" --market US --format watch-json --watch-evidence-file ./trend-series.json
uv run mcp-trendpulse-cli watch evaluate --id YOUR_RULE_ID --evidence ./trend-series.json
```

This is an opt-in, user-started provider request; `watch evaluate` still works
offline and never fetches data. The export requires exactly one keyword and
market, accepts complete date-only observations with normalized 0-100 scores,
preserves partial-point markers, and refuses duplicate, future, malformed,
hourly or oversized evidence rather than silently changing its meaning.
The ordinary `brief-pack --format json` is a separate summary schema and
cannot be passed directly to `watch evaluate`. Existing output files are
never overwritten. A stale or irregular resulting series still cannot
trigger an alert; provider permissions, quota limits and source review remain
the operator's responsibility.

```json
{
  "keyword": "AI research",
  "market": "US",
  "points": [
    {"date": "2026-10-12", "value": 12},
    {"date": "2026-10-13", "value": 15},
    {"date": "2026-10-14", "value": 19},
    {"date": "2026-10-15", "value": 20},
    {"date": "2026-10-16", "value": 28},
    {"date": "2026-10-17", "value": 40},
    {"date": "2026-10-18", "value": 47},
    {"date": "2026-10-19", "value": 55}
  ]
}
```

The data must be one market and one term, chronologically sorted, with valid
ISO dates and normalized scores 0–100. Rows marked `isPartial: true` are
excluded. Scores must be JSON numbers, not quoted numeric strings or booleans,
including on partial rows. Watch CLI evidence must be a regular file, not a
pipe or device. Maximum size 256 KiB / 520 observations. Never treat interest
scores as absolute keyword volumes. Keep normalization and timeframe
consistent across both comparison windows.

An alert is suppressed with `irregular_data` when the compared observations
contain a large unexplained gap relative to their usual cadence, or with
`stale_data` when the latest complete observation is too old for its daily,
weekly or monthly sampling interval (minimum 14 days, maximum 62 days of
freshness allowance). These outcomes do not consume the watch's alert cooldown.
Refresh the evidence before treating historical growth as current interest.

```bash
uv run mcp-trendpulse-cli watch evaluate --id YOUR_RULE_ID --evidence ./trend-series.json
uv run mcp-trendpulse-cli watch remove --id YOUR_RULE_ID
```

To test a threshold without recording an alert, run the same evaluation with
`--dry-run`. The output adds `"dry_run": true`; `"triggered"` then means a
potential decision, not an issued alert. Preview never advances the saved
`last_alert_date` or consumes cooldown, and uses no provider requests.

```bash
uv run mcp-trendpulse-cli watch evaluate --id YOUR_RULE_ID --evidence ./trend-series.json --dry-run
```

This preview is a read-only snapshot of the saved rule, not an atomic
reservation; a concurrent real evaluation can change the subsequent decision.
Without the flag, recording and the original JSON output are unchanged.

To review several existing Watch rules at once without fetching data, supply
up to twelve saved series and use `watch preview-all`. The JSON default, CSV
and human-readable Markdown outputs include unmatched rules as missing
evidence, never zero demand. Save a review to a **new** file with `--output-file`:

```bash
uv run mcp-trendpulse-cli watch preview-all --evidence ./us-ai.json --evidence ./gb-cloud.json --format markdown --output-file ./watch-triage.md
```

The saved UTF-8 report contains the same content as stdout, with untrusted
Markdown and spreadsheet-formula text escaped in their respective formats.
An existing destination, invalid source, or missing destination directory
fails without overwriting a report. The preview never creates alerts, changes
cooldowns, compares separately normalized series as absolute demand, or
contacts any provider.

For a retrospective, non-recording **walk-forward simulation** across one
supplied series, run `watch backtest`. It evaluates each complete two-window
prefix in date order, simulates cooldown from the first candidate observation,
and reports a count of decisions by status plus the hypothetical alert dates.
The saved rule's real `last_alert_date` neither affects this scenario nor gets
updated. A series with fewer than two full windows reports zero evaluations.

```bash
uv run mcp-trendpulse-cli watch backtest --id YOUR_RULE_ID --evidence ./trend-series.json
```

To compare a different alert policy **without editing the saved rule**, add any
combination of `--growth-pct`, `--minimum-interest`, `--window`, and
`--cooldown-days`. All use the same bounds as `watch create`. For example:

```bash
uv run mcp-trendpulse-cli watch backtest --id YOUR_RULE_ID --evidence ./trend-series.json --growth-pct 45 --cooldown-days 14
```

With overrides, JSON includes a `scenario` object showing the effective values
and exactly which settings were supplied. With no overrides, the previous
backtest output is unchanged. Neither form modifies the saved thresholds or
alert history. Compare candidate reports yourself; this is not automatic
parameter tuning, optimization, or evidence of predictive accuracy.

For a side-by-side explanation of a proposed policy against the **saved rule**,
add `--compare-baseline` together with at least one override:

```bash
uv run mcp-trendpulse-cli watch backtest --id YOUR_RULE_ID --evidence ./trend-series.json --growth-pct 45 --cooldown-days 14 --compare-baseline
```

The opt-in `comparison` JSON includes saved and proposed threshold settings,
each policy's evaluated-window and status counts, hypothetical alert dates,
dates added or removed by the proposed policy, and the change in hypothetical
alert count. Missing `--growth-pct`/other override with this flag is rejected.
The unflagged backtest output is unchanged. Different comparison-window sizes
can create **different numbers of eligible historical evaluations**, so a
count difference is not a fair accuracy score, evidence of an earlier original
publication date, or a recommendation to adopt the proposed rule. Both
simulations are offline and leave the real rule and alert history untouched.

For a spreadsheet-friendly comparison, add `--format csv` to the same command,
or save it directly without PowerShell redirection:

```bash
uv run mcp-trendpulse-cli watch backtest --id YOUR_RULE_ID --evidence ./trend-series.json --growth-pct 45 --compare-baseline --format csv --output-file watch-backtest.csv
```

The CSV contains one `summary` row (even when no historical window is
eligible) and one `alert` row for each distinct hypothetical alert date, in
chronological order. `baseline_alert` and `scenario_alert` are 0/1; `change`
is `added`, `removed`, or `shared`. Without `--compare-baseline`, baseline
fields and change labels remain blank rather than implying that hypothetical
alerts are improvements. The summary records each policy's eligible window
count, alert count, net difference (only with comparison), `simulated: true`,
and the source limitation note. A different window size can change the number
of opportunities to alert. User-supplied keyword text is spreadsheet-formula
escaped. Saved files use BOM-free UTF-8, refuse overwrites, and are only
created after the bounded evidence is validated; neither source evidence nor
the saved watch rule is altered. JSON output remains the default, and CSV is
not a predictive score, an authenticated trend history, or a real alert log.

The JSON result is explicitly marked `simulated: true`. Historical observations
are evaluated as of each observation date, so old data may produce historical
*hypothetical* alerts even though live evaluation correctly returns
`stale_data`. This is **not** a reconstruction of which data was published on
each historical date: partial/revised points, missing observations, source
authenticity, and changing provider normalization cannot be established from
this one file. It never polls a provider, records an alert, or sends a message.

The evaluator compares average interest across the latest `window` complete
points with the preceding `window` points. It only triggers if the relative
growth and minimum current interest meet your thresholds. An entirely zero
baseline produces `zero_baseline`, **not** an infinite-growth alert. A positive
baseline so small that the percentage overflows produces `nonfinite_growth`,
with null growth and no alert or cooldown change. Repeating the same evidence
cannot trigger again; the configured cooldown also prevents rapid retriggers
on newer observations. SQLite transactions make alert
recording safe when multiple local agents evaluate the same rule concurrently.

The decision is labeled *user-supplied, not independently verified*. It may
be useful for a human decision, but **is not proof of market demand**.
Article/news corroboration and Google Search Console context can be assessed
separately by the operator; this feature does not fabricate those sources.

## Why automated checks are not enabled

Automatic polling would consume upstream provider quota and needs explicit
authorization plus a documented budget. Hosted public integration remains
blocked by repository issue #22 until compliant data access is established.
This foundation is usable manually without increasing upstream traffic.
