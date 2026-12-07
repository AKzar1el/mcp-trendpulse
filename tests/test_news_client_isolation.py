from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from mcp_trendpulse import news


class FakeGNews:
    instances: list["FakeGNews"] = []

    def __init__(self, *, language: str = "en", country: str = "US"):
        self.language = language
        self.country = country
        self.period = None
        self.max_results = None
        self.calls: list[tuple[str, str | None]] = []
        type(self).instances.append(self)

    def get_news(self, keyword: str):
        self.calls.append(("keyword", keyword))
        return [{"url": f"https://example.com/{keyword}"}]

    def get_top_news(self):
        self.calls.append(("top", None))
        return [{"url": "https://example.com/top"}]

    def get_news_by_location(self, location: str):
        self.calls.append(("location", location))
        return [{"url": f"https://example.com/{location}"}]

    def get_news_by_topic(self, topic: str):
        self.calls.append(("topic", topic))
        return [{"url": f"https://example.com/{topic}"}]

    def get_news_by_site(self, site: str):
        self.calls.append(("site", site))
        return [{"url": f"https://example.com/{site}"}]


@pytest.fixture(autouse=True)
def reset_instances():
    FakeGNews.instances = []


def test_google_news_client_defers_rss_url_resolution():
    client = news._DeferredUrlGNews(language="en", country="US")
    rss_url = "https://news.google.com/rss/articles/example"
    item = {
        "title": "Example title",
        "description": "Example description",
        "published": "Wed, 23 Sep 2026 10:00:00 GMT",
        "link": rss_url,
        "source": {"href": "https://example.com"},
    }

    result = client._process(item)

    assert result is not None
    assert result["url"] == rss_url
    assert result["title"] == "Example title"
    assert result["published date"] == "Wed, 23 Sep 2026 10:00:00 GMT"


@pytest.mark.parametrize("description", [None, 42, False, [], {"html": "untrusted"}])
def test_google_news_client_preserves_entries_with_invalid_optional_descriptions(description):
    client = news._DeferredUrlGNews(language="en", country="US")
    item = {
        "link": "https://example.com/article",
        "title": "Usable headline",
        "description": description,
    }

    result = client._process(item)

    assert result["title"] == "Usable headline"
    assert result["url"] == item["link"]
    assert result["description"] == ""


def test_google_news_feed_isolates_malformed_entries_and_preserves_valid_descriptions(monkeypatch):
    client = news._DeferredUrlGNews(language="en", country="US")
    entries = [
        None,
        {"link": 42},
        {"link": "   "},
        {"link": "https://example.com/first", "description": None},
        {"link": "https://example.com/second", "description": "<b>News</b>&nbsp;update"},
        {"link": "https://example.com/third"},
    ]
    monkeypatch.setattr(client, "_fetch_feed", lambda url: SimpleNamespace(status=200, entries=entries))

    result = client._get_news("")

    assert [(item["url"], item["description"]) for item in result] == [
        ("https://example.com/first", ""),
        ("https://example.com/second", "News update"),
        ("https://example.com/third", ""),
    ]


@pytest.mark.parametrize(
    ("source", "excluded", "accepted"),
    [
        (None, [], True),
        (None, ["example.com"], False),
        ({"href": "https://example.com/path"}, ["example.com"], False),
        ({"href": "https://example.com:443/path"}, ["example.com"], False),
        ({"href": "https://example.com.evil.test/"}, ["example.com"], True),
    ],
)
def test_news_source_filter_handles_missing_and_similar_publisher_domains(source, excluded, accepted):
    client = news._DeferredUrlGNews(language="en", country="US")
    client._exclude_websites = excluded
    item = {"link": "https://news.google.com/rss/articles/example", "source": source}

    assert (client._process(item) is not None) is accepted


@pytest.mark.asyncio
async def test_news_queries_use_request_scoped_clients(monkeypatch):
    monkeypatch.setattr(news, "_DeferredUrlGNews", FakeGNews)
    process = AsyncMock(return_value=[])
    monkeypatch.setattr(news, "process_gnews_articles", process)

    await news.get_news_by_keyword("alpha", period=2, max_results=3, nlp=False)
    await news.get_top_news(period=4, max_results=5, nlp=False)
    await news.get_news_by_location("Ljubljana", period=6, max_results=7, nlp=False)
    await news.get_news_by_topic("TECHNOLOGY", period=8, max_results=9, nlp=False)
    await news.get_news_by_site("example.com", period=10, max_results=11, nlp=False)

    assert len(FakeGNews.instances) == 5
    assert [(client.period, client.max_results) for client in FakeGNews.instances] == [
        ("2d", 3),
        ("4d", 5),
        ("6d", 7),
        ("8d", 9),
        ("10d", 11),
    ]
    assert [client.calls for client in FakeGNews.instances] == [
        [("keyword", "alpha")],
        [("top", None)],
        [("location", "Ljubljana")],
        [("topic", "TECHNOLOGY")],
        [("site", "example.com")],
    ]
    assert process.await_count == 5


@pytest.mark.asyncio
async def test_news_queries_use_configured_google_news_locale(monkeypatch):
    monkeypatch.setenv("GOOGLE_NEWS_LANGUAGE", "sl")
    monkeypatch.setenv("GOOGLE_NEWS_COUNTRY", "si")
    monkeypatch.setattr(news, "_DeferredUrlGNews", FakeGNews)
    monkeypatch.setattr(news, "process_gnews_articles", AsyncMock(return_value=[]))

    await news.get_news_by_keyword("Ljubljana", period=2, max_results=3, nlp=False)

    assert len(FakeGNews.instances) == 1
    assert FakeGNews.instances[0].language == "sl"
    assert FakeGNews.instances[0].country == "SI"


@pytest.mark.asyncio
async def test_empty_provider_result_skips_article_processing(monkeypatch):
    class EmptyGNews(FakeGNews):
        def get_news(self, keyword: str):
            self.calls.append(("keyword", keyword))
            return []

    monkeypatch.setattr(news, "_DeferredUrlGNews", EmptyGNews)
    process = AsyncMock(return_value=[])
    monkeypatch.setattr(news, "process_gnews_articles", process)

    result = await news.get_news_by_keyword("nothing", period=1, max_results=1)

    assert result == []
    process.assert_not_awaited()
