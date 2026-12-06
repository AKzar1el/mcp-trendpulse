"""Atomic publication, failure recovery and destination preservation."""

import errno
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from mcp_trendpulse import _safe_export as export


def test_new_export_is_complete_utf8_with_no_staging_file(tmp_path):
    target = tmp_path / "evidence.json"
    export.write_text_export(target, '{"title":"Slovenščina"}\n')
    assert target.read_bytes() == '{"title":"Slovenščina"}\n'.encode()
    assert list(tmp_path.iterdir()) == [target]
    if os.name == "posix":
        assert target.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("replace_existing", [False, True])
def test_partial_stage_write_does_not_publish_or_damage_previous(monkeypatch, tmp_path, replace_existing):
    target = tmp_path / "evidence.json"
    if replace_existing:
        target.write_bytes(b"previous")
    def fail(handle, payload):
        handle.write(payload[:3])
        handle.flush()
        raise OSError(errno.ENOSPC, "synthetic disk full")
    monkeypatch.setattr(export, "_write_staged_payload", fail)
    with pytest.raises(OSError, match="synthetic disk full"):
        export.write_text_export(target, "new evidence", replace_existing=replace_existing)
    if replace_existing:
        assert target.read_bytes() == b"previous"
        assert list(tmp_path.iterdir()) == [target]
    else:
        assert not list(tmp_path.iterdir())


def test_fsync_failure_prevents_publication(monkeypatch, tmp_path):
    def fail(_):
        raise OSError("synthetic flush failure")
    monkeypatch.setattr(export.os, "fsync", fail)
    with pytest.raises(OSError, match="synthetic flush failure"):
        export.write_text_export(tmp_path / "evidence.json", "complete")
    assert not list(tmp_path.iterdir())


def test_new_destination_race_preserves_competing_writer(monkeypatch, tmp_path):
    target = tmp_path / "evidence.json"
    original = export._write_staged_payload
    def race(handle, payload):
        original(handle, payload)
        assert not target.exists()
        target.write_bytes(b"other writer")
    monkeypatch.setattr(export, "_write_staged_payload", race)
    with pytest.raises(FileExistsError):
        export.write_text_export(target, "new evidence")
    assert target.read_bytes() == b"other writer"
    assert list(tmp_path.iterdir()) == [target]


def test_two_simultaneous_exports_only_publish_one_complete_document(monkeypatch, tmp_path):
    target = tmp_path / "evidence.json"
    barrier = Barrier(2, timeout=5)
    original = export._write_staged_payload
    def stage(handle, payload):
        original(handle, payload)
        barrier.wait()
    monkeypatch.setattr(export, "_write_staged_payload", stage)
    def attempt(document):
        try:
            export.write_text_export(target, document)
            return True
        except FileExistsError:
            return False
    documents = ["a" * 10000, "b" * 10000]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, documents))
    assert results.count(True) == 1
    assert target.read_text() == documents[results.index(True)]
    assert list(tmp_path.iterdir()) == [target]


def test_unsupported_atomic_no_replace_fails_closed(monkeypatch, tmp_path):
    def fail(*_):
        raise OSError(errno.ENOTSUP, "no hard-link support")
    monkeypatch.setattr(export.os, "link", fail)
    with pytest.raises(OSError, match="no hard-link support"):
        export.write_text_export(tmp_path / "evidence.json", "complete")
    assert not list(tmp_path.iterdir())


def test_replacement_is_atomic_and_refuses_multiply_linked_file(tmp_path):
    target = tmp_path / "evidence.json"
    target.write_text("previous")
    export.write_text_export(target, "replacement", replace_existing=True)
    assert target.read_text() == "replacement"
    alias = tmp_path / "alias"
    os.link(target, alias)
    with pytest.raises(OSError, match="single-link"):
        export.write_text_export(target, "rejected", replace_existing=True)
    assert target.read_text() == alias.read_text() == "replacement"


@pytest.mark.parametrize("replace_existing", [False, True])
def test_dangling_symlink_destination_not_followed(tmp_path, replace_existing):
    missing = tmp_path / "missing"
    target = tmp_path / "evidence.json"
    try:
        target.symlink_to(missing)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable in test environment")
    with pytest.raises(OSError):
        export.write_text_export(target, "private", replace_existing=replace_existing)
    assert target.is_symlink() and not missing.exists()


def test_size_and_encoding_rejected_before_staging(monkeypatch, tmp_path):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 3)
    target = tmp_path / "evidence.json"
    with pytest.raises(OSError, match="byte limit"):
        export.write_text_export(target, "éé")
    with pytest.raises(UnicodeError):
        export.write_text_export(target, "\ud800")
    assert not list(tmp_path.iterdir())


def test_cleanup_failure_after_publish_distinguished_from_failed_publication(monkeypatch, tmp_path):
    target = tmp_path / "evidence.json"
    original = export.Path.unlink
    def fail(path, *args, **kwargs):
        if path.name.startswith(export.STAGING_PREFIX):
            raise OSError("synthetic cleanup failure")
        return original(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(export.Path, "unlink", fail)
        with pytest.raises(export.ExportCleanupError) as info:
            export.write_text_export(target, "complete")
    assert info.value.published
    assert target.read_text() == "complete"
    stages = list(tmp_path.glob(export.STAGING_PREFIX + "*"))
    assert len(stages) == 1
    stages[0].unlink()
    assert target.read_text() == "complete"
