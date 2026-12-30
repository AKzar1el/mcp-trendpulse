"""V7.06 public multimedia metadata and archival reference regressions."""
import pytest

from mcp_trendpulse import intelligence_multimedia_review as media
from mcp_trendpulse.news_intelligence_schema import _digest

CUT = "2026-12-01T12:00:00Z"
SOURCE = "https://publisher.example.org/article"
ASSET = "https://cdn.example.org/public/example.png"
RIGHTS = media.MetadataPermission(terms_url="https://publisher.example.org/terms",
                                  permission_scope="public_metadata_only")
HASH_RIGHTS = media.MetadataPermission(terms_url="https://publisher.example.org/terms",
                                       permission_scope="public_metadata_and_asset_hash")


def metadata(**kwargs):
    return media.AssetMetadata(**{"media_kind": "image", "mime_type": "image/png",
                                  "width": 640, "height": 480, **kwargs})


def observation(*, value=None, captured_at="2026-11-29T12:00:00Z", permission=RIGHTS, **kwargs):
    return media.MediaObservation(original_source_url=kwargs.pop("original_source_url", SOURCE),
                                  asset_url=kwargs.pop("asset_url", ASSET), captured_at=captured_at,
                                  metadata_basis="publisher_metadata", metadata=value or metadata(),
                                  permission=permission, **kwargs)


def archive(*, target_kind="asset", status="locator_supplied", value=None, permission=RIGHTS, **kwargs):
    target = ASSET if target_kind == "asset" else SOURCE
    fields = {"archive_url": "https://web.archive.org/web/20261128120000id_/"+target,
              "locator_capture_at": "2026-11-28T12:00:00Z"} if status == "locator_supplied" else {}
    return media.ArchiveObservation(**{
        "original_source_url": SOURCE, "asset_url": ASSET, "target_kind": target_kind,
        "checked_at": "2026-11-30T12:00:00Z", "status": status, "archived_asset_metadata": value,
        "permission": permission, **fields, **kwargs,
    })


def review(rows=None, archives=(), **kwargs):
    return media.review_multimedia_metadata(
        observations=[observation()] if rows is None else rows, archive_observations=archives,
        as_of=kwargs.pop("as_of", CUT), permit_public_metadata=kwargs.pop("permit_public_metadata", True),
        **kwargs,
    )


def test_deterministic_exact_scope_comparison_and_escaped_original_links():
    a, b = observation(), observation(value=metadata(width=800), captured_at="2026-11-30T12:00:00Z")
    r = review([a, b])
    assert r == review([b, a])
    assert r["report_id"] == _digest({k: v for k, v in r.items() if k != "report_id"})
    assert r["status"] == "representation_differences_require_review"
    assert r["comparison_count"] == 1
    assert r["comparisons"][0]["status"] == "metadata_differs"
    assert r["comparisons"][0]["field_differences"][0]["field"] == "width"
    assert r["comparisons"][0]["unknown_fields"] == ["byte_length"]
    assert r["authenticity_verdict"] is None and not r["asset_bytes_verified"]
    assert r["groups"][0]["original_source_url"] == SOURCE
    assert r["groups"][0]["asset_url"] == ASSET
    text = media.format_multimedia_review_markdown(r)
    assert "Original source references" in text and "not authentication" in text
    assert "![" not in text and "<img" not in text
    assert a.observation_id[:12] in text and b.observation_id[:12] in text
    assert r["groups"][0]["scope_id"][:12] in text


def test_identical_metadata_is_not_media_authentication():
    r = review([observation(), observation(captured_at="2026-11-30T12:00:00Z")])
    assert r["comparisons"][0]["status"] == "metadata_fields_agree"
    assert r["comparisons"][0]["declared_digest_comparison"] == "not_comparable"
    assert not r["metadata_authenticity_verified"] and not r["source_authentication_verified"]
    assert not r["network_performed"] and r["provider_requests"] == 0
    assert not r["files_read"] and not r["history_written"] and not r["paid_services_used"]


