"""Build and compare two clean, hash-pinned local release candidates.

The source archive is canonicalized without changing payload bytes. This
recipe is scoped to the same platform, Python, uv and build backend.
It never publishes, deploys or signs artifacts.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
BACKEND = "84.2.1"
MAX_MEMBERS = 10000
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_name(name):
    path = PurePosixPath(name)
    if (
        not name or path.is_absolute() or "\\" in name or ":" in name or "\0" in name
        or any(part in ("", ".", "..") for part in name.split("/"))
        or any(part.endswith((" ", ".")) for part in path.parts)
    ):
        raise ValueError("Invalid archive member path")
    return path


def inspect_archive(archive, *, single_root=True):
    """Return bounded regular-file/directory metadata and payload fingerprints."""
    seen = set()
    roots = set()
    rows = []
    total = 0
    with tarfile.open(archive, "r:*") as source:
        for member in source:
            if len(rows) >= MAX_MEMBERS:
                raise ValueError("Archive member limit exceeded")
            path = safe_name(member.name)
            roots.add(path.parts[0])
            # Reject aliases on case-insensitive target filesystems.
            folded = member.name.casefold()
            if folded in seen:
                raise ValueError("Duplicate archive member path")
            seen.add(folded)
            if member.isdir():
                if member.size != 0:
                    raise ValueError("Unexpected directory payload")
                rows.append((member.name, "directory", 0o755, 0, None))
                continue
            if not member.isfile() or not 0 <= member.size <= MAX_MEMBER_BYTES:
                raise ValueError("Unsupported archive member type or size")
            total += member.size
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("Archive payload limit exceeded")
            stream = source.extractfile(member)
            if stream is None:
                raise ValueError("Missing archive payload")
            with stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            mode = 0o755 if member.mode & 0o111 else 0o644
            rows.append((member.name, "file", mode, member.size, digest))
    if not rows or (single_root and len(roots) != 1):
        raise ValueError("Unexpected archive roots")
    return sorted(rows)


def canonicalize_sdist(source, destination, epoch):
    """Rewrite archive metadata, verify complete payload/entry equivalence."""
    if not 315532800 <= epoch <= 4294967295:
        raise ValueError("SOURCE_DATE_EPOCH is outside supported archive range")
    if source.resolve() == destination.resolve() or destination.exists():
        raise ValueError("Canonical archive requires a new destination")
    rows = inspect_archive(source)
    try:
        with tarfile.open(source, "r:*") as original, destination.open("xb") as raw:
            members = {member.name: member for member in original.getmembers()}
            # No filename or wall-clock timestamp in the gzip header.
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=epoch, compresslevel=9) as packed:
                with tarfile.open(fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT) as target:
                    for name, kind, mode, size, _ in rows:
                        info = tarfile.TarInfo(name)
                        info.type = tarfile.DIRTYPE if kind == "directory" else tarfile.REGTYPE
                        info.mode, info.size, info.mtime = mode, size, epoch
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        if kind == "directory":
                            target.addfile(info)
                        else:
                            stream = original.extractfile(members[name])
                            if stream is None:
                                raise ValueError("Missing source member")
                            with stream:
                                target.addfile(info, stream)
        if inspect_archive(destination) != rows:
            raise ValueError("Canonical archive payload verification failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return len(rows)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def run_build(source, output, env, *, sdist):
    command = [
        "uv", "build", "--offline", "--no-sources", "--no-build-isolation",
        "--python", sys.executable, "--out-dir", str(output),
        "--sdist" if sdist else "--wheel", str(source),
    ]
    subprocess.run(command, env=env, check=True, timeout=180)


def one_file(directory, pattern):
    files = list(directory.glob(pattern))
    if len(files) != 1:
        raise ValueError("Expected exactly one distribution artifact")
    return files[0]


def build_once(source_tar, work, epoch, env):
    source = work / "source"
    source.mkdir(parents=True)
    inspect_archive(source_tar, single_root=False)
    with tarfile.open(source_tar) as snapshot:
        snapshot.extractall(source, filter="data")
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
    if project["build-system"] != {
        "requires": [f"setuptools=={BACKEND}"], "build-backend": "setuptools.build_meta",
    }:
        raise ValueError("Source build backend differs from verified pin")
    raw = work / "raw"
    output = work / "artifacts"
    raw.mkdir()
    output.mkdir()
    run_build(source, raw, env, sdist=True)
    original = one_file(raw, "*.tar.gz")
    canonical = output / original.name
    members = canonicalize_sdist(original, canonical, epoch)
    # Build the wheel from the exact canonical source distribution, rather
    # than an editable checkout or a second different source tree.
    run_build(canonical, output, env, sdist=False)
    wheel = one_file(output, "*.whl")
    artifacts = {p.name: sha256_file(p) for p in (canonical, wheel)}
    return output, artifacts, members


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not sys.flags.isolated or sys.flags.optimize:
        raise SystemExit("Use the hash-pinned build interpreter with python -I")
    if importlib.metadata.version("setuptools") != BACKEND:
        raise SystemExit("Incorrect build backend version")
    revision = git("rev-parse", "--verify", "--end-of-options", f"{args.revision}^{{commit}}")
    if not re.fullmatch(r"[a-f0-9]{40,64}", revision):
        raise ValueError("Invalid commit identifier")
    epoch = int(git("show", "-s", "--format=%ct", revision))
    output = args.output.resolve()
    if output.exists():
        raise SystemExit("Output directory must not already exist")
    env = dict(os.environ, SOURCE_DATE_EPOCH=str(epoch), TZ="UTC", PYTHONHASHSEED="0")
    # Build in two independent clean source snapshots; never overwrite
    # existing dist files or write into the shared working checkout.
    with tempfile.TemporaryDirectory(prefix="trendpulse-repro-build-") as directory:
        work = Path(directory)
        snapshot = work / "source.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "--output", str(snapshot), revision],
                       check=True, timeout=60)
        first, hashes_a, members_a = build_once(snapshot, work / "first", epoch, env)
        _, hashes_b, members_b = build_once(snapshot, work / "second", epoch, env)
        if hashes_a != hashes_b or members_a != members_b:
            raise SystemExit("Independent build artifact hashes differ; no candidate emitted")
        # Stage a sibling directory and rename only after both builds match.
        output.parent.mkdir(parents=True, exist_ok=True)
        staged = Path(tempfile.mkdtemp(prefix=".trendpulse-repro-", dir=output.parent))
        try:
            for name in hashes_a:
                shutil.copyfile(first / name, staged / name)
                if sha256_file(staged / name) != hashes_a[name]:
                    raise ValueError("Copied artifact hash differs")
            receipt = {
                "schema_version": 1, "revision": revision, "source_date_epoch": epoch,
                "python": sys.version.split()[0], "platform": sys.platform,
                "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
                "setuptools": BACKEND, "sdist_members": members_a,
                "independent_builds": 2, "byte_identical": True,
                "artifacts": hashes_a, "release_approved": False,
            }
            if output.exists():
                raise ValueError("Output directory appeared during build")
            staged.rename(output)
        finally:
            if staged.exists():
                shutil.rmtree(staged)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
