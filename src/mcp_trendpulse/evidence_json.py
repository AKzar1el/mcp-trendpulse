"""Bound JSON nesting before decoding caller-supplied offline evidence."""

import json

MAX_JSON_NESTING = 64


def load_evidence_json(raw: bytes, *, encoding: str = "utf-8", **kwargs):
    """Decode size-bounded evidence consistently across Python JSON decoders."""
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
        return json.loads(text, **kwargs)
    except RecursionError as exc:
        raise ValueError("Evidence exceeds supported JSON nesting depth") from exc