def test_hash_agreement_conflict_and_difference_remain_caller_attested():
    basis = "caller_attested_complete_asset_bytes"
    a = observation(value=metadata(declared_asset_sha256="a"*64, digest_basis=basis), permission=HASH_RIGHTS)
    same = observation(value=a.metadata, permission=HASH_RIGHTS, captured_at="2026-11-30T11:00:00Z")
    conflict = observation(value=metadata(width=800, declared_asset_sha256="a"*64, digest_basis=basis),
                           permission=HASH_RIGHTS, captured_at="2026-11-30T12:00:00Z")
    changed = observation(value=metadata(declared_asset_sha256="b"*64, digest_basis=basis),
                          permission=HASH_RIGHTS, captured_at="2026-11-30T13:00:00Z")
    r = review([a, same, conflict, changed])
    assert r["comparison_status_counts"] == {
        "declared_hash_agrees": 1, "declared_hash_differs": 3, "declared_hash_metadata_conflict": 2,
    }
    assert r["comparisons"][0]["status"] == "declared_hash_metadata_conflict"
    assert all(not x["original_bytes_verified"] for x in r["comparisons"])
    with pytest.raises(ValueError, match="hash permission"):
        observation(value=a.metadata)
    with pytest.raises(ValueError, match="complete-byte"):
        metadata(declared_asset_sha256="a"*64)


def test_archive_locator_scope_and_asset_metadata():
    rows = [archive(value=metadata(width=320)), archive(target_kind="source_page")]
    r = review(archives=rows)
    g = r["groups"][0]
    assert g["archive_locator_count"] == 2 and g["archive_asset_metadata_count"] == 1
    assert r["comparison_count"] == 1 and r["comparisons"][0]["status"] == "metadata_differs"
    assert not g["archive_existence_verified"] and not r["archival_capture_verified"]
    assert r["archive_observations"][0]["archive_url"].startswith("https://web.archive.org/web/")
    assert r == review(archives=rows[::-1])


@pytest.mark.parametrize("status", ["unavailable", "not_found_reported", "not_checked"])
def test_unavailable_archive_outcomes_not_absence(status):
    r = review(archives=[archive(status=status)])
    assert r["groups"][0]["archive_status_counts"] == {status: 1}
    assert r["groups"][0]["archive_locator_count"] == 0
    assert r["comparison_count"] == 0 and r["status"] == "metadata_review_only"
    with pytest.raises(ValueError, match="Unavailable archive"):
        archive(status=status, value=metadata())


@pytest.mark.parametrize("url", [
    "https://web.archive.org/web/20261128120000id_/https://cdn.example.org/public/other.png",
    "https://archive.example.org/web/20261128120000id_/"+ASSET,
    "https://web.archive.org/web/20261128/"+ASSET,
    "https://web.archive.org/web/20261128120000if_/"+ASSET,
    "https://web.archive.org/web/20260230120000id_/"+ASSET,
])
def test_wrong_or_unsupported_archive_locator_refused(url):
    with pytest.raises(ValueError):
        archive(archive_url=url)


def test_archive_timestamp_and_page_asset_mismatch():
    with pytest.raises(ValueError, match="timestamp"):
        archive(locator_capture_at="2026-11-28T12:00:01Z")
    with pytest.raises(ValueError, match="timestamp"):
        archive(checked_at="2026-11-27T12:00:00Z")
    with pytest.raises(ValueError, match="Page snapshot"):
        archive(target_kind="source_page", value=metadata())
    with pytest.raises(ValueError, match="matching original"):
        review([observation(asset_url="https://cdn.example.org/public/another.png")], [archive()])


def test_exact_url_pairs_not_cross_source_identity_even_with_same_hash():
    value = metadata(declared_asset_sha256="c"*64, digest_basis="caller_attested_complete_asset_bytes")
    a = observation(value=value, permission=HASH_RIGHTS)
    b = observation(value=value, permission=HASH_RIGHTS, original_source_url="https://other.example.org/post")
    c = observation(value=value, permission=HASH_RIGHTS, asset_url="https://other.example.org/image.png")
    r = review([a, b, c])
    assert len(r["groups"]) == 3 and r["comparison_count"] == 0
    assert not any(x["source_relationship_verified"] for x in r["groups"])


@pytest.mark.parametrize("url", [
    "http://cdn.example.org/file.png", "https://localhost/file.png",
    "https://127.0.0.1/file.png", "https://user:password@cdn.example.org/file.png",
    "https://cdn.example.org/file.png?token=hidden", "https://cdn.example.org/file.png?public=1",
    "https://cdn.example.org/file.png#secret", "https://cdn.example.org/%2540/file.png",
    "https://cdn.example.org/private%2fperson%40example.org.png",
    "https://cdn.example.org/%0Afile.png", "https://web.archive.org/web/20261128120000id_/"+ASSET,
    "https://cdn.example.org/%E2%80%AEfile.png", "https://cdn.example.org/%FFfile.png",
])
def test_private_or_ambiguous_original_references_rejected(url):
    with pytest.raises(ValueError):
        observation(asset_url=url)


