"""V6.05 regression tests with real offline V4/V5/V6 reports, no live requests."""
import json
from datetime import date, datetime, timedelta

import pytest

from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse import news_intelligence_investigate as news
from mcp_trendpulse.claim_intelligence_investigate import investigate_claims
from mcp_trendpulse.intelligence_trend_explain import (
    explain_trend_spikes, format_spike_explanations_markdown,
)
from mcp_trendpulse.news_intelligence_schema import _digest, parse_news_capture

CUT = "2026-11-28T12:00:00Z"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: datetime.fromisoformat(CUT))
    monkeypatch.setattr(trend, "_now", lambda: datetime.fromisoformat(CUT))


def signals(values, *, term="python", country="SI"):
    rows = []
    for i, v in enumerate(values):
        day = (date(2026, 11, 1) + timedelta(days=i)).isoformat()
        rows.append({
            "schema_version": 1, "source_id": "wikimedia_pageviews",
            "source_url": "https://example.org/source", "observed_at": CUT, "published_at": None,
            "country": country, "language": "en", "raw_term": term, "normalized_term": term,
            "metric_type": "wikimedia_pageviews", "metric_unit": "pageviews",
            "period": {"start_date": day, "end_date": day, "granularity": "daily"},
            "value": v, "value_label": None, "sampling_scope": "Exact source scope",
            "coverage_status": "observed",
            "provenance": {"method": "official_api", "sampling_basis": "original comparable sample",
                           "source_record_id": None, "is_observed_search_query": False},
        })
    return rows


def tr(values=None, **kw):
    return trend.investigate_trend_signals(
        imported_signals=signals(values if values is not None else [20]*20+[100], **kw), as_of=CUT,
    )


def capture(*items):
    raw = json.dumps([
        {"title": title, "url": f"https://news.google.com/rss/articles/{i}",
         "publish_date": stamp, "meta_site_name": "Example publisher",
         "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"}}
        for i, (title, stamp) in enumerate(items)
    ]).encode()
    return parse_news_capture(raw, provider="google_news_rss", captured_at=CUT)


async def nr(*items):
    return await news.investigate_news("python", sources=(), imported_batches=[capture(*items)])


def explain(t=None, n=None, **kw):
    return explain_trend_spikes(t if t is not None else tr(), as_of=CUT, news_report=n, **kw)


def resign(report, field):
    report[field] = _digest({k: v for k, v in report.items() if k != field})
    return report


@pytest.mark.asyncio
async def test_exact_news_links_signed_offsets_and_competing_hypotheses():
    n = await nr(("Python announces a new release on 2026-11-19", "2026-11-19T10:00:00Z"),
                 ("Python release draws further reporting", "2026-11-23T09:00:00Z"),
                 ("Python sees developer attention", "2026-11-21T08:00:00Z"),
                 ("Pythonic changes in another project", "2026-11-20T08:00:00Z"),
                 ("Python old announcement", "2026-11-01T10:00:00Z"))
    t = tr()
    result = explain(t, n)
    assert len(result["explanations"]) == 1
    row = result["explanations"][0]
    assert row["candidate_kind"] == "positive_deviation"
    assert row["candidate_period"] == {"start": "2026-11-21", "end": "2026-11-21"}
    assert row["evaluated_through_period_end"] == "2026-11-21"
    assert len(row["news_links"]) == 3 and row["news_link_counts"]["outside_window_lexical_matches"] == 1
    offsets = {x["publication_timing"]["offset_from_period_start_days"] for x in row["news_links"]}
    assert offsets == {-2, 0, 2}
    assert all(x["scope"] == ["imported_unscoped"] for x in row["news_links"])
    assert all(x["event_occurrence_at"] is None and not x["market_scope_verified"] for x in row["news_links"])
    assert all(x["provider_seen_timing"] is None for x in row["news_links"])
    assert any(x["headline_date_candidate"] == "2026-11-19" for x in row["news_links"])
    assert all(x["causal_verdict"] is None for x in row["alternative_hypotheses"])
    h = row["alternative_hypotheses"][0]
    assert len(h["observations_for"]) == 2 and len(h["counterindications"]) == 1
    assert row["causal_verdict"] is None and not result["causal_inference_performed"]
    assert row["original_signal_ids"] == t["advanced_comparison"]["series"][0]["cohort_views"][0]["signal_ids"]
    assert result["report_id"] == _digest({k: v for k, v in result.items() if k != "report_id"})
    assert result == explain(t, n)


@pytest.mark.asyncio
async def test_undated_headline_date_not_event_or_publication_time():
    n = await nr(("Python announces plans for 2026-11-21", None))
    link = explain(n=n)["explanations"][0]["news_links"][0]
    assert link["headline_date_candidate"] == "2026-11-21"
    assert link["publication_timing"] is None and link["provider_seen_timing"] is None
    assert not link["reported_timing_available"] and link["event_occurrence_at"] is None


