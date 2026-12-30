"""V7.02 rolling-origin forecast evaluation and temporal leakage regressions."""
from datetime import date, datetime, timedelta

import pytest

from mcp_trendpulse import intelligence_trend_history as history
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse.intelligence_trend_forecast import ForecastTarget
from mcp_trendpulse.intelligence_trend_forecast_evaluation import _fold_metrics, evaluate_count_forecasts
from mcp_trendpulse.news_intelligence_schema import _digest

START = date(2026, 10, 1)


def stamp(day):
    return (START + timedelta(days=day)).isoformat() + "T12:00:00Z"


def clock(monkeypatch, day):
    for module in (history, trend):
        monkeypatch.setattr(module, "_now", lambda: datetime.fromisoformat(stamp(day)))


def signal(day, value, *, capture=None, coverage="observed"):
    d = (START + timedelta(days=day)).isoformat()
    return {
        "schema_version": 1, "source_id": "wikimedia_pageviews",
        "source_url": "https://example.org/pageviews",
        "observed_at": stamp(day+1 if capture is None else capture), "published_at": None,
        "country": "SI", "language": "en", "raw_term": "python", "normalized_term": "python",
        "metric_type": "wikimedia_pageviews", "metric_unit": "pageviews",
        "period": {"start_date": d, "end_date": d, "granularity": "daily"},
        "value": value, "value_label": None, "coverage_status": coverage,
        "sampling_scope": "Exact source scope",
        "provenance": {"method": "official_api", "sampling_basis": "original comparable sample",
                       "source_record_id": None, "is_observed_search_query": False},
    }


def retain(path, rows, day, monkeypatch):
    clock(monkeypatch, day)
    report = trend.investigate_trend_signals(imported_signals=rows, as_of=stamp(day))
    history.record_trend_history(report, path=path, rights={"wikimedia_pageviews": "https://example.org/terms"},
                                 permit_local_retention=True)


def series(path, monkeypatch, *, value=lambda d: 10+d, end=31):
    retain(path, [signal(d, value(d), capture=14) for d in range(14)], 14, monkeypatch)
    for d in range(14, end):
        retain(path, [signal(d, value(d))], d+1, monkeypatch)


def run(path, *, calibration=range(14, 22), evaluation=range(24, 29), cutoff=31, horizon=1):
    return evaluate_count_forecasts(
        target=ForecastTarget.from_signal(signal(0, 10), horizon_periods=horizon),
        history_path=path, calibration_origins=[stamp(d) for d in calibration],
        evaluation_origins=[stamp(d) for d in evaluation], evaluation_as_of=stamp(cutoff),
    )


def metrics(r):
    assert len(r["metrics_by_lead"]) == 1
    lead = r["metrics_by_lead"][0]
    assert lead["lead_periods_from_last_observation"] == 2
    return {m["model_id"]: m for m in lead["models"]}


def test_linear_walk_forward_matched_mae_mase_and_earlier_intervals(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch)
    before = path.read_bytes()
    r = run(path)
    assert r["status"] == "descriptive_evaluation"
    assert r["evaluation_target_counts"]["requested"] == r["evaluation_target_counts"]["observed"] == 5
    m = metrics(r)
    assert m["last_observation"]["mae"] == m["last_observation"]["mase_nonseasonal_lag1"] == 2
    assert m["linear_drift"]["mae"] == m["linear_drift"]["mase_nonseasonal_lag1"] == 0
    assert m["seasonal_naive"]["mae"] == 7
    assert m["recent_window_median"]["mae"] == 5
    matched = m["linear_drift"]["matched_last_observation_comparison"]
    assert matched["matched_targets"] == 5 and matched["relative_mae_reduction_pct"] == 100
    assert not matched["predictive_superiority_verified"]
    other = m["recent_window_median"]["matched_other_baseline_comparisons"]
    assert {x["reference_model_id"] for x in other} == {"seasonal_naive", "linear_drift"}
    assert all(x["matched_targets"] == 5 for x in other)
    assert m["linear_drift"]["empirical_interval_coverage"] == 1
    assert m["linear_drift"]["interval_scored_targets"] == 5
    for fold in r["folds"]:
        if fold["partition"] != "evaluation":
            continue
        for p in fold["outcomes"][0]["predictions"]:
            interval = p["interval"]
            assert interval["calibration_count"] == 8
            assert interval["residual_rank"] == 8
            assert all(s["outcome_latest_local_available_at"] <= fold["origin"]
                       and s["origin"] < fold["origin"] for s in interval["calibration_samples"])
            assert not interval["coverage_guaranteed"]
            assert all(s["prediction_set_id"] in {f["prediction_set_id"] for f in r["folds"]}
                       for s in interval["calibration_samples"])
    assert r == run(path)
    assert r["evaluation_id"] == _digest({k: v for k, v in r.items() if k != "evaluation_id"})
    assert path.read_bytes() == before and not r["history_written"] and not r["network_performed"]
    assert r["best_model"] is None and not r["independent_holdout_verified"]


def test_constant_series_mase_undefined_not_fabricated_zero(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch, value=lambda d: 0)
    r = run(path, calibration=[], evaluation=[24, 25])
    for m in metrics(r).values():
        assert m["mae"] == 0 and m["mase_nonseasonal_lag1"] is None
        assert m["mase_denominator_count"] == 0 and m["mase_zero_or_unavailable_scale_count"] == 2
        assert m["interval_scored_targets"] == 0
    assert metrics(r)["linear_drift"]["matched_last_observation_comparison"]["relative_mae_reduction_pct"] is None


