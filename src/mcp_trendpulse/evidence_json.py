"""Validate JSON structure before consuming caller-supplied offline evidence."""

import json
import math
import os
import stat
from contextlib import contextmanager

MAX_JSON_NESTING = 64
MAX_JSON_INTEGER_DIGITS = 4300


@contextmanager
def open_regular_evidence(path):
    """Open evidence without blocking on a FIFO and validate the actual descriptor."""
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("Evidence must be a regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("Evidence must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            yield handle, file_stat
    finally:
        os.close(fd)


def _unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("Duplicate JSON key")
        data[key] = value
    return data


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _bounded_int(value):
    # Keep the normal Python conversion ceiling even if the host disables it.
    if len(value) - int(value.startswith("-")) > MAX_JSON_INTEGER_DIGITS:
        raise ValueError("Evidence integer exceeds supported number of digits")
    return int(value)


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite or nonnumeric evidence value")
    # Do not silently turn a nonzero observation into zero during conversion.
    if number == 0.0 and any(digit in "123456789" for digit in value.lower().partition("e")[0]):
        raise ValueError("Evidence number underflows to zero")
    return number


def _validate_unicode(value):
    # JSON escape sequences can introduce lone surrogates even in UTF-8 input.
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Invalid Unicode surrogate in evidence JSON") from exc
    elif isinstance(value, list):
        for item in value:
            _validate_unicode(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_unicode(key)
            _validate_unicode(item)


def load_evidence_json(raw: bytes, *, encoding: str = "utf-8"):
    """Decode size-bounded evidence with unique keys, bounded numbers and valid Unicode."""
    text = raw.decode(encoding)
    depth = 0
    in_string = escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_NESTING:
                raise ValueError("Evidence exceeds supported JSON nesting depth")
        elif character in "]}":
            depth -= 1

    # Keep decoder-specific recursion errors in the normal validation contract.
    try:
        data = json.loads(
            text, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant, parse_float=_finite_float,
            parse_int=_bounded_int,
        )
        _validate_unicode(data)
        return data
    except RecursionError as exc:
        raise ValueError("Evidence exceeds supported JSON nesting depth") from exc
