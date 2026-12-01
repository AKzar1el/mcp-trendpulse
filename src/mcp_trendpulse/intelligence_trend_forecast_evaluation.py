"""V7.02: bounded rolling-origin evaluation of source-count forecasts.

Earlier retained local data only; disjoint target periods, explicit calibration
and evaluation partitions, matched errors and descriptive residual intervals.
No claim of prospective issuance, exchangeability or predictive superiority.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from statistics import mean, median

from mcp_trendpulse.intelligence_lifecycle import _MIN_WINDOW, _series_key
from mcp_trendpulse.intelligence_research import _checked_signal
from mcp_trendpulse.intelligence_trend_forecast import (
    ForecastTarget, MAX_EXACT_COUNT, _model, prepare_count_forecast,
)
from mcp_trendpulse.intelligence_trend_history import (
    MAX_REPORT_BYTES, _json, _stamp, export_trend_history,
)
from mcp_trendpulse.news_intelligence_schema import _digest

METHOD = "rolling_origin_count_forecast_evaluation_v1"
MAX_ORIGINS = 32
MAX_TARGET_PERIODS = 192
MIN_CALIBRATION_TARGETS = 8
MIN_COMPARISON_TARGETS = 5
NOMINAL_INTERVAL_COVERAGE = 0.8
_MODELS = ("last_observation", "seasonal_naive", "linear_drift", "recent_window_median")


def _origins(calibration, evaluation, cutoff, horizon):
    if (not isinstance(calibration, (list, tuple)) or not isinstance(evaluation, (list, tuple))
            or not evaluation or len(calibration) + len(evaluation) > MAX_ORIGINS
            or (len(calibration) + len(evaluation)) * horizon > MAX_TARGET_PERIODS):
        raise ValueError("Invalid bounded calibration/evaluation origin plan")
    a, b = [_stamp(x) for x in calibration], [_stamp(x) for x in evaluation]
    all_origins = a + b
    if (all_origins != sorted(set(all_origins)) or len({x[:10] for x in all_origins}) != len(all_origins)
            or all_origins[-1] >= cutoff):
        raise ValueError("Origins must be distinct increasing UTC dates before evaluation cutoff")
    return [("calibration", x) for x in a] + [("evaluation", x) for x in b]


def _periods_key(period):
    return period["period_start"], period["period_end"]


def _actual(records, period, *, origin, cutoff, term):
    """No latest-revision selection, imputation or retrospective date substitution."""
    start, end = _periods_key(period)
    if start <= origin[:10]:
        raise ValueError("Outcome target is not strictly future to origin")
    matching = [(entry, s) for entry, s in records
                if entry["available_at"] <= cutoff
                and s.period.start_date.isoformat() <= end and s.period.end_date.isoformat() >= start]
    result = {
        "status": "unavailable", "reason": None, "value": None,
        "record_ids": sorted(entry["record_id"] for entry, _ in matching),
        "first_local_available_at": min((entry["available_at"] for entry, _ in matching), default=None),
        "latest_local_available_at": max((entry["available_at"] for entry, _ in matching), default=None),
        "provider_availability_verified": False,
    }
    if end >= cutoff[:10]:
        result["reason"] = "target_period_not_closed"
    elif not matching:
        result["reason"] = "no_retained_outcome"
    elif any(entry["available_at"] <= origin or s.period.end_date >= s.observed_at.date()
             for entry, s in matching):
        result["reason"] = "outcome_not_valid_later_closed_observation"
    elif any(s.raw_term != term or (s.period.start_date.isoformat(), s.period.end_date.isoformat()) != (start, end)
             for _, s in matching):
        result["reason"] = "incompatible_outcome_scope_or_period"
    elif any(s.coverage_status != "observed" or s.value is None or s.value > MAX_EXACT_COUNT
             for _, s in matching):
        result["reason"] = "incomplete_or_unsafe_outcome"
    elif len({s.value for _, s in matching}) != 1:
        result["reason"] = "conflicting_outcome_revisions"
    else:
        result.update(status="observed", value=int(matching[0][1].value))
    return result


def _candidate(forecast, grain):
    """A fixed robust location model, not an outcome-tuned candidate."""
    window = _MIN_WINDOW[grain]
    values = [p["value"] for p in forecast["training_periods"]][-window:]
    center = float(median(values))
    return _model("recent_window_median", {"training_window_periods": window},
                  predictions=[{**p, "value": center, "floored_at_zero": False}
                               for p in forecast["target_periods"]])


def _scale(forecast):
    values = [p["value"] for p in forecast["training_periods"]]
    return mean(abs(b-a) for a, b in zip(values, values[1:])) if len(values) >= 2 else None


def _interval(calibration, records, *, model_id, lead, prediction, origin):
    """Use only the calibration partition and outcomes locally available at origin."""
    samples = []
    for fold in calibration:
        if fold["status"] != "baseline_previews_available":
            continue
        model = next(m for m in fold["models"] if m["model_id"] == model_id)
        for point in model["point_predictions"]:
            if point["lead_periods_from_last_observation"] != lead:
                continue
            actual = _actual(records, point, origin=fold["origin"], cutoff=origin, term=fold["raw_term"])
            if actual["status"] != "observed":
                continue
            samples.append({
                "forecast_id": fold["forecast_id"], "prediction_set_id": fold["prediction_set_id"],
                "origin": fold["origin"],
                "period_start": point["period_start"], "period_end": point["period_end"],
                "absolute_error": abs(actual["value"] - point["value"]),
                "outcome_record_ids": actual["record_ids"],
                "outcome_latest_local_available_at": actual["latest_local_available_at"],
            })
    n = len(samples)
    result = {
        "status": "abstained", "reason": None, "nominal_coverage": NOMINAL_INTERVAL_COVERAGE,
        "calibration_count": n, "calibration_samples": samples, "residual_rank": None,
        "lower": None, "upper": None, "coverage_guaranteed": False,
        "method": "earlier_partition_absolute_residual_order_statistic",
    }
    if n < MIN_CALIBRATION_TARGETS:
        result["reason"] = "insufficient_earlier_compatible_calibration_outcomes"
        return result
    # ceil(4*(n+1)/5), using integer arithmetic, with no interpolation.
    rank = (4 * (n + 1) + 4) // 5
    result["residual_rank"] = rank
    if rank > n:
        result["reason"] = "insufficient_finite_residual_quantile"
        return result
    radius = sorted(s["absolute_error"] for s in samples)[rank - 1]
    if prediction + radius > MAX_EXACT_COUNT:
        result["reason"] = "interval_exceeds_safe_count_bound"
        return result
    result.update(status="available", lower=max(0.0, prediction-radius), upper=prediction+radius)
    return result


def _fold_metrics(points):
    errors = [p["absolute_error"] for p in points]
    scaled = [p["scaled_absolute_error"] for p in points if p["scaled_absolute_error"] is not None]
    covered = [p for p in points if p["interval_covered"] is not None]
    return {
        "scored_targets": len(errors), "mae": mean(errors) if errors else None,
        "mase_nonseasonal_lag1": mean(scaled) if scaled else None, "mase_denominator_count": len(scaled),
        "mase_zero_or_unavailable_scale_count": len(errors)-len(scaled),
        "interval_scored_targets": len(covered),
        "interval_covered_targets": sum(p["interval_covered"] for p in covered),
        "empirical_interval_coverage": sum(p["interval_covered"] for p in covered)/len(covered) if covered else None,
        "mean_interval_width": mean(p["interval"]["upper"]-p["interval"]["lower"] for p in covered)
        if covered else None,
    }


def _matched_comparison(outcomes, model, reference):
    pairs = []
    for o in outcomes:
        scored = {p["model_id"]: p for p in o["predictions"] if p["absolute_error"] is not None}
        if model in scored and reference in scored:
            pairs.append((scored[model], scored[reference]))
    candidate = _fold_metrics([p[0] for p in pairs])
    baseline = _fold_metrics([p[1] for p in pairs])
    base_mae, candidate_mae = baseline["mae"], candidate["mae"]
    return {
        "reference_model_id": reference, "matched_targets": len(pairs),
        "candidate": candidate, "baseline": baseline,
        "relative_mae_reduction_pct": (100*(1-candidate_mae/base_mae)
                                       if len(pairs) >= MIN_COMPARISON_TARGETS and base_mae else None),
        "minimum_descriptive_comparison_targets": MIN_COMPARISON_TARGETS,
        "sufficient_descriptive_sample": len(pairs) >= MIN_COMPARISON_TARGETS,
        "predictive_superiority_verified": False,
    }


def _summaries(folds):
    """Matched comparisons by exact lead; no pooled horizon or model winner."""
    groups = defaultdict(list)
    for fold in folds:
        if fold["partition"] != "evaluation":
            continue
        for outcome in fold["outcomes"]:
            groups[outcome["lead_periods_from_last_observation"]].append(outcome)
    result = []
    for lead in sorted(groups):
        outcomes = groups[lead]
        by_model = defaultdict(list)
        for outcome in outcomes:
            for p in outcome["predictions"]:
                if p["absolute_error"] is not None:
                    by_model[p["model_id"]].append(p)
        metrics = []
        for model in _MODELS:
            points = by_model[model]
            row = {
                "model_id": model, "model_version": 1,
                "forecasted_targets": sum(any(p["model_id"] == model for p in o["predictions"]) for o in outcomes),
                **_fold_metrics(points),
            }
            if model != "last_observation":
                row["matched_last_observation_comparison"] = _matched_comparison(outcomes, model, "last_observation")
            if model == "recent_window_median":
                row["matched_other_baseline_comparisons"] = [
                    _matched_comparison(outcomes, model, reference)
                    for reference in ("seasonal_naive", "linear_drift")
                ]
            metrics.append(row)
        result.append({
            "lead_periods_from_last_observation": lead, "target_periods": len(outcomes),
            "observed_outcomes": sum(o["actual"]["status"] == "observed" for o in outcomes),
            "models": metrics,
        })
    return result


def evaluate_count_forecasts(*, target, history_path, calibration_origins=(), evaluation_origins,
                             evaluation_as_of):
    """Replay fixed models at chronological origins, then score later observations.

    Dates/partitions are caller-selected; no verified independent holdout or
    prospective forecast archive. All operations are read-only and bounded.
    """
    if not isinstance(target, ForecastTarget):
        raise ValueError("Expected explicit typed ForecastTarget")
    target = ForecastTarget.model_validate_json(target.model_dump_json())
    cutoff = _stamp(evaluation_as_of)
    origins = _origins(calibration_origins, evaluation_origins, cutoff, target.horizon_periods)
    snapshot = export_trend_history(path=history_path, as_of=cutoff, source_id=target.source_id)
    records = []
    for entry in snapshot["signals"]:
        s = _checked_signal(entry["content"]["signal"])
        if _digest(_series_key(s)) == target.series_id:
            if (s.source_id, s.metric_type, s.metric_unit, s.period.granularity) != (
                    target.source_id, target.metric_type, target.metric_unit, target.granularity):
                raise ValueError("Evaluation target does not match exact series")
            records.append((entry, s))

    folds, calibration = [], []
    previous_end = None
    for partition, origin in origins:
        forecast = prepare_count_forecast(target=target, history_path=history_path, as_of=origin)
        expected = [entry for entry, _ in records if entry["available_at"] <= origin]
        if forecast["training_records"] != expected:
            raise ValueError("Retained history changed during evaluation; use a stable local history")
        available = forecast["status"] == "baseline_previews_available"
        fold = {
            "partition": partition, "origin": origin, "forecast_id": forecast["forecast_id"],
            "history_snapshot_id": forecast["history_snapshot_id"], "status": forecast["status"],
            "reason": forecast["reason"], "training_record_ids": [e["record_id"] for e in expected],
            "training_period_count": len(forecast["training_periods"]),
            "training_naive_lag1_mae": _scale(forecast) if available else None,
            "raw_term": forecast["target_scope"]["original_terms"][0] if available else None,
            "target_periods": forecast["target_periods"], "models": [], "outcomes": [], "prediction_set_id": None,
        }
        if available:
            periods = forecast["target_periods"]
            if previous_end is not None and periods[0]["period_start"] <= previous_end:
                raise ValueError("Forecast target periods overlap; choose non-overlapping origins")
            previous_end = periods[-1]["period_end"]
            fold["models"] = forecast["baselines"] + [_candidate(forecast, target.granularity)]
            fold["prediction_set_id"] = _digest([fold["forecast_id"], fold["models"]])
            for p in periods:
                actual = _actual(records, p, origin=origin, cutoff=cutoff, term=fold["raw_term"])
                row = {**p, "actual": actual, "predictions": []}
                for model in fold["models"]:
                    point = next((x for x in model["point_predictions"]
                                  if _periods_key(x) == _periods_key(p)), None)
                    if point is None:
                        continue
                    interval = (_interval(calibration, records, model_id=model["model_id"],
                                          lead=p["lead_periods_from_last_observation"],
                                          prediction=point["value"], origin=origin)
                                if partition == "evaluation" else None)
                    error = abs(actual["value"]-point["value"]) if actual["status"] == "observed" else None
                    scale = fold["training_naive_lag1_mae"]
                    covered = (interval["lower"] <= actual["value"] <= interval["upper"]
                               if error is not None and interval is not None and interval["status"] == "available"
                               else None)
                    row["predictions"].append({
                        "model_id": model["model_id"], "model_version": model["model_version"],
                        "value": point["value"], "absolute_error": error,
                        "scaled_absolute_error": error/scale if error is not None and scale else None,
                        "interval": interval, "interval_covered": covered,
                    })
                fold["outcomes"].append(row)
        folds.append(fold)
        if partition == "calibration":
            calibration.append(fold)

    evaluation = [f for f in folds if f["partition"] == "evaluation"]
    outcome_counts = Counter(
        o["actual"]["status"] if o["actual"]["status"] == "observed" else o["actual"]["reason"]
        for f in evaluation for o in f["outcomes"]
    )
    requested = len(evaluation) * target.horizon_periods
    forecasted = sum(len(f["outcomes"]) for f in evaluation)
    outcome_counts["forecast_abstained"] = requested-forecasted
    result = {
        "schema_version": 1, "method": METHOD, "target": target.model_dump(mode="json"),
        "evaluation_as_of": cutoff, "history_snapshot_id": snapshot["snapshot_id"],
        "retained_target_records": [e for e, _ in records],
        "source_history_receipt_ids": [e["record_id"] for e in snapshot["source_receipts"]],
        "origin_plan": [{"partition": p, "origin": o} for p, o in origins],
        "folds": folds, "evaluation_target_counts": {
            "requested": requested, "forecasted": forecasted, "observed": outcome_counts["observed"],
            "by_status": dict(sorted(outcome_counts.items())),
        },
        "metrics_by_lead": _summaries(folds),
        "status": "descriptive_evaluation" if outcome_counts["observed"] else "insufficient_eligible_outcomes",
        "nominal_interval_coverage": NOMINAL_INTERVAL_COVERAGE,
        "minimum_calibration_targets": MIN_CALIBRATION_TARGETS,
        "model_selection_performed": False, "best_model": None,
        "predictive_superiority_verified": False, "independent_holdout_verified": False,
        "prospective_issuance_verified": False, "prediction_interval_coverage_guaranteed": False,
        "missing_values_imputed": False, "network_performed": False, "history_written": False,
        "paid_services_used": False, "business_success_probability": None,
        "limitations": [
            "Caller-selected origin partitions and retained observations are not independently audited or prospectively issued.",
            "Target periods cannot overlap across origins; same-source rolling training windows and errors may still be dependent.",
            "Only local first-ingestion availability is enforced; provider identity, availability, rights and coverage are not independently verified.",
            "Later conflicting/partial/unsafe/missing outcomes are excluded and counted, never filled or selected by accuracy.",
            "MAE uses original units; MASE uses each origin's training-only mean absolute one-period difference, undefined when that scale is zero.",
            "Pairwise comparisons use identical observed targets at each exact lead; different lead/coverage denominators must not be pooled.",
            "Intervals use only earlier calibration-partition residuals whose outcomes were available at the evaluation origin, by exact model and lead.",
            "Nominal 80 percent residual intervals are descriptive; serial dependence and drift invalidate an assumed exchangeability guarantee.",
            "Empirical coverage and width are reported only on scored evaluation intervals, not a population or future coverage guarantee.",
            "No optimization, independent benchmark, statistically established improvement, purchasing or commercial prediction is claimed.",
        ],
    }
    _json(result, MAX_REPORT_BYTES)
    result["evaluation_id"] = _digest(result)
    return result
