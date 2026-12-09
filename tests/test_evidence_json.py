"""The offline decoder depth limit does not depend on interpreter recursion behavior."""

import json
import sys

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


@pytest.mark.parametrize("literal", [b"NaN", b"Infinity", b"-Infinity", b"1e9999", b"-1e9999"])
def test_json_rejects_nonfinite_numbers_in_unconsumed_metadata(literal):
    with pytest.raises(ValueError, match="Invalid JSON numeric constant|Non-finite"):
        load_evidence_json(b'{"metadata":{"value":' + literal + b'}}')


def test_json_preserves_finite_floats_and_numeric_strings():
    assert load_evidence_json(b'[1.25, -2e3, 5e-324, "NaN", "1e9999"]') == [
        1.25, -2000.0, 5e-324, "NaN", "1e9999",
    ]


@pytest.mark.parametrize("literal", [b"1e-9999", b"-1E-9999", b"2.4e-324", b"-0.01e-9999"])
def test_json_rejects_nonzero_numbers_that_underflow(literal):
    with pytest.raises(ValueError, match="underflows to zero"):
        load_evidence_json(b'{"metadata":{"value":' + literal + b'}}')


def test_json_preserves_exact_zero_and_representable_subnormal_numbers():
    assert load_evidence_json(b'[0e-9999, -0.0E-9999, 3e-324, -5e-324, "1e-9999"]') == [
        0.0, -0.0, 5e-324, -5e-324, "1e-9999",
    ]


@pytest.mark.parametrize("sign", [b"", b"-"])
def test_json_rejects_oversized_integers_even_when_interpreter_guard_is_disabled(sign):
    original_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        literal = sign + b"9" * 4301
        with pytest.raises(ValueError, match="integer.*digits"):
            load_evidence_json(b'{"metadata":{"value":' + literal + b'}}')
    finally:
        sys.set_int_max_str_digits(original_limit)


def test_json_preserves_integer_boundary_and_large_numeric_strings():
    original_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        digits = b"9" * 4300
        assert load_evidence_json(digits) == int(digits)
        assert load_evidence_json(b"-" + digits) == -int(digits)
        assert load_evidence_json(b'"' + digits + b'9"') == (digits + b"9").decode()
        assert sys.get_int_max_str_digits() == 0
    finally:
        sys.set_int_max_str_digits(original_limit)


@pytest.mark.parametrize("payload", [
    b'"\\ud800"',
    b'{"metadata":["\\udfff"]}',
    b'{"metadata":{"\\ud800":"value"}}',
    b'["\\udc00\\ud800"]',
])
def test_json_rejects_unpaired_surrogates_everywhere(payload):
    with pytest.raises(ValueError, match="Invalid Unicode surrogate"):
        load_evidence_json(payload)


def test_json_preserves_valid_unicode_pairs_and_literal_escape_text():
    expected = {chr(0x1F600): [chr(0x1F680), r"\ud800", chr(0x0161)]}
    for ensure_ascii in (True, False):
        assert load_evidence_json(json.dumps(expected, ensure_ascii=ensure_ascii).encode()) == expected


def test_json_decoder_recursion_is_normalized(monkeypatch):
    def fail(*args, **kwargs):
        raise RecursionError("decoder recursion limit")

    monkeypatch.setattr(json, "loads", fail)
    with pytest.raises(ValueError, match="nesting depth"):
        load_evidence_json(b"{}")
