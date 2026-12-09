"""Source observation recency uses only fixed labels and offline fixtures."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from mcp_trendpulse import intelligence_core as core, news, trends_rate_control
from mcp_trendpulse.errors import ProviderRateLimitError
from mcp_trendpulse.provider_health import CATALOG_SOURCES, SOURCES, SourceHealth
from mcp_trendpulse.provider_metrics import ProviderMetrics


def row(health, source, **kwargs):
    return next(r for r in health.snapshot(**kwargs)["sources"] if r["source_id"] == source)


def test_catalog_coverage_and_no_observed_sources_at_start():
    assert CATALOG_SOURCES == {item["id"] for item in core.source_catalog()}
    assert len(SOURCES) == 30
    health = SourceHealth()
    report = health.snapshot()
    assert len(report["sources"]) == 30
    assert all(r["status"] == "no_completion_observed" for r in report["sources"])
    assert not report["provider_health_verified"] and not report["source_data_freshness_verified"]


def test_local_activity_does_not_refresh_completion_recency():
    now = [100.0]
    health = SourceHealth(clock=lambda: now[0])
    health.record("gleif", "observed")
    now[0] += 3600
    for event in ("cache_hit", "cooldown_blocked", "budget_blocked", "local_contention"):
        health.record("gleif", event)
    result = row(health, "gleif")
    assert result["status"] == "stale_last_completion"
    assert result["last_positive_completion_age_seconds"] == 3600
    assert result["last_completion_outcome"] == "observed"
    assert result["outcome_counts"]["cache_hit"] == 1
    health.record("gleif", "http_error")
    result = row(health, "gleif")
    assert result["status"] == "recent_nonpositive_completion"
    assert result["last_positive_completion_age_seconds"] == 3600
    assert result["last_completion_age_seconds"] == 0
    health.record("gleif", "observed")
    assert row(health, "gleif")["status"] == "recent_positive_completion"


def test_invalid_labels_and_clock_regression_are_not_fresh_observations():
    now = [100.0]
    health = SourceHealth(clock=lambda: now[0])
    assert not health.record("https://private.example/?key=sentinel", "observed")
    assert not health.record_catalog("google_trends_http", "observed")
    with pytest.raises(ValueError, match="Unknown source-health outcome"):
        health.record("gleif", "secret query sentinel")
    assert "sentinel" not in str(health.snapshot())
    health.record("gleif", "observed")
    now[0] = 99
    assert row(health, "gleif")["status"] == "completion_age_unknown"
    assert row(health, "gleif")["last_positive_completion_age_seconds"] is None


@pytest.mark.parametrize("threshold", [True, 0, 86401, float("nan")])
def test_invalid_recency_threshold_rejected(threshold):
    with pytest.raises(ValueError, match="recency threshold"):
        SourceHealth().snapshot(max_age_seconds=threshold)


class Response:
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, *_):
        return b'{"data":[{"id":"example"}]}'


def test_real_catalog_boundary_separates_cache_budget_cooldown(monkeypatch, tmp_path):
    health = SourceHealth()
    monkeypatch.setattr(core, "source_health", health)
    calls = []

    class Opener:
        def open(self, request, *, timeout):
            calls.append(request.full_url)
            return Response()

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    store = core.BudgetCache(tmp_path)
    plan = replace(core.plan_source("gleif", keyword="private research sentinel"), budget_per_day=1)
    assert core.collect(plan)["status"] == "planned"
    assert row(health, "gleif")["outcome_counts"] == {}
    assert core.collect(plan, cache=store, fetch=True)["status"] == "observed"
    assert core.collect(plan, cache=store, fetch=True)["cache_hit"] is True
    second = replace(core.plan_source("gleif", keyword="another query"), budget_per_day=1)
    with pytest.raises(core.DailyBudgetExceeded):
        core.collect(second, cache=store, fetch=True)
    store.cool_down("gleif", 60)
    assert core.collect(second, cache=store, fetch=True)["reason"] == "provider_cooldown"
    result = row(health, "gleif")
    assert result["outcome_counts"] == {
        "budget_blocked": 1, "cache_hit": 1, "cooldown_blocked": 1, "observed": 1,
    }
    assert len(calls) == 1
    assert "sentinel" not in str(health.snapshot())


@pytest.mark.parametrize("kind,outcome", [
    ("429", "rate_limited"), ("503", "http_error"), ("transport", "transport_or_decode_error"),
    ("oversize", "invalid_source_shape"),
])
def test_catalog_error_boundary_and_cached_failure_do_not_imply_observation(
    monkeypatch, tmp_path, kind, outcome
):
    health = SourceHealth()
    monkeypatch.setattr(core, "source_health", health)

    class Oversized(Response):
        def read(self, *_):
            return b"x" * (core.MAX_RESPONSE_BYTES + 1)

    class Opener:
        def open(self, request, *, timeout):
            if kind == "transport":
                raise URLError("private failure sentinel")
            if kind == "oversize":
                return Oversized()
            raise HTTPError(request.full_url, int(kind), "private failure sentinel", {}, None)

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    plan = core.plan_source("gleif", keyword="private query sentinel")
    store = core.BudgetCache(tmp_path)
    if kind == "oversize":
        result = core.collect(plan, cache=store, fetch=True)
        assert result["status"] == "invalid_source_shape"
        assert result["failure_class"] == "response_too_large"
        assert core.collect(plan, cache=store, fetch=True)["cache_hit"]
    else:
        assert core.collect(plan, cache=store, fetch=True)["status"] == "unavailable"
        assert core.collect(plan, cache=store, fetch=True)["cache_hit"]
    result = row(health, "gleif")
    assert result["last_completion_outcome"] == outcome
    assert result["last_positive_completion_age_seconds"] is None
    assert result["status"] == "recent_nonpositive_completion"
    assert result["outcome_counts"][outcome] == 1
    assert "sentinel" not in str(health.snapshot())


def test_legacy_transport_and_library_return_have_distinct_evidence_scope(monkeypatch):
    health = SourceHealth()
    monkeypatch.setattr(trends_rate_control, "source_health", health)
    monkeypatch.setattr(news, "source_health", health)
    pacer = trends_rate_control.TrendsRequestPacer(
        delay_provider=lambda: 0, clock=lambda: 10.0, sleeper=lambda _: None,
        jitter=lambda: 0, shared_provider=lambda: None,
    )
    pacer.send(lambda **_: SimpleNamespace(status_code=200))
    assert row(health, "google_trends_http")["last_completion_outcome"] == "http_success"
    pacer.send(lambda **_: SimpleNamespace(status_code=503))
    assert row(health, "google_trends_http")["status"] == "recent_nonpositive_completion"
    assert news._call_google_news(SimpleNamespace(get_news=lambda _: []), "get_news", "private query") == []
    result = row(health, "google_news_gnews")
    assert result["last_completion_outcome"] == "operation_returned"
    assert result["positive_completion_basis"] == "library_operation_returned_not_http_or_payload_validated"

    def limited(_):
        raise ProviderRateLimitError("google_news", "get_news")

    with pytest.raises(ProviderRateLimitError):
        news._call_google_news(SimpleNamespace(get_news=limited), "get_news", "private query")
    assert row(health, "google_news_gnews")["last_completion_outcome"] == "rate_limited"
    assert "private query" not in str(health.snapshot())


@pytest.mark.parametrize("elapsed", [-1, float("nan"), float("inf"), True, "private"])
def test_invalid_latency_cannot_pollute_histogram(elapsed):
    metrics = ProviderMetrics()
    with pytest.raises(ValueError, match="finite and non-negative"):
        metrics.observe_ms("news_feed", elapsed)
    assert metrics.snapshot()["latency_buckets_ms"] == {}



def test_catalog_invalid_projection_records_negative_completion(monkeypatch, tmp_path):
    health = SourceHealth()
    monkeypatch.setattr(core, "source_health", health)

    class Invalid(Response):
        def read(self, *_):
            return b'{"error":"private sentinel"}'

    class Opener:
        def open(self, request, *, timeout):
            return Invalid()

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    plan = core.plan_source("gleif", keyword="sample")
    result = core.collect(plan, cache=core.BudgetCache(tmp_path), fetch=True)
    assert result["status"] == "invalid_source_shape"
    report = row(health, "gleif")
    assert report["last_completion_outcome"] == "invalid_source_shape"
    assert report["last_positive_completion_age_seconds"] is None
    assert "private sentinel" not in str(health.snapshot())


def test_concurrent_recording_keeps_exact_counts_and_fixed_labels():
    health = SourceHealth(clock=lambda: 100.0)

    def record_batch(_):
        for _ in range(100):
            health.record_catalog("gleif", "observed")
            health.record_catalog("gleif", "cache_hit")

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(record_batch, range(4)))
    result = row(health, "gleif")
    assert result["outcome_counts"] == {"cache_hit": 400, "observed": 400}
    assert result["last_positive_completion_age_seconds"] == 0


def test_large_integer_latency_does_not_overflow_finite_check():
    metrics = ProviderMetrics()
    metrics.observe_ms("news_feed", 10 ** 400)
    assert metrics.snapshot()["latency_buckets_ms"] == {"news_feed_gt_20000": 1}
