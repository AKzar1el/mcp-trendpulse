"""Shared text boundaries for live and saved Google News RSS evidence."""

RSS_TITLE_MAX_LENGTH = 500
RSS_PUBLISHER_MAX_LENGTH = 200
RSS_URL_MAX_LENGTH = 2048
RSS_DATE_MAX_LENGTH = 64


def is_valid_rss_text(value: object, *, max_length: int) -> bool:
    """Accept nonblank bounded text that can be emitted in single-line UTF-8 reports."""
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        return False
    return not any(
        ord(character) < 32 or 0x7F <= ord(character) <= 0x9F
        or ord(character) in (0x2028, 0x2029)
        or 0xD800 <= ord(character) <= 0xDFFF
        for character in value
    )
