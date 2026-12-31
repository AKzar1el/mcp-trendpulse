# TrendPulse v0.4.0 — Bounded research and evidence workflows

**Release candidate (not published).** This draft describes the code integrated
into protected main after v0.3.1, subject to the final exact-artifact checks and
release-scope approval.

## Changes

- Bounded news collection, extraction receipts, offline evidence grouping and
  scoped investigations; preserve original publisher and source limitations.
- Claim and evidence models for offline assessment, review, change tracking
  and lineage.
- Scoped trend intelligence, forecasts, local history and explicit manual
  monitoring; no automatic paid requests or unsupported prediction guarantees.
- Public metadata planning for Crossref, public GitHub and Hugging Face,
  Federal Register and corrected CORDIS access, with bounded source selection,
  typed failures and cooldown handling.
- Optional concept and hackathon diligence MCP tools, plus explicit local
  adaptive-hunt CLI checkpoints. The 16 community tools and six hosted tools
  retain their previous scope; the optional intelligence catalogue has 19.
- Atomic evidence exports, bounded workers, cache freshness and recovery,
  strict Windows evidence decoding, and safer transport logging and ingress.
- Docutils 0.23.1 security floor and exact dependency lock update.

## Compatibility and scope

Python >=3.11.5 remains required. The experimental V3 pilot remains excluded
from public wheel and source distributions. The source distribution omits
the repository-only test suite; run the full suite from the Git checkout.
Paid fallbacks and production
hosted activation are not part of this candidate. This is not a claim of
provider uptime, independent benchmark quality, certification or permission to
redistribute source content. The existing published desktop wrapper remains
pinned to v0.3.1 until a new package has actually been published and independently
verified.

## Release gates

The publication workflow builds the exact tag twice with the hash-pinned
backend, then validates the same artifacts against a hash-locked runtime before
handing them to the publisher. Before publishing, verify all protected checks, the final exact reproducible
wheel and source archive, installed-wheel and container smoke tests, applicable
MCP protocol and Inspector checks, and dependency/advisory status. The
independent held-out evaluation, human review and source-rights clearance
remain open; do not treat development tests or local synthetic acceptance as
substitutes. Keep the V3 and hosted promotion holds intact. No registry or
container publication is implied by this draft.
