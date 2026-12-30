"""Keep the offline evidence onboarding path discoverable and executable."""

import json
from importlib import import_module
from pathlib import Path

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli


EXAMPLE = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"


def test_intelligence_help_explains_the_offline_evidence_workflow():
    result = CliRunner().invoke(cli, ["intelligence", "--help"])
    assert result.exit_code == 0, result.output
    help_text = " ".join(result.output.split())
    assert "--format signals-json" in help_text
    assert "research-report --input" in help_text
    assert "no provider calls" in help_text
    assert "cluster-keywords" in help_text
    assert "lifecycle" in help_text


@pytest.mark.parametrize("command", [
    ["bigquery-discover"],
    *[["intelligence", name] for name in (
        "trending-now", "explore-evidence", "bing-keywords", "wikimedia-pageviews",
        "npm-downloads", "pypi-downloads", "stackexchange-questions",
        "hn-discussions", "github-problems",
    )],
])
def test_documented_source_export_is_available(command):
    result = CliRunner().invoke(cli, [*command, "--help"])
    assert result.exit_code == 0, result.output
    assert "signals-json" in result.output
    assert "--output-file" in result.output


SOURCE_COMMANDS = [
    (["intelligence", "hn-discussions", "--query", "timeout"],
     "intelligence_hn_algolia", "discover_hn_discussions", None),
    (["intelligence", "github-problems", "--query", "timeout"],
     "intelligence_github_issues", "discover_github_problems", None),
    (["bigquery-discover", "--country", "GB"],
     "bigquery_trends", "discover_sandbox_trends", "google_trends_bigquery"),
    (["intelligence", "trending-now"],
     "intelligence_rss", "discover_trending_rss", None),
    (["intelligence", "bing-keywords", "--term", "python", "--country", "US", "--language", "en-US"],
     "intelligence_bing_keywords", "discover_bing_keyword", "bing_webmaster_keyword_research"),
    (["intelligence", "wikimedia-pageviews", "--article", "Python"],
     "intelligence_wikimedia", "discover_pageviews", "wikimedia_pageviews"),
    (["intelligence", "npm-downloads", "--package", "zod"],
     "intelligence_package_downloads", "discover_package_downloads", "npm_package_downloads"),
    (["intelligence", "pypi-downloads", "--package", "pydantic"],
     "intelligence_package_downloads", "discover_package_downloads", "pypi_package_downloads"),
    (["intelligence", "stackexchange-questions", "--tag", "python"],
     "intelligence_stackexchange", "discover_stackoverflow_questions", "stackexchange_question_mentions"),
]


@pytest.mark.parametrize("args,module,collector,source", SOURCE_COMMANDS)
@pytest.mark.parametrize("case", ["existing", "missing-parent", "wrong-format", "preview"])
def test_source_file_rejects_bad_destination_before_collection(
    args, module, collector, source, case, monkeypatch, tmp_path,
):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid destination must not collect source evidence")

    monkeypatch.setattr(import_module(f"mcp_trendpulse.{module}"), collector, unexpected)
    existing = tmp_path / "existing.json"
    existing.write_bytes(b"previous capture")
    destination = {
        "existing": existing,
        "missing-parent": tmp_path / "missing" / "new.json",
    }.get(case, tmp_path / "new.json")
    options = ["--format", "json" if case == "wrong-format" else "signals-json",
               "--output-file", str(destination)]
    if case != "preview":
        options.append("--execute")
    result = CliRunner().invoke(cli, [*args, *options])
    assert result.exit_code == 1, result.output
    assert not result.stdout
    assert existing.read_bytes() == b"previous capture"
    if destination != existing:
        assert not destination.exists()


@pytest.mark.parametrize("args,module,collector,source", [row for row in SOURCE_COMMANDS if row[3]])
@pytest.mark.parametrize("status", ["observed", "provider_unavailable"])
def test_source_file_is_utf8_and_feeds_offline_report(
    args, module, collector, source, status, monkeypatch, tmp_path,
):
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["signals"]
    signal = next(row for row in example if row["source_id"] == source)
    rows = [signal] if status == "observed" else []
    calls = []

    def collect(**kwargs):
        calls.append(kwargs)
        return {"status": status, "signals": rows}

    monkeypatch.setattr(import_module(f"mcp_trendpulse.{module}"), collector, collect)
    destination = tmp_path / "capture.json"
    options = ["--execute", "--format", "signals-json"]
    runner = CliRunner()
    result = runner.invoke(cli, [*args, *options, "--output-file", str(destination)])
    assert len(calls) == 1
    assert not result.stdout
    if status != "observed":
        assert result.exit_code == 1, result.output
        assert status in result.stderr
        assert not destination.exists()
        return
    assert result.exit_code == 0, result.output
    assert destination.read_bytes().endswith(b"\n")
    assert json.loads(destination.read_bytes().decode("utf-8")) == {"signals": [signal]}
    legacy = runner.invoke(cli, [*args, *options])
    assert legacy.exit_code == 0, legacy.output
    assert json.loads(legacy.stdout) == json.loads(destination.read_text(encoding="utf-8"))
    report = runner.invoke(cli, ["intelligence", "research-report", "--input", str(destination), "--format", "json"])
    assert report.exit_code == 0, report.output
    assert json.loads(report.stdout)["source_provider_operations"] == 0


def test_offline_example_has_no_provider_operations():
    result = CliRunner().invoke(cli, [
        "intelligence", "research-report", "--input", str(EXAMPLE), "--format", "json",
    ])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["network_performed"] is False
    assert report["source_provider_operations"] == 0
    assert report["sqlite_or_quotas_modified"] is False
    assert report["paid_services_used"] is False