def test_missing_future_outcomes_are_not_zeros(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch, end=26)
    clock(monkeypatch, 31)
    r = run(path, calibration=[], evaluation=[24, 25, 26, 30])
    assert r["evaluation_target_counts"]["by_status"] == {
        "forecast_abstained": 1, "no_retained_outcome": 2, "observed": 1,
    }
    for f in r["folds"]:
        for o in f["outcomes"]:
            if o["actual"]["status"] != "observed":
                assert o["actual"]["value"] is None
                assert all(p["absolute_error"] is None for p in o["predictions"])


def test_late_conflicting_calibration_revision_does_not_change_earlier_interval(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch)
    old = run(path, evaluation=[24])
    retain(path, [signal(15, 999, capture=32)], 32, monkeypatch)
    new = run(path, evaluation=[24], cutoff=32)
    a, b = old["folds"][-1], new["folds"][-1]
    assert a["forecast_id"] == b["forecast_id"]
    assert a["outcomes"] == b["outcomes"]
    assert new["folds"][0]["outcomes"][0]["actual"]["reason"] == "conflicting_outcome_revisions"


def test_late_evaluation_revision_unscored_preserves_forecast(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch)
    old = run(path, evaluation=[24])
    retain(path, [signal(25, 999, capture=32)], 32, monkeypatch)
    new = run(path, evaluation=[24], cutoff=32)
    assert old["folds"][-1]["forecast_id"] == new["folds"][-1]["forecast_id"]
    assert new["status"] == "insufficient_eligible_outcomes"
    assert new["evaluation_target_counts"]["by_status"]["conflicting_outcome_revisions"] == 1
    assert all(p["absolute_error"] is None and p["interval_covered"] is None
               for p in new["folds"][-1]["outcomes"][0]["predictions"])


def test_pending_and_partial_outcomes_distinct(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch, end=26)
    retain(path, [signal(26, None, coverage="unavailable")], 27, monkeypatch)
    r = run(path, calibration=[], evaluation=[25], cutoff=27)
    assert r["folds"][0]["outcomes"][0]["actual"]["reason"] == "incomplete_or_unsafe_outcome"
    other = tmp_path / "other.sqlite3"
    series(other, monkeypatch, end=26)
    pending = run(other, calibration=[], evaluation=[25], cutoff=26)
    assert pending["folds"][0]["outcomes"][0]["actual"]["reason"] == "target_period_not_closed"


def test_calibration_only_earlier_available_outcomes(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch)
    r = run(path, calibration=range(14, 22), evaluation=[22, 24])
    first, later = r["folds"][-2:]
    assert first["outcomes"][0]["predictions"][0]["interval"]["calibration_count"] == 7
    assert first["outcomes"][0]["predictions"][0]["interval"]["status"] == "abstained"
    assert later["outcomes"][0]["predictions"][0]["interval"]["calibration_count"] == 8
    assert later["outcomes"][0]["predictions"][0]["interval"]["status"] == "available"


def test_distinct_horizon_leads_and_overlapping_targets_rejected(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    series(path, monkeypatch)
    r = run(path, calibration=[], evaluation=[20, 23], horizon=2)
    assert [m["lead_periods_from_last_observation"] for m in r["metrics_by_lead"]] == [2, 3]
    assert all(m["observed_outcomes"] == 2 for m in r["metrics_by_lead"])
    with pytest.raises(ValueError, match="overlap"):
        run(path, calibration=[], evaluation=[20, 21], horizon=2)


@pytest.mark.parametrize(("calibration", "evaluation"), [
    ([20], [19]), ([], []), ([20], [20]), ([], [32]), ([], list(range(33))),
])
def test_invalid_origin_plan_rejected_before_io(calibration, evaluation):
    with pytest.raises(ValueError, match="origin|Origin"):
        run("/nonexistent/history.sqlite3", calibration=calibration, evaluation=evaluation)


def test_retrospective_import_cannot_create_historical_training(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    retain(path, [signal(d, 10+d, capture=14) for d in range(14)], 30, monkeypatch)
    r = run(path, calibration=[], evaluation=[14], cutoff=30)
    assert r["status"] == "insufficient_eligible_outcomes"
    assert r["folds"][0]["reason"] == "no_retained_target_history"
    assert r["evaluation_target_counts"]["by_status"]["forecast_abstained"] == 1


def test_mixed_interval_coverage_is_fraction_not_boolean():
    rows = [
        {"absolute_error": 1, "scaled_absolute_error": 0.5, "interval_covered": True,
         "interval": {"lower": 0, "upper": 2}},
        {"absolute_error": 3, "scaled_absolute_error": 1.5, "interval_covered": False,
         "interval": {"lower": 0, "upper": 4}},
        {"absolute_error": 2, "scaled_absolute_error": None, "interval_covered": None, "interval": None},
    ]
    r = _fold_metrics(rows)
    assert r["scored_targets"] == 3 and r["mae"] == 2
    assert r["mase_denominator_count"] == 2 and r["mase_nonseasonal_lag1"] == 1
    assert r["interval_scored_targets"] == 2 and r["interval_covered_targets"] == 1
    assert r["empirical_interval_coverage"] == 0.5 and r["mean_interval_width"] == 3
