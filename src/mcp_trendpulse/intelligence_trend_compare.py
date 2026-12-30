"""V6.02: descriptive robust comparisons over exact M00 source cohorts.

Reuse M13 eligibility and time grids. Never mix normalized capture batches,
infer missing values, compare cross-market magnitudes, or forecast. Thresholds
are declared heuristics, not fitted tests or calibrated probabilities.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime
from statistics import mean, median
from urllib.parse import unquote

from mcp_trendpulse.intelligence_lifecycle import (
    MAX_NORMALIZED_BATCH_VIEWS, MAX_SERIES, _analyze, _series_key, _weekly_repetition,
)
from mcp_trendpulse.intelligence_research import MAX_INPUT_BYTES, MAX_INPUT_SIGNALS, _SECRET, _checked_signal
from mcp_trendpulse.news_intelligence_schema import _digest, _utc

MAX_CHANGE_CANDIDATES = 12
_LOW_BASE = 5.0
_MIN_SHIFT = 0.25
_PERSISTENCE = 0.75
_MAD_SCALE = 1.4826
_METHOD = "source_scoped_robust_comparison_v1"


def _r(value):
    return round(float(value), 4)


def _mad(values, center):
    return median(abs(x - center) for x in values)


def _pct(before, after):
    return _r(100 * (after / before - 1)) if before >= _LOW_BASE else None


def _span(rows):
    return {
        "first_period_start": rows[0].period.start_date.isoformat(),
        "last_period_end": rows[-1].period.end_date.isoformat(),
        "period_count": len(rows),
    }


def _shift(before, after):
    base, current = median(before), median(after)
    mad = _mad(before, base)
    delta = current - base
    threshold = max(1.0, _MIN_SHIFT * base, 3 * _MAD_SCALE * mad)
    up = sum(x >= base + threshold for x in after)
    down = sum(x <= base - threshold for x in after)
    need = math.ceil(_PERSISTENCE * len(after))
    direction = (
        "up" if delta >= threshold and up >= need else
        "down" if delta <= -threshold and down >= need else None
    ) if base >= _LOW_BASE else None
    return {
        "baseline_median": _r(base), "recent_median": _r(current),
        "baseline_mad": _r(mad), "baseline_mean": _r(mean(before)),
        "recent_mean": _r(mean(after)), "median_delta_original_unit": _r(delta),
        "median_change_pct": _pct(base, current), "low_baseline": base < _LOW_BASE,
        "shift_threshold_original_unit": _r(threshold),
        "recent_periods_above_threshold": up, "recent_periods_below_threshold": down,
        "recent_periods_required_for_persistence": need,
        "persistent_direction_candidate": direction,
        "status": "low_base_percentage_suppressed" if base < _LOW_BASE else
                  "persistent_shift_candidate" if direction else "no_persistent_shift_detected",
    }


def _outliers(rows, values, w):
    if len(rows) < 3 * w:
        return {"status": "insufficient_history", "required_periods": 3 * w, "candidates": []}
    baseline_rows = rows[-3*w:-w]
    baseline = values[-3*w:-w]
    center = median(baseline)
    mad = _mad(baseline, center)
    result = {
        "status": "low_base_abstention" if center < _LOW_BASE else
                  "zero_mad_no_standardized_score" if mad == 0 else "evaluated",
        "baseline_window": _span(baseline_rows),
        "baseline_median": _r(center), "baseline_mad": _r(mad), "candidates": [],
    }
    if center < _LOW_BASE:
        return result
    for row, value in zip(rows[-w:], values[-w:]):
        z = (value - center) / (_MAD_SCALE * mad) if mad else None
        # Flat reference: report an absolute deviation, NOT a standardized
        # outlier. Persistent shifts may also generate deviation candidates.
        if (z is not None and abs(z) >= 3.5) or (
            z is None and abs(value - center) >= max(1.0, _MIN_SHIFT * center)
        ):
            result["candidates"].append({
                "period_start": row.period.start_date.isoformat(),
                "value_original_unit": _r(value), "delta_original_unit": _r(value - center),
                "robust_standardized_deviation": _r(z) if z is not None else None,
                "kind": "mad_deviation_candidate" if z is not None else "constant_baseline_deviation",
            })
    return result


def _changes(rows, values, w):
    found = []
    previous_direction = None
    first_up = None
    for i in range(w, len(values) - w + 1):
        comparison = _shift(values[i-w:i], values[i:i+w])
        direction = comparison["persistent_direction_candidate"]
        # One candidate per contiguous run of qualifying boundaries. A
        # retrospective boundary is not the exact physical onset or a signal
        # known at that date; its following window was required.
        if direction and direction != previous_direction:
            candidate = {
                "boundary_candidate_period": rows[i].period.start_date.isoformat(),
                "following_window_last_period_end": rows[i+w-1].period.end_date.isoformat(),
                "direction": direction,
                "baseline_window": _span(rows[i-w:i]),
                "following_window": _span(rows[i:i+w]),
                "comparison": comparison,
            }
            found.append(candidate)
            if direction == "up" and first_up is None:
                first_up = candidate
        previous_direction = direction
    return {
        "candidate_count": len(found),
        "candidates": found[:MAX_CHANGE_CANDIDATES],
        "candidates_omitted": max(0, len(found) - MAX_CHANGE_CANDIDATES),
        "first_upshift_boundary_candidate": first_up["boundary_candidate_period"] if first_up else None,
        "first_upshift_following_window_end": first_up["following_window_last_period_end"] if first_up else None,
        "method": "adjacent_rolling_windows_median_mad_persistence_retrospective",
        "exact_change_point_verified": False,
    }


def _acceleration(values, w, comparison):
    if len(values) < 3 * w:
        return {"status": "insufficient_history", "required_periods": 3 * w}
    older, before, recent = (median(values[-3*w:-2*w]), median(values[-2*w:-w]), median(values[-w:]))
    first, second = _pct(older, before), _pct(before, recent)
    if first is None or second is None:
        return {"status": "low_base_percentage_suppressed", "older_median": _r(older),
                "prior_change_pct": first, "recent_change_pct": second,
                "acceleration_percentage_points": None, "positive_acceleration_candidate": False}
    return {
        "status": "evaluated", "older_median": _r(older),
        "prior_change_pct": first, "recent_change_pct": second,
        "acceleration_percentage_points": _r(second - first),
        "positive_acceleration_candidate": first >= 10 and second >= 25 and second - first >= 20
            and comparison["persistent_direction_candidate"] == "up",
    }


def _corr(a, b):
    am, bm = mean(a), mean(b)
    denom = math.sqrt(sum((x-am)**2 for x in a) * sum((x-bm)**2 for x in b))
    return sum((x-am)*(y-bm) for x, y in zip(a, b)) / denom if denom else 0.0


def _seasonality(values, grain):
    if grain == "daily":
        # Reuse M13's four-cycle weekly shape heuristic; explicitly screen
        # small bases before the normalization used by that helper.
        if len(values) >= 28 and any(mean(values[i:i+7]) < _LOW_BASE for i in range(len(values)-28, len(values), 7)):
            return {"detected": False, "reason": "low_cycle_mean", "period_days": 7}
        return _weekly_repetition(values)
    if grain != "monthly":
        return {"detected": False, "reason": "weekly_annual_cycle_not_assessed"}
    if len(values) < 36:
        return {"detected": False, "reason": "fewer_than_three_full_12month_cycles", "period_months": 12}
    last = values[-36:]
    cycles = [last[i:i+12] for i in range(0, 36, 12)]
    averages = [mean(c) for c in cycles]
    if min(averages) < _LOW_BASE:
        return {"detected": False, "reason": "low_cycle_mean", "period_months": 12}
    if max(averages) / min(averages) > 1.25:
        return {"detected": False, "reason": "cycle_level_drift_exceeds_25pct", "period_months": 12}
    profiles = [[x/avg for x in c] for c, avg in zip(cycles, averages)]
    profile = [mean(p[j] for p in profiles) for j in range(12)]
    amplitude = max(profile) - min(profile)
    # Each cycle is compared with the profile formed WITHOUT that cycle.
    correlations = [_corr(p, [mean(profiles[k][j] for k in range(3) if k != i)
                             for j in range(12)]) for i, p in enumerate(profiles)]
    return {
        "detected": amplitude >= .65 and min(correlations) >= .85,
        "reason": "three_cycle_recurrence_heuristic",
        "period_months": 12, "complete_cycles": 3,
        "minimum_leave_one_cycle_out_correlation": _r(min(correlations)),
        "normalized_profile_peak_to_trough": _r(amplitude),
        "annual_seasonality_verified": False,
    }


def _view(key, signals, batch):
    legacy = _analyze(key, signals)
    view = {
        "normalization_batch_proxy": batch,
        "legacy_status": legacy["status"], "legacy_lifecycle": legacy["lifecycle"],
        "status": "abstained", "reason": legacy["reason"], "analysis": None,
        "input_records": len(signals), "signal_ids": sorted({_digest(s.model_dump(mode="json")) for s in signals}),
        "observed_at_values": sorted({s.observed_at.isoformat() for s in signals}),
        "repeated_period_records": len(signals) - len({(s.period.start_date, s.period.end_date) for s in signals}),
        "repeated_samples_independent": False,
    }
    # The existing M13 gate already rejects partial data, incompatible period
    # shapes, conflicts, unsafe numeric counts and gaps. Its heuristic may
    # abstain on irregular values even when the comparison windows are valid.
    if legacy["compared_window_dates"] is None:
        return view, None
    if any(s.period.end_date >= s.observed_at.date() for s in signals):
        view["reason"] = "Source period may still be open on its observation UTC date."
        return view, None
    by_period = {}
    for sig in sorted(signals, key=lambda x: (x.observed_at, _digest(x.model_dump(mode="json")))):
        by_period.setdefault((sig.period.start_date, sig.period.end_date), sig)
    rows = [by_period[k] for k in sorted(by_period)]
    values = [float(s.value) for s in rows]
    w = legacy["min_points_per_window"]
    comparison = _shift(values[-2*w:-w], values[-w:])
    seasonality = _seasonality(values, key[10])
    change = _changes(rows, values, w)
    view.update(status="evaluated", reason=None, analysis={
        "minimum_history_periods": 2*w, "observed_distinct_periods": len(rows),
        "baseline_window": _span(rows[-2*w:-w]), "recent_window": _span(rows[-w:]),
        "comparison": comparison, "acceleration": _acceleration(values, w, comparison),
        "outlier_candidates": _outliers(rows, values, w), "change_candidates": change,
        "seasonal_recurrence": seasonality, "seasonally_adjusted": False,
        "period_grid": [[r.period.start_date.isoformat(), r.period.end_date.isoformat()] for r in rows],
        "period_coverage": "complete_inside_supplied_grid_only",
        "provider_boundary_coverage_verified": False,
    })
    # Country matching compares timing only; no levels, volumes, or combined
    # normalization. Suppress seasonal-recurrence cohorts from onset ordering.
    geography = None
    if key[3] and not seasonality["detected"]:
        captures_by_period = defaultdict(set)
        for sig in signals:
            captures_by_period[(sig.period.start_date, sig.period.end_date)].add(sig.observed_at.isoformat())
        geography = {
            "match": (*key[:3], *key[4:], batch,
                      tuple(tuple(p) for p in view["analysis"]["period_grid"]),
                      tuple(tuple(sorted(captures_by_period[p])) for p in sorted(captures_by_period))),
            "country": key[3], "series_id": _digest(key), "normalization_batch_proxy": batch,
            "first_upshift_boundary_candidate": change["first_upshift_boundary_candidate"],
            "first_upshift_following_window_end": change["first_upshift_following_window_end"],
            "seasonality_excluded_as_explanation": False,
        }
    return view, geography


def _geography(candidates):
    groups = defaultdict(list)
    for row in candidates:
        groups[row["match"]].append(row)
    result = []
    for key, rows in sorted(groups.items(), key=lambda item: repr(item[0])):
        countries = {r["country"] for r in rows}
        if len(countries) < 2 or not any(r["first_upshift_boundary_candidate"] for r in rows):
            continue
        result.append({
            "matched_scope_id": _digest(key),
            "source_id": key[0], "source_url": key[1], "normalized_term": key[2],
            "language": key[3] or None, "metric_type": key[4], "metric_unit": key[5],
            "market_timing": [{k: v for k, v in r.items() if k != "match"}
                              for r in sorted(rows, key=lambda r: r["country"])],
            "temporal_scope": {"first_period_start": key[-2][0][0], "last_period_end": key[-2][-1][1]},
            "cross_market_magnitudes_compared": False,
            "geographical_diffusion_verified": False,
            "interpretation": "Matched source/cohort/date-grid onset candidates only; ordering cannot establish diffusion or causality.",
        })
    return result


def analyze_advanced_trends(payload, *, as_of):
    """Bounded offline source-by-source descriptive analysis."""
    cutoff = datetime.fromisoformat(_utc(as_of))
    if not isinstance(payload, list) or not 1 <= len(payload) <= MAX_INPUT_SIGNALS:
        raise ValueError("Expected bounded M00 source observations")
    try:
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Invalid source observation input") from None
    if len(raw.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("Source observation byte budget exceeded")
    if _SECRET.search(raw) or _SECRET.search(unquote(raw)):
        raise ValueError("Recognizable sensitive source observation")
    groups = defaultdict(list)
    for row in payload:
        signal = _checked_signal(row)
        if signal.observed_at > cutoff:
            raise ValueError("Source observation after cutoff")
        groups[_series_key(signal)].append(signal)
    if len(groups) > MAX_SERIES:
        raise ValueError("Source series budget exceeded")
    outputs, geography = [], []
    for key, records in sorted(groups.items()):
        batches = defaultdict(list)
        for sig in records:
            batches[sig.observed_at.isoformat() if key[6] == "relative_index_0_100" else None].append(sig)
        views = []
        ordered = sorted(batches, key=lambda x: x or "")
        for batch in ordered[-MAX_NORMALIZED_BATCH_VIEWS:]:
            view, geo = _view(key, batches[batch], batch)
            views.append(view)
            if geo:
                geography.append(geo)
        outputs.append({
            "series_id": _digest(key), "source_id": key[0], "source_url": key[1],
            "normalized_term": key[2], "country": key[3] or None, "language": key[4] or None,
            "metric_type": key[5], "metric_unit": key[6], "sampling_scope": key[7],
            "provenance_method": key[8], "sampling_basis": key[9], "granularity": key[10],
            "status": "incomparable_normalized_batches" if len(batches) > 1 else views[0]["status"],
            "cohort_count": len(batches), "cohort_views_omitted": len(batches) - len(views),
            "cohort_views": views,
        })
    result = {
        "schema_version": 1, "method": _METHOD, "as_of": cutoff.isoformat(),
        "input_records": len(payload), "series_count": len(outputs), "series": outputs,
        "geographic_timing_candidates": _geography(geography),
        "network_performed": False, "paid_services_used": False, "forecast_generated": False,
        "cross_source_metric_comparison_performed": False, "geographical_diffusion_verified": False,
        "statistical_significance_established": False, "market_demand_score": None,
        "heuristic_thresholds": {
            "low_median_base_original_unit": _LOW_BASE, "minimum_relative_shift": _MIN_SHIFT,
            "minimum_persistent_fraction": _PERSISTENCE, "mad_scale": _MAD_SCALE,
            "outlier_standardized_deviation_threshold": 3.5,
            "daily_window": 7, "weekly_window": 4, "monthly_window": 3,
        },
        "limitations": [
            "M13 alignment/coverage gate reused; complete inside supplied periods does not establish full source coverage.",
            "Low bases suppress percentages and persistent shifts; thresholds are fixed descriptive heuristics, not calibrated tests.",
            "Median/MAD deviations and rolling-window boundaries are retrospective candidates, not exact event times or independent anomalies.",
            "Seasonal shape recurrence is not verified seasonality; no adjustment, significance test, causal or predictive claim.",
            "Normalized values are only compared inside original capture timestamp proxies and exact source scope; equal timestamps do not authenticate a cohort.",
            "Repeated records/sampling are not independent replications; contradictory period revisions are not selected by outcome.",
            "Geographic timing compares matched windows within one source, never levels or diffusion causality.",
        ],
    }
    result["report_id"] = _digest(result)
    return result
