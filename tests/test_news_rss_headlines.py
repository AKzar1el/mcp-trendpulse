import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mcp_trendpulse import news, providers, server
from mcp_trendpulse.rss_review import review_saved_rss_headlines


GOOGLE_LINK = "https://news.google.com/rss/articles/CBMTest"
NOW = datetime(2026, 10, 25, 2, 40, tzinfo=timezone.utc)


async def test_rss_headlines_are_labeled_filtered_and_never_extracted(monkeypatch):
    rows = [
        {
            "title": "AI &amp; Discovery",
            "url": GOOGLE_LINK,
            "published date": "Sun, 25 Oct 2026 01:30:00 GMT",
            "publisher": {"title": "Publisher &amp; Co"},
            "description": "A feed teaser is not article text",
        },
        {"title": "duplicate", "url": GOOGLE_LINK, "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "stale", "url": "https://news.google.com/rss/articles/stale", "published date": "Mon, 20 Oct 2025 00:00:00 GMT"},
        {"title": "future", "url": "https://news.google.com/rss/articles/future", "published date": "Sun, 25 Oct 2026 04:00:00 GMT"},
        {"title": "bad domain", "url": "https://evil.example/rss/articles/fake", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "no date", "url": "https://news.google.com/rss/articles/undated"},
        {"title": "bad path", "url": "https://news.google.com/news/fake", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
    ]
    operation = AsyncMock(return_value=rows)
    forbidden_download = AsyncMock(side_effect=AssertionError("article extraction forbidden"))
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", operation)
    monkeypatch.setattr(news, "download_article", forbidden_download)

    result = await news.get_rss_headlines_by_keyword("OpenAI", period=2, max_results=10, now=NOW)
    assert len(result) == 1
    assert result[0]["title"] == "AI & Discovery"
    assert result[0]["url"] == GOOGLE_LINK
    assert result[0]["meta_site_name"] == "Publisher & Co"
    assert result[0]["meta_data"] == {
        "content_level": "rss_headline_only",
        "source": "google_news_rss",
    }
    assert result[0]["publish_date"].startswith("2026-10-25T01:30:00")
    assert "text" not in result[0] and "summary" not in result[0]
    forbidden_download.assert_not_awaited()
    operation.assert_awaited_once()


async def test_rss_headlines_limit_after_validity_filter(monkeypatch):
    rows = [
        {"title": "A", "url": "https://news.google.com/rss/articles/A", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "B", "url": "https://news.google.com/rss/articles/B", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
    ]
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", AsyncMock(return_value=rows))
    result = await news.get_rss_headlines_by_keyword("OpenAI", period=1, max_results=1, now=NOW)
    assert [item["title"] for item in result] == ["A"]


async def test_rss_headlines_skip_dates_outside_representable_utc(monkeypatch):
    base = "https://news.google.com/rss/articles/"
    rows = [
        {"title": "Too early", "url": base + "early", "published date": "0001-01-01T00:00:00+01:00"},
        {"title": "Too late", "url": base + "late", "published date": "9999-12-31T23:59:59-01:00"},
        {"title": "Valid", "url": GOOGLE_LINK, "published date": "2026-10-25T02:30:00+01:00"},
    ]
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", AsyncMock(return_value=rows))

    result = await news.get_rss_headlines_by_keyword("AI", period=1, max_results=1, now=NOW)
    assert [row["title"] for row in result] == ["Valid"]
    assert result[0]["publish_date"] == "2026-10-25T01:30:00+00:00"


async def test_rss_headlines_reject_unrepresentable_reference_time_before_provider_call(monkeypatch):
    operation = AsyncMock()
    monkeypatch.setattr(news, "_call_google_news_async", operation)
    with pytest.raises(ValueError, match="reference time"):
        await news.get_rss_headlines_by_keyword(
            "AI", now=datetime.fromisoformat("9999-12-31T23:59:59-01:00"),
        )
    operation.assert_not_awaited()


async def test_rss_headlines_default_reference_time_is_after_provider_fetch(monkeypatch):
    fetched = False

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert fetched, "Reference time must be measured after the feed is retrieved"
            return NOW

    async def fetch(*args, **kwargs):
        nonlocal fetched
        fetched = True
        return [{"title": "Valid", "url": GOOGLE_LINK, "published date": "2026-10-25T02:39:59Z"}]

    monkeypatch.setattr(news, "datetime", Clock)
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", fetch)

    result = await news.get_rss_headlines_by_keyword("AI", period=1, max_results=1)
    assert [row["title"] for row in result] == ["Valid"]


async def test_rss_headlines_skip_noncanonical_provider_urls_and_preserve_good_rows(monkeypatch):
    explicit_443 = "https://news.google.com:443/rss/articles/explicit"
    rows = [
        {"title": "Malformed IPv6", "url": "https://[broken/rr", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Malformed port", "url": "https://news.google.com:abc/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Empty port", "url": "https://news.google.com:/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Out-of-range port", "url": "https://news.google.com:99999/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Unexpected port", "url": "https://news.google.com:8080/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Off-origin", "url": "https://example.invalid/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Lookalike host", "url": "https://news.google.com.evil.invalid/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Plain HTTP", "url": "http://news.google.com/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Credential-bearing", "url": "https://user:pass@news.google.com/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Wrong path", "url": "https://news.google.com/news/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Fragment", "url": "https://news.google.com/rss/articles/bad#fragment", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Whitespace", "url": " https://news.google.com/rss/articles/bad", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Backslash", "url": "https://news.google.com/rss/articles/bad\\evil", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "C1 control", "url": "https://news.google.com/rss/articles/bad?x=\u0080", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Surrogate", "url": "https://news.google.com/rss/articles/bad?x=\ud800", "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Valid feed entry", "url": GOOGLE_LINK, "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
        {"title": "Valid explicit 443", "url": explicit_443, "published date": "Sun, 25 Oct 2026 01:30:00 GMT"},
    ]
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", AsyncMock(return_value=rows))

    result = await news.get_rss_headlines_by_keyword("OpenAI", period=1, max_results=20, now=NOW)

    assert [item["title"] for item in result] == ["Valid feed entry", "Valid explicit 443"]
    assert [item["url"] for item in result] == [GOOGLE_LINK, explicit_443]


async def test_live_rss_headlines_round_trip_through_saved_evidence_review(monkeypatch):
    base = "https://news.google.com/rss/articles/"
    published = "Sun, 25 Oct 2026 01:30:00 GMT"
    rows = [
        {"title": "Bad\u0080title", "url": base + "badcontrol", "published date": published},
        {"title": "Bad\ud800title", "url": base + "badsurrogate", "published date": published},
        {"title": "Bad&#x2028;title", "url": base + "badentity", "published date": published},
        {"title": "A" * 501, "url": base + "longtitle", "published date": published},
        {"title": "Oversized URL", "url": base + "x" * 2048, "published date": published},
        {"title": "Valid &amp; useful", "url": base + "good", "published date": published,
         "publisher": {"title": "Unsafe\u009bpublisher"}},
        {"title": "Valid second", "url": base + "second", "published date": published,
         "publisher": {"title": "P" * 201}},
        {"title": "Valid third", "url": base + "third", "published date": published,
         "publisher": {"title": "Publisher &amp; Co"}},
    ]
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", AsyncMock(return_value=rows))

    result = await news.get_rss_headlines_by_keyword("AI", period=1, max_results=10, now=NOW)
    assert [row["title"] for row in result] == ["Valid & useful", "Valid second", "Valid third"]
    assert [row["meta_site_name"] for row in result] == [None, None, "Publisher & Co"]
    capture = {"schema_version": 1, "source": "google_news_rss", "content_level": "rss_headline_only",
               "count": len(result), "headlines": [
                   {"title": row["title"], "url": row["url"], "publisher": row["meta_site_name"],
                    "publish_date": row["publish_date"]} for row in result
               ]}
    report, needs_attention = review_saved_rss_headlines(json.dumps(capture).encode(), output_format="json")
    assert needs_attention
    assert json.loads(report)["summary"]["missing_publishers"] == 2


async def test_rss_headlines_reject_blank_keyword_without_provider_call(monkeypatch):
    operation = AsyncMock()
    monkeypatch.setattr(news, "_call_google_news_async", operation)
    with pytest.raises(ValueError):
        await news.get_rss_headlines_by_keyword("   ")
    operation.assert_not_awaited()


async def test_rss_headlines_server_is_explicit_metadata_only(monkeypatch):
    provider = SimpleNamespace(
        get_rss_headlines_by_keyword=AsyncMock(return_value=[{
            "title": "A headline",
            "url": GOOGLE_LINK,
            "publish_date": "2026-10-25T01:30:00+00:00",
            "meta_site_name": "Example publisher",
            "meta_data": {"source": "google_news_rss", "content_level": "rss_headline_only"},
        }]),
    )
    monkeypatch.setattr(server, "get_provider_set", lambda: SimpleNamespace(news=provider))
    forbidden_summary = AsyncMock(side_effect=AssertionError("summary is forbidden"))
    monkeypatch.setattr(server, "summarize_articles", forbidden_summary)
    monkeypatch.setattr(server, "_article_to_output", Mock(side_effect=AssertionError("article fields should not be touched")))
    result = await server.get_news_by_keyword(
        None, keyword="OpenAI", period=1, max_results=4, headlines_only=True
    )
    assert len(result) == 1
    assert result[0].title == "A headline"
    assert result[0].url == GOOGLE_LINK
    assert result[0].meta_data["content_level"] == "rss_headline_only"
    assert result[0].text is None and result[0].summary is None
    forbidden_summary.assert_not_awaited()
    provider.get_rss_headlines_by_keyword.assert_awaited_once_with(
        keyword="OpenAI", period=1, max_results=4
    )


async def test_community_adapter_forwards_rss_only(monkeypatch):
    operation = AsyncMock(return_value=[])
    monkeypatch.setattr(news, "get_rss_headlines_by_keyword", operation)
    adapter = providers.CommunityNewsProvider()
    assert await adapter.get_rss_headlines_by_keyword("OpenAI", period=2, max_results=3) == []
    operation.assert_awaited_once_with(keyword="OpenAI", period=2, max_results=3)


async def test_topic_rss_headlines_are_labeled_and_never_download(monkeypatch):
    feed = AsyncMock(return_value=[{
        "title": "Latest &amp; Technology",
        "url": GOOGLE_LINK,
        "published date": "Sun, 25 Oct 2026 01:30:00 GMT",
        "publisher": {"title": "Tech Publisher"},
    }])
    forbidden = AsyncMock(side_effect=AssertionError("article extraction forbidden"))
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", feed)
    monkeypatch.setattr(news, "download_article", forbidden)
    rows = await news.get_rss_headlines_by_topic("technology", period=2, max_results=3, now=NOW)
    assert len(rows) == 1
    assert rows[0]["title"] == "Latest & Technology"
    assert rows[0]["url"] == GOOGLE_LINK
    assert rows[0]["meta_data"]["content_level"] == "rss_headline_only"
    assert "text" not in rows[0] and "summary" not in rows[0]
    assert feed.await_args.args[1:] == ("get_news_by_topic", "TECHNOLOGY")
    forbidden.assert_not_awaited()


async def test_topic_rss_rejects_unknown_topic_before_fetch(monkeypatch):
    feed = AsyncMock()
    monkeypatch.setattr(news, "_call_google_news_async", feed)
    with pytest.raises(ValueError, match="Unsupported news topic"):
        await news.get_rss_headlines_by_topic("invented-topic")
    feed.assert_not_awaited()


async def test_topic_headline_only_server_skips_article_and_summary(monkeypatch):
    provider = SimpleNamespace(get_rss_headlines_by_topic=AsyncMock(return_value=[{
        "title": "Technology report",
        "url": GOOGLE_LINK,
        "publish_date": "2026-10-25T01:30:00+00:00",
        "meta_site_name": "Tech Publisher",
        "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"},
    }]))
    monkeypatch.setattr(server, "get_provider_set", lambda: SimpleNamespace(news=provider))
    summary = AsyncMock(side_effect=AssertionError("summary must not run"))
    monkeypatch.setattr(server, "summarize_articles", summary)
    monkeypatch.setattr(server, "_article_to_output", Mock(side_effect=AssertionError("article fields must not change")))
    result = await server.get_news_by_topic(None, topic="TECHNOLOGY", period=1, max_results=2, headlines_only=True)
    assert len(result) == 1
    assert result[0].title == "Technology report"
    assert result[0].meta_data["content_level"] == "rss_headline_only"
    assert result[0].text is None and result[0].summary is None
    provider.get_rss_headlines_by_topic.assert_awaited_once_with(topic="TECHNOLOGY", period=1, max_results=2)
    summary.assert_not_awaited()


async def test_community_adapter_forwards_topic_rss_only(monkeypatch):
    fn = AsyncMock(return_value=[])
    monkeypatch.setattr(news, "get_rss_headlines_by_topic", fn)
    assert await providers.CommunityNewsProvider().get_rss_headlines_by_topic("TECHNOLOGY", period=2, max_results=3) == []
    fn.assert_awaited_once_with(topic="TECHNOLOGY", period=2, max_results=3)


async def test_top_news_rss_headlines_no_query_argument_and_no_extraction(monkeypatch):
    feed = AsyncMock(return_value=[{
        "title": "World &amp; research",
        "url": GOOGLE_LINK,
        "published date": "Sun, 25 Oct 2026 01:30:00 GMT",
        "publisher": {"title": "News publisher"},
    }])
    forbidden_download = AsyncMock(side_effect=AssertionError("article extraction forbidden"))
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: object())
    monkeypatch.setattr(news, "_call_google_news_async", feed)
    monkeypatch.setattr(news, "download_article", forbidden_download)
    rows = await news.get_rss_headlines_for_top_news(period=2, max_results=3, now=NOW)
    assert len(rows) == 1
    assert rows[0]["title"] == "World & research"
    assert rows[0]["url"] == GOOGLE_LINK
    assert rows[0]["meta_data"]["content_level"] == "rss_headline_only"
    assert "text" not in rows[0] and "summary" not in rows[0]
    assert feed.await_args.args[1:] == ("get_top_news",)
    forbidden_download.assert_not_awaited()


async def test_top_news_headline_only_server_skips_article_and_summary(monkeypatch):
    provider = SimpleNamespace(get_rss_headlines_for_top_news=AsyncMock(return_value=[{
        "title": "World research",
        "url": GOOGLE_LINK,
        "publish_date": "2026-10-25T01:30:00+00:00",
        "meta_site_name": "Publisher",
        "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"},
    }]))
    monkeypatch.setattr(server, "get_provider_set", lambda: SimpleNamespace(news=provider))
    summary = AsyncMock(side_effect=AssertionError("summary must not run"))
    monkeypatch.setattr(server, "summarize_articles", summary)
    monkeypatch.setattr(server, "_article_to_output", Mock(side_effect=AssertionError("article fields must not change")))
    result = await server.get_top_news(None, period=1, max_results=2, headlines_only=True)
    assert len(result) == 1
    assert result[0].title == "World research"
    assert result[0].text is None and result[0].summary is None
    assert result[0].meta_data["content_level"] == "rss_headline_only"
    provider.get_rss_headlines_for_top_news.assert_awaited_once_with(period=1, max_results=2)
    summary.assert_not_awaited()


async def test_community_adapter_forwards_top_news_rss_only(monkeypatch):
    fn = AsyncMock(return_value=[])
    monkeypatch.setattr(news, "get_rss_headlines_for_top_news", fn)
    assert await providers.CommunityNewsProvider().get_rss_headlines_for_top_news(period=2, max_results=3) == []
    fn.assert_awaited_once_with(period=2, max_results=3)


@pytest.mark.parametrize(
    ("method", "value", "gnews_method", "expected_arg"),
    [
        ("get_rss_headlines_by_location", "New York", "get_news_by_location", "New%20York"),
        ("get_rss_headlines_by_site", "bbc.com", "get_news_by_site", "bbc.com"),
    ],
)
async def test_location_and_site_rss_are_real_metadata_only(
    monkeypatch, method, value, gnews_method, expected_arg
):
    feed = object()
    operation = AsyncMock(return_value=[{
        "title": "Verified headline",
        "url": GOOGLE_LINK,
        "published date": "Sun, 25 Oct 2026 01:30:00 GMT",
        "publisher": {"title": "Example publisher"},
    }])
    forbidden_download = AsyncMock(side_effect=AssertionError("article fetch forbidden"))
    monkeypatch.setattr(news, "_new_google_news", lambda period, max_results: feed)
    monkeypatch.setattr(news, "_call_google_news_async", operation)
    monkeypatch.setattr(news, "download_article", forbidden_download)
    result = await getattr(news, method)(value, period=1, max_results=2, now=NOW)
    assert len(result) == 1
    assert result[0]["title"] == "Verified headline"
    assert result[0]["meta_site_name"] == "Example publisher"
    assert result[0]["meta_data"]["content_level"] == "rss_headline_only"
    assert "summary" not in result[0] and "text" not in result[0]
    operation.assert_awaited_once_with(feed, gnews_method, expected_arg)
    forbidden_download.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "field"),
    [
        ("get_rss_headlines_by_location", "location"),
        ("get_rss_headlines_by_site", "site"),
    ],
)
async def test_location_and_site_rss_reject_blank_without_provider_calls(monkeypatch, method, field):
    operation = AsyncMock()
    monkeypatch.setattr(news, "_call_google_news_async", operation)
    with pytest.raises(ValueError, match=field):
        await getattr(news, method)("   ")
    operation.assert_not_awaited()


