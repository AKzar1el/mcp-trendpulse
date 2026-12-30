"""V7.01 bounded forecast target and local availability regressions."""
from datetime import date, datetime, timedelta

import pytest

from mcp_trendpulse import intelligence_trend_history as history
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse.intelligence_lifecycle import _month_end, _next_anchor
from mcp_trendpulse.intelligence_trend_forecast import ForecastTarget, prepare_count_forecast
from mcp_trendpulse.news_intelligence_schema import _digest

CUT = "2026-11-28T12:00:00Z"
LATER = "2026-11-29T12:00:00Z"


def clock(monkeypatch, value):
    for module in (history, trend):
        monkeypatch.setattr(module, "_now", lambda: datetime.fromisoformat(value))


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    clock(monkeypatch, CUT)


def records(values, *, start=date(2026, 11, 6), grain="daily", capture=CUT,
            source="wikimedia_pageviews", term="python", country="SI"):
    metric, unit = (
        ("google_trends_normalized_interest", "relative_index_0_100")
        if source == "google_trends_explore" else ("wikimedia_pageviews", "pageviews")
    )
    result = []
    for value in values:
        end = start if grain == "daily" else (
            start + timedelta(days=6) if grain == "weekly" else _month_end(start)
        )
        result.append({
            "schema_version": 1, "source_id": source, "source_url": "https://example.org/" + source,
            "observed_at": capture, "published_at": None, "country": country, "language": "en",
            "raw_term": term, "normalized_term": term.casefold(), "metric_type": metric, "metric_unit": unit,
            "period": {"start_date": start.isoformat(), "end_date": end.isoformat(), "granularity": grain},
            "value": value, "value_label": None, "sampling_scope": "Exact source scope",
            "coverage_status": "unavailable" if value is None else "observed",
            "provenance": {
                "method": "community_provider" if source == "google_trends_explore" else "official_api",
                "sampling_basis": "original comparable sample", "source_record_id": None,
                "is_observed_search_query": False,
            },
        })
        start = _next_anchor(start, grain)
    return result


def retain(path, rows, *, at=CUT):
    report = trend.investigate_trend_signals(imported_signals=rows, as_of=at)
    return history.record_trend_history(
        report, path=path, rights={row["source_id"]: "https://example.org/terms" for row in rows},
        permit_local_retention=True,
    )


def run(path, rows, *, horizon=3, at=CUT):
    target = ForecastTarget.from_signal(rows[0], horizon_periods=horizon)
    return prepare_count_forecast(target=target, history_path=path, as_of=at)