@pytest.mark.asyncio
async def test_day_precision_and_v5_original_news_receipt():
    value = capture(("Python launch reported", "2026-11-20"))
    v5 = await investigate_claims("python", news_sources=(), imported_batches=[value])
    r = explain(n=v5)
    assert r["news_receipt"]["claim_investigation_id"] == v5["report_id"]
    assert not r["news_receipt"]["claim_assessments_used"]
    link = r["explanations"][0]["news_links"][0]
    assert link["publication_timing"]["basis"] == "reported_calendar_date_timezone_unknown"
    assert not link["publication_timing"]["exact_temporal_precedence_established"]


def test_abstention_no_spike_no_news_and_retrospective_boundary():
    empty = explain(tr([20]*21))
    assert empty["status"] == "no_evaluable_upward_candidates"
    assert empty["explanations"] == [] and not empty["comparison_unavailable"]
    short = explain(tr([20]*7))
    assert short["abstained_cohorts"] and not short["explanations"]
    r = explain(tr([10]*7+[20]*7+[50]*7))
    assert r["news_receipt"] is None
    changes = [x for x in r["explanations"] if x["candidate_kind"] == "retrospective_upshift"]
    assert changes
    assert all(x["evaluated_through_period_end"] > x["candidate_period"]["end"] for x in changes)
    assert all(x["status"] == "causal_explanation_abstained" for x in r["explanations"])
    assert all(not x["historical_availability_verified"] for x in changes)


def test_tampered_comparison_and_temporal_cutoff_fail_closed():
    t = tr()
    t["advanced_comparison"]["series"][0]["cohort_views"][0]["analysis"]["outlier_candidates"]["candidates"] = []
    resign(t, "report_id")
    with pytest.raises(ValueError, match="does not match"):
        explain(t)
    with pytest.raises(ValueError, match="cutoff"):
        explain_trend_spikes(tr(), as_of="2026-11-27T12:00:00Z")
    with pytest.raises(ValueError, match="window"):
        explain(window_days=31)


@pytest.mark.asyncio
async def test_news_citation_and_event_revision_tampering_rejected_even_with_new_hash():
    n = await nr(("Python launch", "2026-11-20T09:00:00Z"))
    n["citations"][0]["title"] = "Unrelated"
    with pytest.raises(ValueError, match="citation"):
        explain(n=resign(n, "run_id"))
    n = await nr(("Python launch", "2026-11-20T09:00:00Z"))
    n["all_sample_and_context"]["event_report"]["events"][0]["occurrence_status"] = "confirmed"
    with pytest.raises(ValueError, match="revision mismatch"):
        explain(n=resign(n, "run_id"))


@pytest.mark.asyncio
async def test_bounded_links_omission_and_inert_markdown():
    n = await nr(*[(f"Python release note {i}", "2026-11-20T09:00:00Z") for i in range(14)],
                 ("Python <script>![x](https://example.org/x)</script>", "2026-11-20T09:00:00Z"))
    r = explain(n=n)
    row = r["explanations"][0]
    assert len(row["news_links"]) == 12
    assert row["news_link_counts"]["links_omitted"] == 3
    rendered = format_spike_explanations_markdown(r)
    assert "<script>" not in rendered and "![x](" not in rendered
    assert "Causal attribution: not established" in rendered
    r["status"] = "causal"
    with pytest.raises(ValueError, match="fingerprinted"):
        format_spike_explanations_markdown(r)


def test_source_scope_is_not_pooled_and_no_coverage_claim():
    t = trend.investigate_trend_signals(
        imported_signals=signals([20]*20+[100])+signals([10]*21, country="AT"), as_of=CUT,
    )
    row = explain(t)["explanations"][0]
    assert row["country"] == "SI" and row["linked_source_receipts"] == []
    h = next(x for x in row["alternative_hypotheses"] if x["hypothesis"] == "sampling_coverage_or_measurement_change")
    assert h["status"] == "not_assessed" and not h["counterindications"][0]["provider_coverage_verified"]


@pytest.mark.asyncio
async def test_timing_summary_covers_matches_outside_preview(monkeypatch):
    from mcp_trendpulse import intelligence_trend_explain as module

    n = await nr(("Python announces release", "2026-11-20T09:00:00Z"),
                 ("Python release draws coverage", "2026-11-22T09:00:00Z"))
    monkeypatch.setattr(module, "MAX_NEWS_LINKS", 1)
    row = explain(n=n)["explanations"][0]
    assert len(row["news_links"]) == 1
    assert row["news_link_counts"]["links_omitted"] == 1
    totals = row["news_link_counts"]["all_matching_timestamp_record_counts"]["publication_timing"]
    assert totals == {"before_period": 1, "within_period": 0, "after_period": 1}
    assert [h["status"] for h in row["alternative_hypotheses"][:2]] == ["temporal_context_only"]*2

