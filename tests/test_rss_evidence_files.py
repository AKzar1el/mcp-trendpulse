"""Offline RSS CLI evidence must be regular, distinct files."""

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from mcp_trendpulse.cli import cli


@pytest.fixture
def captures(tmp_path):
    payload = {
        "schema_version": 1,
        "source": "google_news_rss",
        "content_level": "rss_headline_only",
        "count": 1,
        "headlines": [{
            "title": "Saved headline",
            "url": "https://news.google.com/rss/articles/example",
            "publisher": "Example",
            "publish_date": "2026-11-19T10:00:00Z",
        }],
    }
    older, newer = tmp_path / "older.json", tmp_path / "newer.json"
    for path in (older, newer):
        path.write_text(json.dumps(payload), encoding="utf-8")
    return older, newer


def _invoke(command, captures, destination):
    older, newer = captures
    args = ([command, "--evidence", str(older)] if command == "rss-review"
            else [command, "--older", str(older), "--newer", str(newer)])
    with patch("mcp_trendpulse.cli.get_provider_set", side_effect=AssertionError("offline only")):
        return CliRunner().invoke(cli, [*args, "--output-file", str(destination)])


@pytest.mark.parametrize("command,position", [("rss-review", 0), ("rss-compare", 0), ("rss-compare", 1)])
@pytest.mark.parametrize("replace_after_stat", [False, True])
def test_rss_rejects_nonregular_evidence(tmp_path, captures, monkeypatch, command, position, replace_after_stat):
    target = captures[position]
    destination = tmp_path / "report.md"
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

    try:
        monkeypatch.setattr(Path, "stat", evidence_stat)
        monkeypatch.setattr(os, "open", open_evidence)
        result = _invoke(command, captures, destination)
        assert result.exit_code == 1, result.output
        assert "Evidence must be a regular file" in result.output
        assert len(opened) == int(replace_after_stat)
        for fd in opened:
            with pytest.raises(OSError):
                os.fstat(fd)
        assert not destination.exists()
    finally:
        os.close(read_fd)


def test_rss_compare_uses_opened_capture_identity(tmp_path, captures, monkeypatch):
    older, newer = captures
    original_open = os.open

    def replace_newer(path, flags, *args, **kwargs):
        if os.fspath(path) == str(newer):
            path = older
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_newer)
    destination = tmp_path / "report.md"
    result = _invoke("rss-compare", captures, destination)
    assert result.exit_code == 1, result.output
    assert "two distinct captures" in result.output
    assert not destination.exists()


@pytest.mark.parametrize("command", ["rss-review", "rss-compare"])
def test_rss_still_rejects_symlink_evidence(tmp_path, captures, command):
    older, newer = captures
    alias = tmp_path / "alias.json"
    try:
        alias.symlink_to(older)
    except (OSError, NotImplementedError):
        pytest.skip("filesystem does not support symlinks")
    destination = tmp_path / "report.md"
    result = _invoke(command, (alias, newer), destination)
    assert result.exit_code == 1, result.output
    assert "Symbolic-link RSS evidence is not supported" in result.output
    assert not destination.exists()
