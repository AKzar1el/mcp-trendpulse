"""Local Trend Watch evaluation without polling, notifications or credentials."""

import csv
import io
import json
import os
import stat
from datetime import date, timedelta
from pathlib import Path
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli
from mcp_trendpulse.trend_watch import MAX_EVIDENCE_BYTES, WatchStore, parse_evidence


def evidence(keyword, market, scores, *, partial_last=False):
    today = date.today()
    points = [
        {"date": (today - timedelta(days=len(scores) - index - 1)).isoformat(), "value": score}
        for index, score in enumerate(scores)
    ]
    if partial_last:
        points[-1]["isPartial"] = True
    return json.dumps({"keyword": keyword, "market": market, "points": points}).encode()


@pytest.mark.parametrize("command", ["evaluate", "preview-all", "backtest"])
@pytest.mark.parametrize("replace_after_stat", [False, True])
def test_watch_cli_rejects_nonregular_evidence(tmp_path, monkeypatch, command, replace_after_stat):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence(rule.keyword, rule.market, [10, 10, 40, 60]))
    original_stat = Path.stat
    original_open = os.open
    opened = []
    read_fd, write_fd = os.pipe()
    os.close(write_fd)

    def evidence_stat(file_path, *args, **kwargs):
        if file_path == path and not replace_after_stat:
            return SimpleNamespace(st_mode=stat.S_IFIFO)
        return original_stat(file_path, *args, **kwargs)

    def open_evidence(file_path, flags, *args, **kwargs):
        if os.fspath(file_path) == str(path):
            assert replace_after_stat, "Non-regular paths must be rejected before opening"
            if hasattr(os, "O_NONBLOCK"):
                assert flags & os.O_NONBLOCK
            fd = os.dup(read_fd)
            opened.append(fd)
            return fd
        return original_open(file_path, flags, *args, **kwargs)

    try:
        monkeypatch.setattr(Path, "stat", evidence_stat)
        monkeypatch.setattr(os, "open", open_evidence)
        args = ["watch", command, "--evidence", str(path)]
        if command != "preview-all":
            args.extend(["--id", rule.id])
        if command != "evaluate":
            output = tmp_path / "report.json"
            args.extend(["--output-file", str(output)])
        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1, result.output
        assert "Evidence must be a regular file" in result.output
        assert len(opened) == int(replace_after_stat)
        for fd in opened:
            with pytest.raises(OSError):
                os.fstat(fd)
        assert store.get(rule.id).last_alert_date is None
        if command != "evaluate":
            assert not output.exists()
    finally:
        os.close(read_fd)


