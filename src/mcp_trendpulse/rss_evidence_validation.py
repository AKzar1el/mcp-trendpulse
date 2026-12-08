"""Shared text boundaries for live and saved Google News RSS evidence."""

import re
from datetime import datetime

RSS_TITLE_MAX_LENGTH = 500
RSS_PUBLISHER_MAX_LENGTH = 200
RSS_URL_MAX_LENGTH = 2048
RSS_DATE_MAX_LENGTH = 64

_PUBLICATION_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{1,9})?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?)?"
)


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


def is_valid_rss_publication_date(value: object) -> bool:
    """Validate a nonmissing date without normalizing its supplied representation."""
    if not isinstance(value, str) or not is_valid_rss_text(value, max_length=RSS_DATE_MAX_LENGTH):
        return False
    # fromisoformat alone accepts arbitrary separators and normalizes invalid offsets.
    if _PUBLICATION_DATE.fullmatch(value) is None:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True