def test_daily_baselines_exact_units_and_future_grid(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records(list(range(10, 31)))
    retain(path, rows)
    before = path.read_bytes()
    result = run(path, rows)
    assert result["status"] == "baseline_previews_available"
    assert result["target"]["metric_unit"] == "pageviews"
    assert result["last_observed_period_end"] == "2026-11-26"
    assert result["skipped_periods_before_first_target"] == 2
    assert [p["period_start"] for p in result["target_periods"]] == [
        "2026-11-29", "2026-11-30", "2026-12-01",
    ]
    assert [p["lead_periods_from_last_observation"] for p in result["target_periods"]] == [3, 4, 5]
    values = {m["model_id"]: [p["value"] for p in m["point_predictions"]] for m in result["baselines"]}
    assert values == {"last_observation": [30, 30, 30], "seasonal_naive": [26, 27, 28],
                      "linear_drift": [33, 34, 35]}
    assert result["forecast_id"] == _digest({k: v for k, v in result.items() if k != "forecast_id"})
    assert result == run(path, rows)
    assert path.read_bytes() == before and not result["history_written"] and not result["network_performed"]
    assert result["actual_issued_at"] is None and not result["accuracy_evaluated"]
    assert all(m["prediction_intervals"] is None for m in result["baselines"])


def test_local_availability_and_late_revision_no_lookahead(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    rows = records([20]*21)
    retain(path, rows)
    old = run(path, rows)
    clock(monkeypatch, LATER)
    retain(path, [{**rows[0], "value": 21}], at=LATER)
    assert run(path, rows) == old
    now = run(path, rows, at=LATER)
    assert now["reason"] == "conflicting_source_revisions"
    assert len(now["training_records"]) == 22
    assert not now["target_periods"]
    assert all(r["available_at"] <= now["training_cutoff"] for r in now["training_records"])


def test_late_import_has_no_eligible_history_at_older_cutoff(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    rows = records([20]*21)
    clock(monkeypatch, LATER)
    retain(path, rows, at=LATER)
    result = run(path, rows)
    assert result["reason"] == "no_retained_target_history"
    assert not result["training_records"]


def test_same_value_revisions_preserve_refs_but_not_extra_periods(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records([20]*21)
    earlier = {**rows[0], "observed_at": "2026-11-27T12:00:00Z"}
    retain(path, rows+[earlier])
    result = run(path, rows)
    assert len(result["training_records"]) == 22
    assert len(result["training_periods"]) == 21
    assert len(result["training_periods"][0]["record_ids"]) == 2
    assert result["status"] == "baseline_previews_available"


@pytest.mark.parametrize(("alteration", "reason"), [
    ("missing", "incomplete_or_missing_observations"),
    ("partial", "incomplete_or_missing_observations"),
    ("gap", "noncontiguous_or_unaligned_history"),
    ("short", "insufficient_complete_history"),
    ("stale", "stale_training_history"),
    ("open", "potentially_open_source_period"),
    ("mixed_term", "ambiguous_original_term_scope"),
    ("unsafe", "unsafe_count_precision"),
])
def test_abstention_gates(tmp_path, alteration, reason):
    path = tmp_path / "history.sqlite3"
    rows = records([20]*21)
    if alteration == "missing":
        rows[0].update(value=None, coverage_status="unavailable")
    elif alteration == "partial":
        rows[0]["coverage_status"] = "partial"
    elif alteration == "gap":
        del rows[4]
    elif alteration == "short":
        rows = rows[-7:]
    elif alteration == "stale":
        rows = rows[:-3]
    elif alteration == "open":
        rows = records([20]*21, start=date(2026, 11, 8))
    elif alteration == "mixed_term":
        rows[0]["raw_term"] = "Python"
    else:
        rows[0]["value"] = 2**53
    retain(path, rows)
    result = run(path, rows)
    assert result["status"] == "abstained" and result["reason"] == reason
    assert not result["baselines"] and not result["target_periods"]
    assert not result["missing_values_imputed"]


def test_incomparable_normalized_interest_not_forecast(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records([20]*21, source="google_trends_explore")
    retain(path, rows)
    result = run(path, rows)
    assert result["reason"] == "unsupported_or_incomparable_forecast_metric"
    assert not result["baselines"]


def test_exact_scope_selection_and_measured_zero(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records([0]*21)
    other = records([90]*21, country="GB")
    retain(path, rows+other)
    r = run(path, rows)
    assert len(r["training_records"]) == 21
    assert all(x["content"]["signal"]["country"] == "SI" for x in r["training_records"])
    assert all(p["value"] == 0 for m in r["baselines"] for p in m["point_predictions"])
    assert r["business_success_probability"] is None and not r["payment_verified"]


def test_weekly_full_spans_and_seasonal_abstention(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records([30]*8, start=date(2026, 9, 28), grain="weekly")
    retain(path, rows)
    r = run(path, rows)
    assert r["status"] == "baseline_previews_available"
    assert r["target_periods"][0]["period_start"] == "2026-11-30"
    assert r["target_periods"][0]["period_end"] == "2026-12-06"
    assert r["target_periods"][0]["lead_periods_from_last_observation"] == 2
    assert r["baselines"][1]["status"] == "abstained"
    assert r["baselines"][1]["parameters"]["seasonal_lag_periods"] == 52


def test_monthly_calendar_grid_and_seasonal_baseline(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records(list(range(1, 25)), start=date(2024, 11, 1), grain="monthly")
    retain(path, rows)
    r = run(path, rows, horizon=4)
    assert r["status"] == "baseline_previews_available"
    assert [(p["period_start"], p["period_end"]) for p in r["target_periods"]] == [
        ("2026-12-01", "2026-12-31"), ("2027-01-01", "2027-01-31"),
        ("2027-02-01", "2027-02-28"), ("2027-03-01", "2027-03-31"),
    ]
    assert [p["value"] for p in r["baselines"][1]["point_predictions"]] == [14, 15, 16, 17]


def test_decline_floor_and_drift_overflow(tmp_path):
    path = tmp_path / "history.sqlite3"
    rows = records(list(range(20, -1, -1)))
    retain(path, rows)
    r = run(path, rows)
    assert all(p["value"] == 0 and p["floored_at_zero"] for p in r["baselines"][2]["point_predictions"])
    other = tmp_path / "other.sqlite3"
    huge = records([0]*20+[2**53-1])
    retain(other, huge)
    r = run(other, huge)
    assert r["baselines"][0]["status"] == "available"
    assert r["baselines"][2]["reason"] == "forecast_exceeds_exact_count_bound"


def test_invalid_targets_rejected_before_io():
    row = records([20])[0]
    for horizon in (0, 31, True, 1.0):
        with pytest.raises(ValueError):
            ForecastTarget.from_signal(row, horizon_periods=horizon)
    monthly = records([20], start=date(2026, 10, 1), grain="monthly")[0]
    with pytest.raises(ValueError):
        ForecastTarget.from_signal(monthly, horizon_periods=7)
    target = ForecastTarget.from_signal(row, horizon_periods=1).model_dump()
    with pytest.raises(ValueError, match="metric unit mismatch"):
        ForecastTarget(**{**target, "metric_unit": "downloads"})
    with pytest.raises(ValueError, match="typed ForecastTarget"):
        prepare_count_forecast(target=target, history_path="/not/created.sqlite3", as_of=CUT)
