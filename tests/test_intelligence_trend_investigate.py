"""V6.01 regressions against existing M00/M13/M14 and keyless adapters."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from mcp_trendpulse import intelligence_hn_algolia as hn
from mcp_trendpulse import intelligence_package_downloads as packages
from mcp_trendpulse import intelligence_stackexchange as stack
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse import intelligence_wikimedia as wiki
from mcp_trendpulse.news_intelligence_schema import _digest

CUT = "2026-11-28T12:00:00Z"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(trend, "_now", lambda: datetime.fromisoformat(CUT))


def test_existing_real_multisource_example_replays_with_exact_signals():
    path = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload if isinstance(payload, list) else payload["signals"]
    r = trend.investigate_trend_signals(imported_signals=rows, as_of=CUT)
    assert r["signal_count"] == 42
    assert len({x["signal"]["source_id"] for x in r["signals"]}) == 7
    assert r["research_report"]["market_demand_score"] is None
    assert r["research_report"]["observed_query_candidates_total"] == 0
    assert r["advanced_comparison"]["input_records"] == 42
    assert r["evidence_dimensions"]["distinct_signal_count"] == 42
    assert r["advanced_comparison"]["series_count"] == r["lifecycle_series_count"]
    assert r["network_performed"] is False
    assert all(x["origins"] == ["caller_import"] for x in r["signals"])
    assert r["report_id"] == _digest({k: v for k, v in r.items() if k != "report_id"})
    assert r == trend.investigate_trend_signals(imported_signals=rows[::-1], as_of=CUT)


def test_all_five_source_types_plan_without_network():
    for source, selector, extra in (
        ("wikimedia", "Python (programming language)", {"project": "en.wikipedia.org"}),
        ("npm", "zod", {}), ("pypi", "Pydantic", {}),
        ("hn", "AI agents", {}), ("stackoverflow", "python", {"term": "timeout"}),
    ):
        r = trend.investigate_trend_signals(requests=[
            trend.SignalRequest(source=source, selector=selector, **extra),
        ], as_of=CUT)
        assert r["source_receipts"][0]["status"] == "planned"
        assert r["provider_requests_attempted"] == 0 and not r["network_performed"]
        assert r["research_report"] is None and r["lifecycle_report"] is None


class Cache:
    def __init__(self):
        self.reservations = []

    def cached(self, key):
        return None

    def blocked(self, source):
        return False

    def reserve(self, source, cap):
        self.reservations.append((source, 1))

    def reserve_many(self, source, cap, count):
        self.reservations.append((source, count))

    def save(self, *args):
        pass


def test_actual_package_adapters_keep_distinct_units_zero_and_provider_failure(monkeypatch):
    calls = []

    def fetch(url, ecosystem):
        calls.append(ecosystem)
        if ecosystem == "pypi":
            return 503, {}
        return 200, {"package": "zod", "start": "2026-11-20", "end": "2026-11-26",
                     "downloads": [{"day": f"2026-11-{20+i}", "downloads": i} for i in range(7)]}

    monkeypatch.setattr(packages, "_http_get", fetch)
    cache = Cache()
    monkeypatch.setattr(cache, "cool_down", lambda *args: None, raising=False)
    r = trend.investigate_trend_signals(execute=True, cache=cache, requests=[
        trend.SignalRequest(source="pypi", selector="pydantic"),
        trend.SignalRequest(source="npm", selector="zod"),
    ])
    assert calls == ["npm", "pypi"]
    assert cache.reservations == [("npm_package_downloads", 1), ("pypi_package_downloads", 1)]
    assert r["provider_requests_attempted"] == 2 and r["network_performed"] is True
    assert r["status"] == "observed_partial"
    assert [x["status"] for x in r["source_receipts"]] == ["observed", "provider_rate_limited"]
    assert r["signal_count"] == 7
    assert sorted(x["signal"]["value"] for x in r["signals"]) == list(range(7))
    assert r["lifecycle_report"]["series"][0]["status"] == "insufficient_history"
    assert not r["cross_source_metric_comparison_performed"]


def test_actual_wikimedia_adapter_reports_partial_window_without_imputation(monkeypatch):
    calls = []

    def fetch(url, params):
        calls.append(url)
        if params:
            return 200, {"query": {"pages": [{"pageid": 123, "ns": 0, "title": "Python", "pageprops": {}}]}}
        return 200, {"items": [{
            "project": "en.wikipedia", "article": "Python", "granularity": "daily",
            "access": "all-access", "agent": "user", "timestamp": "2026112600", "views": 0,
        }]}

    monkeypatch.setattr(wiki, "_http_get", fetch)
    r = trend.investigate_trend_signals(execute=True, cache=Cache(), requests=[
        trend.SignalRequest(source="wikimedia", selector="Python", project="en.wikipedia.org", days=2),
    ])
    assert len(calls) == 2
    receipt = r["source_receipts"][0]
    assert receipt["status"] == "observed_partial"
    assert receipt["missing_dates"] == ["2026-11-23", "2026-11-24", "2026-11-25"]
    assert r["signal_count"] == 1
    assert r["signals"][0]["signal"]["value"] == 0


def test_all_requests_preflight_before_first_live_operation(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider operation")

    monkeypatch.setattr(packages, "_http_get", forbidden)
    with pytest.raises(ValueError):
        trend.investigate_trend_signals(execute=True, requests=[
            trend.SignalRequest(source="npm", selector="zod"),
            trend.SignalRequest(source="pypi", selector="bad/package"),
        ])
    with pytest.raises(ValueError, match="distinct source"):
        trend.investigate_trend_signals(requests=[
            trend.SignalRequest(source="npm", selector="zod"),
            trend.SignalRequest(source="npm", selector="react"),
        ])
    with pytest.raises(ValueError, match="Combined signal capacity"):
        trend.investigate_trend_signals(requests=[
            trend.SignalRequest(source="wikimedia", selector="Python", project="en.wikipedia.org", days=30),
            trend.SignalRequest(source="npm", selector="zod", days=30),
            trend.SignalRequest(source="pypi", selector="pydantic", days=30),
            trend.SignalRequest(source="hn", selector="Python"),
        ])
    with pytest.raises(ValueError, match="current observation time"):
        trend.investigate_trend_signals(execute=True, as_of=CUT)


def signal(**overrides):
    row = {
        "schema_version": 1, "source_id": "google_trends", "source_url": "https://trends.google.com/trends/explore",
        "observed_at": CUT, "published_at": None, "country": "SI", "language": "sl",
        "raw_term": "python", "normalized_term": "python", "metric_type": "google_trends_normalized_interest",
        "metric_unit": "relative_index_0_100", "value": 20, "value_label": None,
        "period": {"start_date": "2026-11-20", "end_date": "2026-11-20", "granularity": "daily"},
        "sampling_scope": "Exact source scope",
        "coverage_status": "observed",
        "provenance": {"method": "community_provider", "sampling_basis": "original normalized cohort",
                       "source_record_id": None, "is_observed_search_query": True},
    }
    return {**row, **overrides}


def test_normalized_batches_remain_incomparable_and_publication_revisions_preserved():
    a = signal(observed_at="2026-11-26T12:00:00Z")
    b = signal(observed_at="2026-11-27T12:00:00Z", value=100)
    c = {**a, "published_at": "2026-11-20T12:00:00Z"}
    r = trend.investigate_trend_signals(imported_signals=[a, b, c, a], as_of=CUT)
    assert r["signal_count"] == 3 and r["imported_signal_count"] == 4
    assert len({x["normalization_batch_proxy"] for x in r["signals"]}) == 2
    assert r["lifecycle_report"]["series"][0]["status"] == "incomparable_normalized_batches"
    assert r["market_demand_score"] is None and r["source_independence"] == "unknown"


def test_invalid_or_sensitive_imports_and_unknown_source_values():
    with pytest.raises(ValueError, match="outside the observation cutoff"):
        trend.investigate_trend_signals(imported_signals=[signal(observed_at="2026-11-29T12:00:00Z")], as_of=CUT)
    with pytest.raises(ValueError):
        trend.investigate_trend_signals(imported_signals=[signal(coverage_status="unavailable", value=0)], as_of=CUT)
    r = trend.investigate_trend_signals(imported_signals=[signal(coverage_status="unavailable", value=None)], as_of=CUT)
    assert r["signals"][0]["signal"]["value"] is None
    with pytest.raises(ValueError, match="sensitive"):
        trend.investigate_trend_signals(imported_signals=[
            signal(source_url="https://example.org/contact?x=test%40example.org"),
        ], as_of=CUT)


def test_more_than_legacy_lifecycle_series_budget_is_explicit_not_truncated():
    rows = [signal(raw_term=f"term {i}", normalized_term=f"term {i}") for i in range(17)]
    r = trend.investigate_trend_signals(imported_signals=rows, as_of=CUT)
    assert r["signal_count"] == 17 and r["research_report"] is not None
    assert r["lifecycle_status"] == "series_budget_exceeded"
    assert r["lifecycle_series_count"] == 17 and r["lifecycle_report"] is None
    assert r["advanced_comparison"] is None


def test_discussion_adapters_retain_bounded_sampling_and_no_private_body(monkeypatch):
    stamp = datetime.fromisoformat("2026-11-26T10:00:00Z")
    epoch = int(stamp.timestamp())

    def hn_fetch(url, params):
        return 200, {"hits": [{
            "objectID": "12345678", "title": "Python timeout reliability",
            "url": "https://example.org/article", "created_at": stamp.isoformat(),
            "created_at_i": epoch, "points": 1, "num_comments": 2, "_tags": ["story"],
            "story_text": "DO_NOT_RETURN_HN_BODY", "author": "DO_NOT_RETURN_AUTHOR",
        }], "nbHits": 100, "nbPages": 10, "page": 0, "hitsPerPage": 10}

    def stack_fetch(url, params):
        return 200, {"items": [{
            "question_id": 120034567, "title": "Python API timeout", "tags": ["python"],
            "link": "https://stackoverflow.com/questions/120034567/python-api-timeout",
            "creation_date": epoch, "last_activity_date": epoch + 10, "answer_count": 1,
            "is_answered": True, "view_count": 42, "score": 1,
            "body": "DO_NOT_RETURN_STACK_BODY",
        }], "has_more": True, "quota_remaining": 200, "quota_max": 300}

    monkeypatch.setattr(hn, "_fetch", hn_fetch)
    monkeypatch.setattr(stack, "_http_get", stack_fetch)
    r = trend.investigate_trend_signals(execute=True, cache=Cache(), requests=[
        trend.SignalRequest(source="hn", selector="Python timeout"),
        trend.SignalRequest(source="stackoverflow", selector="python", term="timeout"),
    ])
    a, b = r["source_receipts"]
    assert a["status"] == b["status"] == "observed_partial"
    assert a["source_coverage"]["source_total_matches_reported"] == 100
    assert a["source_coverage"]["matching_hits_not_fetched_reported"] == 99
    assert b["source_coverage"]["has_more"] is True
    assert b["source_coverage"]["quota_remaining"] == 200
    assert r["signal_count"] == 2
    assert all(x["signal"]["coverage_status"] == "partial" for x in r["signals"])
    assert "DO_NOT_RETURN" not in json.dumps(r)
    assert r["market_demand_score"] is None


def test_wikimedia_redirect_is_not_silently_substituted(monkeypatch):
    calls = []

    def fetch(url, params):
        calls.append(url)
        return 200, {"query": {"redirects": [{"from": "Python", "to": "Other title"}],
                               "pages": [{"pageid": 123, "ns": 0, "title": "Other title"}]}}

    monkeypatch.setattr(wiki, "_http_get", fetch)
    r = trend.investigate_trend_signals(execute=True, cache=Cache(), requests=[
        trend.SignalRequest(source="wikimedia", selector="Python", project="en.wikipedia.org"),
    ])
    assert len(calls) == 1
    assert r["source_receipts"][0]["status"] == "redirect_requires_canonical_title"
    assert r["status"] == "unavailable" and not r["signals"]


def test_impossible_success_without_cache_or_transport_is_rejected(monkeypatch):
    actual = trend.discover_package_downloads

    def fake(**kwargs):
        plan = actual(**{**kwargs, "execute": False})
        return {**plan, "status": "no_data"} if kwargs["execute"] else plan

    monkeypatch.setattr(trend, "discover_package_downloads", fake)
    r = trend.investigate_trend_signals(execute=True, requests=[
        trend.SignalRequest(source="pypi", selector="pydantic"),
    ])
    assert r["source_receipts"][0]["status"] == "invalid_adapter_receipt"
    assert r["status"] == "unavailable"


def test_context_preflight_rejects_bad_goal_or_future_context_before_adapter_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Adapter dispatch must not run")

    monkeypatch.setattr(trend, "_dispatch", forbidden)
    request = trend.SignalRequest(source="npm", selector="zod")
    with pytest.raises(ValueError, match="research goal"):
        trend.investigate_trend_signals(execute=True, requests=[request], research_goal="invented")
    with pytest.raises(ValueError, match="after cutoff"):
        trend.investigate_trend_signals(execute=True, requests=[request], context_snapshots=[
            {"topic": "zod", "snapshot": {"source": "openalex", "status": "observed",
                                         "retrieved_at": "2026-11-29T12:00:00Z"}},
        ])

