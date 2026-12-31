"""Atomic publication of explicit, local UTF-8 evidence exports.

Use a same-directory staging file, flush it before publication, and rely
on filesystem-level no-replace semantics rather than checking existence
before an ordinary rename. No automatic directories, backups or uploads.
The destination directory must be trusted and controlled by the operator.
"""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from pathlib import Path
from typing import BinaryIO

MAX_EXPORT_BYTES = 16 * 1024 * 1024
STAGING_PREFIX = ".trendpulse-export-"


class ExportCleanupError(OSError):
    """Distinguish successful publication from failure to remove staging."""

    def __init__(self, *, published: bool) -> None:
        self.published = published
        super().__init__(
            "Complete export was published; a staging file may remain"
            if published else "Export was not published; a staging file may remain"
        )


def _write_staged_payload(handle: BinaryIO, payload: bytes) -> None:
    if handle.write(payload) != len(payload):
        raise OSError("Incomplete staging write")
    handle.flush()
    os.fsync(handle.fileno())


def write_text_export(destination: str | Path, document: str, *, replace_existing: bool = False) -> None:
    """Publish a complete file or preserve the previous destination.

    Default publication uses a hard link with atomic no-replace semantics.
    Filesystems without hard-link support fail closed; direct final-path
    writes are not a fallback. Explicit legacy replacement uses os.replace
    and refuses symlinks, nonregular files and multiply-linked destinations.
    This is not a defense against concurrent mutation of an untrusted
    directory. Directory fsync and multi-file atomicity are not provided.
    """
    if type(replace_existing) is not bool:
        raise ValueError("Invalid export replacement flag")
    payload = document.encode("utf-8", errors="strict")
    if len(payload) > MAX_EXPORT_BYTES:
        raise OSError("Export exceeds the 16 MiB byte limit")
    path = Path(destination)
    if not path.parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "Export directory must already exist")
    try:
        existing = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not replace_existing:
            raise FileExistsError(errno.EEXIST, "Export destination already exists")
        if not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1:
            raise OSError("Export replacement requires a regular single-link file")

    fd, staging_name = tempfile.mkstemp(prefix=STAGING_PREFIX, suffix=".tmp", dir=path.parent)
    staging = Path(staging_name)
    published = False
    try:
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            _write_staged_payload(handle, payload)
        if replace_existing:
            os.replace(staging, path)
        else:
            # Even if the destination appeared after preflight, link fails
            # without changing it. Never fall back to a truncating write.
            os.link(staging, path)
        published = True
    finally:
        try:
            staging.unlink(missing_ok=True)
        except OSError as exc:
            raise ExportCleanupError(published=published) from exc
