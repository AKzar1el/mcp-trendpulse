#!/usr/bin/env python3
"""Offline V8.03 dependency inventory: exact lock entries and installed METADATA.

This reads repository manifests and the selected interpreter's distribution
metadata, not package imports, credentials, install paths, or provider data.
A lock match is not wheel hash verification or a legal/security approval.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import re
import sys
import sysconfig
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_PACKAGES = 1000
SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,199}", re.I)
SAFE_VERSION = re.compile(r"[a-z0-9][a-z0-9.+!_-]{0,99}", re.I)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                          .encode("utf-8")).hexdigest()


def name(value):
    if not isinstance(value, str) or not SAFE_NAME.fullmatch(value):
        raise ValueError("Invalid distribution name")
    return re.sub(r"[-_.]+", "-", value).lower()


def version(value):
    if not isinstance(value, str) or not SAFE_VERSION.fullmatch(value):
        raise ValueError("Invalid distribution version")
    return value


def read_toml(path):
    if path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("Manifest byte limit exceeded")
    data = path.read_bytes()
    return tomllib.loads(data.decode("utf-8")), hashlib.sha256(data).hexdigest()


def lock_inventory(path, project_path):
    lock, lock_hash = read_toml(path)
    project, project_hash = read_toml(project_path)
    packages = lock["package"]
    if not isinstance(packages, list) or not 1 <= len(packages) <= MAX_PACKAGES:
        raise ValueError("Invalid lock package count")
    rows = []
    for p in packages:
        source = p.get("source", {})
        kinds = sorted(source)
        if kinds not in (["registry"], ["editable"], ["virtual"], ["path"], ["git"], ["url"]):
            raise ValueError("Unrecognized lock source kind")
        # No source paths/URLs exported. Archive hash presence is an inventory,
        # not validation of the actual installed distribution artifact.
        archives = [*p.get("wheels", []), *([p["sdist"]] if p.get("sdist") else [])]
        hashes = [a.get("hash") for a in archives]
        valid = [h for h in hashes if isinstance(h, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", h)]
        rows.append({"name": name(p["name"]), "version": version(p["version"]),
                     "source_kind": kinds[0], "archive_count": len(archives),
                     "sha256_archive_count": len(valid), "archive_hash_set_sha256": digest(sorted(valid)),
                     "dependency_count": len(p.get("dependencies", [])),
                     "lock_entry_sha256": digest(p)})
    rows.sort(key=lambda r: (r["name"], r["version"], r["lock_entry_sha256"]))
    manifest = project["project"]
    return {
        "lock_sha256": lock_hash, "project_manifest_sha256": project_hash,
        "package_entry_count": len(rows), "distinct_names": len({r["name"] for r in rows}),
        "registry_entries_without_all_archive_hashes": sum(
            r["source_kind"] == "registry" and (not r["archive_count"]
            or r["archive_count"] != r["sha256_archive_count"]) for r in rows),
        "direct_dependency_count": len(manifest.get("dependencies", [])),
        "optional_dependency_counts": {k: len(v) for k, v in sorted(manifest.get("optional-dependencies", {}).items())},
        "dependency_group_counts": {k: len(v) for k, v in sorted(project.get("dependency-groups", {}).items())},
        "packages": rows,
    }


def _short_license(value):
    # License metadata is untrusted. Do not output entire embedded license
    # bodies, URLs, contacts, escape sequences or arbitrary metadata fields.
    if (isinstance(value, str) and len(value) <= 160
            and re.fullmatch(r"[a-zA-Z0-9 ._+()/:,-]+", value)
            and "://" not in value):
        return value
    return None


def installed_inventory(distributions, lock):
    rows = []
    pairs = {(r["name"], r["version"]) for r in lock["packages"]}
    seen = set()
    for dist in distributions:
        if len(rows) >= MAX_PACKAGES:
            raise ValueError("Installed package count exceeds limit")
        m = dist.metadata
        n, v = name(m["Name"]), version(m["Version"])
        if n in seen:
            raise ValueError("Duplicate installed distribution name")
        seen.add(n)
        # Exact installed metadata text fingerprint; no package import and no
        # direct_url.json, filesystem path, environment or raw metadata output.
        raw = dist.read_text("METADATA")
        if raw is None:
            raw = dist.read_text("PKG-INFO")
        if raw is None or len(raw.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError("Missing or oversized distribution metadata")
        expression = m.get("License-Expression")
        legacy = m.get("License")
        classifiers = sorted({x for x in m.get_all("Classifier", [])
                              if x.startswith("License ::") and _short_license(x)})
        license_files = m.get_all("License-File", [])
        record_files = [str(x) for x in (dist.files or ())]
        listed_licenses = sum(bool(re.search(r"(?:\.dist-info/)(?:licenses/|(?:LICENSE|COPYING|NOTICE)(?:[._/-]|$))",
                                             x, re.I)) for x in record_files)
        rows.append({
            "name": n, "version": v, "name_version_in_lock": (n, v) in pairs,
            "metadata_utf8_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "requires_dist_count": len(m.get_all("Requires-Dist", [])),
            "requires_dist_sha256": digest(sorted(m.get_all("Requires-Dist", []))),
            "license_expression": _short_license(expression),
            "legacy_license_label": _short_license(legacy),
            "legacy_license_sha256": hashlib.sha256(legacy.encode("utf-8")).hexdigest() if legacy else None,
            "license_classifiers": classifiers,
            "declared_license_file_count": len(license_files),
            "record_listed_license_file_count": listed_licenses,
            "license_evidence_present": bool(expression or legacy or classifiers or license_files or listed_licenses),
        })
    rows.sort(key=lambda r: r["name"])
    mismatch = [r["name"] for r in rows if not r["name_version_in_lock"]]
    return {"package_count": len(rows), "name_version_mismatch_count": len(mismatch),
            "mismatched_names": mismatch, "license_evidence_missing_count": sum(
                not r["license_evidence_present"] for r in rows),
            "license_expression_missing_count": sum(r["license_expression"] is None for r in rows),
            "packages": rows}


def installed_site_distributions():
    """Only physical install metadata, not editable checkout egg-info.

    A source checkout can expose extra distribution metadata via its .pth
    file. Inventory the interpreter's actual purelib/platlib directories;
    separately report all visible duplicate names and version conflicts.
    Do not silently deduplicate genuinely distinct installed packages.
    """
    dirs = {str(Path(sysconfig.get_path(k)).resolve()) for k in ("purelib", "platlib")}
    return metadata.distributions(path=sorted(dirs))


def visible_metadata_summary(distributions):
    counts, versions = Counter(), defaultdict(set)
    for i, dist in enumerate(distributions):
        if i >= MAX_PACKAGES:
            raise ValueError("Visible distribution metadata count exceeds limit")
        n, v = name(dist.metadata["Name"]), version(dist.metadata["Version"])
        counts[n] += 1
        versions[n].add(v)
    return {
        "visible_metadata_entry_count": sum(counts.values()),
        "duplicate_visible_names": sorted(n for n, count in counts.items() if count > 1),
        "conflicting_visible_version_names": sorted(n for n, values in versions.items() if len(values) > 1),
        "inventory_scope": "interpreter_purelib_and_platlib_only",
        "source_tree_metadata_not_counted_as_installed": True,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("locked-dev", "wheel-smoke", "desktop", "lock-only"), required=True)
    args = parser.parse_args(argv)
    locks = {
        "root": lock_inventory(ROOT/"uv.lock", ROOT/"pyproject.toml"),
        "desktop": lock_inventory(ROOT/"desktop"/"uv.lock", ROOT/"desktop"/"pyproject.toml"),
    }
    installed = (None if args.mode == "lock-only" else
                 installed_inventory(installed_site_distributions(), locks["desktop" if args.mode == "desktop" else "root"]))
    visible = None if installed is None else visible_metadata_summary(metadata.distributions())
    summary = {
        "schema_version": 1, "mode": args.mode, "python_version": ".".join(map(str, sys.version_info[:3])),
        "locks": {k: {**{a: b for a, b in v.items() if a != "packages"},
                      "package_inventory_sha256": digest(v["packages"])} for k, v in locks.items()},
        "installed": ({**{k: v for k, v in installed.items() if k != "packages"},
                       "package_inventory_sha256": digest(installed["packages"])} if installed is not None else None),
        "visible_metadata": visible,
        "artifact_hash_verified": False, "license_compatibility_verified": False,
        "security_advisory_scan_performed": False, "release_approved": False,
    }
    summary["manifest_id"] = digest(summary)
    for k, lock in sorted(locks.items()):
        for row in lock["packages"]:
            print("DEPENDENCY_LOCK_ROW "+json.dumps({"lock": k, **row}, sort_keys=True, ensure_ascii=True))
    if installed is not None:
        for row in installed["packages"]:
            print("DEPENDENCY_INSTALLED_ROW "+json.dumps(row, sort_keys=True, ensure_ascii=True))
    print("DEPENDENCY_MANIFEST_SUMMARY "+json.dumps(summary, sort_keys=True, ensure_ascii=True))
    # Wheel smoke intentionally resolves outside the lock. Report mismatches,
    # never silently count that resolution as the locked runtime.
    if args.mode == "locked-dev" and (not installed["package_count"] or installed["name_version_mismatch_count"]
                                      or visible["conflicting_visible_version_names"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
