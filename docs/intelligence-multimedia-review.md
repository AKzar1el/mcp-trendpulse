# V7.06 — Permitted multimedia metadata review

This optional post-core workflow reviews **supplied public metadata**, not
image or video content. It introduces no external provider, dependencies,
archive fetch, local media reading, storage, inference, CLI/MCP registration
or release/deployment change. It reuses the existing frozen typed evidence,
public citation checks, privacy screening, fingerprinting and escaped
Markdown representation contracts.

```python
from mcp_trendpulse.intelligence_multimedia_review import (
    AssetMetadata, MetadataPermission, MediaObservation, ArchiveObservation,
    review_multimedia_metadata, format_multimedia_review_markdown,
)

permission = MetadataPermission(
    terms_url=reviewed_public_metadata_terms_url,
    permission_scope="public_metadata_only",
)
original = MediaObservation(
    original_source_url=original_publisher_page,
    asset_url=original_public_asset,
    captured_at=metadata_capture_timestamp,
    metadata_basis="publisher_metadata",
    metadata=AssetMetadata(media_kind="image", mime_type="image/png",
                           width=640, height=480),
    permission=permission,
)
report = review_multimedia_metadata(
    observations=[original],
    archive_observations=explicit_supplied_archive_records,
    as_of=explicit_review_cutoff,
    permit_public_metadata=True,
)
```

## Source and archive provenance

Preserve the exact caller-designated original source URL and original asset
URL. Compare only records with an identical pair: no redirect following,
canonicalization, cross-source identity, independent provenance inference,
or proof the page actually embeds the asset. Separate reported publication
time, metadata capture time, archive locator timestamp, archive check time
and review cutoff. Reject observations after the cutoff. None of these
timestamps establishes original creation, exposure or event occurrence.

An optional `ArchiveObservation` reports a caller-supplied outcome:
`locator_supplied`, `unavailable`, `not_found_reported` or `not_checked`.
For a supplied locator, accept only the literal Internet Archive Wayback
replay shape `https://web.archive.org/web/YYYYMMDDHHMMSS/https://...` or
its `id_` variant. Require exact original target URL and matching explicit
UTC capture label, no wildcards or later-than-check timestamp. This checks
syntax and consistency only, not whether the archive exists, whether the
response is accessible or whether its contents are authentic. Page and
asset archive targets are distinct; a page snapshot cannot supply archived
asset metadata. Unavailable outcomes cannot assert a snapshot, asset
metadata, removal, retraction or historical absence. No archive API is
called and no service quota or license is inferred.

## Technical metadata comparison and uncertainty

Allow only JPEG, PNG, WebP, GIF, AVIF images and MP4, WebM, QuickTime, MPEG
or Ogg video. Fields are declared MIME, dimensions, optional video duration
in milliseconds, byte length and optional SHA-256 string. Dimensions are
both supplied or both absent. Missing fields are unknown, not zero; image
duration is not applicable. A declared digest requires explicit complete
asset byte basis and separate metadata-and-hash permission. No bytes are
read or hashed by the workflow. Compare all eligible original and
archive-asset representations within each exact scope. Report common and
unknown fields, differing fields, declared digest agreement/difference and
inconsistency when matching declared hashes have differing technical metadata.
Agreement is not a byte match or authenticity determination; differences may
reflect rendition, encoding, editing or annotation errors. Preserve original
observations and archive references, with no automatic preferred revision.

## Limits and privacy

At most 16 original observations and 16 archive observations per call,
at most 128 displayed comparisons (conflicts/differences prioritized,
explicit counts for omitted comparisons), 1 MiB report cap. Explicit
public-metadata opt-in and caller-attested source-specific terms URL required
per observation, including archive records. No verified license, anonymity,
source authentication, historical availability, or permission to redistribute.
Only HTTPS query-free public citations are supported, including the narrower
archive shape above; credential-bearing, private, query-bearing, double
encoded and ambiguous references (including malformed UTF-8 and encoded
control/format characters) are rejected rather than guessed. Recognizable
secret/contact screening is not comprehensive DLP. Callers must exclude
private or personal data, location or identifying path components, and
ensure lawful rights for report use. No automatic persistence; any caller
retention or onward use is separately governed by source rights.

No raw media, uploads, local file paths, binary content, SVG/HTML, streaming
manifests, audio-only files, EXIF/GPS, captions/transcripts, OCR, faces,
voiceprints, biometric templates or perceptual matching. Unsupported URLs
(including ordinary query-based video watch URLs), other archive services,
content inspection, cryptographic signature/C2PA verification, reverse
image search and authenticity/deepfake determinations are out of scope.
No biometric identification, no claim or event verdict and no paid inference.
The Markdown preview presents escaped source references, abbreviated scope
and observation IDs, and comparison status, not embedded media. Full IDs
and original metadata remain in the JSON.
Independent real-world acceptance, provider rights and release gates remain
open; this module establishes deterministic metadata review mechanics only.
