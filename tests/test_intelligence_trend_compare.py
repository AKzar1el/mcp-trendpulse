"""V6.02: synthetic descriptive gates and existing source-scoped integration."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from mcp_trendpulse.intelligence_trend_compare import analyze_advanced_trends
from mcp_trendpulse.news_intelligence_schema import _digest

CUT = "2026-11-28T12:00:00Z"


def rows(values, *, country="SI", grain="daily", batch=CUT, normalized=False, start=None):
    start = start or date(2026, 8, 1)
    result = []
    for i, v in enumerate(values):
        if grain == "monthly":
            month = start.year*12 + start.month-1+i
            day = date(month//12, month%12+1, 1)
        else:
            day = start + timedelta(days=i*(7 if grain == "weekly" else 1))
        result.append({
            "schema_version": 1,
            "source_id": "google_trends" if normalized else "wikimedia_pageviews",
            "source_url": "https://trends.google.com/trends/explore" if normalized else "https://example.org/source",
            "observed_at": batch, "published_at": None, "country": country, "language": "en",
            "raw_term": "python", "normalized_term": "python",
            "metric_type": "google_trends_normalized_interest" if normalized else "wikimedia_pageviews",
            "metric_unit": "relative_index_0_100" if normalized else "pageviews",
            "period": {"start_date": day.isoformat(), "end_date": day.isoformat(), "granularity": grain},
            "value": v, "value_label": None, "sampling_scope": "Exact source scope",
            "coverage_status": "observed" if v is not None else "no_data",
            "provenance": {"method": "official_api", "sampling_basis": "original comparable sample",
                           "source_record_id": None, "is_observed_search_query": False},
        })
    return result


def report(data):
    return analyze_advanced_trends(data, as_of=CUT)


def view(data):
    return report(data)["series"][0]["cohort_views"][0]


def test_persistent_growth_acceleration_and_exact_reproducibility():
    data = rows([10]*7+[20]*7+[50]*7)
    r = report(data)
    a = r["series"][0]["cohort_views"][0]["analysis"]
    assert a["comparison"]["persistent_direction_candidate"] == "up"
    assert a["comparison"]["median_change_pct"] == 150
    assert a["comparison"]["recent_periods_above_threshold"] == 7
    assert a["acceleration"]["positive_acceleration_candidate"] is True
    assert a["acceleration"]["acceleration_percentage_points"] == 50
    assert a["change_candidates"]["candidate_count"] >= 1
    assert r["report_id"] == _digest({k: v for k, v in r.items() if k != "report_id"})
    assert r == report(data[::-1])
    assert not r["statistical_significance_established"] and not r["forecast_generated"]


def test_single_spike_is_not_persistent_change_and_flat_baseline_is_not_z_score():
    a = view(rows([20]*20+[100]))["analysis"]
    assert a["comparison"]["persistent_direction_candidate"] is None
    assert a["comparison"]["median_change_pct"] == 0
    assert a["change_candidates"]["candidate_count"] == 0
    out = a["outlier_candidates"]
    assert out["status"] == "zero_mad_no_standardized_score"
    assert len(out["candidates"]) == 1
    assert out["candidates"][0]["kind"] == "constant_baseline_deviation"
    assert out["candidates"][0]["robust_standardized_deviation"] is None


def test_nonzero_mad_spike_and_decline():
    a = view(rows([18,19,20,21,22,20,20]*2+[20]*6+[100]))["analysis"]
    out = a["outlier_candidates"]
    assert out["status"] == "evaluated" and len(out["candidates"]) == 1
    assert out["candidates"][0]["robust_standardized_deviation"] > 3.5
    b = view(rows([100]*7+[50]*7))["analysis"]["comparison"]
    assert b["persistent_direction_candidate"] == "down" and b["median_change_pct"] == -50


@pytest.mark.parametrize("base", [0, 1, 4])
def test_low_base_suppresses_percentages_and_robust_direction(base):
    a = view(rows([base]*14+[50]*7))["analysis"]
    assert a["comparison"]["median_change_pct"] is None
    assert a["comparison"]["median_delta_original_unit"] == 50-base
    assert a["comparison"]["persistent_direction_candidate"] is None
    assert a["acceleration"]["positive_acceleration_candidate"] is False
    assert a["outlier_candidates"]["status"] == "low_base_abstention"


def test_repeated_observations_not_independent_and_conflicts_abstain():
    data = rows([10]*14)
    repeated = {**data[0], "observed_at": "2026-11-27T12:00:00Z"}
    a = view([*data, repeated])
    assert a["repeated_period_records"] == 1
    assert a["repeated_samples_independent"] is False
    assert a["analysis"]["observed_distinct_periods"] == 14
    b = view([*data, {**repeated, "value": 20}])
    assert b["legacy_status"] == "conflicting_source_revisions"
    assert b["analysis"] is None


def test_missing_partial_short_and_open_period_abstentions():
    data = rows([20]*14)
    for invalid in (
        data[:-1], data[:3]+data[4:], rows([20]*13+[None]),
        [*data[:-1], {**data[-1], "coverage_status": "partial"}],
        rows([20]*14, start=date(2026, 11, 15)),
    ):
        assert view(invalid)["analysis"] is None
    with pytest.raises(ValueError, match="after cutoff"):
        report(rows([20], batch="2026-11-29T12:00:00Z"))


def test_normalized_batches_are_not_combined_or_selected_by_outcome():
    a = rows([10]*14, normalized=True, batch="2026-11-26T12:00:00Z")
    b = rows([10]*7+[60]*7, normalized=True, batch="2026-11-27T12:00:00Z")
    r = report(a+b)["series"][0]
    assert r["status"] == "incomparable_normalized_batches"
    assert r["cohort_count"] == 2
    assert [v["analysis"]["comparison"]["median_change_pct"] for v in r["cohort_views"]] == [0,500]
    assert r["cohort_views"][0]["observed_at_values"] == ["2026-11-26T12:00:00+00:00"]


def test_weekly_and_annual_recurrence_is_only_a_heuristic():
    a = view(rows([10,10,10,10,10,30,30]*4))["analysis"]["seasonal_recurrence"]
    assert a["detected"] is True
    seasonal = [10]*9+[40]*3
    b = view(rows(seasonal*3, grain="monthly", start=date(2023, 1, 1)))["analysis"]["seasonal_recurrence"]
    assert b["detected"] is True and b["complete_cycles"] == 3
    assert b["annual_seasonality_verified"] is False
    c = view(rows(seasonal*2, grain="monthly", start=date(2023, 1, 1)))["analysis"]["seasonal_recurrence"]
    assert c["detected"] is False


def test_geographical_timing_requires_exact_match_and_does_not_compare_levels():
    a = rows([20]*7+[80]*14, country="SI")
    b = rows([10]*14+[40]*7, country="AT")
    r = report(a+b)
    g = r["geographic_timing_candidates"]
    assert len(g) == 1
    assert [x["country"] for x in g[0]["market_timing"]] == ["AT", "SI"]
    assert g[0]["market_timing"][0]["first_upshift_boundary_candidate"] > g[0]["market_timing"][1]["first_upshift_boundary_candidate"]
    assert not g[0]["cross_market_magnitudes_compared"] and not g[0]["geographical_diffusion_verified"]
    assert not report(a+[{**x, "language": "de"} for x in b])["geographic_timing_candidates"]
    assert not report(a+b[1:])["geographic_timing_candidates"]
    assert not report(a+[{**x, "country": None} for x in b])["geographic_timing_candidates"]


def test_real_saved_source_fixture_and_sensitive_input():
    path = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    data = payload if isinstance(payload, list) else payload["signals"]
    r = report(data)
    assert r["input_records"] == 42 and not r["network_performed"]
    assert {s["source_id"] for s in r["series"]} == {x["source_id"] for x in data}
    with pytest.raises(ValueError, match="sensitive"):
        report([{**rows([1])[0], "source_url": "https://example.org/?q=test%40example.org"}])


def test_geographical_matching_checks_capture_anchor_for_every_period():
    a = rows([20]*7+[80]*14, country="SI")
    b = rows([10]*14+[40]*7, country="AT")
    a[0]["observed_at"] = "2026-11-27T12:00:00Z"
    b[1]["observed_at"] = "2026-11-27T12:00:00Z"
    # Same set of capture dates, different per-period capture assignments.
    assert not report(a+b)["geographic_timing_candidates"]
    b[1]["observed_at"] = CUT
    b[0]["observed_at"] = "2026-11-27T12:00:00Z"
    g = report(a+b)["geographic_timing_candidates"][0]["market_timing"]
    assert all(x["series_id"] for x in g)
    assert all(x["first_upshift_following_window_end"] > x["first_upshift_boundary_candidate"] for x in g)
    assert not any(x["seasonality_excluded_as_explanation"] for x in g)

