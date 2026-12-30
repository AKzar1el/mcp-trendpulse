# V7.01 — Point-in-time forecast targets and baseline contract

The internal API defines one explicit source-scoped count target and fixed
reference baselines. It does not evaluate model accuracy, claim predictive
improvement, produce calibrated intervals or forecast commercial outcomes.

```python
from mcp_trendpulse.intelligence_trend_forecast import ForecastTarget, prepare_count_forecast

# original_m00_signal is one original typed observation, not a derived score.
target = ForecastTarget.from_signal(original_m00_signal, horizon_periods=7)
report = prepare_count_forecast(
    target=target, history_path=absolute_local_history_path,
    as_of="2026-12-01T00:00:00Z",
)
```

The target contains the exact M13 series digest (source URL, metric, unit,
lexical term, country/language, sampling scope, provenance and grain), source
ID, metric/unit, daily/weekly/monthly grain and explicit horizon. Only original
count metrics are eligible. 0–100 normalized Google series are excluded even
with one historical cohort: comparable future normalization is not established.
Ranks, traffic buckets, generated hypotheses, operator/derived evidence and
ambiguous original term spellings are not forecast. Unknown geography is
unknown, not worldwide. No cross-series aggregation or selection.

The read-only V6.04 export filters by exact source ID; its retained-source
record/byte limits remain in force. Training uses only exact target records
whose first local ingestion was at or before the training cutoff, including
original capture, rights and revision records. Later imports cannot appear in
earlier replays. No provider availability, identity or population coverage
is independently established. A saved retrospective baseline does not
prove historical issuance; actual issuance timestamp remains null.
No automatic collection, retention writes, credentials or new dependencies.

## Fixed eligibility and date policy

- All supplied target periods must be complete, observed, nonconflicting,
  consecutive, safe-count precision and closed before their capture UTC date.
  Equal-value repeats retain all record IDs without inflating period count.
- Daily minimum 14 periods, weekly 8, monthly 6, reusing M13 minima. Weekly
  requires inclusive seven-day spans on one grid; monthly inclusive calendar
  spans. Point labels for whole weeks/months are insufficient.
- Horizons: 1–30 daily, 1–12 weekly, 1–6 monthly full periods. First target
  starts strictly after the cutoff UTC date. At most two intervening date
  periods can be skipped from the last observed anchor; otherwise abstain.
  Lead includes skipped periods. These conservative fixed bounds are policy,
  not measured SLOs; provider time-zone boundaries remain unverified.

## Reference models, version 1

| Model | Definition |
| --- | --- |
| Last observation | Repeat the final observed count for every future lead. |
| Seasonal naive | Repeat the final 7 daily, 52 weekly or 12 monthly periods, indexed by lead from last observation. Require two complete cycles. A 52-week lag is not exact calendar-year alignment. |
| Linear drift | Last value + lead × (last minus first) / (number of periods minus one); floor negatives at zero, abstain if projected beyond safe count bound. |

The JSON includes explicit target dates, lead, original units, model
parameters, version, training record and period identities, local available-at,
snapshot fingerprint and forecast fingerprint. Seasonal naive may abstain
independently when history is insufficient. Fractional point forecasts are
not observed counts. No model selected; all interval fields null. The fixed
methods are standard naive/seasonal-naive/drift reference methods, not a
claim of superiority. See https://otexts.com/fpp3/simple-methods.html for
methodological background. V7.02 must evaluate actual later eligible outcomes
against the same targets, retain errors and missingness, compare on matched
folds and predeclare coverage/interval policy before any accuracy claim.
No new CLI or MCP tool, scheduling, production or release change.
