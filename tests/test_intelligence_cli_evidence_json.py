"""Offline intelligence commands must reject ambiguous JSON before analysis."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli


EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "examples"
CASES = [
    ("cluster-keywords", None, "trends"),
    ("phrase-hypotheses", "mjau-m12-evidence.json", "evidence"),
    ("lifecycle", "mjau-m13-observed-package-downloads.json", "signals"),
    ("research-report", "mjau-m14-real-multisource-signals.json", "signals"),
]


@pytest.mark.parametrize("command, fixture, key", CASES)
def test_offline_command_rejects_duplicate_evidence_keys(tmp_path, command, fixture, key):
    if fixture is None:
        data = {"mode": "google_trending_now_public_rss_source_attributed", "trends": []}
    else:
        data = json.loads((EXAMPLES / fixture).read_text(encoding="utf-8"))
    path = tmp_path / "evidence.json"
    valid = json.dumps(data)
    path.write_text(valid, encoding="utf-8")
    args = ["intelligence", command, "--input", str(path), "--format", "json"]
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output

    # Permissive decoders silently discard the first conflicting observation.
    path.write_text('{' + json.dumps(key) + ':"PRIVATE_EVIDENCE",' + valid[1:], encoding="utf-8")
    result = runner.invoke(cli, args)
    assert result.exit_code == 1
    assert result.output.startswith("Error:")
    assert "PRIVATE_EVIDENCE" not in result.output


@pytest.mark.parametrize("command", [case[0] for case in CASES])
def test_offline_command_reports_excessive_json_nesting(tmp_path, command):
    path = tmp_path / "nested.json"
    path.write_bytes(b"[" * 2000 + b'"PRIVATE_EVIDENCE"' + b"]" * 2000)
    result = CliRunner().invoke(cli, ["intelligence", command, "--input", str(path)])
    assert result.exit_code == 1
    assert result.output.startswith("Error:")
    assert "PRIVATE_EVIDENCE" not in result.output


def test_cluster_keywords_enforces_exact_byte_limit(tmp_path):
    path = tmp_path / "clusters.json"
    args = ["intelligence", "cluster-keywords", "--input", str(path), "--format", "json"]
    runner = CliRunner()
    path.write_bytes(b"[]" + b" " * (128 * 1024 - 2))
    assert runner.invoke(cli, args).exit_code == 0
    with path.open("ab") as handle:
        handle.write(b" ")
    result = runner.invoke(cli, args)
    assert result.exit_code == 1
    assert "too large" in result.output
