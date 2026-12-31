"""Keep the approved public package/version in sync with the V3 release hold."""
import json
import runpy
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_public_version_and_python_floor():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert project["project"]["version"] == "0.4.0"
    assert manifest["version"] == manifest["packages"][0]["version"] == "0.4.0"
    assert project["project"]["requires-python"] == ">=3.11.5"
    for manifest_path in (
        "manifest.json",
        "plugin.json",
        "gemini-extension.json",
        ".claude-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
    ):
        declared = json.loads((ROOT / manifest_path).read_text(encoding="utf-8"))
        assert declared["version"] == project["project"]["version"], manifest_path


def test_public_package_excludes_unreleased_v3_pilot():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    find = project["tool"]["setuptools"]["packages"]["find"]
    assert find["where"] == ["src"]
    assert "mcp_trendpulse.mjau_v3" in find["exclude"]
    assert "mcp_trendpulse.mjau_v3.*" in find["exclude"]
    assert "prune src/mcp_trendpulse/mjau_v3" in (
        ROOT / "MANIFEST.in"
    ).read_text(encoding="utf-8")
    assert "prune tests" in (
        ROOT / "MANIFEST.in"
    ).read_text(encoding="utf-8")
    assert (ROOT / "src/mcp_trendpulse/mjau_v3/mcp.py").is_file()


def test_public_build_workflows_gate_artifacts_before_publish():
    step = "python scripts/check_public_distribution.py dist"
    for filename in ["ci.yml", "publish.yml"]:
        text = (ROOT / ".github/workflows" / filename).read_text(encoding="utf-8")
        assert step in text
        build = "scripts/build_reproducible.py --output dist"
        assert text.index(step) > text.index(build)
        assert text.index(step) < text.index("twine check")


def test_publish_uses_exact_checked_distribution_and_locked_runtime():
    text = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    assert "uv pip sync --require-hashes" in text
    assert "uv pip install --no-deps" in text
    assert "uv pip check" in text
    upload = text.index("Upload package distributions")
    assert text.index("scripts/verify_packaged_contracts.py") < upload
    assert text.index("scripts/audit_release_dependencies.py --mode wheel-smoke") < upload
    assert text.index("Download package distributions") > upload

def test_public_metadata_excludes_retired_offer():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert all("demand brief" not in label.casefold() for label in project["urls"])
    assert all("#demand-brief" not in url for url in project["urls"].values())


def test_scoped_release_rejects_bundled_provider_data():
    guard = runpy.run_path(str(ROOT / "scripts/check_public_distribution.py"))
    check = guard["assert_software_only"]
    check({"mcp_trendpulse/server.py", "mcp_trendpulse-0.4.0.dist-info/METADATA"}, "0.4.0", "wheel")
    with pytest.raises(AssertionError, match="non-software"):
        check({"mcp_trendpulse/data/articles.json"}, "0.4.0", "wheel")
    check({"mcp_trendpulse-0.4.0/README.md",
           "mcp_trendpulse-0.4.0/src/mcp_trendpulse/server.py"}, "0.4.0", "sdist")
    with pytest.raises(AssertionError, match="non-software"):
        check({"mcp_trendpulse-0.4.0/src/mcp_trendpulse/data/articles.json"}, "0.4.0", "sdist")


def test_scoped_release_status_is_explicit():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    notes = (ROOT / "docs/release-v0.4.0.md").read_text(encoding="utf-8")
    assert "experimental local research" in readme
    assert "not independently validated" in readme
    assert "software-only" in notes
    assert "0/500" in notes and "0 verified human reviews" in notes
    assert "not authorization to redistribute" in notes