@pytest.mark.parametrize(
    ("tool", "field", "method", "value"),
    [
        ("get_news_by_location", "location", "get_rss_headlines_by_location", "New York"),
        ("get_news_by_site", "site", "get_rss_headlines_by_site", "bbc.com"),
    ],
)
async def test_location_and_site_server_rss_bypass_extraction_and_summary(
    monkeypatch, tool, field, method, value
):
    operation = AsyncMock(return_value=[{
        "title": "RSS title",
        "url": GOOGLE_LINK,
        "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"},
    }])
    monkeypatch.setattr(server, "get_provider_set", lambda: SimpleNamespace(news=SimpleNamespace(**{method: operation})))
    monkeypatch.setattr(server, "summarize_articles", AsyncMock(side_effect=AssertionError("summary forbidden")))
    monkeypatch.setattr(server, "_article_to_output", Mock(side_effect=AssertionError("article extraction forbidden")))
    result = await getattr(server, tool)(None, **{field: value}, period=1, max_results=2, headlines_only=True)
    assert len(result) == 1
    assert result[0].text is None and result[0].summary is None
    assert result[0].meta_data["content_level"] == "rss_headline_only"
    operation.assert_awaited_once_with(**{field: value}, period=1, max_results=2)


@pytest.mark.parametrize(
    ("method", "source", "field", "value"),
    [
        ("get_rss_headlines_by_location", "get_rss_headlines_by_location", "location", "Paris"),
        ("get_rss_headlines_by_site", "get_rss_headlines_by_site", "site", "bbc.com"),
    ],
)
async def test_community_adapter_forwards_location_and_site(monkeypatch, method, source, field, value):
    operation = AsyncMock(return_value=[])
    monkeypatch.setattr(news, source, operation)
    result = await getattr(providers.COMMUNITY_PROVIDERS.news, method)(**{field: value}, period=2, max_results=3)
    assert result == []
    operation.assert_awaited_once_with(**{field: value}, period=2, max_results=3)
