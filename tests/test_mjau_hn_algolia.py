"""M07 Hacker News Algolia: one-page, source-grounded, zero-network tests."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone, timedelta
from io import BytesIO

import pytest
from click.testing import CliRunner

from mcp_trendpulse import intelligence_hn_algolia as hn
from mcp_trendpulse.cli import cli
from mcp_trendpulse.intelligence_core import BudgetCache

NOW = datetime(2026, 11, 20, 22, 25, tzinfo=timezone.utc)
QUERY = "agent reliability"
STAMP = datetime(2026, 11, 18, 15, tzinfo=timezone.utc)
SOURCE = "hacker_news_algolia"


def story(number=12345678, when=STAMP, *, title="Agent reliability in production", tags=None):
    return {
        "objectID": str(number), "title": title, "url": "https://example.com/thing",
        "created_at": when.isoformat().replace("+00:00", "Z"),
        "created_at_i": int(when.timestamp()),
        "points": 42, "num_comments": 12,
        "_tags": tags if tags is not None else ["story"],
        "story_text": "untrusted_SECRET_BODY",
        "author": "untrusted_secret_author",
    }


def comment(number=22345678, thread=12345678, when=STAMP):
    return {
        "objectID": str(number), "story_id": thread,
        "parent_id": 111,
        "story_title": "Agent reliability in production",
        "comment_text": "sensitive_comment_BODY",
        "created_at": when.isoformat().replace("+00:00", "Z"),
        "created_at_i": int(when.timestamp()),
        "author": "do_not_store_this_user",
        "_tags": ["comment", f"story_{thread}"],
    }


def payload(*hits, total=None, pages=1, cap=10):
    return {
        "hits": list(hits),
        "nbHits": len(hits) if total is None else total,
        "nbPages": pages if hits else 0,
        "hitsPerPage": cap, "page": 0,
        "processingTimeMS": 1,
        "query": QUERY,
    }


class Fetcher:
    def __init__(self, data=None, *, status=200, error=None):
        self.data = data if data is not None else payload(story())
        self.status = status
        self.error = error
        self.calls = []

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        if self.error is not None:
            raise self.error
        return self.status, self.data


def run(tmp_path, client, *, query=QUERY, tag="story", days=14, limit=10):
    return hn.discover_hn_discussions(
        query=query, tag=tag, days=days, limit=limit, execute=True,
        cache=BudgetCache(tmp_path), fetcher=client, observed_at=NOW,
    )


def test_plan_only_never_opens_sqlite_or_fetches(monkeypatch):
    monkeypatch.setattr(hn, "BudgetCache", lambda *_a, **_kw: (
        (_ for _ in ()).throw(AssertionError("Offline plan must never open SQLite"))
    ))
    monkeypatch.setattr(hn, "_fetch", lambda *_a: (
        (_ for _ in ()).throw(AssertionError("Offline plan must never fetch"))
    ))
    out = hn.discover_hn_discussions(query=QUERY, observed_at=NOW)
    assert out["status"] == "planned"
    assert out["source_url"] == hn.URL
    assert out["requests_attempted"] == 0
    assert out["network_performed"] is False
    assert out["signals"] == []
    assert out["source_total_matches_reported"] is None
    assert out["window"]["end_epoch_exclusive"] == int(
        datetime(2026, 11, 20, 22, tzinfo=timezone.utc).timestamp()
    )
    assert out["query_provenance"] == "manual_research_phrase"
    assert out["country"] is None and out["language"] is None


@pytest.mark.parametrize("options", [
    {"query": "agent reliability\nSECRET"},
    {"query": "https://example.com"},
    {"query": "@someone"},
    {"query": "xy"},
    {"query": "a" * 91},
    {"query": " agent reliability"},
    {"query": 8},
    {"tag": "user"},
    {"tag": "(story,comment)"},
    {"days": 0},
    {"days": 31},
    {"days": True},
    {"limit": 0},
    {"limit": 21},
    {"limit": True},
    {"execute": "true"},
])
def test_invalid_inputs_rejected_before_network(options):
    kw = dict(query=QUERY, observed_at=NOW)
    kw.update(options)
    with pytest.raises(ValueError):
        hn.discover_hn_discussions(**kw)


def test_story_source_ids_and_date_sample_not_total_market(tmp_path):
    client = Fetcher(data=payload(
        story(12345678, STAMP),
        story(12345679, STAMP + timedelta(minutes=1), title="How to test AI agents"),
        story(12345680, STAMP + timedelta(days=1), title="Show HN: agent checks"),
        total=137, pages=14,
    ))
    out = run(tmp_path, client)
    assert out["status"] == "observed_partial"
    assert out["source_rows_received"] == 3
    assert out["source_rows_rejected"] == 0
    assert out["source_total_matches_reported"] == 137
    assert out["matching_hits_not_fetched_reported"] == 134
    assert out["source_other_pages_present"] is True
    assert out["summary"]["unit"] == "distinct_story_items"
    assert out["summary"]["observed_items_on_returned_page"] == 3
    assert out["summary"]["distinct_discussion_threads_on_returned_page"] == 3
    assert out["summary"]["distinct_utc_days_on_returned_page"] == 2
    assert out["summary"]["daily_sample_counts"] == [
        {"date": "2026-11-18", "count": 2},
        {"date": "2026-11-19", "count": 1},
    ]
    assert out["summary"]["not_all_hacker_news_items_counted"] is True
    assert out["customer_demand_verified"] is False
    assert len(out["signals"]) == 2
    assert [s["value"] for s in out["signals"]] == [2, 1]
    assert all(s["metric_type"] == "hacker_news_story_mentions" for s in out["signals"])
    assert all(s["metric_unit"] == "stories" for s in out["signals"])
    assert all(s["coverage_status"] == "partial" for s in out["signals"])
    assert all(s["country"] is None and s["language"] is None for s in out["signals"])
    assert all(s["provenance"]["method"] == "public_api" for s in out["signals"])
    assert all(not s["provenance"]["is_observed_search_query"] for s in out["signals"])
    assert all(s["period"]["granularity"] == "daily" for s in out["signals"])
    assert out["requests_attempted"] == 1 and out["network_performed"]
    endpoint, params = client.calls[0]
    assert endpoint == hn.URL
    assert params["query"] == QUERY and params["tags"] == "story"
    assert params["page"] == "0" and params["hitsPerPage"] == "10"
    start, end = out["window"]["start_epoch_inclusive"], out["window"]["end_epoch_exclusive"]
    assert params["numericFilters"] == f"created_at_i>={start},created_at_i<{end}"
    assert not any(k in params for k in ("apikey", "auth", "token"))
    assert "untrusted_SECRET_BODY" not in json.dumps(out)
    assert "untrusted_secret_author" not in json.dumps(out)
    assert len({r["item_id"] for r in out["records"]}) == 3
    assert all(r["hn_url"].startswith("https://news.ycombinator.com/item?id=")
               for r in out["records"])

    hit = run(tmp_path, client)
    assert hit["cache_hit"] is True and hit["requests_attempted"] == 0
    assert hit["network_performed"] is False
    assert hit["summary"] == out["summary"]
    assert hit["signals"] == out["signals"]
    assert len(client.calls) == 1


def test_comment_matches_are_not_story_or_customer_counts(tmp_path):
    comments = payload(
        comment(22345678, 12345678),
        comment(22345679, 12345678, when=STAMP + timedelta(minutes=5)),
        comment(22345680, 12345690, when=STAMP + timedelta(minutes=8)),
    )
    out = run(tmp_path, Fetcher(data=comments), tag="comment")
    assert out["status"] == "observed"
    assert out["kind"] == "comment"
    assert out["summary"]["unit"] == "comment_matches"
    assert out["summary"]["observed_items_on_returned_page"] == 3
    assert out["summary"]["distinct_discussion_threads_on_returned_page"] == 2
    assert out["summary"]["distinct_utc_days_on_returned_page"] == 1
    assert out["signals"] == []  # Do not mislabel comment matches as story counts.
    assert "sensitive_comment_BODY" not in json.dumps(out)
    assert "do_not_store_this_user" not in json.dumps(out)
    repeat = run(tmp_path, Fetcher(error=RuntimeError("NO_NETWORK")), tag="comment")
    assert repeat["status"] == "observed" and repeat["cache_hit"]
    assert repeat["requests_attempted"] == 0


@pytest.mark.parametrize("tag", ["show_hn", "ask_hn"])
def test_launch_and_question_tags_stay_distinct(tmp_path, tag):
    out = run(
        tmp_path,
        Fetcher(data=payload(story(tags=["story", tag]))),
        tag=tag,
    )
    assert out["status"] == "observed"
    assert out["summary"]["unit"] == "distinct_story_items"
    assert len(out["signals"]) == 1
    mismatch = run(
        tmp_path / "mismatch",
        Fetcher(data=payload(story(tags=["story"]))),
        tag=tag,
    )
    assert mismatch["status"] == "invalid_source_shape"
    assert mismatch["signals"] == []


def test_duplicates_are_dropped_and_disclosed(tmp_path):
    out = run(tmp_path, Fetcher(data=payload(story(), story())))
    assert out["status"] == "observed_partial"
    assert out["source_rows_received"] == 2
    assert out["source_rows_rejected"] == 1
    assert out["summary"]["observed_items_on_returned_page"] == 1
    assert out["summary"]["distinct_utc_days_on_returned_page"] == 1
    assert len(out["signals"]) == 1


@pytest.mark.parametrize("tag", ["story", "show_hn", "ask_hn", "comment"])
def test_mixed_story_comment_tags_are_not_evidence(tmp_path, tag):
    if tag == "comment":
        invalid = comment()
        invalid["_tags"].append("story")
        valid = comment(98765433)
    else:
        tags = ["story"] if tag == "story" else ["story", tag]
        invalid = story(tags=[*tags, "comment"])
        valid = story(98765433, tags=tags)

    client = Fetcher(data=payload(invalid, valid))
    out = run(tmp_path, client, tag=tag)
    assert out["status"] == "observed_partial"
    assert out["source_rows_rejected"] == 1
    assert [row["item_id"] for row in out["records"]] == [valid["objectID"]]
    assert out["summary"]["observed_items_on_returned_page"] == 1
    assert [signal["value"] for signal in out["signals"]] == ([] if tag == "comment" else [1])
    cached = run(tmp_path, client, tag=tag)
    assert cached["cache_hit"] and cached["records"] == out["records"]
    assert len(client.calls) == 1


def test_comment_cannot_be_its_own_story(tmp_path):
    invalid = comment(number=12345678, thread=12345678)
    out = run(tmp_path, Fetcher(data=payload(invalid)), tag="comment")
    assert out["status"] == "invalid_source_shape"
    assert out["records"] == [] and out["signals"] == []


def test_cached_self_referential_comment_is_refetched(tmp_path):
    client = Fetcher(data=payload(comment()))
    assert run(tmp_path, client, tag="comment")["status"] == "observed"
    window = hn._observed_scope(tag="comment", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "comment", 10, window)
    db = BudgetCache(tmp_path)
    original = db.cached(key)
    row = original["records"][0]
    db.save(key, {**original, "records": [{**row, "story_id": row["item_id"]}]}, hn.CACHE_TTL_SECONDS)
    out = run(tmp_path, client, tag="comment")
    assert out["cache_hit"] is False
    assert out["records"][0]["story_id"] == str(comment()["story_id"])
    assert len(client.calls) == 2


@pytest.mark.parametrize("status", [[], {}, ["observed"], {"value": "observed"}])
def test_cached_non_string_status_is_refetched(tmp_path, status):
    client = Fetcher()
    original = run(tmp_path, client)
    assert original["status"] == "observed"
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "story", 10, window)
    db = BudgetCache(tmp_path)
    db.save(key, {**db.cached(key), "status": status}, hn.CACHE_TTL_SECONDS)

    refreshed = run(tmp_path, client)
    assert refreshed["status"] == "observed" and not refreshed["cache_hit"]
    assert refreshed["records"] == original["records"]
    assert len(client.calls) == 2
    assert run(tmp_path, client)["cache_hit"] is True
    assert len(client.calls) == 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("tag", ["story", "comment"])
def test_conflicting_item_ids_are_excluded_independent_of_order(tmp_path, reverse, tag):
    if tag == "story":
        first = story()
        conflict = story(when=STAMP + timedelta(days=1))
        valid = story(98765432)
    else:
        first = comment()
        conflict = comment(thread=98765432)
        valid = comment(98765433)
    pair = [first, conflict]
    if reverse:
        pair.reverse()
    client = Fetcher(data=payload(*pair, first, valid))
    out = run(tmp_path, client, tag=tag)
    assert out["status"] == "observed_partial"
    assert out["source_rows_received"] == 4
    assert out["source_rows_rejected"] == 3
    assert [row["item_id"] for row in out["records"]] == [valid["objectID"]]
    assert out["summary"]["observed_items_on_returned_page"] == 1
    assert out["summary"]["distinct_discussion_threads_on_returned_page"] == 1
    cached = run(tmp_path, client, tag=tag)
    assert cached["cache_hit"] and cached["records"] == out["records"]
    assert cached["signals"] == out["signals"]
    assert len(client.calls) == 1


@pytest.mark.parametrize("tag", ["story", "comment"])
def test_non_ascii_item_or_thread_ids_never_become_evidence(tmp_path, tag):
    invalid = story("1\u0662") if tag == "story" else comment(thread="1\u0662")
    out = run(tmp_path, Fetcher(data=payload(invalid)), tag=tag)
    assert out["status"] == "invalid_source_shape"
    assert out["records"] == [] and out["signals"] == []


def test_cached_non_ascii_item_id_is_not_trusted(tmp_path):
    client = Fetcher()
    assert run(tmp_path, client)["status"] == "observed"
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "story", 10, window)
    db = BudgetCache(tmp_path)
    original = db.cached(key)
    row = {**original["records"][0], "item_id": "1\u0662", "story_id": "1\u0662",
           "hn_url": "https://news.ycombinator.com/item?id=1\u0662"}
    db.save(key, {**original, "records": [row]}, hn.CACHE_TTL_SECONDS)
    out = run(tmp_path, client)
    assert out["cache_hit"] is False
    assert [row["item_id"] for row in out["records"]] == [story()["objectID"]]
    assert len(client.calls) == 2


def test_missing_engagement_counters_are_not_zero(tmp_path):
    record = story()
    record["points"] = None
    record.pop("num_comments")
    out = run(tmp_path, Fetcher(data=payload(record)))
    assert out["status"] == "observed"
    assert out["records"][0]["points"] is None
    assert out["records"][0]["num_comments"] is None


def test_missing_and_out_of_scope_rows_do_not_invent_activity(tmp_path):
    old = story(33333333, NOW - timedelta(days=50))
    wrong = story(44444444)
    wrong["_tags"] = ["comment"]
    bad_timestamp = story(55555555)
    bad_timestamp["created_at"] = "2026-11-20T22:25:00Z"
    data = payload(story(), old, wrong, bad_timestamp)
    out = run(tmp_path, Fetcher(data=data))
    assert out["status"] == "observed_partial"
    assert out["source_rows_received"] == 4
    assert out["source_rows_rejected"] == 3
    assert len(out["records"]) == 1
    assert len(out["signals"]) == 1


def test_invalid_source_scope_or_envelope_not_treated_as_no_data(tmp_path):
    shapes = [
        {"hits": "PRIVATE", "nbHits": 1, "nbPages": 1, "page": 0, "hitsPerPage": 10},
        {"hits": [], "nbHits": 5, "nbPages": 2, "page": 0, "hitsPerPage": 10},
        {"hits": [story()], "nbHits": 1, "nbPages": 1, "page": 1, "hitsPerPage": 10},
        {"hits": [story()], "nbHits": 1, "nbPages": 1, "page": 0, "hitsPerPage": 99},
        {"hits": [story()], "nbHits": "1", "nbPages": 1, "page": 0, "hitsPerPage": 10},
        {"hits": [story()] * 11, "nbHits": 11, "nbPages": 2, "page": 0, "hitsPerPage": 10},
        {"error": {"message": "PRIVATE_API_ERROR"}},
    ]
    for i, data in enumerate(shapes):
        out = run(tmp_path / str(i), Fetcher(data=data))
        assert out["status"] == "invalid_source_shape"
        assert out["records"] == [] and out["signals"] == []
        assert "PRIVATE" not in repr(out)


def test_empty_page_is_unknown_coverage_not_zero_demand(tmp_path):
    out = run(tmp_path, Fetcher(data=payload()))
    assert out["status"] == "no_data"
    assert out["summary"]["observed_items_on_returned_page"] == 0
    assert out["signals"] == []
    assert out["customer_demand_verified"] is False
    assert out["source_total_matches_reported"] == 0
    assert out["search_volume_verified"] is False


def test_empty_page_with_additional_pages_is_not_no_data(tmp_path):
    client = Fetcher(data={**payload(), "nbPages": 2})
    out = run(tmp_path, client)
    assert out["status"] == "invalid_source_shape"
    assert out["signals"] == []
    client.data = payload()
    refreshed = run(tmp_path, client)
    assert refreshed["status"] == "no_data" and not refreshed["cache_hit"]
    assert len(client.calls) == 2


@pytest.mark.parametrize("tag", ["story", "comment"])
def test_positive_hits_with_zero_pages_are_not_evidence(tmp_path, tag):
    hit = story() if tag == "story" else comment()
    client = Fetcher(data=payload(hit, pages=0))
    out = run(tmp_path, client, tag=tag)
    assert out["status"] == "invalid_source_shape"
    assert out["records"] == [] and out["signals"] == []

    client.data = payload(hit)
    refreshed = run(tmp_path, client, tag=tag)
    assert refreshed["status"] == "observed" and not refreshed["cache_hit"]
    assert len(client.calls) == 2
    assert run(tmp_path, client, tag=tag)["cache_hit"] is True


def test_legacy_cache_without_page_count_is_not_replayed(tmp_path, monkeypatch):
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    legacy_payload = json.dumps(
        ["mjau_m07_v3", QUERY.casefold(), "story", 10, window],
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    )
    legacy_key = "mjau_hn:" + hashlib.sha256(legacy_payload.encode("utf-8")).hexdigest()
    client = Fetcher()
    with monkeypatch.context() as legacy:
        legacy.setattr(hn, "_key", lambda *_args: legacy_key)
        assert run(tmp_path, client)["status"] == "observed"
    assert BudgetCache(tmp_path).cached(legacy_key) is not None

    refreshed = run(tmp_path, client)
    assert refreshed["status"] == "observed" and not refreshed["cache_hit"]
    assert len(client.calls) == 2
    assert run(tmp_path, client)["cache_hit"] is True


def test_cached_empty_page_with_additional_pages_is_refetched(tmp_path):
    client = Fetcher(data=payload())
    assert run(tmp_path, client)["status"] == "no_data"
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "story", 10, window)
    db = BudgetCache(tmp_path)
    db.save(key, {**db.cached(key), "source_other_pages_present": True}, hn.CACHE_TTL_SECONDS)

    refreshed = run(tmp_path, client)
    assert refreshed["status"] == "no_data" and not refreshed["cache_hit"]
    assert refreshed["source_other_pages_present"] is False
    assert len(client.calls) == 2
    assert run(tmp_path, client)["cache_hit"] is True


@pytest.mark.parametrize(("code", "expected"), [
    (401, "provider_unavailable"), (403, "provider_unavailable"),
    (429, "provider_rate_limited"), (503, "provider_rate_limited"),
    (500, "provider_unavailable"), (302, "provider_unavailable"),
])
def test_failure_cooldown_and_no_raw_error_leak(tmp_path, code, expected):
    client = Fetcher(status=code, data={"token": "PRIVATE_PROVIDER_DATA"})
    out = run(tmp_path, client)
    assert out["status"] == expected
    assert len(client.calls) == 1
    assert "PRIVATE_PROVIDER_DATA" not in json.dumps(out)
    if code in (429, 503):
        new_client = Fetcher()
        blocked = run(tmp_path, new_client, query="different test term")
        assert blocked["status"] == "provider_cooldown"
        assert blocked["requests_attempted"] == 0
        assert new_client.calls == []


def test_upstream_exception_does_not_leak_authenticated_urls(tmp_path):
    out = run(tmp_path, Fetcher(error=RuntimeError(
        "Unauthorized https://private.domain.example?token=SECRET"
    )))
    assert out["status"] == "provider_unavailable"
    assert out["requests_attempted"] == 1
    assert "SECRET" not in repr(out)
    assert "private.domain" not in repr(out)


def test_shared_daily_limit_with_one_request_per_uncached_query(tmp_path):
    client = Fetcher(data=payload())
    for i in range(hn.UTC_DAILY_REQUEST_CAP):
        out = run(tmp_path, client, query=f"agent reliability subject {i}")
        assert out["status"] == "no_data"
    assert len(client.calls) == hn.UTC_DAILY_REQUEST_CAP
    blocked = run(tmp_path, client, query="unseen new investigation")
    assert blocked["status"] == "local_daily_budget_exhausted"
    assert blocked["requests_attempted"] == 0
    assert len(client.calls) == hn.UTC_DAILY_REQUEST_CAP


def test_cache_metadata_redaction_and_tamper_fail_closed(tmp_path):
    client = Fetcher(data=payload(story()))
    first = run(tmp_path, client)
    assert first["status"] == "observed"
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "story", 10, window)
    db = BudgetCache(tmp_path)
    original = db.cached(key)
    assert isinstance(original, dict)
    db.save(key, {**original, "private_token": "SHOULD_NEVER_SHOW"},
            hn.CACHE_TTL_SECONDS)
    cached = run(tmp_path, client)
    assert cached["cache_hit"] and cached["requests_attempted"] == 0
    assert "SHOULD_NEVER_SHOW" not in repr(cached)

    db.save(key, {**original, "records": [
        {"item_id": "INVALID", "token": "DONT_EXPOSE"},
    ]}, hn.CACHE_TTL_SECONDS)
    for i in range(hn.UTC_DAILY_REQUEST_CAP - 1):
        db.reserve(SOURCE, hn.UTC_DAILY_REQUEST_CAP)
    other = Fetcher()
    blocked = run(tmp_path, other)
    assert blocked["status"] == "local_daily_budget_exhausted"
    assert blocked["requests_attempted"] == 0
    assert other.calls == []
    assert "DONT_EXPOSE" not in repr(blocked)


def test_cache_fail_closed_on_storage_unavailable():
    class Broken:
        def cached(self, *_args):
            raise OSError("SECRET path")
    client = Fetcher()
    result = hn.discover_hn_discussions(
        query=QUERY, execute=True, observed_at=NOW,
        cache=Broken(), fetcher=client,
    )
    assert result["status"] == "local_budget_unavailable"
    assert result["requests_attempted"] == 0
    assert client.calls == []
    assert "SECRET" not in repr(result)


@pytest.mark.parametrize("field", ["observed_at", "created_at"])
@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_cached_timestamp_utc_overflow_is_refetched(tmp_path, field, stamp):
    client = Fetcher()
    first = run(tmp_path, client)
    assert first["status"] == "observed"
    window = hn._observed_scope(tag="story", days=14, limit=10, observed_at=NOW)
    key = hn._key(QUERY, "story", 10, window)
    db = BudgetCache(tmp_path)
    original = db.cached(key)
    if field == "observed_at":
        original[field] = stamp
    else:
        original["records"][0][field] = stamp
    db.save(key, original, hn.CACHE_TTL_SECONDS)

    refreshed = run(tmp_path, client)
    assert refreshed["status"] == "observed"
    assert refreshed["cache_hit"] is False
    assert refreshed["requests_attempted"] == 1
    assert refreshed["records"] == first["records"]
    assert refreshed["signals"] == first["signals"]
    assert len(client.calls) == 2
    assert run(tmp_path, client)["cache_hit"] is True


def test_transport_single_fixed_host_no_proxy_no_redirect_and_bounded_body(monkeypatch):
    import requests

    class Stream:
        def __init__(self, body):
            self.stream = BytesIO(body)
        def read(self, maximum, decode_content=False):
            assert maximum == hn.MAX_RESPONSE_BYTES + 1
            return self.stream.read(maximum)

    class Response:
        status_code = 200
        headers = {"Content-Type": "application/json"}
        raw = Stream(b'{"hits":[]}')
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return None

    sessions = []

    class Session:
        trust_env = True
        def __init__(self):
            sessions.append(self)
        def get(self, url, *, params, stream, allow_redirects, timeout, headers):
            assert url == hn.URL and self.trust_env is False
            assert params["page"] == "0"
            assert not allow_redirects and stream
            assert timeout == (5, 12)
            assert "github.com/AKzar1el/mcp-trendpulse" in headers["User-Agent"]
            return Response()
        def close(self):
            self.closed = True

    monkeypatch.setattr(requests, "Session", Session)
    http, data = hn._fetch(hn.URL, {"page": "0"})
    assert http == 200 and data == {"hits": []}
    assert sessions[-1].closed
    Response.raw = Stream(b"X" * (hn.MAX_RESPONSE_BYTES + 1))
    with pytest.raises(hn.ResponseTooLarge):
        hn._fetch(hn.URL, {"page": "0"})
    assert sessions[-1].closed
    with pytest.raises(ValueError):
        hn._fetch("https://hn.algolia.com.evil.tld/api/v1/search_by_date", {})


def test_cli_preview_never_fetches_and_invalid_tag_refused():
    runner = CliRunner()
    preview = runner.invoke(cli, [
        "intelligence", "hn-discussions", "--query", QUERY,
        "--tag", "story", "--days", "14", "--limit", "10", "--format", "json",
    ])
    assert preview.exit_code == 0, preview.output
    body = json.loads(preview.output)
    assert body["status"] == "planned"
    assert body["network_performed"] is False
    assert body["requests_attempted"] == 0
    bad = runner.invoke(cli, [
        "intelligence", "hn-discussions", "--query", QUERY,
        "--tag", "author_foo", "--format", "json",
    ])
    assert bad.exit_code != 0
    assert "invalid" in bad.output.lower()


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("save_file", [False, True])
def test_cli_signal_export_feeds_offline_research(tmp_path, monkeypatch, partial, save_file):
    client = Fetcher(payload(story(), total=11 if partial else 1,
                             pages=2 if partial else 1))
    discover = hn.discover_hn_discussions
    store = BudgetCache(tmp_path / "cache")
    monkeypatch.setattr(hn, "discover_hn_discussions", lambda **kwargs: discover(
        **kwargs, observed_at=NOW, cache=store, fetcher=client,
    ))
    runner = CliRunner()
    args = ["intelligence", "hn-discussions", "--query", QUERY,
            "--execute", "--format", "signals-json"]
    evidence = tmp_path / "signals.json"
    options = ["--output-file", str(evidence)] if save_file else []
    exported = runner.invoke(cli, [*args, *options])
    assert exported.exit_code == 0, exported.output
    if save_file:
        assert not exported.stdout
        data = json.loads(evidence.read_bytes().decode("utf-8"))
    else:
        data = json.loads(exported.stdout)
        evidence.write_text(exported.stdout, encoding="utf-8")
    assert set(data) == {"signals"}
    assert len(data["signals"]) == 1
    signal = data["signals"][0]
    assert signal["source_id"] == SOURCE
    assert signal["metric_unit"] == "stories" and signal["value"] == 1
    assert signal["coverage_status"] == "partial"
    assert signal["provenance"]["is_observed_search_query"] is False
    assert signal["country"] is None and signal["language"] is None
    assert "untrusted_SECRET_BODY" not in exported.stdout
    assert json.loads(runner.invoke(cli, args).stdout) == data
    full = runner.invoke(cli, [*args[:-1], "json"])
    assert full.exit_code == 0, full.output
    report = json.loads(full.stdout)
    assert report["status"] == ("observed_partial" if partial else "observed")
    assert report["signals"] == data["signals"]
    assert json.loads(evidence.read_bytes().decode("utf-8")) == data
    original = evidence.read_bytes()
    assert runner.invoke(cli, [*args, "--output-file", str(evidence)]).exit_code != 0
    assert evidence.read_bytes() == original
    result = runner.invoke(cli, ["intelligence", "research-report", "--input",
                                str(evidence), "--format", "json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert len(report["developer_problem_evidence"]) == 1
    assert report["developer_problem_evidence"][0]["metric_unit"] == "stories"
    assert report["observed_query_candidates"] == []
    assert report["market_demand_score"] is None
    assert report["search_volume_estimate"] is None
    assert report["network_performed"] is False
    assert report["sqlite_or_quotas_modified"] is False
    assert len(client.calls) == 1


def test_cli_export_preserves_exact_hn_sample_scope(tmp_path, monkeypatch):
    # All four samples have the same term, observed time, date and count.
    # Their tag, window or page limit must keep them distinct in M14.
    clients = {
        10: Fetcher(payload(story(tags=["story", "show_hn"]))),
        5: Fetcher(payload(story(), cap=5)),
    }
    discover = hn.discover_hn_discussions
    store = BudgetCache(tmp_path / "cache")
    monkeypatch.setattr(hn, "discover_hn_discussions", lambda **kwargs: discover(
        **kwargs, observed_at=NOW, cache=store, fetcher=clients[kwargs["limit"]],
    ))
    runner = CliRunner()
    base = ["intelligence", "hn-discussions", "--query", QUERY,
            "--execute", "--format", "signals-json"]
    signals = []
    for options in ([], ["--tag", "show_hn"], ["--days", "7"], ["--limit", "5"]):
        result = runner.invoke(cli, [*base, *options])
        assert result.exit_code == 0, result.output
        signals.extend(json.loads(result.stdout)["signals"])
        assert runner.invoke(cli, [*base, *options]).stdout == result.stdout
    assert len(signals) == 4
    assert len({signal["sampling_scope"] for signal in signals}) == 4
    evidence = tmp_path / "scopes.json"
    evidence.write_text(json.dumps({"signals": signals}), encoding="utf-8")
    result = runner.invoke(cli, ["intelligence", "research-report", "--input",
                                str(evidence), "--format", "json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["deduplicated_source_records"] == 4
    assert len(report["developer_problem_evidence"]) == 4
    assert all(not group["source_metric_values_summed"]
               for group in report["developer_problem_evidence"])
    assert sum(len(client.calls) for client in clients.values()) == 4


@pytest.mark.parametrize("client,status", [
    (Fetcher(payload()), "no_data"),
    (Fetcher(status=429), "provider_rate_limited"),
])
def test_cli_signal_export_refuses_preview_and_unavailable_data(tmp_path, monkeypatch, client, status):
    discover = hn.discover_hn_discussions
    monkeypatch.setattr(hn, "discover_hn_discussions", lambda **kwargs: discover(
        **kwargs, observed_at=NOW, cache=BudgetCache(tmp_path), fetcher=client,
    ))
    runner = CliRunner()
    args = ["intelligence", "hn-discussions", "--query", QUERY,
            "--format", "signals-json"]
    preview = runner.invoke(cli, args)
    assert preview.exit_code != 0 and not preview.stdout
    assert "--execute" in preview.stderr
    comments = runner.invoke(cli, [*args, "--tag", "comment", "--execute"])
    assert comments.exit_code != 0 and not comments.stdout
    assert "comment" in comments.stderr.lower()
    assert not client.calls
    unavailable = runner.invoke(cli, [*args, "--execute"])
    assert unavailable.exit_code != 0 and not unavailable.stdout
    assert status in unavailable.stderr
