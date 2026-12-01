"""V7.01: explicit point-in-time count-forecast targets and baseline previews.

Use retained local history, not retrospectively supplied observation dates, as
the availability boundary. No evaluation, model selection, calibrated
intervals, network, automatic collection or commercial outcome prediction.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Literal

from pydantic import Field, model_validator

from mcp_trendpulse.intelligence_lifecycle import (
    _expected_gap_dates, _metadata, _MIN_WINDOW, _month_end, _next_anchor, _period_shape, _series_key,
)
from mcp_trendpulse.intelligence_research import _checked_signal
from mcp_trendpulse.intelligence_signal import METRIC_DEFINITIONS, MetricType, MetricUnit
from mcp_trendpulse.intelligence_trend_history import (
    MAX_REPORT_BYTES, _json, _stamp, export_trend_history,
)
from mcp_trendpulse.news_intelligence_schema import FrozenModel, _digest

METHOD = "source_count_forecast_baseline_contract_v1"
MAX_HORIZONS = {"daily": 30, "weekly": 12, "monthly": 6}
SEASONAL_LAGS = {"daily": 7, "weekly": 52, "monthly": 12}
MAX_SKIPPED_PERIODS = 2
MAX_EXACT_COUNT = 2**53 - 1
_COUNT_UNITS = frozenset({"impressions", "pageviews", "stories", "issues", "downloads", "questions", "mentions"})
_SHAPES = {"daily": "daily", "weekly": "weekly_inclusive_span", "monthly": "monthly_inclusive_span"}


class ForecastTarget(FrozenModel):
    """Select exactly one original M13 series, metric, grain and horizon."""

    series_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,59}$")
    metric_type: MetricType
    metric_unit: MetricUnit
    granularity: Literal["daily", "weekly", "monthly"]
    horizon_periods: int = Field(ge=1, le=30)

    @model_validator(mode="after")
    def _consistent_target(self):
        if self.metric_unit != METRIC_DEFINITIONS[self.metric_type][0]:
            raise ValueError("Forecast metric unit mismatch")
        if self.horizon_periods > MAX_HORIZONS[self.granularity]:
            raise ValueError("Forecast horizon exceeds grain-specific bound")
        return self

    @classmethod
    def from_signal(cls, raw, *, horizon_periods):
        signal = _checked_signal(raw)
        return cls(
            series_id=_digest(_series_key(signal)), source_id=signal.source_id,
            metric_type=signal.metric_type, metric_unit=signal.metric_unit,
            granularity=signal.period.granularity, horizon_periods=horizon_periods,
        )


def _future_periods(last, grain, cutoff, horizon):
    """Use source date labels; target only whole periods starting after cutoff date."""
    anchor = _next_anchor(last, grain)
    skipped = 0
    while anchor <= cutoff:
        skipped += 1
        if skipped > MAX_SKIPPED_PERIODS:
            return [], skipped
        anchor = _next_anchor(anchor, grain)
    periods = []
    for h in range(1, horizon + 1):
        end = anchor if grain == "daily" else (
            anchor + timedelta(days=6) if grain == "weekly" else _month_end(anchor)
        )
        periods.append({
            "horizon_step": h, "lead_periods_from_last_observation": skipped + h,
            "period_start": anchor.isoformat(), "period_end": end.isoformat(),
        })
        if h < horizon:
            anchor = _next_anchor(anchor, grain)
    return periods, skipped


def _model(model_id, params, *, status="available", predictions=(), reason=None):
    return {
        "model_id": model_id, "model_version": 1, "parameters": params,
        "status": status, "reason": reason, "point_predictions": list(predictions),
        "prediction_intervals": None,
    }


def _baselines(values, periods, grain):
    """Fixed baselines; no optimization, in-sample winner selection or intervals."""
    def rows(fn):
        result = []
        for p in periods:
            prediction = fn(p["lead_periods_from_last_observation"])
            if prediction > MAX_EXACT_COUNT:
                return None
            result.append({
                **p, "value": round(float(max(0, prediction)), 4),
                "floored_at_zero": prediction < 0,
            })
        return result

    naive = _model("last_observation", {}, predictions=rows(lambda h: values[-1]))
    lag = SEASONAL_LAGS[grain]
    seasonal_params = {"seasonal_lag_periods": lag, "minimum_complete_cycles": 2}
    if len(values) < 2 * lag:
        seasonal = _model("seasonal_naive", seasonal_params, status="abstained",
                          reason="fewer_than_two_complete_reference_cycles")
    else:
        seasonal = _model("seasonal_naive", seasonal_params,
                          predictions=rows(lambda h: values[-lag + ((h - 1) % lag)]))
    slope = Fraction(values[-1] - values[0], len(values) - 1)
    drift_params = {
        "slope_numerator": slope.numerator, "slope_denominator": slope.denominator,
        "nonnegative_floor": 0, "training_period_count": len(values),
    }
    projected = rows(lambda h: values[-1] + h * slope)
    drift = (_model("linear_drift", drift_params, predictions=projected) if projected is not None else
             _model("linear_drift", drift_params, status="abstained", reason="forecast_exceeds_exact_count_bound"))
    return [naive, seasonal, drift]


def prepare_count_forecast(*, target, history_path, as_of):
    """Replay the bounded local export at a fixed cutoff; never write or fetch.

    Forecasts are reference baseline previews in the original metric unit.
    A historical replay is not evidence that a forecast was actually issued
    then. V7.02 will separately evaluate later compatible observed outcomes.
    """
    if not isinstance(target, ForecastTarget):
        raise ValueError("Expected explicit typed ForecastTarget")
    target = ForecastTarget.model_validate_json(target.model_dump_json())
    cutoff = _stamp(as_of)
    snapshot = export_trend_history(path=history_path, as_of=cutoff, source_id=target.source_id)
    selected = []
    for entry in snapshot["signals"]:
        signal = _checked_signal(entry["content"]["signal"])
        key = _series_key(signal)
        if _digest(key) != target.series_id:
            continue
        if (signal.source_id, signal.metric_type, signal.metric_unit, signal.period.granularity) != (
            target.source_id, target.metric_type, target.metric_unit, target.granularity,
        ):
            raise ValueError("Forecast target does not match exact series")
        if not entry["available_at"] == entry["ingested_at"] <= cutoff:
            raise ValueError("Forecast training record outside local availability cutoff")
        selected.append((entry, signal))
    source_records = [sig for _, sig in selected]
    meta = _metadata(_series_key(source_records[0]), source_records) if source_records else None
    report = {
        "schema_version": 1, "method": METHOD, "target": target.model_dump(mode="json"),
        "target_scope": meta, "training_cutoff": cutoff, "actual_issued_at": None,
        "prospective_issuance_verified": False, "history_snapshot_id": snapshot["snapshot_id"],
        "history_source_filter": target.source_id, "history_retention_limited": True,
        "source_history_receipt_ids": [x["record_id"] for x in snapshot["source_receipts"]],
        "training_records": [entry for entry, _ in selected],
        "training_periods": [], "target_periods": [], "baselines": [],
        "last_observed_period_end": None, "skipped_periods_before_first_target": None,
        "status": "abstained", "reason": None,
        "minimum_history_periods": 2 * _MIN_WINDOW[target.granularity],
        "maximum_skipped_periods": MAX_SKIPPED_PERIODS,
        "network_performed": False, "history_written": False, "paid_services_used": False,
        "provider_availability_verified": False, "provider_authentication_verified": False,
        "population_coverage_verified": False, "missing_values_imputed": False,
        "accuracy_evaluated": False, "prediction_intervals_calibrated": False, "best_model": None,
        "business_success_probability": None, "payment_verified": False,
        "limitations": [
            "First retained local ingestion is availability evidence, not provider availability or independently verified provenance.",
            "Only retained source records inside one exact scope are used; expiry can limit reproducibility.",
            "No incomplete, missing, conflicting, stale, open or ambiguous training periods are filled or selected by outcome.",
            "Target dates are source period labels after the cutoff UTC date, not verified provider time-zone boundaries.",
            "The horizon is the number of future full date-labeled periods; lead includes skipped periods.",
            "Seasonal naive uses a fixed lag (weekly 52 periods, not calendar-year alignment); two cycles are required, not proof of seasonality.",
            "Point predictions in original count units may be fractional; nonnegative drift is a baseline heuristic, not a measured count.",
            "No accuracy, interval coverage, causal, purchasing or predictive superiority claim is made by this contract.",
            "Google 0–100 query-normalized cohorts lack comparable future scales; ranks, buckets and generated hypotheses are excluded.",
        ],
    }

    def finish(reason=None):
        report["reason"] = reason
        if reason is None:
            report["status"] = "baseline_previews_available"
        _json(report, MAX_REPORT_BYTES)
        report["forecast_id"] = _digest(report)
        return report

    if target.metric_unit not in _COUNT_UNITS:
        return finish("unsupported_or_incomparable_forecast_metric")
    if not selected:
        return finish("no_retained_target_history")
    if any(s.provenance.method in ("operator_supplied", "derived") for s in source_records):
        return finish("unsupported_evidence_provenance")
    if len({s.raw_term for s in source_records}) != 1:
        return finish("ambiguous_original_term_scope")
    if any(s.coverage_status != "observed" or s.value is None for s in source_records):
        return finish("incomplete_or_missing_observations")
    if any(s.value > MAX_EXACT_COUNT for s in source_records):
        return finish("unsafe_count_precision")
    grain = target.granularity
    if any(_period_shape(s) != _SHAPES[grain] for s in source_records):
        return finish("ambiguous_or_mixed_period_shape")
    if any(s.period.end_date >= s.observed_at.date() for s in source_records):
        return finish("potentially_open_source_period")
    grouped = defaultdict(list)
    for entry, s in selected:
        grouped[(s.period.start_date, s.period.end_date)].append((entry, s))
    distinct = []
    for key, records in sorted(grouped.items()):
        if len({s.value for _, s in records}) != 1:
            return finish("conflicting_source_revisions")
        sig = records[0][1]
        distinct.append(sig)
        report["training_periods"].append({
            "period_start": key[0].isoformat(), "period_end": key[1].isoformat(), "value": int(sig.value),
            "record_ids": sorted(entry["record_id"] for entry, _ in records),
            "first_local_available_at": min(entry["available_at"] for entry, _ in records),
        })
    _, gaps, aligned = _expected_gap_dates(distinct, grain)
    if not aligned or gaps:
        return finish("noncontiguous_or_unaligned_history")
    if len(distinct) < report["minimum_history_periods"]:
        return finish("insufficient_complete_history")
    last = distinct[-1]
    report["last_observed_period_end"] = last.period.end_date.isoformat()
    try:
        periods, skipped = _future_periods(last.period.start_date, grain, datetime.fromisoformat(cutoff).date(),
                                           target.horizon_periods)
    except OverflowError:
        return finish("target_date_outside_supported_range")
    report["skipped_periods_before_first_target"] = skipped
    if not periods:
        return finish("stale_training_history")
    report["target_periods"] = periods
    report["baselines"] = _baselines([int(s.value) for s in distinct], periods, grain)
    return finish()
