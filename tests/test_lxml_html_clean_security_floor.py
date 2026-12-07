"""Prevent vulnerable HTML-cleaner resolutions (CVE-2026-141555/141556)."""

import tomllib
from pathlib import Path

import pytest
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]
MINIMUM = Version("0.4.7")


@pytest.mark.parametrize("directory", [ROOT, ROOT / "desktop"])
def test_html_cleaner_security_floor_in_manifest_and_all_lock_branches(directory):
    project = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))
    assert "lxml-html-clean>=0.4.7" in project["project"]["dependencies"]
    lock = tomllib.loads((directory / "uv.lock").read_text(encoding="utf-8"))
    rows = [row for row in lock["package"] if row["name"] == "lxml-html-clean"]
    assert rows
    for row in rows:
        assert Version(row["version"]) >= MINIMUM
        assert not Version(row["version"]).is_prerelease
        assert row["source"]["registry"] == "https://pypi.org/simple"
        assert row["sdist"]["hash"].startswith("sha256:")
        assert row["wheels"]
        assert all(wheel["hash"].startswith("sha256:") for wheel in row["wheels"])
