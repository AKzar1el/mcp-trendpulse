"""The offline decoder depth limit does not depend on interpreter recursion behavior."""

import json

import pytest

from mcp_trendpulse.evidence_json import MAX_JSON_NESTING, load_evidence_json


@pytest.mark.parametrize("opening, closing", [(b"[", b"]"), (b'{"k":', b"}")])
def test_json_depth_boundary(opening, closing):
    allowed = opening * MAX_JSON_NESTING + b"0" + closing * MAX_JSON_NESTING
    assert load_evidence_json(allowed) == json.loads(allowed)
    with pytest.raises(ValueError, match="nesting depth"):
        load_evidence_json(opening + allowed + closing)


def test_json_depth_ignores_brackets_and_escaped_quotes_in_strings():
    value = {"text": ('[{\\"}]' * (MAX_JSON_NESTING + 1))}
    assert load_evidence_json(json.dumps(value).encode()) == value


def test_json_depth_preserves_decoder_errors_and_bom_support():
    with pytest.raises(json.JSONDecodeError):
        load_evidence_json(b'{"broken":}')
    assert load_evidence_json(b'\xef\xbb\xbf{"a":1}', encoding="utf-8-sig") == {"a": 1}


@pytest.mark.parametrize("payload", [
    b'{"market":"GB","market":"US"}',
    b'{"points":[{"value":10,"value":90}]}',
    b'{"market":"GB","\\u006darket":"US"}',
    b'{"value":10,"value":10}',
])
def test_json_rejects_duplicate_object_keys(payload):
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        load_evidence_json(payload)


def test_json_allows_same_key_in_separate_objects():
    assert load_evidence_json(b'[{"value":10},{"value":90}]') == [{"value": 10}, {"value": 90}]


def test_json_decoder_recursion_is_normalized(monkeypatch):
    def fail(*args, **kwargs):
        raise RecursionError("decoder recursion limit")

    monkeypatch.setattr(json, "loads", fail)
    with pytest.raises(ValueError, match="nesting depth"):
        load_evidence_json(b"{}")
