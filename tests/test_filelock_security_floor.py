"""Keep every resolver branch above the December 2026 filelock security floor."""

import tomllib
from pathlib import Path

import pytest
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("directory", [ROOT, ROOT / "desktop"])
def test_filelock_security_floor_in_manifest_and_all_lock_branches(directory):
    project = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))
    assert "filelock>=4.3.0" in project["project"]["dependencies"]
    lock = tomllib.loads((directory / "uv.lock").read_text(encoding="utf-8"))
    rows = [row for row in lock["package"] if row["name"] == "filelock"]
    assert rows
    for row in rows:
        version = Version(row["version"])
        assert version >= Version("4.3.0")
        assert not version.is_prerelease
        assert row["source"]["registry"] == "https://pypi.org/simple"
        assert row["sdist"]["hash"].startswith("sha256:")
        assert row["wheels"]
        assert all(wheel["hash"].startswith("sha256:") for wheel in row["wheels"])
