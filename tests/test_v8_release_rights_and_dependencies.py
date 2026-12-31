"""V8.03 coverage and offline manifest checks; not rights certification."""
import json
import runpy
from email.parser import Parser
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

from mcp_trendpulse import intelligence_core, intelligence_settings, intelligence_trend_investigate
from mcp_trendpulse import news_intelligence_investigate
from mcp_trendpulse.mjau_v2 import depsdev_graph, endoflife_release, github_stars, hf_catalog, openssf_scorecard
from mcp_trendpulse.mjau_v3 import budgeted_sources
from mcp_trendpulse.news_intelligence_schema import _url

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = runpy.run_path(str(ROOT/"scripts"/"audit_release_dependencies.py"))


def ledger():
    return json.loads((ROOT/"docs"/"intelligence-provider-rights-v8.json").read_text("utf-8"))


def test_named_source_registries_have_exact_ledger_coverage():
    data = ledger()
    rows = data["sources"]
    groups = {}
    for row in rows:
        groups.setdefault(row["group"], set()).add(row["id"])
    assert len({(r["group"], r["id"]) for r in rows}) == len(rows) == data["provider_record_count"]
    assert {k: len(v) for k, v in groups.items()} == data["source_groups"]
    assert groups["catalog"] == {r["id"] for r in intelligence_core.source_catalog()}
    assert groups["news"] == set(news_intelligence_investigate.SOURCES)
    assert groups["trend"] == set(get_args(get_type_hints(intelligence_trend_investigate.SignalRequest)["source"]))
    assert groups["mjau_v2"] == {m.SOURCE for m in (
        depsdev_graph, endoflife_release, github_stars, hf_catalog, openssf_scorecard)}
    assert groups["mjau_v3"] == {budgeted_sources.WIKIDATA_BUDGET_KEY, budgeted_sources.OSV_BUDGET_KEY}
    assert set(intelligence_settings.PROVIDERS).issubset(groups["catalog"] | groups["other"] | {"bing_webmaster"})


def test_no_ledger_record_self_approves_public_release():
    data = ledger()
    assert data["public_commercial_release_approved"] is False
    for row in data["sources"]:
        assert row["public_commercial_release_approved"] is False
        for key in ("access", "scope", "rights_scope", "attribution", "retention", "downstream"):
            assert isinstance(row[key], str) and row[key].strip()
        for url in row["policy_references"]:
            _url(url)
        assert bool(row["checked_on"]) == (row["evidence_basis"] == "current_primary_policy")
        if row["checked_on"]:
            assert row["policy_references"]
    for row in data["osv_feed_license_hints"]:
        assert row["record_rights_verified"] is False and row["bulk_redistribution_approved"] is False
    assert "Chainguard / Wolfi" in {r["feed"] for r in data["osv_feed_license_hints"]}
    assert "expired" in data["cache_retention_gap"].lower() or "expiry" in data["cache_retention_gap"].lower()


def test_both_repository_locks_parse_and_preserve_archive_identity():
    for parent in (ROOT, ROOT/"desktop"):
        result = SCRIPT["lock_inventory"](parent/"uv.lock", parent/"pyproject.toml")
        assert result["package_entry_count"] == len(result["packages"])
        assert result["distinct_names"] <= result["package_entry_count"]
        assert result["registry_entries_without_all_archive_hashes"] == 0
        assert any(p["name"] == "mcp-trendpulse" for p in result["packages"])
        assert len(result["lock_sha256"]) == 64


class Distribution:
    def __init__(self, n="demo", v="1.0", license_expression="MIT", legacy=None):
        fields = [f"Name: {n}", f"Version: {v}"]
        if license_expression is not None:
            fields.append("License-Expression: " + license_expression)
        if legacy:
            # Distribution METADATA uses RFC-style folded fields. Construct
            # actual valid continuation lines rather than asking Message to
            # serialize an invalid header containing an unindented newline.
            fields.append("License: " + legacy.replace("\n", "\n "))
        fields.extend(("Requires-Dist: other>=1", "License-File: licenses/LICENSE"))
        self.raw = "\n".join(fields) + "\n\n"
        self.metadata = Parser().parsestr(self.raw)
        self.files = ["demo-1.0.dist-info/licenses/LICENSE", "private/config.json"]

    def read_text(self, filename):
        assert filename == "METADATA"
        return self.raw


def test_installed_metadata_receipt_and_mismatch_not_artifact_verification():
    lock = {"packages": [{"name": "demo", "version": "1.0"}]}
    rows = SCRIPT["installed_inventory"]([Distribution(), Distribution("other", "2.0")], lock)
    assert rows["package_count"] == 2 and rows["mismatched_names"] == ["other"]
    assert rows["packages"][0]["license_expression"] == "MIT"
    assert rows["packages"][0]["record_listed_license_file_count"] == 1
    assert len(rows["packages"][0]["metadata_utf8_sha256"]) == 64
    assert "private/config.json" not in str(rows)


def test_duplicate_distribution_names_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        SCRIPT["installed_inventory"]([Distribution("demo_pkg"), Distribution("Demo.Pkg")], {"packages": []})


def test_long_or_multiline_license_body_not_echoed():
    raw = "private license body\ncontact@example.org"
    row = SCRIPT["installed_inventory"](
        [Distribution(license_expression=None, legacy=raw)], {"packages": []})["packages"][0]
    assert row["legacy_license_label"] is None and row["legacy_license_sha256"]
    assert raw not in str(row) and "contact@example.org" not in str(row)
    assert row["license_evidence_present"]


def test_local_source_without_hashes_not_confused_with_registry():
    result = SCRIPT["lock_inventory"](ROOT/"uv.lock", ROOT/"pyproject.toml")
    project = next(x for x in result["packages"] if x["name"] == "mcp-trendpulse")
    assert project["source_kind"] == "editable"
    assert project["archive_count"] == 0


def test_visible_metadata_duplicate_names_and_conflicting_versions_are_explicit():
    result = SCRIPT["visible_metadata_summary"]([
        Distribution("demo", "1.0"), Distribution("Demo", "1.0"),
        Distribution("other", "2.0"), Distribution("other", "3.0"),
    ])
    assert result["visible_metadata_entry_count"] == 4
    assert result["duplicate_visible_names"] == ["demo", "other"]
    assert result["conflicting_visible_version_names"] == ["other"]
    assert result["source_tree_metadata_not_counted_as_installed"]


def test_install_scope_deduplicates_interpreter_library_paths(monkeypatch, tmp_path):
    module = SCRIPT["installed_site_distributions"].__globals__
    seen = []
    monkeypatch.setattr(module["sysconfig"], "get_path", lambda key: str(tmp_path))
    def discover(*, path):
        seen.extend(path)
        return [Distribution()]
    monkeypatch.setattr(module["metadata"], "distributions", discover)
    assert len(SCRIPT["installed_site_distributions"]()) == 1
    assert seen == [str(tmp_path.resolve())]
