"""The official probe toolchain is pinned and remains development-only."""

import json
import runpy
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "tools/mcp-conformance/package-lock.json"
HELPERS = runpy.run_path(str(ROOT / "scripts/run_official_mcp_checks.py"))


def test_package_lock_is_pinned_and_registry_only():
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    declared = json.loads((LOCK.parent / "package.json").read_text(encoding="utf-8"))
    assert declared["dependencies"] == HELPERS["EXPECTED"]
    assert declared["private"] is True
    for name, row in lock["packages"].items():
        if name:
            assert row["resolved"].startswith("https://registry.npmjs.org/")
            assert row["integrity"].startswith("sha512-")
    for name, version in HELPERS["EXPECTED"].items():
        record = lock["packages"][f"node_modules/{name}"]
        assert record["version"] == version
        assert record["integrity"] == HELPERS["INTEGRITY"][name]


def test_toolchain_requires_exact_reference_lock_and_versions(tmp_path):
    shutil.copyfile(LOCK, tmp_path / LOCK.name)
    for name, version in HELPERS["EXPECTED"].items():
        path = tmp_path / "node_modules" / name / "package.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"version": version}), encoding="utf-8")
    assert len(HELPERS["verify_toolchain"](tmp_path)) == 64
    changed = tmp_path / "node_modules/@modelcontextprotocol/inspector/package.json"
    changed.write_text(json.dumps({"version": "0.0.0"}), encoding="utf-8")
    with pytest.raises(AssertionError):
        HELPERS["verify_toolchain"](tmp_path)
    changed.write_text(json.dumps({"version": HELPERS["INSPECTOR"]}), encoding="utf-8")
    lock_path = tmp_path / LOCK.name
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["packages"]["node_modules/@modelcontextprotocol/inspector"]["integrity"] = "sha512-x"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(AssertionError):
        HELPERS["verify_toolchain"](tmp_path)


def test_development_toolchain_excluded_from_public_artifacts():
    assert "prune tools/mcp-conformance" in (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "tools/mcp-conformance/" in (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert '"/tools/mcp-conformance/"' in (ROOT / "scripts/check_public_distribution.py").read_text(encoding="utf-8")
