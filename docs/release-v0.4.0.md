# TrendPulse v0.4.0 — Bounded research and evidence workflows

**Scoped free local software release candidate.** On 2026-12-31 the owner
approved packaging v0.4.0 as local software with new intelligence features
explicitly experimental, subject to exact-artifact and protected CI checks.
Publication is verified separately against PyPI and Official MCP Registry.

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
Paid fallbacks, production hosted activation and V3 are outside the approved
scope. This is a software-only distribution: no provider datasets, captures,
review inputs or gold labels are included. Software access is not authorization to redistribute
source content or to use any provider outside its terms. Retention and cache
expiry do not establish deletion. No source-rights clearance, performance,
accuracy, productivity or certification is claimed. The existing published desktop wrapper remains
pinned to v0.3.1 until a new package has actually been published and independently
verified.

## Release gates

The publication workflow builds the exact tag twice with the hash-pinned
backend, then validates the same artifacts against a hash-locked runtime before
handing them to the publisher. Before publishing, verify all protected checks, the final exact reproducible
wheel and source archive, installed-wheel and container smoke tests, applicable
MCP protocol and Inspector checks, and dependency/advisory status. The software-only artifact scope is checked at build time.
Independent held-out evaluation remains **0/500**; there are **0 verified human reviews**.
Source-rights clearance for public/commercial data use remains open. These
are gates for validated research claims, data distribution and promotion, not
represented as completed by this experimental local software release. Do not
treat development tests or local synthetic acceptance as substitutes. Keep the
V3 and hosted promotion holds intact. No registry or container publication is
implied by this document.

## Dependency-security note (2026-12-31)

The exact hash-locked runtime audit reports Pillow 13.0.0
([CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)),
a moderate ImageMath integer arithmetic availability issue. No fixed public
PyPI version was available at review. Source and installed Python dependency
inspection found no ImageMath callers outside Pillow itself; this is a bounded
reachability assessment, not a proof of absence of all vulnerability paths.
Pillow remains required by newspaper4k. Do not downgrade its security floor.
Track the upstream patch and re-audit the installed environment when available.
The private MCP probe npm lock now audits with zero findings after the Hono
patch; it is not included in the public distributions.
