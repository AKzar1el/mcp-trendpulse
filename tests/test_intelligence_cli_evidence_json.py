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


REMAINING_CASES = [
    (["explore-evidence", "--format", "json"], "--source-file", 128 * 1024,
     "intelligence_explore", "select_seed", b'{"status":"observed"}'),
    (["observe"], "--input-json", 220_000,
     "intelligence_observations", "observe_source_snapshots", b'{"topic":"AI","snapshots":[]}'),
    (["opportunities", "evaluate"], "--input-json", 180_000,
     "intelligence_opportunities", "evaluate_opportunities", b'{"candidates":[],"evidence":[]}'),
    (["opportunities", "backtest"], "--input-json", 180_000,
     "intelligence_backtest", "walk_forward_evaluation", b'[]'),
    (["jobs-analyze", "--source", "greenhouse", "--company", "example"], "--input-json", 512 * 1024,
     "intelligence_jobs", "normalize_jobs", b'{"jobs":[]}'),
]


@pytest.mark.parametrize("args, option, limit, module, handler, valid", REMAINING_CASES)
def test_remaining_offline_commands_validate_before_analysis(
    tmp_path, monkeypatch, args, option, limit, module, handler, valid,
):
    from importlib import import_module

    calls = []

    def consume(*args, **kwargs):
        calls.append(True)
        return [] if handler == "normalize_jobs" else {}

    monkeypatch.setattr(import_module(f"mcp_trendpulse.{module}"), handler, consume)
    if handler == "select_seed":
        async def discover(*args, **kwargs):
            return {}

        monkeypatch.setattr("mcp_trendpulse.intelligence_explore.discover_explore", discover)
    if handler == "normalize_jobs":
        monkeypatch.setattr("mcp_trendpulse.intelligence_jobs.extract_job_pains", lambda jobs: {})

    path = tmp_path / "input.json"
    command = ["intelligence", *args, option, str(path)]
    runner = CliRunner()
    path.write_bytes(valid + b" " * (limit - len(valid)))
    result = runner.invoke(cli, command)
    assert result.exit_code == 0, result.output
    assert calls == [True]

    ambiguous = (b'[{"x":1,"x":2}]' if valid.startswith(b"[")
                 else b'{"x":1,"x":2,' + valid[1:])
    invalid_payloads = [
        ambiguous,
        b'{"x":NaN}',
        b'{"x":1e-9999}',
        b'{"x":"\\ud800"}',
        b"[" * 2000 + b"0" + b"]" * 2000,
        valid + b" " * (limit - len(valid) + 1),
    ]
    for payload in invalid_payloads:
        calls.clear()
        path.write_bytes(payload)
        result = runner.invoke(cli, command)
        assert result.exit_code == 1, (payload[:80], result.output)
        assert result.output.startswith("Error:")
        assert not calls
