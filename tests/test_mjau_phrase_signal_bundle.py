"""M12 accepts the same bounded typed exports as the other offline workflows."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli
from mcp_trendpulse.intelligence_phrases import MAX_INPUT_RECORDS, extract_phrase_hypotheses


EXAMPLE = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"


def test_real_source_bundle_matches_explicit_wrappers():
    bundle = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    wrapped = {"evidence": [{"kind": "signal", "signal": row} for row in bundle["signals"]]}
    expected = extract_phrase_hypotheses(wrapped)
    actual = extract_phrase_hypotheses(bundle)
    assert actual == expected
    assert actual["input_records"] == 42
    assert actual["network_performed"] is False
    assert not actual["observed_query_terms"]
    assert actual["source_topics_not_queries"]


def test_cli_consumes_real_bundle_without_conversion():
    result = CliRunner().invoke(cli, [
        "intelligence", "phrase-hypotheses", "--input", str(EXAMPLE), "--format", "json",
    ])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["input_records"] == 42


@pytest.mark.parametrize("invalid", [
    {"signals": []},
    {"signals": {}},
    {"signals": None},
    {"signals": [{}] * (MAX_INPUT_RECORDS + 1)},
    {"signals": [{"kind": "manual_note", "text": "not a typed signal", "language": "en"}]},
    {"signals": [], "evidence": []},
])
def test_invalid_signal_bundle_fails_closed(invalid):
    with pytest.raises(ValueError):
        extract_phrase_hypotheses(invalid)


def test_bundle_revalidates_all_records():
    bundle = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    bundle["signals"].append({"source_id": "invalid"})
    with pytest.raises(ValueError):
        extract_phrase_hypotheses(bundle)
