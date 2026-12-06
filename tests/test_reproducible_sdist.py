"""Canonical archive normalization must never disguise payload changes."""

import gzip
import io
import runpy
import tarfile
from pathlib import Path

import pytest


HELPERS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_reproducible.py"))
canonicalize = HELPERS["canonicalize_sdist"]
inspect = HELPERS["inspect_archive"]
EPOCH = 1796579116


def fixture(path, timestamp, entries):
    with path.open("wb") as stream:
        with gzip.GzipFile(filename=path.name, fileobj=stream, mode="wb", mtime=timestamp) as packed:
            with tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for name, kind, data in entries:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    info.mtime = timestamp + 0.125
                    info.uid, info.gid = 111, 222
                    info.uname, info.gname = "fixture-user", "fixture-group"
                    info.mode = 0o755
                    if kind == tarfile.REGTYPE:
                        info.size = len(data)
                        archive.addfile(info, io.BytesIO(data))
                    else:
                        if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                            info.linkname = "other"
                        archive.addfile(info)


def test_archive_timestamps_order_ownership_normalized_but_payload_preserved(tmp_path):
    entries = [
        ("pkg", tarfile.DIRTYPE, b""),
        ("pkg/second.txt", tarfile.REGTYPE, b"second"),
        ("pkg/first.txt", tarfile.REGTYPE, b"first"),
    ]
    a, b = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    fixture(a, EPOCH + 1, entries)
    fixture(b, EPOCH + 2, list(reversed(entries)))
    assert a.read_bytes() != b.read_bytes()
    ca, cb = tmp_path / "ca.tar.gz", tmp_path / "cb.tar.gz"
    assert canonicalize(a, ca, EPOCH) == canonicalize(b, cb, EPOCH) == 3
    assert ca.read_bytes() == cb.read_bytes()
    assert inspect(ca) == inspect(a)
    with tarfile.open(ca) as archive:
        assert all(m.mtime == EPOCH and m.uid == m.gid == 0 for m in archive)
    changed = tmp_path / "changed.tar.gz"
    fixture(b, EPOCH + 3, entries[:-1] + [("pkg/first.txt", tarfile.REGTYPE, b"different")])
    canonicalize(b, changed, EPOCH)
    assert inspect(changed) != inspect(ca)
    assert changed.read_bytes() != ca.read_bytes()


@pytest.mark.parametrize("entries", [
    [("../escape", tarfile.REGTYPE, b"x")],
    [("/absolute", tarfile.REGTYPE, b"x")],
    [("pkg/../escape", tarfile.REGTYPE, b"x")],
    [("pkg/unsafe\\path", tarfile.REGTYPE, b"x")],
    [("pkg/link", tarfile.SYMTYPE, b"")],
    [("pkg/link", tarfile.LNKTYPE, b"")],
    [("pkg/device", tarfile.CHRTYPE, b"")],
    [("pkg/duplicate", tarfile.REGTYPE, b"x"), ("pkg/DUPLICATE", tarfile.REGTYPE, b"y")],
    [("pkg/file", tarfile.REGTYPE, b"x"), ("other/file", tarfile.REGTYPE, b"y")],
])
def test_archive_rejects_unsafe_members_without_emitting_output(tmp_path, entries):
    source, output = tmp_path / "raw.tar.gz", tmp_path / "canonical.tar.gz"
    fixture(source, EPOCH, entries)
    with pytest.raises(ValueError):
        canonicalize(source, output, EPOCH)
    assert not output.exists()


def test_archive_never_overwrites_existing_destination(tmp_path):
    source, output = tmp_path / "raw.tar.gz", tmp_path / "canonical.tar.gz"
    fixture(source, EPOCH, [("pkg/file", tarfile.REGTYPE, b"x")])
    output.write_bytes(b"retain")
    with pytest.raises(ValueError):
        canonicalize(source, output, EPOCH)
    assert output.read_bytes() == b"retain"
