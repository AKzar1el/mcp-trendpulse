"""V7.06: offline review of permitted public image/video metadata.

No media bytes, remote requests, archive retrieval, biometric processing,
content authenticity checks, inference, persistent storage or tool registry.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import combinations
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, field_validator, model_validator

from mcp_trendpulse.claim_intelligence_graph import _typed
from mcp_trendpulse.claim_intelligence_investigate import _public_projection
from mcp_trendpulse.intelligence_trend_explain import _bounded, _fingerprint
from mcp_trendpulse.news_intelligence_investigate import _md
from mcp_trendpulse.news_intelligence_schema import Digest, FrozenModel, _digest, _url, _utc

METHOD = "permitted_multimedia_metadata_review_v1"
MAX_OBSERVATIONS = 16
MAX_ARCHIVE_CHECKS = 16
MAX_COMPARISONS = 128
MAX_REPORT_BYTES = 1024 * 1024
_ARCHIVE_HOST = "web.archive.org"
_ARCHIVE_PATH = re.compile(r"/web/([0-9]{14})(?:id_)?/(https://.+)")
_MIME = {
    "image": frozenset({"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"}),
    "video": frozenset({"video/mp4", "video/webm", "video/quicktime", "video/mpeg", "video/ogg"}),
}
_FIELDS = ("media_kind", "mime_type", "width", "height", "duration_ms", "byte_length")
_PRIORITY = {
    "declared_hash_metadata_conflict": 0, "declared_hash_differs": 1, "metadata_differs": 2,
    "declared_hash_agrees": 3, "metadata_fields_agree": 4,
}


def _public_metadata_url(value):
    """Narrow query-free citation policy, not an egress authorization."""
    _url(value)
    try:
        decoded = unquote(value, errors="strict")
    except UnicodeDecodeError:
        raise ValueError("Invalid UTF-8 metadata citation encoding") from None
    if (len(value) > 1024 or not value.isascii() or "?" in decoded or "#" in decoded
            or "@" in decoded or "\\" in decoded or "%" in decoded
            or any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in decoded)):
        raise ValueError("Expected bounded public query-free metadata citation")
    _public_projection(value)
    return value


def _original_url(value):
    value = _public_metadata_url(value)
    if urlsplit(value).hostname == _ARCHIVE_HOST:
        raise ValueError("Archive replay is not an original source URL")
    return value


def _dt(value):
    return datetime.fromisoformat(value)


def _identity(model, field):
    expected = _digest(model.model_dump(mode="json", exclude={field}))
    if getattr(model, field) not in (None, expected):
        raise ValueError("Multimedia metadata identity mismatch")
    object.__setattr__(model, field, expected)


class MetadataPermission(FrozenModel):
    """Caller attests permission to include this public projection in a report."""

    terms_url: str
    permission_scope: Literal["public_metadata_only", "public_metadata_and_asset_hash"]
    basis: Literal["caller_attested"] = "caller_attested"

    @field_validator("terms_url")
    @classmethod
    def _terms(cls, value):
        return _public_metadata_url(value)


class AssetMetadata(FrozenModel):
    """Bounded caller-supplied technical fields, never decoded media."""

    media_kind: Literal["image", "video"]
    mime_type: str
    width: int | None = Field(default=None, ge=1, le=100000)
    height: int | None = Field(default=None, ge=1, le=100000)
    duration_ms: int | None = Field(default=None, ge=0, le=31_536_000_000)
    byte_length: int | None = Field(default=None, ge=1, le=2**53-1)
    declared_asset_sha256: Digest | None = None
    digest_basis: Literal["caller_attested_complete_asset_bytes"] | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.mime_type not in _MIME[self.media_kind]:
            raise ValueError("Unsupported image/video MIME type")
        if (self.width is None) != (self.height is None):
            raise ValueError("Supply both dimensions or neither")
        if self.media_kind == "image" and self.duration_ms is not None:
            raise ValueError("Duration is only supported for video")
        if (self.declared_asset_sha256 is None) != (self.digest_basis is None):
            raise ValueError("Declared digest requires explicit complete-byte basis")
        return self


def _check_permission(metadata, permission):
    if (metadata is not None and metadata.declared_asset_sha256 is not None
            and permission.permission_scope != "public_metadata_and_asset_hash"):
        raise ValueError("Asset digest requires explicit metadata and hash permission")


class MediaObservation(FrozenModel):
    """Caller-designated original source/asset pair and reported metadata."""

    observation_id: Digest | None = None
    original_source_url: str
    asset_url: str
    captured_at: str
    reported_publication_at: str | None = None
    metadata_basis: Literal["publisher_metadata", "caller_asset_metadata", "repository_metadata"]
    metadata: AssetMetadata
    permission: MetadataPermission

    @field_validator("original_source_url", "asset_url")
    @classmethod
    def _source(cls, value):
        return _original_url(value)

    @field_validator("captured_at", "reported_publication_at")
    @classmethod
    def _time(cls, value):
        return _utc(value) if value is not None else None

    @model_validator(mode="after")
    def _check(self):
        if self.reported_publication_at is not None and _dt(self.reported_publication_at) > _dt(self.captured_at):
            raise ValueError("Reported publication follows metadata capture")
        _check_permission(self.metadata, self.permission)
        _identity(self, "observation_id")
        return self


class ArchiveObservation(FrozenModel):
    """Caller-supplied archive locator or unavailable outcome, not a live check."""

    archive_observation_id: Digest | None = None
    original_source_url: str
    asset_url: str
    target_kind: Literal["source_page", "asset"]
    checked_at: str
    status: Literal["locator_supplied", "unavailable", "not_found_reported", "not_checked"]
    archive_url: str | None = None
    locator_capture_at: str | None = None
    archived_asset_metadata: AssetMetadata | None = None
    permission: MetadataPermission

    @field_validator("original_source_url", "asset_url")
    @classmethod
    def _source(cls, value):
        return _original_url(value)

    @field_validator("archive_url")
    @classmethod
    def _archive(cls, value):
        return _public_metadata_url(value) if value is not None else None

    @field_validator("checked_at", "locator_capture_at")
    @classmethod
    def _time(cls, value):
        return _utc(value) if value is not None else None

    @model_validator(mode="after")
    def _check(self):
        if self.status == "locator_supplied":
            if self.archive_url is None or self.locator_capture_at is None:
                raise ValueError("Archive locator requires an explicit capture label")
            parsed = urlsplit(self.archive_url)
            match = _ARCHIVE_PATH.fullmatch(parsed.path)
            target = self.original_source_url if self.target_kind == "source_page" else self.asset_url
            if (parsed.netloc != _ARCHIVE_HOST or match is None or match[2] != target):
                raise ValueError("Archive locator must exactly match the declared original target")
            encoded = datetime.strptime(match[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            if encoded != _dt(self.locator_capture_at) or encoded > _dt(self.checked_at):
                raise ValueError("Inconsistent archive locator capture timestamp")
            if self.target_kind != "asset" and self.archived_asset_metadata is not None:
                raise ValueError("Page snapshot does not establish archived asset metadata")
        elif any(v is not None for v in (self.archive_url, self.locator_capture_at, self.archived_asset_metadata)):
            raise ValueError("Unavailable archive outcome cannot supply a snapshot or asset metadata")
        _check_permission(self.archived_asset_metadata, self.permission)
        _identity(self, "archive_observation_id")
        return self


def _scope(record):
    return record.original_source_url, record.asset_url


def _reference(record):
    if isinstance(record, MediaObservation):
        return {
            "observation_id": record.observation_id, "representation": record.metadata_basis,
            "metadata_reported_at": record.captured_at, "archive_locator_capture_at": None,
        }, record.metadata
    return {
        "observation_id": record.archive_observation_id, "representation": "caller_archived_asset_metadata",
        "metadata_reported_at": record.checked_at, "archive_locator_capture_at": record.locator_capture_at,
    }, record.archived_asset_metadata


def _compare(left, right, scope_id):
    lref, a = _reference(left)
    rref, b = _reference(right)
    shared, differences, unknown = [], [], []
    for field in _FIELDS:
        x, y = getattr(a, field), getattr(b, field)
        if x is None or y is None:
            if field == "duration_ms" and a.media_kind == b.media_kind == "image":
                continue
            unknown.append(field)
            continue
        shared.append(field)
        if x != y:
            differences.append({"field": field, "left": x, "right": y})
    ha, hb = a.declared_asset_sha256, b.declared_asset_sha256
    hash_status = "not_comparable" if ha is None or hb is None else "agrees" if ha == hb else "differs"
    status = (
        "declared_hash_metadata_conflict" if hash_status == "agrees" and differences else
        "declared_hash_differs" if hash_status == "differs" else
        "metadata_differs" if differences else
        "declared_hash_agrees" if hash_status == "agrees" else "metadata_fields_agree"
    )
    result = {
        "scope_id": scope_id, "left": lref, "right": rref, "status": status,
        "comparable_fields": shared, "field_differences": differences, "unknown_fields": unknown,
        "declared_digest_comparison": hash_status, "original_bytes_verified": False,
        "authenticity_verified": False,
    }
    result["comparison_id"] = _digest(result)
    return result


def review_multimedia_metadata(*, observations, archive_observations=(), as_of, permit_public_metadata=False):
    """Check only the supplied representations, grouped by exact URL pairs.

    Permissions are explicit caller attestations, not independently established
    licenses. No fetch, file reading, metadata extraction or authentication.
    """
    if permit_public_metadata is not True:
        raise ValueError("Explicit permission for public metadata review required")
    cutoff = _utc(as_of)
    rows = _typed(observations, MediaObservation, MAX_OBSERVATIONS)
    archives = _typed(archive_observations, ArchiveObservation, MAX_ARCHIVE_CHECKS)
    if not rows:
        raise ValueError("Supply at least one original-source metadata observation")
    if len({r.observation_id for r in rows}) != len(rows):
        raise ValueError("Duplicate multimedia observation identity")
    if len({r.archive_observation_id for r in archives}) != len(archives):
        raise ValueError("Duplicate archive observation identity")
    by_scope, archive_groups = defaultdict(list), defaultdict(list)
    for row in rows:
        if _dt(row.captured_at) > _dt(cutoff):
            raise ValueError("Metadata capture after review cutoff")
        by_scope[_scope(row)].append(row)
    for row in archives:
        if _dt(row.checked_at) > _dt(cutoff):
            raise ValueError("Archive check after review cutoff")
        if _scope(row) not in by_scope:
            raise ValueError("Archive observation lacks matching original source/asset pair")
        archive_groups[_scope(row)].append(row)

    groups, comparisons = [], []
    for pair, items in sorted(by_scope.items()):
        scope_id = _digest(list(pair))
        checks = archive_groups[pair]
        comparable = items + [r for r in checks if r.archived_asset_metadata is not None]
        comparable.sort(key=lambda r: _reference(r)[0]["observation_id"])
        comparisons.extend(_compare(a, b, scope_id) for a, b in combinations(comparable, 2))
        groups.append({
            "scope_id": scope_id, "original_source_url": pair[0], "asset_url": pair[1],
            "observation_ids": sorted(r.observation_id for r in items),
            "archive_observation_ids": sorted(r.archive_observation_id for r in checks),
            "archive_status_counts": dict(sorted(Counter(r.status for r in checks).items())),
            "archive_locator_count": sum(r.status == "locator_supplied" for r in checks),
            "archive_asset_metadata_count": sum(r.archived_asset_metadata is not None for r in checks),
            "source_relationship_verified": False, "archive_existence_verified": False,
        })
    comparisons.sort(key=lambda x: (_PRIORITY[x["status"]], x["scope_id"], x["comparison_id"]))
    statuses = Counter(x["status"] for x in comparisons)
    result = {
        "schema_version": 1, "method": METHOD, "as_of": cutoff,
        "status": "representation_differences_require_review" if any(statuses[k] for k in (
            "declared_hash_metadata_conflict", "declared_hash_differs", "metadata_differs"
        )) else "metadata_review_only",
        "groups": groups,
        "observations": [r.model_dump(mode="json") for r in sorted(rows, key=lambda x: x.observation_id)],
        "archive_observations": [r.model_dump(mode="json")
                                 for r in sorted(archives, key=lambda x: x.archive_observation_id)],
        "comparison_count": len(comparisons), "comparison_status_counts": dict(sorted(statuses.items())),
        "comparisons_omitted": max(0, len(comparisons)-MAX_COMPARISONS),
        "comparisons": comparisons[:MAX_COMPARISONS],
        "network_performed": False, "provider_requests": 0, "paid_services_used": False,
        "files_read": False, "history_written": False, "biometric_identification_performed": False,
        "source_authentication_verified": False, "asset_bytes_verified": False,
        "archival_capture_verified": False, "metadata_authenticity_verified": False,
        "rights_verified": False, "event_occurrence_verified": False, "authenticity_verdict": None,
        "limitations": [
            "All original-source relationships, permissions, metadata and digests are caller supplied; IDs fingerprint representations.",
            "Only exact source/asset URL pairs are compared. No redirect, mirror or cross-URL identity inference.",
            "An accepted archive replay locator matches the declared original URL and timestamp label syntactically; no archive was queried.",
            "A page snapshot does not establish asset capture; unavailable or not-found reports do not prove absence, deletion or retraction.",
            "Reported publication, metadata capture, archive locator capture and review cutoff do not establish media creation or event time.",
            "Matching supplied metadata or digest strings do not authenticate media; differences can reflect edits, encoding or annotation errors.",
            "No image/video bytes, EXIF, GPS, faces, voiceprints, captions, OCR, embeddings or biometric analysis are accepted or produced.",
            "Only permitted public metadata is accepted. Query-bearing, private and credential-bearing references are unsupported.",
            "Recognizable secret/contact screening is not comprehensive DLP; callers must remove personal and sensitive metadata before use.",
            "No persistent retention, automatic fetching, archive service access, tool registration or authenticity verdict.",
        ],
    }
    _public_projection(result)
    _bounded(result, MAX_REPORT_BYTES-100)
    result["report_id"] = _digest(result)
    return result


def format_multimedia_review_markdown(report):
    """Escaped original-source and archive references, never media embeds."""
    _bounded(report, MAX_REPORT_BYTES)
    _public_projection(report)
    _fingerprint(report, METHOD, "report_id")
    lines = ["# Multimedia metadata review (not authentication)", "", "Status: " + _md(report["status"]),
             "As of: " + _md(report["as_of"]), "", "## Original source references", ""]
    for group in report["groups"]:
        lines.append("- Scope " + _md(group["scope_id"][:12]) + ": " + _md(group["original_source_url"])
                     + "; asset: " + _md(group["asset_url"]))
    lines.extend(["", "## Supplied metadata observations", ""])
    for row in report["observations"]:
        lines.append("- " + _md(row["observation_id"][:12]) + " — " + _md(row["metadata_basis"])
                     + "; captured: " + _md(row["captured_at"]) + "; MIME: " + _md(row["metadata"]["mime_type"]))
    lines.extend(["", "## Supplied archive outcomes", ""])
    for row in report["archive_observations"]:
        lines.append("- " + _md(row["archive_observation_id"][:12]) + " — "
                     + _md(row["target_kind"]) + ": " + _md(row["status"])
                     + ("; locator: " + _md(row["archive_url"]) if row["archive_url"] else ""))
    lines.extend(["", "## Representation comparisons", ""])
    for row in report["comparisons"]:
        fields = ", ".join(x["field"] for x in row["field_differences"])
        lines.append("- Scope " + _md(row["scope_id"][:12]) + " — " + _md(row["left"]["observation_id"][:12])
                     + " vs " + _md(row["right"]["observation_id"][:12]) + ": " + _md(row["status"])
                     + ("; differing fields: " + _md(fields) if fields else ""))
    if report["comparisons_omitted"]:
        lines.append("Additional comparisons omitted: " + str(report["comparisons_omitted"]))
    lines.extend(["", "## Limitations", ""])
    lines.extend("- " + _md(x) for x in report["limitations"])
    return "\n".join(lines) + "\n"
