"""V6.07 integration regressions; no external provider or production access."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from mcp_trendpulse import intelligence_package_downloads as packages
from mcp_trendpulse import intelligence_trend_history as history
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse import intelligence_trend_validate as validation
from mcp_trendpulse import news_intelligence_investigate as news
from mcp_trendpulse.intelligence_core import BudgetCache
from mcp_trendpulse.news_intelligence_schema import _digest, parse_news_capture

CUT = "2026-11-28T12:00:00Z"
LATER = "2026-11-29T12:00:00Z"


def clock(monkeypatch, value):
    for module in (history, trend, validation, news):
        monkeypatch.setattr(module, "_now", lambda: datetime.fromisoformat(value))


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    clock(monkeypatch, CUT)


def signals(values, *, source="wikimedia_pageviews", term="python", country="SI", capture=CUT):
    metric, unit = {
        "wikimedia_pageviews": ("wikimedia_pageviews", "pageviews"),
        "npm_package_downloads": ("npm_package_downloads", "downloads"),
        "google_trends_explore": ("google_trends_normalized_interest", "relative_index_0_100"),
    }[source]
    result = []
    for i, value in enumerate(values):
        day = (date(2026, 10, 1) + timedelta(days=i)).isoformat()
        result.append({
            "schema_version": 1, "source_id": source, "source_url": "https://example.org/" + source,
            "observed_at": capture, "published_at": None, "country": country, "language": "en",
            "raw_term": term, "normalized_term": term.casefold(), "metric_type": metric, "metric_unit": unit,
            "period": {"start_date": day, "end_date": day, "granularity": "daily"},
            "value": value, "value_label": None, "sampling_scope": "Exact source scope",
            "coverage_status": "unavailable" if value is None else "observed",
            "provenance": {"method": "community_provider" if source == "google_trends_explore" else "official_api",
                           "sampling_basis": "original comparable sample",
                           "source_record_id": None, "is_observed_search_query": False},
        })
    return result


def investigate(rows, **kwargs):
    return trend.investigate_trend_signals(imported_signals=rows, as_of=CUT, **kwargs)


def validate(rows, **kwargs):
    return validation.validate_trend(as_of=CUT, trend_report=investigate(rows), **kwargs)


def resign(report):
    report["report_id"] = _digest({k: v for k, v in report.items() if k != "report_id"})
    return report


def test_saved_multisource_fixture_exact_replay():
    path = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload if isinstance(payload, list) else payload["signals"]
    r = validate(rows)
    assert len(r["signals"]) == 42
    assert len({s["signal"]["source_id"] for s in r["signals"]}) == 7
    assert r == validate(rows[::-1])
    assert r == resign(dict(r))
    assert r["global_trend_verdict"] is None and r["market_demand_score"] is None
    assert not r["network_performed"] and not r["payment_verified"]
    assert r["official_google_trends_alpha"]["requested"] is False


def test_opposing_directions_are_not_contradictory_facts():
    rows = signals([20]*14 + [80]*7) + signals([80]*14 + [20]*7, source="npm_package_downloads")
    r = validate(rows)
    assert r["status"] == "conflicting_evidence_requires_review"
    assert not r["conflicting_revision_signal_ids"]
    assert len(r["divergent_source_directions"]) == 1
    group = r["divergent_source_directions"][0]
    assert {s["direction_candidate"] for s in group["series_directions"]} == {"up", "down"}
    assert {s["metric_unit"] for s in group["series_directions"]} == {"pageviews", "downloads"}
    assert not group["contradictory_facts_established"] and not group["numeric_cross_source_comparison"]
    assert any(a["action"] == "investigate_divergent_source_directions" for a in r["next_validation_steps"])
    # Unknown market or shifted time grid cannot support an aligned direction group.
    unscoped = signals([80]*14+[20]*7, source="npm_package_downloads", country=None)
    assert not validate(rows[:21] + unscoped)["divergent_source_directions"]
    shifted = signals([80]*15+[20]*7, source="npm_package_downloads")
    assert not validate(rows[:21]+shifted)["divergent_source_directions"]


def test_flat_spike_step_and_seasonal_synthetic_cases():
    flat = validate(signals([20]*21))
    assert flat["status"] == "descriptive_evidence_available"
    assert not flat["spike_explanations"]["explanations"]
    spike = validate(signals([20]*20+[100]))
    assert spike["spike_explanations"]["explanations"]
    assert spike["causal_verdict"] is None
    step = validate(signals([20]*14+[80]*7))
    series = step["advanced_comparison"]["series"][0]["cohort_views"][0]["analysis"]
    assert series["comparison"]["persistent_direction_candidate"] == "up"
    seasonal = validate(signals([10, 10, 10, 10, 10, 100, 100]*4))
    a = seasonal["advanced_comparison"]["series"][0]["cohort_views"][0]["analysis"]
    assert "seasonal_recurrence" in a and not a["seasonally_adjusted"]


def test_missing_gap_zero_and_revision_conflict():
    rows = signals([20]*21)
    missing = validate(rows[:7]+rows[8:])
    assert missing["status"] == "insufficient_comparable_evidence"
    assert not missing["missing_values_imputed"]
    zero = validate(signals([0, None]))
    assert {s["signal"]["value"] for s in zero["signals"]} == {0, None}
    conflict = validate(rows + [{**rows[0], "value": 21}])
    assert len(conflict["conflicting_revision_signal_ids"]) == 2
    assert conflict["status"] == "conflicting_evidence_requires_review"
    assert conflict["evaluated_cohort_views"] == 0


def test_normalized_batches_not_pooled():
    a = signals([20]*14+[80]*7, source="google_trends_explore", capture="2026-11-26T12:00:00Z")
    b = signals([80]*14+[20]*7, source="google_trends_explore")
    r = validate(a+b)
    series = r["advanced_comparison"]["series"][0]
    assert series["status"] == "incomparable_normalized_batches"
    assert series["cohort_count"] == 2
    assert not r["divergent_source_directions"]
    assert not r["conflicting_revision_signal_ids"]


def test_mocked_real_adapters_preserve_failure_and_zero(tmp_path, monkeypatch):
    def fetch(url, ecosystem):
        if ecosystem == "pypi":
            return 503, {}
        return 200, {"package": "zod", "start": "2026-11-20", "end": "2026-11-26",
                     "downloads": [{"day": f"2026-11-{20+i}", "downloads": i} for i in range(7)]}

    monkeypatch.setattr(packages, "_http_get", fetch)
    report = trend.investigate_trend_signals(execute=True, cache=BudgetCache(tmp_path), requests=[
        trend.SignalRequest(source="pypi", selector="pydantic"),
        trend.SignalRequest(source="npm", selector="zod"),
    ])
    r = validation.validate_trend(as_of=CUT, trend_report=report)
    assert len(r["unavailable_source_receipt_ids"]) == 1
    assert {s["status"] for s in r["source_receipts"]} == {"observed", "provider_rate_limited"}
    assert sorted(s["signal"]["value"] for s in r["signals"]) == list(range(7))
    assert not r["network_performed"]  # this validation is offline, unlike its saved receipt
    assert any(s["network_performed"] for s in r["source_receipts"])
    assert r["status"] == "insufficient_comparable_evidence"


def test_read_only_history_replay_excludes_late_import(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    rights = {"wikimedia_pageviews": "https://example.org/terms"}
    first = investigate(signals([20]*21))
    history.record_trend_history(first, path=path, rights=rights, permit_local_retention=True)
    old = validation.validate_trend(as_of=CUT, history_path=path)
    clock(monkeypatch, LATER)
    revision = investigate([{**signals([20])[0], "value": 99}])
    history.record_trend_history(revision, path=path, rights=rights, permit_local_retention=True)
    before = path.read_bytes()
    assert validation.validate_trend(as_of=CUT, history_path=path) == old
    now = validation.validate_trend(as_of=LATER, history_path=path)
    assert len(now["signals"]) == 22 and len(now["conflicting_revision_signal_ids"]) == 2
    assert all(x["available_at"] == x["ingested_at"] for x in now["history_snapshot"]["signals"])
    assert path.read_bytes() == before and not now["history_written"]


@pytest.mark.asyncio
async def test_real_saved_news_receipt_links_spike_without_causality():
    raw = json.dumps([{"title": "Python release reported",
                       "url": "https://news.google.com/rss/articles/1",
                       "publish_date": "2026-10-20T10:00:00Z", "meta_site_name": "Example publisher",
                       "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"}}]).encode()
    capture = parse_news_capture(raw, provider="google_news_rss", captured_at=CUT)
    n = await news.investigate_news("python", sources=(), imported_batches=[capture])
    r = validate(signals([20]*20+[100]), news_report=n)
    e = r["spike_explanations"]["explanations"][0]
    assert e["news_links"][0]["publication_timing"]["offset_from_period_start_days"] == -1
    assert e["causal_verdict"] is None and r["causal_verdict"] is None


def test_tampered_derived_report_rejected_even_with_new_digest():
    for field in ("lifecycle_report", "research_report", "evidence_dimensions", "advanced_comparison"):
        report = investigate(signals([20]*21))
        report[field] = None
        with pytest.raises(ValueError):
            validation.validate_trend(as_of=CUT, trend_report=resign(report))
    with pytest.raises(ValueError):
        validation.validate_trend(as_of="2026-11-27T12:00:00Z", trend_report=investigate(signals([20])))


def test_empty_plan_and_markdown_preview():
    report = investigate([], requests=[trend.SignalRequest(source="npm", selector="zod")])
    r = validation.validate_trend(as_of=CUT, trend_report=report)
    assert not r["signals"] and len(r["planned_source_receipt_ids"]) == 1
    assert not r["unavailable_source_receipt_ids"]
    assert r["status"] == "insufficient_comparable_evidence"
    text = validation.format_trend_validation_markdown(r)
    assert "No global trend, purchasing or causal verdict" in text
    assert "npm" in text and "planned" in text
    assert r["next_validation_steps"]
    with pytest.raises(ValueError, match="exactly one"):
        validation.validate_trend(as_of=CUT)
    with pytest.raises(ValueError, match="History filters"):
        validation.validate_trend(as_of=CUT, trend_report=report, history_source_id="npm_package_downloads")
