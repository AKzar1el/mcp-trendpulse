"""Offline intelligence commands must reject ambiguous JSON before analysis."""

import json
import os
import stat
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


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
@pytest.mark.parametrize("command, fixture, key", CASES)
def test_offline_command_accepts_windows_redirected_evidence(tmp_path, command, fixture, key, encoding):
    # Use genuine source fixtures for the four offline consumer paths.
    if fixture is None:
        data = json.loads((EXAMPLES / "mjau-m14-real-multisource-signals.json").read_text(encoding="utf-8"))
    else:
        data = json.loads((EXAMPLES / fixture).read_text(encoding="utf-8"))
    if fixture is None:
        key = "signals"
    path = tmp_path / "evidence.json"
    valid = json.dumps(data, ensure_ascii=False)
    args = ["intelligence", command, "--input", str(path), "--format", "json"]
    runner = CliRunner()
    path.write_text(valid, encoding="utf-8")
    expected = runner.invoke(cli, args)
    assert expected.exit_code == 0, expected.output
    path.write_text(valid, encoding=encoding)
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == json.loads(expected.output)

    # An encoding marker must not permit ambiguous or unsafe evidence.
    path.write_text('{' + json.dumps(key) + ':"PRIVATE_EVIDENCE",' + valid[1:], encoding=encoding)
    result = runner.invoke(cli, args)
    assert result.exit_code == 1
    assert result.output.startswith("Error:")
    assert "PRIVATE_EVIDENCE" not in result.output


def test_windows_redirected_evidence_preserves_raw_byte_limit(tmp_path):
    path = tmp_path / "clusters.json"
    args = ["intelligence", "cluster-keywords", "--input", str(path), "--format", "json"]
    runner = CliRunner()
    path.write_bytes(b"\xff\xfe" + ("[]" + " " * (64 * 1024 - 3)).encode("utf-16-le"))
    assert path.stat().st_size == 128 * 1024
    assert runner.invoke(cli, args).exit_code == 0
    with path.open("ab") as handle:
        handle.write(b" \x00")
    result = runner.invoke(cli, args)
    assert result.exit_code == 1
    assert "too large" in result.output


@pytest.mark.parametrize("payload", [
    b"\xff\xfe[",  # Truncated UTF-16LE code unit.
    b"\xff\xfe" + '"\\ud800"'.encode("utf-16-le"),
    b"\xff\xfe" + ('[' * 65 + '0' + ']' * 65).encode("utf-16-le"),
    b"\xff\xfe" + '[1e-9999]'.encode("utf-16-le"),
    "[]".encode("utf-16-le"),  # No explicit encoding marker.
    "[]".encode("utf-32"),
])
def test_windows_redirected_evidence_still_fails_closed(tmp_path, payload):
    path = tmp_path / "evidence.json"
    path.write_bytes(payload)
    result = CliRunner().invoke(cli, ["intelligence", "cluster-keywords", "--input", str(path)])
    assert result.exit_code == 1
    assert result.output.startswith("Error:")


@pytest.mark.parametrize("command, fixture, key", CASES)
def test_offline_command_rejects_duplicate_evidence_keys(tmp_path, command, fixture, key):
    if fixture is None:
        from datetime import datetime, timezone

        from mcp_trendpulse.intelligence_rss import _normalize_feed

        # A complete observed RSS report is the valid positive control.
        data = _normalize_feed(
            [{"keyword": "AI agents", "volume": "1K+"}], "SI",
            datetime(2026, 11, 20, tzinfo=timezone.utc),
        )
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


FILE_CASES = [
    ([command], "--input") for command, _, _ in CASES
] + [
    (args, option) for args, option, *_ in REMAINING_CASES
] + [(["discover", "--idea-map"], "--keyword-evidence-file")]


@pytest.mark.parametrize("args, option", FILE_CASES)
@pytest.mark.parametrize("replace_after_stat", [False, True])
def test_offline_commands_reject_nonregular_evidence(tmp_path, monkeypatch, args, option, replace_after_stat):
    target = tmp_path / "evidence.json"
    target.write_bytes(b"{}")
    original_stat, original_open = Path.stat, os.open
    opened = []
    read_fd, write_fd = os.pipe()
    os.close(write_fd)

    def evidence_stat(path, *args, **kwargs):
        if path == target and not replace_after_stat:
            values = list(original_stat(path, *args, **kwargs))
            values[0] = stat.S_IFIFO
            return os.stat_result(values)
        return original_stat(path, *args, **kwargs)

    def open_evidence(path, flags, *args, **kwargs):
        if os.fspath(path) == str(target):
            assert replace_after_stat, "Nonregular evidence must not be opened"
            if hasattr(os, "O_NONBLOCK"):
                assert flags & os.O_NONBLOCK
            fd = os.dup(read_fd)
            opened.append(fd)
            return fd
        return original_open(path, flags, *args, **kwargs)

    def reject_decode(*args, **kwargs):
        pytest.fail("Nonregular evidence must not reach the JSON decoder")

    try:
        monkeypatch.setattr(Path, "stat", evidence_stat)
        monkeypatch.setattr(os, "open", open_evidence)
        monkeypatch.setattr("mcp_trendpulse.evidence_json.load_evidence_json", reject_decode)
        result = CliRunner().invoke(cli, ["intelligence", *args, option, str(target)])
        assert result.exit_code == 1, result.output
        assert result.output.startswith("Error:")
        assert len(opened) == int(replace_after_stat)
        for fd in opened:
            with pytest.raises(OSError):
                os.fstat(fd)
    finally:
        os.close(read_fd)