@pytest.mark.parametrize("command", ["evaluate", "preview-all", "backtest"])
@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_watch_cli_bounds_evidence_read_even_if_file_grows(tmp_path, monkeypatch, command, extra_bytes):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence(rule.keyword, rule.market, [10, 10, 40, 60])
    path = tmp_path / "growing.json"
    path.write_bytes(payload)
    # Simulate a regular file that grows after its descriptor was checked.
    contents = payload.ljust(MAX_EVIDENCE_BYTES + extra_bytes, b" ")
    original_fdopen = os.fdopen
    reads = []

    class EvidenceReader(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    def open_file(fd, *args, **kwargs):
        if os.path.samestat(os.fstat(fd), path.stat()):
            return EvidenceReader(contents)
        return original_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", open_file)
    args = ["watch", command, "--evidence", str(path)]
    if command != "preview-all":
        args.extend(["--id", rule.id])
    if command == "evaluate":
        args.append("--dry-run")
    result = CliRunner().invoke(cli, args)

    assert reads == [MAX_EVIDENCE_BYTES + 1]
    if extra_bytes:
        assert result.exit_code != 0 and "256 KiB" in result.output
    else:
        assert result.exit_code == 0, result.output
    assert store.get(rule.id).last_alert_date is None


def test_rule_evaluation_trigger_then_duplicate_and_cooldown(tmp_path):
    store = WatchStore(tmp_path)
    watch = store.create(keyword="AI research", market="US", growth_pct=30, minimum_interest=20, window=2)
    payload = evidence(watch.keyword, "US", [20, 20, 40, 60])
    first = store.evaluate_and_record(watch.id, payload)
    assert first.status == "triggered"
    assert first.growth_pct == 150.0
    assert first.current_interest == 50.0
    assert store.evaluate_and_record(watch.id, payload).status == "duplicate"
    assert store.get(watch.id).last_alert_date == date.today().isoformat()

    expanded = {
        "keyword": watch.keyword,
        "market": "US",
        "points": [
            {"date": (date.today() - timedelta(days=4)).isoformat(), "value": 5},
            {"date": (date.today() - timedelta(days=3)).isoformat(), "value": 10},
            {"date": (date.today() - timedelta(days=2)).isoformat(), "value": 40},
            {"date": (date.today() - timedelta(days=1)).isoformat(), "value": 50},
        ],
    }
    # Historical evidence must not create a duplicate or move the alert backward.
    assert store.evaluate_and_record(watch.id, json.dumps(expanded).encode()).status == "duplicate"


def test_watch_preview_does_not_consume_alert_or_change_existing_status(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence("AI", "US", [10, 10, 45, 55])

    assert store.preview(rule.id, payload).status == "triggered"
    assert store.preview(rule.id, payload).status == "triggered"
    assert store.get(rule.id).last_alert_date is None

    assert store.evaluate_and_record(rule.id, payload).status == "triggered"
    assert store.preview(rule.id, payload).status == "duplicate"
    assert store.get(rule.id).last_alert_date == date.today().isoformat()


def test_cli_watch_preview_is_opt_in_and_never_records(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "watch.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 45, 55]))
    runner = CliRunner()
    args = ["watch", "evaluate", "--id", rule.id, "--evidence", str(path)]

    for _ in range(2):
        preview = runner.invoke(cli, [*args, "--dry-run"])
        assert preview.exit_code == 0, preview.output
        result = json.loads(preview.output)
        assert result["status"] == "triggered" and result["dry_run"] is True
        assert store.get(rule.id).last_alert_date is None

    recorded = runner.invoke(cli, args)
    assert recorded.exit_code == 0, recorded.output
    assert json.loads(recorded.output)["status"] == "triggered"
    assert "dry_run" not in json.loads(recorded.output)
    assert store.get(rule.id).last_alert_date == date.today().isoformat()


def test_watch_preview_all_evaluates_multiple_saved_series_without_recording(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    first = store.create(keyword="AI", market="US", growth_pct=30, window=2)
    second = store.create(keyword="Cloud", market="GB", growth_pct=300, window=2)
    first_path = tmp_path / "first.json"
    second_path = tmp_path / "second.json"
    first_path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    second_path.write_bytes(evidence("Cloud", "GB", [20, 20, 30, 35]))

    args = ["watch", "preview-all", "--evidence", str(first_path), "--evidence", str(second_path)]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["dry_run"] is True and report["source_verified"] is False
    assert {item["rule_id"]: item["status"] for item in report["rules"]} == {
        first.id: "triggered", second.id: "below_threshold",
    }
    assert report["status_counts"] == {"triggered": 1, "below_threshold": 1}
    assert all(item["evidence_present"] for item in report["rules"])
    assert store.get(first.id).last_alert_date is None
    assert store.get(second.id).last_alert_date is None


def test_watch_preview_all_reuses_series_for_distinct_policies_and_marks_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    easy = store.create(keyword="AI", market="US", growth_pct=30, window=2)
    hard = store.create(keyword="AI", market="US", growth_pct=600, window=2)
    missing = store.create(keyword="Cloud", market="GB", window=2)
    path = tmp_path / "ai.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))

    result = CliRunner().invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert result.exit_code == 0, result.output
    by_id = {item["rule_id"]: item for item in json.loads(result.output)["rules"]}
    assert by_id[easy.id]["status"] == "triggered"
    assert by_id[hard.id]["status"] == "below_threshold"
    assert by_id[missing.id]["status"] == "missing_evidence"
    assert by_id[missing.id]["evidence_date"] is None
    assert by_id[missing.id]["evidence_present"] is False


def test_watch_preview_all_markdown_triages_rules_without_alerts(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    triggered = store.create(keyword="AI", market="US", growth_pct=30, window=2)
    below = store.create(keyword="Cloud", market="GB", growth_pct=300, window=2)
    missing = store.create(keyword="Robots", market="DE", window=2)
    first = tmp_path / "ai.json"
    second = tmp_path / "cloud.json"
    first.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    second.write_bytes(evidence("Cloud", "GB", [20, 20, 30, 35]))

    result = CliRunner().invoke(cli, [
        "watch", "preview-all", "--format", "markdown",
        "--evidence", str(first), "--evidence", str(second),
    ])
    assert result.exit_code == 0, result.output
    assert "# Trend Watch batch preview (offline)" in result.output
    assert "## Manual follow-up candidates" in result.output
    assert "## Evidence gaps" in result.output
    assert "## Other evaluated rules" in result.output
    assert "1 triggered" in result.output and "1 missing evidence" in result.output
    assert triggered.id in result.output and below.id in result.output and missing.id in result.output
    assert r"below\_threshold" in result.output
    assert "not independently verified" in result.output
    assert "does not record alerts" in result.output
    assert all(store.get(item.id).last_alert_date is None for item in (triggered, below, missing))


def test_watch_preview_all_markdown_escapes_untrusted_labels_and_marks_insufficient(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    keyword = "**research** | <script>alert(1)</script>"
    rule = store.create(keyword=keyword, market="US", window=2)
    path = tmp_path / "short.json"
    path.write_bytes(evidence(keyword, "US", [20, 30]))
    result = CliRunner().invoke(cli, [
        "watch", "preview-all", "--format", "markdown", "--evidence", str(path),
    ])
    assert result.exit_code == 0, result.output
    assert rule.id in result.output and r"insufficient\_data" in result.output
    assert "**research**" not in result.output
    assert "<script>" not in result.output
    assert "&lt;script&gt;" in result.output
    assert "\\|" in result.output
    assert "not available" in result.output
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("format_name", ["json", "csv", "markdown"])
def test_watch_preview_all_can_save_exact_offline_report_without_recording(tmp_path, monkeypatch, format_name):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI | research", market="US", growth_pct=30, window=2)
    evidence_file = tmp_path / "series.json"
    evidence_file.write_bytes(evidence(rule.keyword, "US", [10, 10, 40, 60]))
    target = tmp_path / f"watch-report.{format_name}"
    args = ["watch", "preview-all", "--evidence", str(evidence_file), "--format", format_name]
    runner = CliRunner()
    expected = runner.invoke(cli, args)
    assert expected.exit_code == 0, expected.output

    saved = runner.invoke(cli, [*args, "--output-file", str(target)])
    assert saved.exit_code == 0, saved.output
    assert target.read_bytes() == expected.output.encode("utf-8")
    assert "Wrote Trend Watch preview" in saved.output
    assert store.get(rule.id).last_alert_date is None


def test_watch_preview_all_output_file_refuses_overwrite_or_bad_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "series.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 50, 60]))
    report = tmp_path / "existing.md"
    report.write_text("owner report", encoding="utf-8")
    args = ["watch", "preview-all", "--evidence", str(path), "--format", "markdown", "--output-file"]
    runner = CliRunner()
    existing = runner.invoke(cli, [*args, str(report)])
    assert existing.exit_code != 0 and "new file" in existing.output
    assert report.read_text(encoding="utf-8") == "owner report"
    invalid = runner.invoke(cli, [*args, str(tmp_path / "absent" / "report.md")])
    assert invalid.exit_code != 0 and "existing directory" in invalid.output
    assert store.get(rule.id).last_alert_date is None


def test_watch_preview_all_invalid_evidence_never_creates_output_file(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    bad = tmp_path / "bad.json"
    bad.write_bytes(b"not json")
    target = tmp_path / "report.csv"
    result = CliRunner().invoke(cli, [
        "watch", "preview-all", "--evidence", str(bad), "--format", "csv", "--output-file", str(target),
    ])
    assert result.exit_code != 0 and not target.exists()
    assert store.get(rule.id).last_alert_date is None


def test_watch_preview_all_csv_escapes_formula_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    keyword = '=HYPERLINK("https://example.test","x")'
    store.create(keyword=keyword, market="US", window=2)
    path = tmp_path / "formula.json"
    path.write_bytes(evidence(keyword, "US", [10, 10, 50, 60]))
    result = CliRunner().invoke(cli, ["watch", "preview-all", "--evidence", str(path), "--format", "csv"])
    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(result.output)))
    assert len(rows) == 1 and rows[0]["keyword"].startswith("'=")
    assert rows[0]["status"] == "triggered"


def test_watch_preview_all_rejects_duplicate_or_unmatched_evidence_without_output(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    watch = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "ai.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 50, 60]))
    runner = CliRunner()
    duplicate = runner.invoke(cli, ["watch", "preview-all", "--evidence", str(path), "--evidence", str(path)])
    assert duplicate.exit_code != 0 and "Duplicate" in duplicate.output
    path.write_bytes(evidence("AI", "GB", [10, 10, 50, 60]))
    unmatched = runner.invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert unmatched.exit_code != 0 and "matching" in unmatched.output
    assert store.get(watch.id).last_alert_date is None


def test_watch_preview_all_enforces_evidence_count_and_size_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "ai.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 50, 60]))
    runner = CliRunner()

    too_many = runner.invoke(cli, ["watch", "preview-all", *sum((["--evidence", str(path)] for _ in range(13)), [])])
    assert too_many.exit_code != 0 and "At most 12" in too_many.output

    path.write_bytes(b"x" * (256 * 1024 + 1))
    oversized = runner.invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert oversized.exit_code != 0 and "256 KiB" in oversized.output


@pytest.mark.parametrize("payload", [
    b"\xff",
    b"[]",
    json.dumps({"keyword": "AI", "market": "US", "points": [{"date": "not-a-date", "value": 50}]}).encode(),
    json.dumps({"keyword": "AI", "market": "US", "points": [{"date": "2026-01-01", "value": 101}]}).encode(),
])
def test_watch_preview_all_rejects_malformed_evidence_without_partial_report(tmp_path, monkeypatch, payload):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "broken.json"
    path.write_bytes(payload)
    result = CliRunner().invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert result.exit_code != 0
    assert not result.output.lstrip().startswith("{")
    assert store.get(rule.id).last_alert_date is None


def test_watch_preview_all_enforces_saved_rule_count_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    for number in range(101):
        store.create(keyword=f"AI {number}", market="US", window=2)
    path = tmp_path / "ai.json"
    path.write_bytes(evidence("AI 0", "US", [10, 10, 50, 60]))
    result = CliRunner().invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert result.exit_code != 0 and "At most 100" in result.output


def test_watch_preview_invalid_evidence_preserves_alert_history(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    with pytest.raises(ValueError, match="does not match"):
        store.preview(rule.id, evidence("AI", "GB", [10, 10, 50, 60]))
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("command", ["evaluate", "backtest", "preview-all"])
@pytest.mark.parametrize("original,replacement", [
    (b'"market": "US"', b'"market": "GB", "market": "US"'),
    (b'"value": 10', b'"value": 100, "value": 10'),
    (b'"value": 10', b'"isPartial": true, "isPartial": false, "value": 10'),
])
def test_watch_rejects_duplicate_json_keys_without_state_changes(tmp_path, monkeypatch, command, original, replacement):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence("AI", "US", [10, 10, 50, 60]).replace(original, replacement, 1)
    assert replacement in payload
    path = tmp_path / "ambiguous.json"
    path.write_bytes(payload)
    args = ["watch", command, "--evidence", str(path)]
    if command != "preview-all":
        args.extend(["--id", rule.id])
    destination = tmp_path / "report.json"
    if command != "evaluate":
        args.extend(["--output-file", str(destination)])
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert "Duplicate JSON key" in result.output
    assert not destination.exists()
    assert store.get(rule.id) == rule


@pytest.mark.parametrize("command", ["evaluate", "backtest", "preview-all"])
def test_watch_rejects_excessive_json_nesting_without_state_changes(tmp_path, monkeypatch, command):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "nested.json"
    path.write_text("[" * 10000 + "0" + "]" * 10000, encoding="utf-8")
    args = ["watch", command, "--evidence", str(path)]
    if command != "preview-all":
        args.extend(["--id", rule.id])
    destination = tmp_path / "report.json"
    if command != "evaluate":
        args.extend(["--output-file", str(destination)])
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1
    assert "nesting" in result.output.lower()
    assert not result.output.lstrip().startswith("{")
    assert not destination.exists()
    assert store.get(rule.id) == rule


def test_watch_backtest_walks_historical_windows_with_virtual_cooldown(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, cooldown_days=3)
    payload = evidence("AI", "US", [10, 10, 30, 50, 40, 50, 90, 100])

    result = store.backtest(rule.id, payload)
    assert result["simulated"] is True
    assert result["evaluated_windows"] == 5
    assert result["status_counts"] == {"triggered": 2, "cooldown": 2, "below_threshold": 1}
    assert [alert["evidence_date"] for alert in result["simulated_alerts"]] == [
        (date.today() - timedelta(days=4)).isoformat(),
        (date.today() - timedelta(days=1)).isoformat(),
    ]
    assert store.get(rule.id).last_alert_date is None

    assert store.evaluate_and_record(rule.id, payload).status == "triggered"
    assert store.backtest(rule.id, payload) == result  # Recorded state cannot taint a hypothetical run.
    assert store.get(rule.id).last_alert_date == date.today().isoformat()


def test_watch_backtest_handles_old_evidence_without_false_live_alert(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    points = [
        {"date": (date.today() - timedelta(days=130 - index)).isoformat(), "value": value}
        for index, value in enumerate([10, 10, 50, 70])
    ]
    payload = json.dumps({"keyword": "AI", "market": "US", "points": points}).encode()
    assert store.evaluate_and_record(rule.id, payload).status == "stale_data"
    result = store.backtest(rule.id, payload)
    assert result["evaluated_windows"] == 1
    assert result["status_counts"] == {"triggered": 1}
    assert result["simulated_alerts"][0]["evidence_date"] == points[-1]["date"]
    assert store.get(rule.id).last_alert_date is None


def test_cli_watch_backtest_is_offline_and_rejects_invalid_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    runner = CliRunner()
    args = ["watch", "backtest", "--id", rule.id, "--evidence", str(path)]

    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["simulated"] is True
    assert report["status_counts"]["triggered"] == 1
    assert store.get(rule.id).last_alert_date is None

    path.write_bytes(evidence("AI", "GB", [10, 10, 40, 60]))
    rejected = runner.invoke(cli, args)
    assert rejected.exit_code != 0
    assert "does not match" in rejected.output
    assert store.get(rule.id).last_alert_date is None


def test_watch_backtest_with_insufficient_data_has_no_windows(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    result = store.backtest(rule.id, evidence("AI", "US", [10, 20, 30]))
    assert result["evaluated_windows"] == 0
    assert result["status_counts"] == {}
    assert result["simulated_alerts"] == []


def test_watch_backtest_scenario_overrides_thresholds_without_changing_saved_rule(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", growth_pct=600, minimum_interest=60, window=2)
    payload = evidence("AI", "US", [10, 10, 40, 50])

    original = store.backtest(rule.id, payload)
    assert original["status_counts"] == {"below_threshold": 1}
    assert "scenario" not in original

    scenario = store.backtest(rule.id, payload, growth_pct=100, minimum_interest=40)
    assert scenario["status_counts"] == {"triggered": 1}
    assert scenario["scenario"] == {
        "growth_pct": 100,
        "minimum_interest": 40,
        "window": 2,
        "cooldown_days": 7,
        "overrides": ["growth_pct", "minimum_interest"],
    }
    assert store.get(rule.id) == rule
    assert store.backtest(rule.id, payload) == original


def test_watch_backtest_scenario_cooldown_and_window_overrides(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, cooldown_days=3)
    payload = evidence("AI", "US", [10, 10, 30, 50, 40, 50, 90, 100])

    assert len(store.backtest(rule.id, payload)["simulated_alerts"]) == 2
    slower = store.backtest(rule.id, payload, cooldown_days=7)
    assert len(slower["simulated_alerts"]) == 1
    assert slower["scenario"]["cooldown_days"] == 7
    wider = store.backtest(rule.id, payload, window=3)
    assert wider["evaluated_windows"] == 3
    assert wider["scenario"]["window"] == 3
    assert store.get(rule.id) == rule


@pytest.mark.parametrize("override", [
    {"growth_pct": 0}, {"growth_pct": float("nan")},
    {"growth_pct": True}, {"growth_pct": "30"}, {"growth_pct": 10**1000},
    {"minimum_interest": False}, {"minimum_interest": "20"}, {"minimum_interest": 10**1000},
    {"minimum_interest": 101}, {"window": 1}, {"cooldown_days": 0},
])
def test_watch_backtest_scenario_rejects_invalid_policy_without_changes(tmp_path, override):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    with pytest.raises(ValueError):
        store.backtest(rule.id, evidence("AI", "US", [10, 10, 40, 60]), **override)
    assert store.get(rule.id) == rule


def test_cli_watch_backtest_scenario_is_opt_in_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, growth_pct=600, minimum_interest=60)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 50]))
    args = ["watch", "backtest", "--id", rule.id, "--evidence", str(path)]
    runner = CliRunner()

    default = runner.invoke(cli, args)
    assert default.exit_code == 0, default.output
    assert json.loads(default.output)["status_counts"] == {"below_threshold": 1}
    scenario = runner.invoke(cli, [*args, "--growth-pct", "100", "--minimum-interest", "40"])
    assert scenario.exit_code == 0, scenario.output
    assert json.loads(scenario.output)["status_counts"] == {"triggered": 1}
    assert json.loads(scenario.output)["scenario"]["overrides"] == ["growth_pct", "minimum_interest"]
    assert store.get(rule.id) == rule

    invalid = runner.invoke(cli, [*args, "--window", "1"])
    assert invalid.exit_code != 0
    assert store.get(rule.id) == rule


def test_watch_backtest_compares_saved_policy_with_unsaved_thresholds(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, growth_pct=600, minimum_interest=60)
    payload = evidence("AI", "US", [10, 10, 40, 50])
    unchanged = store.backtest(rule.id, payload, growth_pct=100, minimum_interest=40)

    result = store.backtest(rule.id, payload, growth_pct=100, minimum_interest=40, compare_baseline=True)
    assert {key: result[key] for key in unchanged} == unchanged
    comparison = result["comparison"]
    assert comparison["baseline"]["policy"]["growth_pct"] == 600
    assert comparison["baseline"]["status_counts"] == {"below_threshold": 1}
    assert comparison["baseline"]["evaluated_windows"] == 1
    assert comparison["baseline"]["simulated_alert_dates"] == []
    assert comparison["scenario"]["status_counts"] == {"triggered": 1}
    assert comparison["added_alert_dates"] == [result["simulated_alerts"][0]["evidence_date"]]
    assert comparison["removed_alert_dates"] == []
    assert comparison["alert_count_delta"] == 1
    assert store.get(rule.id) == rule


def test_watch_backtest_comparison_discloses_cooldown_and_window_differences(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, cooldown_days=3)
    payload = evidence("AI", "US", [10, 10, 30, 50, 40, 50, 90, 100])
    result = store.backtest(rule.id, payload, cooldown_days=7, window=3, compare_baseline=True)
    baseline = result["comparison"]["baseline"]
    scenario = result["comparison"]["scenario"]
    assert baseline["evaluated_windows"] == 5
    assert scenario["evaluated_windows"] == 3
    assert baseline["policy"]["window"] == 2
    assert scenario["policy"]["window"] == 3
    assert sorted(result["comparison"]["removed_alert_dates"]) == sorted(
        set(baseline["simulated_alert_dates"]) - set(scenario["simulated_alert_dates"])
    )
    assert result["comparison"]["alert_count_delta"] == (
        len(scenario["simulated_alert_dates"]) - len(baseline["simulated_alert_dates"])
    )
    assert "historical" in result["comparison"]["note"].lower()
    assert store.get(rule.id) == rule


def test_watch_backtest_comparison_requires_real_override(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    with pytest.raises(ValueError, match="requires.*override"):
        store.backtest(rule.id, evidence("AI", "US", [10, 10, 40, 60]), compare_baseline=True)


def test_cli_watch_backtest_compare_baseline_is_opt_in_and_nonrecording(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, growth_pct=600)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    args = ["watch", "backtest", "--id", rule.id, "--evidence", str(path)]
    runner = CliRunner()

    old = runner.invoke(cli, [*args, "--growth-pct", "100"])
    assert old.exit_code == 0, old.output
    assert "comparison" not in json.loads(old.output)
    compared = runner.invoke(cli, [*args, "--growth-pct", "100", "--compare-baseline"])
    assert compared.exit_code == 0, compared.output
    assert json.loads(compared.output)["comparison"]["alert_count_delta"] == 1
    invalid = runner.invoke(cli, [*args, "--compare-baseline"])
    assert invalid.exit_code != 0
    assert "requires" in invalid.output.lower()
    assert store.get(rule.id) == rule


def test_cli_watch_backtest_csv_exports_summary_and_hypothetical_alerts(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    args = ["watch", "backtest", "--id", rule.id, "--evidence", str(path)]
    runner = CliRunner()

    default = runner.invoke(cli, args)
    assert default.exit_code == 0, default.output
    assert "comparison" not in json.loads(default.output)
    result = runner.invoke(cli, [*args, "--format", "csv"])
    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(result.output)))
    assert len(rows) == 2
    assert rows[0]["row_type"] == "summary"
    assert rows[0]["scenario_evaluated_windows"] == "1"
    assert rows[0]["scenario_alert_count"] == "1"
    assert rows[0]["baseline_alert_count"] == ""
    assert rows[0]["simulated"] == "true"
    assert "not" in rows[0]["note"].lower()
    assert rows[1]["row_type"] == "alert"
    assert rows[1]["alert_date"] == date.today().isoformat()
    assert rows[1]["scenario_alert"] == "1"
    assert rows[1]["baseline_alert"] == ""
    assert rows[1]["change"] == ""
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("saved_growth,scenario_growth,change", [
    (600, 30, "added"), (30, 600, "removed"),
])
def test_cli_watch_backtest_csv_compares_added_and_removed_dates(
    tmp_path, monkeypatch, saved_growth, scenario_growth, change,
):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, growth_pct=saved_growth)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    result = CliRunner().invoke(cli, [
        "watch", "backtest", "--id", rule.id, "--evidence", str(path),
        "--growth-pct", str(scenario_growth), "--compare-baseline", "--format", "csv",
    ])
    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(result.output)))
    assert [row["row_type"] for row in rows] == ["summary", "alert"]
    assert rows[1]["change"] == change
    assert rows[1]["baseline_alert"] == ("0" if change == "added" else "1")
    assert rows[1]["scenario_alert"] == ("1" if change == "added" else "0")
    assert rows[0]["delta_alert_count"] == ("1" if change == "added" else "-1")
    assert rows[0]["baseline_evaluated_windows"] == "1"
    assert store.get(rule.id) == rule


def test_cli_watch_backtest_csv_export_is_safe_and_no_clobber(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    keyword = "=HYPERLINK(\"https://example.invalid\")"
    rule = store.create(keyword=keyword, market="US", window=2)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence(keyword, "US", [10, 20, 30]))
    output = tmp_path / "watch-report.csv"
    args = [
        "watch", "backtest", "--id", rule.id, "--evidence", str(path),
        "--format", "csv", "--output-file", str(output),
    ]
    runner = CliRunner()
    saved = runner.invoke(cli, args)
    assert saved.exit_code == 0, saved.output
    raw = output.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
    assert len(rows) == 1 and rows[0]["row_type"] == "summary"
    assert rows[0]["keyword"].startswith("'=HYPERLINK")
    assert rows[0]["scenario_evaluated_windows"] == "0"
    assert rows[0]["scenario_alert_count"] == "0"
    assert runner.invoke(cli, args).exit_code != 0
    assert output.read_bytes() == raw
    path.write_bytes(evidence(keyword, "GB", [10, 10, 40, 60]))
    other = tmp_path / "invalid.csv"
    invalid = runner.invoke(cli, [*args[:-1], str(other)])
    assert invalid.exit_code != 0
    assert not other.exists()
    assert store.get(rule.id).last_alert_date is None


def test_cli_watch_backtest_csv_shared_date_and_json_file(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, growth_pct=30)
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("AI", "US", [10, 10, 40, 60]))
    args = ["watch", "backtest", "--id", rule.id, "--evidence", str(path)]
    runner = CliRunner()
    compared = runner.invoke(cli, [*args, "--growth-pct", "40", "--compare-baseline", "--format", "csv"])
    assert compared.exit_code == 0, compared.output
    rows = list(csv.DictReader(io.StringIO(compared.output)))
    assert rows[1]["change"] == "shared"
    assert rows[1]["baseline_alert"] == "1" and rows[1]["scenario_alert"] == "1"
    assert rows[0]["delta_alert_count"] == "0"

    output = tmp_path / "backtest.json"
    saved = runner.invoke(cli, [*args, "--output-file", str(output)])
    assert saved.exit_code == 0, saved.output
    assert json.loads(output.read_text(encoding="utf-8")) == json.loads(runner.invoke(cli, args).output)
    assert runner.invoke(cli, [*args, "--output-file", str(output)]).exit_code != 0
    assert store.get(rule.id) == rule


def test_rule_cooldown_prevents_new_alert_on_following_day(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2, cooldown_days=7)
    with store._connection() as db:
        db.execute(
            "UPDATE rules SET last_alert_date=? WHERE id=?",
            ((date.today() - timedelta(days=1)).isoformat(), rule.id),
        )
    decision = store.evaluate_and_record(rule.id, evidence("AI", "US", [10, 10, 45, 55]))
    assert decision.status == "cooldown"
    assert store.get(rule.id).last_alert_date == (date.today() - timedelta(days=1)).isoformat()


def test_watch_store_rejects_symlinked_database(tmp_path, monkeypatch):
    original = Path.is_symlink

    def detect_database_link(path):
        if path.name == "watches.sqlite3":
            return True
        return original(path)

    monkeypatch.setattr(Path, "is_symlink", detect_database_link)
    with pytest.raises(ValueError, match="Watch database must not be a symlink"):
        WatchStore(tmp_path)


def test_evidence_validation_rejects_mixed_market_and_invalid_data(tmp_path):
    rule = WatchStore(tmp_path).create(keyword="local cafe", market="SI")
    with pytest.raises(ValueError, match="does not match"):
        parse_evidence(evidence("local cafe", "US", [5] * 10), keyword=rule.keyword, market=rule.market)
    with pytest.raises(ValueError, match="invalid 0-100"):
        parse_evidence(evidence(rule.keyword, rule.market, [25] * 9 + [110]), keyword=rule.keyword, market=rule.market)
    with pytest.raises(ValueError, match="256 KiB"):
        parse_evidence(b"x" * (256 * 1024 + 1), keyword=rule.keyword, market=rule.market)
    bad = {"keyword": rule.keyword, "market": rule.market, "points": [
        {"date": date.today().isoformat(), "value": 5},
        {"date": date.today().isoformat(), "value": 10},
    ]}
    with pytest.raises(ValueError, match="duplicate"):
        parse_evidence(json.dumps(bad).encode(), keyword=rule.keyword, market=rule.market)
    bad["points"] = [{"date": date.today().strftime("%Y%m%d"), "value": 5}]
    with pytest.raises(ValueError, match="valid date"):
        parse_evidence(json.dumps(bad).encode(), keyword=rule.keyword, market=rule.market)
    bad["points"] = [{"date": date.today().isoformat(), "value": 5, "isPartial": "false"}]
    with pytest.raises(ValueError, match="boolean"):
        parse_evidence(json.dumps(bad).encode(), keyword=rule.keyword, market=rule.market)


def test_zero_baseline_is_not_an_infinite_growth_alert(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="futuristic topic", market="GB", window=2)
    decision = store.evaluate_and_record(rule.id, evidence(rule.keyword, rule.market, [0, 0, 80, 100]))
    assert decision.status == "zero_baseline"
    assert decision.growth_pct is None
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("literal", [b"1e-9999", b"-1e-9999"])
def test_watch_rejects_underflowed_nonzero_values_without_recording(tmp_path, literal):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence(rule.keyword, rule.market, [10, 10, 80, 100]).replace(b'"value": 10', b'"value": ' + literal, 2)

    with pytest.raises(ValueError, match="underflows to zero"):
        store.preview(rule.id, payload)
    with pytest.raises(ValueError, match="underflows to zero"):
        store.evaluate_and_record(rule.id, payload)
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("score", ["-1e-9999", "1e-9999", "80", "8_0", True, None, [], {}])
@pytest.mark.parametrize("partial_last", [False, True])
def test_watch_requires_json_number_scores_without_recording(tmp_path, score, partial_last):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence(rule.keyword, rule.market, [10, 10, 80, score], partial_last=partial_last)

    for evaluate in (store.preview, store.evaluate_and_record, store.backtest):
        with pytest.raises(ValueError, match="valid date and interest value"):
            evaluate(rule.id, payload)
    assert store.get(rule.id).last_alert_date is None


def test_watch_accepts_numeric_score_boundaries_and_fractions():
    rows = parse_evidence(evidence("AI", "US", [0, 12.5, 100]), keyword="AI", market="US")
    assert [score for _, score in rows] == [0.0, 12.5, 100.0]


@pytest.mark.parametrize("baseline", [1e-310, 5e-324])
def test_positive_baseline_overflow_abstains_without_recording(tmp_path, baseline):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence(rule.keyword, rule.market, [baseline, baseline, 80, 100])

    for decision in (store.preview(rule.id, payload), store.evaluate_and_record(rule.id, payload)):
        assert decision.status == "nonfinite_growth"
        assert decision.growth_pct is None
        assert decision.baseline_interest == baseline
        assert decision.current_interest == 90.0
        assert "Infinity" not in decision.as_json()
    assert store.get(rule.id).last_alert_date is None

    report = store.backtest(rule.id, payload)
    assert report["status_counts"] == {"nonfinite_growth": 1}
    assert report["simulated_alerts"] == []
    json.dumps(report, allow_nan=False)


def test_finite_growth_from_small_positive_baseline_still_triggers(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    decision = store.evaluate_and_record(rule.id, evidence(rule.keyword, rule.market, [1e-10, 1e-10, 80, 100]))
    assert decision.status == "triggered"
    assert decision.growth_pct > 1e10
    assert "Infinity" not in decision.as_json()


def test_nonfinite_growth_batch_preview_emits_strict_json(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    path = tmp_path / "series.json"
    path.write_bytes(evidence(rule.keyword, rule.market, [1e-310, 1e-310, 80, 100]))

    result = CliRunner().invoke(cli, ["watch", "preview-all", "--evidence", str(path)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    json.dumps(report, allow_nan=False)
    assert report["status_counts"] == {"nonfinite_growth": 1}
    assert report["rules"][0]["growth_pct"] is None
    assert store.get(rule.id).last_alert_date is None


def test_partial_rows_are_discarded_and_insufficient_data_not_alerted(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="test", market="US", window=2)
    decision = store.evaluate_and_record(rule.id, evidence("test", "US", [25, 25, 100, 100], partial_last=True))
    assert decision.status == "insufficient_data"
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("order,partial_indices", [
    ([4, 0, 1, 2, 3], [4]),
    ([1, 2, 3, 4, 0], [0]),
    ([0, 2, 1, 3, 4], [1, 2]),
    ([4, 3, 2, 1, 0], [0, 1, 2, 3, 4]),
    ([1, 0, 2, 3, 4], []),
])
def test_watch_rejects_unsorted_evidence_even_when_rows_are_partial(tmp_path, order, partial_indices):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = json.loads(evidence("AI", "US", [10, 10, 40, 60, 80]))
    for index in partial_indices:
        payload["points"][index]["isPartial"] = True
    payload["points"] = [payload["points"][index] for index in order]
    encoded = json.dumps(payload).encode()

    for evaluate in (store.preview, store.evaluate_and_record, store.backtest):
        with pytest.raises(ValueError, match="sorted by date"):
            evaluate(rule.id, encoded)
    assert store.get(rule.id).last_alert_date is None


def test_watch_accepts_chronological_partial_rows_without_using_their_scores():
    payload = json.loads(evidence("AI", "US", [10, 99, 20, 98, 30]))
    for index in (1, 3):
        payload["points"][index]["isPartial"] = True
    rows = parse_evidence(json.dumps(payload).encode(), keyword="AI", market="US")
    assert rows == [
        (date.fromisoformat(payload["points"][index]["date"]), score)
        for index, score in ((0, 10), (2, 20), (4, 30))
    ]


def test_below_threshold_does_not_consume_alert(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="test", market="US", window=2, growth_pct=80)
    decision = store.evaluate_and_record(rule.id, evidence("test", "US", [50, 50, 60, 60]))
    assert decision.status == "below_threshold"
    assert decision.growth_pct == 20.0
    assert store.get(rule.id).last_alert_date is None


def test_old_evidence_does_not_issue_a_fresh_growth_alert(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="test", market="US", window=2)
    points = [
        {"date": (date.today() - timedelta(days=123 - index)).isoformat(), "value": value}
        for index, value in enumerate([10, 10, 45, 60])
    ]
    result = store.evaluate_and_record(
        rule.id,
        json.dumps({"keyword": "test", "market": "US", "points": points}).encode(),
    )
    assert result.status == "stale_data"
    assert result.evidence_date == points[-1]["date"]
    assert result.growth_pct is None
    assert store.get(rule.id).last_alert_date is None


def test_irregular_evidence_does_not_fake_a_comparable_growth_window(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="test", market="US", window=2)
    offsets = [43, 42, 41, 0]
    points = [
        {"date": (date.today() - timedelta(days=offset)).isoformat(), "value": value}
        for offset, value in zip(offsets, [10, 10, 45, 60])
    ]
    result = store.evaluate_and_record(
        rule.id,
        json.dumps({"keyword": "test", "market": "US", "points": points}).encode(),
    )
    assert result.status == "irregular_data"
    assert result.growth_pct is None
    assert store.get(rule.id).last_alert_date is None


@pytest.mark.parametrize("interval_days", [1, 7, 30])
def test_regular_daily_weekly_monthly_evidence_still_triggers(tmp_path, interval_days):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="test", market="US", window=2)
    points = [
        {"date": (date.today() - timedelta(days=(3 - index) * interval_days)).isoformat(), "value": value}
        for index, value in enumerate([10, 10, 45, 60])
    ]
    decision = store.evaluate_and_record(
        rule.id,
        json.dumps({"keyword": "test", "market": "US", "points": points}).encode(),
    )
    assert decision.status == "triggered"
    assert store.get(rule.id).last_alert_date == date.today().isoformat()


def test_cli_watch_create_list_evaluate_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENDPULSE_WATCH_DIR", str(tmp_path))
    runner = CliRunner()
    created = runner.invoke(cli, ["watch", "create", "--keyword", "market opportunity", "--market", "si",
                                  "--window", "2", "--minimum-interest", "20"])
    assert created.exit_code == 0, created.output
    rule_id = json.loads(created.output)["id"]
    listing = runner.invoke(cli, ["watch", "list"])
    assert rule_id in listing.output
    path = tmp_path / "evidence.json"
    path.write_bytes(evidence("market opportunity", "SI", [10, 10, 30, 50]))
    triggered = runner.invoke(cli, ["watch", "evaluate", "--id", rule_id, "--evidence", str(path)])
    assert triggered.exit_code == 0, triggered.output
    assert json.loads(triggered.output)["status"] == "triggered"
    repeated = runner.invoke(cli, ["watch", "evaluate", "--id", rule_id, "--evidence", str(path)])
    assert json.loads(repeated.output)["status"] == "duplicate"
    removed = runner.invoke(cli, ["watch", "remove", "--id", rule_id])
    assert json.loads(removed.output)["deleted"] is True
    assert json.loads(runner.invoke(cli, ["watch", "list"]).output) == []


def test_concurrent_evaluations_issue_only_one_alert(tmp_path):
    store = WatchStore(tmp_path)
    rule = store.create(keyword="AI", market="US", window=2)
    payload = evidence("AI", "US", [20, 20, 80, 90])
    barrier = Barrier(2)

    def worker():
        barrier.wait(timeout=5)
        return WatchStore(tmp_path).evaluate_and_record(rule.id, payload).status

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _x: worker(), range(2)))
    assert sorted(statuses) == ["duplicate", "triggered"]


def test_rule_validation_and_listing(tmp_path):
    store = WatchStore(tmp_path)
    with pytest.raises(ValueError, match="market"):
        store.create(keyword="AI", market="USA")
    with pytest.raises(ValueError, match="threshold"):
        store.create(keyword="AI", market="US", growth_pct=0)
    with pytest.raises(ValueError, match="Unknown watch ID"):
        store.get("nonexistent")
    rule = store.create(keyword="AI", market="US")
    assert store.list_rules() == [rule]
    assert store.delete(rule.id)


@pytest.mark.parametrize(("overrides", "message"), [
    ({"keyword": None}, "keyword"),
    ({"market": None}, "market"),
    ({"growth_pct": True}, "threshold"),
    ({"growth_pct": "30"}, "threshold"),
    ({"growth_pct": 10**1000}, "threshold"),
    ({"growth_pct": float("inf")}, "threshold"),
    ({"minimum_interest": False}, "Minimum interest"),
    ({"minimum_interest": "20"}, "Minimum interest"),
    ({"minimum_interest": 10**1000}, "Minimum interest"),
    ({"minimum_interest": float("nan")}, "Minimum interest"),
])
def test_watch_create_rejects_malformed_rule_without_saving(tmp_path, overrides, message):
    store = WatchStore(tmp_path)
    with pytest.raises(ValueError, match=message):
        store.create(**{"keyword": "AI", "market": "US", **overrides})
    assert store.list_rules() == []


@pytest.mark.parametrize(("growth", "minimum"), [(1, 0), (1000.0, 100.0), (30.5, 20.25)])
def test_watch_create_preserves_valid_numeric_thresholds(tmp_path, growth, minimum):
    store = WatchStore(tmp_path)
    rule = store.create(keyword=" AI ", market="US", growth_pct=growth, minimum_interest=minimum)
    assert rule.keyword == "AI"
    assert rule.growth_pct == growth
    assert rule.minimum_interest == minimum
    assert store.get(rule.id) == rule
