# V6.07 — Integrated trend validation

Internal, bounded offline API: `validate_trend(as_of=..., trend_report=...)`
consumes a V6.01 investigation report (which may have been collected through
the existing explicit opt-in operations). Alternatively,
`validate_trend(as_of=..., history_path=...)` reads a V6.04 local as-of
snapshot; optional source/ingestion filters use the existing export contract.
Exactly one input route. No new provider requests, retry, credential handling,
history writes, external alerts, MCP registrations or dependencies.

Revalidates the original signal IDs, source receipt scopes, linkage and capture
cutoff through the history contract; recomputes M13 lifecycle, M14 source
research, V6.03 evidence dimensions and V6.02 comparison (via V6.05), refusing
inconsistent derived content even when the caller recomputes its digest.
Resupply original context snapshots and research goal to reproduce a saved
report that used them. V4 or V5 news receipts are optional; V6.05 examines
retrospective timing and alternative hypotheses without causal attribution.
Hashes establish representation identity, not provider authentication.

The JSON result contains original signal records, source-specific lifecycle and
comparison, evidence dimensions and uncertainty, explicit planned/no-data/
partial/unavailable receipt IDs, revision conflicts, bounded spike explanations,
and policy-ordered next validation actions. Distinct source IDs and metric units
remain visible. Opposite persistent-direction candidates on exact known
lexical country/language/granularity and matched comparison period grids are
listed as divergences, not contradictory facts or independent corroboration.
Unknown country/language is not matching evidence. No numeric cross-source
combination, entity matching or normalization conversion. A source may be
unavailable while other sources have descriptive observations; no missing-to-zero
conversion. All results remain descriptive, not calibrated or causal verdicts.

Local history export retains its original snapshot, ingestion/expiry/rights,
revision identities, receipt links (including absent targets) and provenance.
Signals replayed through V6.01 are labeled caller imports for this analysis;
the snapshot preserves original origins and local availability. Later imports
cannot enter an earlier cutoff. Local retention and filters limit completeness;
provider availability and separately supplied news/context ingestion times are
not authenticated. No stored history is modified. Use the existing explicit
history recording function separately, with source-specific rights.

`format_trend_validation_markdown(report)` renders an escaped concise preview;
full JSON is the auditable result. Existing record and series budgets, source
pacing and rights continue to apply; final result bounded by the existing
4 MiB explanation representation cap. No global trend verdict, verified
purchasing, market score, probability, significance or forecast. Official Google
Trends alpha remains not requested, not required and access/cost/rights
unverified (V6.06). All empirical/held-out, live and release gates stay open.
