"""Compose saved source bundles without provider access or evidence changes."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli
from mcp_trendpulse.intelligence_research import (
    MAX_INPUT_BYTES, MAX_INPUT_SIGNALS, synthesize_public_research,
)


@pytest.fixture
def signals():
    fixture = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    return json.loads(fixture.read_text(encoding="utf-8"))["signals"]


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def compose(*paths, output_file=None):
    args = ["intelligence", "compose-signals"]
    for path in paths:
        args.extend(["--input", str(path)])
    if output_file is not None:
        args.extend(["--output-file", str(output_file)])
    return CliRunner().invoke(cli, args)


@pytest.mark.parametrize("save_file", [False, True])
def test_compose_real_sources_round_trip(tmp_path, signals, save_file):
    first = write_json(tmp_path / "first.json", {"signals": signals[:6]})
    second = write_json(tmp_path / "second.json", signals[6:])
    combined = tmp_path / "combined.json"
    result = compose(first, second, output_file=combined if save_file else None)
    assert result.exit_code == 0, result.output
    if save_file:
        assert not result.stdout
    else:
        combined.write_text(result.stdout, encoding="utf-8")
    assert json.loads(combined.read_bytes().decode("utf-8")) == {"signals": signals}
    assert combined.read_bytes().endswith(b"\n")
    report = CliRunner().invoke(cli, [
        "intelligence", "research-report", "--input", str(combined), "--format", "json",
    ])
    assert report.exit_code == 0, report.output
    original_report = synthesize_public_research({"signals": signals})
    actual = json.loads(report.output)
    assert actual == json.loads(json.dumps(original_report))
    assert actual["input_signal_records"] == 42
    assert actual["network_performed"] is False


def test_compose_retains_duplicates_and_partial_coverage(tmp_path, signals):
    partial = next(row for row in signals if row["coverage_status"] == "partial")
    first = write_json(tmp_path / "first.json", [partial])
    second = write_json(tmp_path / "second.json", {"signals": [partial]})
    result = compose(first, second)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"signals": [partial, partial]}


@pytest.mark.parametrize("bad", [[], {"signals": []}, {"signals": [], "extra": 1},
                                {"signals": [{"raw_term": "PRIVATE_EVIDENCE_TOKEN"}]}])
def test_compose_fails_closed_for_any_invalid_bundle(tmp_path, signals, bad):
    first = write_json(tmp_path / "first.json", [signals[0]])
    second = write_json(tmp_path / "second.json", bad)
    result = compose(first, second)
    assert result.exit_code != 0
    assert "Invalid, unsafe or oversized" in result.output
    assert "PRIVATE_EVIDENCE_TOKEN" not in result.output


def test_compose_rejects_sensitive_source_terms(tmp_path, signals):
    bad = {**signals[0], "raw_term": "private@example.com"}
    first = write_json(tmp_path / "first.json", [signals[0]])
    second = write_json(tmp_path / "second.json", [bad])
    result = compose(first, second)
    assert result.exit_code != 0
    assert "private@example.com" not in result.output


def test_compose_caps_aggregate_record_count(tmp_path, signals):
    first = write_json(tmp_path / "first.json", [signals[0]] * (MAX_INPUT_SIGNALS // 2))
    second = write_json(tmp_path / "second.json", [signals[0]] * (MAX_INPUT_SIGNALS // 2 + 1))
    assert first.stat().st_size + second.stat().st_size < MAX_INPUT_BYTES
    result = compose(first, second)
    assert result.exit_code != 0
    assert "oversized" in result.output


def test_compose_accepts_exact_record_limit(tmp_path, signals):
    rows = [signals[0]] * (MAX_INPUT_SIGNALS // 2)
    first = write_json(tmp_path / "first.json", rows)
    second = write_json(tmp_path / "second.json", rows)
    result = compose(first, second)
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.output)["signals"]) == MAX_INPUT_SIGNALS


def test_compose_caps_aggregate_read_size(tmp_path, signals):
    first = write_json(tmp_path / "first.json", [signals[0]])
    second = write_json(tmp_path / "second.json", [signals[1]])
    for path in (first, second):
        with path.open("ab") as handle:
            handle.write(b" " * (MAX_INPUT_BYTES // 2))
        assert path.stat().st_size < MAX_INPUT_BYTES
    result = compose(first, second)
    assert result.exit_code != 0
    assert "oversized" in result.output


def test_compose_rejects_duplicate_json_keys(tmp_path, signals):
    first = write_json(tmp_path / "first.json", [signals[0]])
    second = tmp_path / "second.json"
    second.write_text('{"signals": [], "signals": []}', encoding="utf-8")
    result = compose(first, second)
    assert result.exit_code != 0
    assert "Invalid, unsafe or oversized" in result.output



def test_compose_rejects_existing_output_before_reading(tmp_path, signals, monkeypatch):
    from mcp_trendpulse import evidence_json

    source = write_json(tmp_path / "source.json", [signals[0]])
    prior = source.read_bytes()
    monkeypatch.setattr(evidence_json, "open_regular_evidence",
                        lambda *_: pytest.fail("existing destination must not read inputs"))
    result = compose(source, output_file=source)
    assert result.exit_code != 0 and not result.stdout
    assert source.read_bytes() == prior


def test_compose_invalid_bundle_does_not_create_output(tmp_path):
    source = write_json(tmp_path / "invalid.json", {"signals": []})
    destination = tmp_path / "combined.json"
    result = compose(source, output_file=destination)
    assert result.exit_code != 0 and not result.stdout
    assert not destination.exists()


@pytest.mark.parametrize("command", ["compose-signals", "research-report"])
def test_research_export_stage_failure_never_publishes_partial(monkeypatch, tmp_path, signals, command):
    from mcp_trendpulse import _safe_export

    source = write_json(tmp_path / "source.json", {"signals": signals})
    target = tmp_path / "report.json"

    def fail(handle, payload):
        handle.write(payload[:8])
        handle.flush()
        raise OSError("synthetic disk full")

    monkeypatch.setattr(_safe_export, "_write_staged_payload", fail)
    args = ["intelligence", command, "--input", str(source), "--output-file", str(target)]
    if command == "research-report":
        args.extend(["--format", "json"])
    result = CliRunner().invoke(cli, args)
    assert result.exit_code != 0
    assert "synthetic disk full" in result.output
    assert not target.exists()
    assert list(tmp_path.iterdir()) == [source]
