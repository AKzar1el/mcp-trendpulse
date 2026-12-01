# V7.02 — Rolling-origin count forecast evaluation

Internal read-only API, using the existing V7.01 exact source-scoped target
and V6.04 local history. No new provider, dependency, MCP registration, CLI,
schedule or production change.

```python
from mcp_trendpulse.intelligence_trend_forecast_evaluation import evaluate_count_forecasts

result = evaluate_count_forecasts(
    target=target, history_path=absolute_local_history_path,
    calibration_origins=earlier_utc_origins,
    evaluation_origins=later_utc_origins,
    evaluation_as_of=explicit_later_cutoff,
)
```

Choose the dates before inspecting outcomes where possible. Origins must be
strictly increasing, on distinct UTC dates, calibration before evaluation,
all before the evaluation cutoff. At most 32 origins and 192 total requested
target periods. At least one evaluation origin; calibration may be empty.
Available forecast target windows must not overlap. Every origin reuses
V7.01 training eligibility, exact target periods, model versions and local
availability; the final export is checked against each earlier training
record set to detect inconsistent retained data. Historical replay is not
proof that a forecast was actually issued then. No independent holdout or
sampling claim follows from caller-selected dates.

## Point models and outcomes

Evaluate the three unchanged V7.01 reference models plus a fixed trailing
median candidate (7 daily, 4 weekly or 3 monthly observations, no tuning).
Each actual must match the exact source-series digest, original raw term
and complete target period, be captured after closure and locally ingested
after its forecast origin but by the scoring cutoff. All overlapping records
are considered; incompatible spans, conflicts, partial or unsafe records,
unclosed or unavailable outcomes abstain. No last-revision cherry-picking.
Measured zero is valid. Original retained record envelopes and IDs,
training and target periods, cutoff, model version, predictions, errors and
outcome references remain inspectable. No automatic storage writes.

## Evaluation and intervals

- MAE is the mean absolute forecast error in original source units.
- MASE divides each absolute error by that origin's training-only mean
  absolute one-period difference (nonseasonal lag 1 for every model).
  If scale is zero/absent, omit that scaled error and report the denominator;
  never add epsilon. Average the available scaled errors only.
- Group metrics by exact lead from last training observation, not just
  nominal horizon step. Pair each candidate against last-observation on
  the identical eligible targets, with both denominators. The trailing median
  candidate is also compared separately to seasonal naive and drift on
  matched outcomes. A relative MAE
  reduction is descriptive only, requires five matched targets and nonzero
  baseline MAE. No automatic winner or cross-lead/cross-series comparison.
- For each evaluation forecast, use only earlier calibration-partition
  errors for the same model and lead whose actuals were already locally
  available at that origin. Re-evaluate calibration actuals as of that
  origin; later revisions cannot retrospectively alter its interval.
  Calibration samples retain the originating prediction-set fingerprint,
  including the candidate model. At least eight eligible distinct target periods. Radius is the
  ceil(0.8 * (n+1))-th sorted absolute residual, lower bounded at zero;
  unsafe or unavailable intervals abstain. Nominal 80% is a design target,
  not a valid coverage guarantee under dependent time-series errors.
- Report actual empirical coverage, number scored/covered and mean width
  on the evaluation partition, separately for each model and exact lead.
  Report requested, forecasted and observed targets and every missing,
  failed or abstained outcome count; intervals may be absent.
- Existing history retention and byte/record caps remain. The local store
  is trusted, not tamper-proof; selected retained history, source identity,
  provenance and rights are not independently authenticated. An independent
  held-out benchmark and adequate empirical coverage are still required.

Methodology background: Hyndman and Athanasopoulos, *Forecasting: Principles
and Practice*, https://otexts.com/fpp3/accuracy.html and
https://otexts.com/fpp3/tscv.html . Ordinary conformal order-statistic coverage
requires assumptions not established for these dependent rolling residuals;
see https://rjournal.github.io/articles/RJ-2026-024/ for the time-series
qualification. These are descriptive residual intervals, not a claim of
valid conformal coverage or a calibrated predictive distribution.
