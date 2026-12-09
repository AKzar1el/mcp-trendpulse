"""Direct, dependency-free checks for saved Google News RSS URL shapes."""

from mcp_trendpulse.rss_url_validation import is_google_news_rss_url


def test_rejects_non_article_google_news_path_suffixes():
    for url in (
        "https://news.google.com/rss/articles/ABC123/extra",
        "https://news.google.com/rss/articles/..",
        "https://news.google.com/rss/articles/%2e%2e",
        "https://news.google.com/rss/articles/ABC123%2Fextra",
    ):
        assert not is_google_news_rss_url(url), url


def test_accepts_google_news_article_token_with_query_and_443():
    assert is_google_news_rss_url("https://news.google.com/rss/articles/CBMiABC_-==?oc=5")
    assert is_google_news_rss_url("https://news.google.com:443/rss/articles/ABC123/")


def test_rejects_empty_explicit_port_on_article_url():
    assert not is_google_news_rss_url("https://news.google.com:/rss/articles/ABC123")


def test_rejects_empty_fragment_delimiter_on_article_url():
    assert not is_google_news_rss_url("https://news.google.com/rss/articles/ABC123#")


def test_rejects_empty_query_delimiter_on_article_url():
    assert not is_google_news_rss_url("https://news.google.com/rss/articles/ABC123?")


def test_rejects_c1_controls_and_surrogates_in_article_query():
    for codepoint in (*range(0x7F, 0xA0), 0xD800, 0xDFFF):
        assert not is_google_news_rss_url(
            f"https://news.google.com/rss/articles/ABC123?x={chr(codepoint)}"
        )
    assert is_google_news_rss_url("https://news.google.com/rss/articles/ABC123?oc=5&hl=en-US")


def test_rejects_raw_invisible_unicode_in_article_query():
    for codepoint in (0xAD, 0x200B, 0x200E, 0x202E, 0x2066, 0x2069, 0xFEFF):
        assert not is_google_news_rss_url(
            f"https://news.google.com/rss/articles/ABC123?x={chr(codepoint)}"
        ), hex(codepoint)


def test_preserves_printable_and_percent_encoded_query_values():
    assert is_google_news_rss_url("https://news.google.com/rss/articles/ABC123?x=%E2%80%8B")
    assert is_google_news_rss_url("https://news.google.com/rss/articles/ABC123?x=caf\u00e9&oc=5")
