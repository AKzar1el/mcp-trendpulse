"""Keep the offline evidence onboarding path discoverable and executable."""

import json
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
    )],
])
def test_documented_source_export_is_available(command):
    result = CliRunner().invoke(cli, [*command, "--help"])
    assert result.exit_code == 0, result.output
    assert "signals-json" in result.output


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
