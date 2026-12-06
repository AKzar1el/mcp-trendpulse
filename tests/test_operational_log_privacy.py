"""V8.04g application log privacy regressions; no external provider calls."""

import logging
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mcp_trendpulse import news

SENTINEL = "PRIVATE_LOG_FIXTURE_SENTINEL"
URL = "https://example.com/article?private=" + SENTINEL


@pytest.mark.parametrize("lookup", ["keyword", "location", "site"])
async def test_empty_lookup_does_not_log_private_query(monkeypatch, caplog, lookup):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    monkeypatch.setattr(news, "_new_google_news", Mock())
    monkeypatch.setattr(news, "_call_google_news_async", AsyncMock(return_value=[]))
    assert await getattr(news, "get_news_by_" + lookup)(SENTINEL) == []
    assert "No articles found" in caplog.text
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize("headers", [
    {"Content-Length": "999999999"},
    {"Content-Type": "application/pdf"},
])
def test_article_rejection_omits_raw_url(caplog, headers):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    response = SimpleNamespace(headers=headers, status_code=200)
    assert news._read_article_response(response, URL, deadline=perf_counter() + 1) is None
    assert "Rejected" in caplog.text
    assert SENTINEL not in caplog.text


def test_article_response_stream_cap_omits_raw_url(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    monkeypatch.setattr(news, "ARTICLE_MAX_HTML_BYTES", 4)
    response = SimpleNamespace(
        headers={"Content-Type": "text/html"}, status_code=200,
        iter_content=lambda **_: iter([b"abc", b"def"]),
    )
    assert news._read_article_response(response, URL, deadline=perf_counter() + 1) is None
    assert "HTML size limit" in caplog.text
    assert SENTINEL not in caplog.text


def test_scraper_initialization_exception_not_logged(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    monkeypatch.setattr(news, "_scraper_local", SimpleNamespace(instance=None))
    monkeypatch.setattr(news.cloudscraper, "create_scraper", Mock(side_effect=RuntimeError(SENTINEL)))
    assert news.get_scraper() is None
    assert "Failed to initialize article scraper" in caplog.text
    assert SENTINEL not in caplog.text


def test_scraper_transport_exception_not_logged(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    scraper = SimpleNamespace(get=Mock(side_effect=RuntimeError(SENTINEL)))
    monkeypatch.setattr(news, "get_scraper", lambda: scraper)
    validator = SimpleNamespace(validate_url=lambda url: url)
    assert news.download_article_with_scraper(URL, validator) is None
    assert "Article scraper download failed" in caplog.text
    assert SENTINEL not in caplog.text


def test_rss_decode_failure_omits_url_and_exception(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    monkeypatch.setattr(news, "_pinned_google_news_decode", Mock(side_effect=RuntimeError(SENTINEL)))
    assert news.decode_url("https://news.google.com/rss/articles/" + SENTINEL) is None
    assert "RSS link decoding failed" in caplog.text
    assert SENTINEL not in caplog.text


async def test_batch_download_rejections_omit_exception_url_and_article_repr(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=news.__name__)
    no_text = SimpleNamespace(text="", private=SENTINEL)
    unusable = SimpleNamespace(text=SENTINEL)
    monkeypatch.setattr(news, "download_article", AsyncMock(side_effect=[ValueError(SENTINEL), no_text, unusable]))
    monkeypatch.setattr(news, "_is_unusable_article_page", lambda article: True)
    inputs = [{"url": URL + str(i)} for i in range(3)]
    assert await news.process_gnews_articles(inputs, nlp=False, max_concurrency=1) == []
    assert "Skipping unusable" in caplog.text and "did not yield article text" in caplog.text
    assert "Rejected unusable article page" in caplog.text
    assert SENTINEL not in caplog.text