@pytest.mark.parametrize("kwargs", [
    {"mime_type": "image/svg+xml"}, {"mime_type": "text/html"}, {"mime_type": "video/mp4"},
    {"width": 0}, {"height": None}, {"duration_ms": 1000}, {"width": True},
    {"gps": [46.0, 14.0]}, {"face_embedding": [0.2]}, {"media_bytes": "encoded"},
])
def test_unsupported_content_and_metadata_fields_refused(kwargs):
    with pytest.raises(ValueError):
        metadata(**kwargs)


def test_video_metadata_duration_and_missing_values_not_zero():
    a = media.AssetMetadata(media_kind="video", mime_type="video/mp4", duration_ms=1000)
    b = media.AssetMetadata(media_kind="video", mime_type="video/mp4")
    r = review([observation(value=a), observation(value=b, captured_at=CUT)])
    row = r["comparisons"][0]
    assert "duration_ms" in row["unknown_fields"] and not row["field_differences"]
    assert row["status"] == "metadata_fields_agree"
    assert not r["biometric_identification_performed"]


def test_future_cutoffs_publication_and_explicit_permission():
    with pytest.raises(ValueError, match="permission"):
        review(permit_public_metadata=False)
    with pytest.raises(ValueError, match="after review cutoff"):
        review([observation(captured_at="2026-12-02T12:00:00Z")])
    with pytest.raises(ValueError, match="after review cutoff"):
        review(archives=[archive(checked_at="2026-12-02T12:00:00Z")])
    with pytest.raises(ValueError, match="publication follows"):
        observation(reported_publication_at=CUT)


def test_tampering_duplicate_and_bounds_fail_closed():
    a = observation()
    with pytest.raises(ValueError, match="Duplicate multimedia"):
        review([a, a])
    with pytest.raises(ValueError, match="Duplicate archive"):
        review(archives=[archive(), archive()])
    with pytest.raises(ValueError):
        review([a.model_copy(update={"asset_url": "https://other.example.org/image.png"})])
    with pytest.raises(ValueError):
        review([a.model_dump(mode="json")])
    with pytest.raises(ValueError):
        review([a]*17)
    with pytest.raises(ValueError):
        review(archives=[archive()]*17)


def test_comparison_cap_prioritizes_differences_without_silent_omission(monkeypatch):
    monkeypatch.setattr(media, "MAX_COMPARISONS", 1)
    rows = [observation(captured_at=f"2026-11-30T{n:02d}:00:00Z",
                        value=metadata(width=640 if n < 3 else 800)) for n in range(4)]
    r = review(rows)
    assert r["comparison_count"] == 6 and r["comparisons_omitted"] == 5
    assert r["comparison_status_counts"] == {"metadata_differs": 3, "metadata_fields_agree": 3}
    assert r["comparisons"][0]["status"] == "metadata_differs"


def test_archived_asset_digest_permission_and_distinct_capture_dates():
    value = metadata(declared_asset_sha256="d"*64, digest_basis="caller_attested_complete_asset_bytes")
    with pytest.raises(ValueError, match="hash permission"):
        archive(value=value)
    prior = archive(value=value, permission=HASH_RIGHTS)
    current = observation(value=value, permission=HASH_RIGHTS,
                          reported_publication_at="2026-11-26T12:00:00Z")
    r = review([current], [prior])
    assert r["comparisons"][0]["status"] == "declared_hash_agrees"
    refs = [r["comparisons"][0][k] for k in ("left", "right")]
    archived = next(x for x in refs if x["archive_locator_capture_at"] is not None)
    assert archived["archive_locator_capture_at"] == "2026-11-28T12:00:00+00:00"
    assert archived["metadata_reported_at"] == "2026-11-30T12:00:00+00:00"
    assert r["observations"][0]["reported_publication_at"] == "2026-11-26T12:00:00+00:00"
    assert not r["event_occurrence_verified"] and not r["archival_capture_verified"]
    assert prior.archive_observation_id[:12] in media.format_multimedia_review_markdown(r)
