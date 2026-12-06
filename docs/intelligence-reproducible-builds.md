# V8.05c — Reproducible local distribution candidates

The package CI gate builds twice from independent clean Git snapshots of
the exact candidate commit. The build backend is pinned to setuptools
84.2.1; the isolated build interpreter installs its official wheel with
the SHA-256 in `tools/reproducible-build-requirements.txt`. The build
process uses uv offline without build isolation or source overrides.
No runtime dependency changes or package publication.

The original backend produced identical wheels with SOURCE_DATE_EPOCH,
but two raw source archives differed in gzip and generated tar member
timestamps. The member set and every regular-file payload were identical.
The recipe therefore canonicalizes the generated sdist: sorted entry
names, fixed commit timestamp, normalized owners and permission metadata,
no original gzip filename. Executable intent and every regular file's
size and SHA-256 must remain unchanged. Reject duplicate or unsafe paths,
links, special members and oversized archives. The canonical sdist is
the actual input to the wheel build.

From a repository checkout, with a new output directory and the
hash-pinned build interpreter:

```text
uv venv --python 3.12 build/repro-venv
uv pip sync --require-hashes --python <build-interpreter> tools/reproducible-build-requirements.txt
<build-interpreter> -I scripts/build_reproducible.py --output build/repro-artifacts
```

The script uses the commit's timestamp as SOURCE_DATE_EPOCH. It does
not include uncommitted changes, and emits the two artifacts only
after comparing their hashes from independent builds. The CI package
guard, metadata check and installed-wheel MCP tests subsequently
validate those exact candidate artifacts.

This is a same-toolchain reproducibility gate, not cross-platform
byte-equivalence, a reproducible native compiler or Python build,
trusted build provenance, a signed release, or permission to publish.
The existing release/publish workflows are not changed by this gate;
promotion requires a separate exact-artifact decision and acceptance.
