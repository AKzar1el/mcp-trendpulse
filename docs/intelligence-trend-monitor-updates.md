# V7.04 — Correction-aware local watch updates and digest previews

`review_watch_updates(store, rule_id, history_path=...)` composes V7.03
manual Watch history, one bounded V6.04 read-only source history export, and
optional original V4 news and typed V5 claim inputs. No outbound alert
transport, polling, scheduling, credentials, inference or new tool registry
surface. Default is read-only preview. Explicit `record=True` acknowledges
a bounded local digest batch, not delivery. It does not change the watch
phase, entry/exit thresholds, cooldown or original decisions.

Trend evaluation events now retain exact period dates and per-period value
fingerprints (not measurements) for complete eligible windows. Review checks
all retained windows, even those that rolled out of the current comparison.
Different eligible value fingerprints flag review of the original decision;
an alternate supplied history may be different without an authenticated
provider correction. Missing, expired or uncomparable windows are counted
separately, never declared corrected or zero. Legacy events without window
references remain readable but unreviewable. The original trigger is offered
as historical metadata only when its retained window still matches. If it
has changed before the first digest, offer correction review instead. Once
recorded, a correction permanently suppresses the original positive trigger
for that retained rule lifetime, even if a later supplied snapshot omits the
revision. The record preserves the original event link; no automatic recovery
or verdict is inferred.
Current evidence freshness and source-family receipts remain explicit.

Optional `news_report` and `previous_news_report` must be fingerprinted
V4 reports with the exact original watch term as query. Reuse V6.05's
reconstruction of typed articles, event membership and citations. Match
candidate membership by provider article IDs and semantic reporting
fingerprints, not capture timestamps, to avoid recapture duplicates.
Prior overlapping memberships and changed reporting revisions are review
candidates, not verified occurrences, corrections or semantic identity.
Prior-only articles/memberships indicate sample absence, never retraction.
Imported and unfiltered context scopes remain distinct. No independent
source or query-relevance guarantee.

Optional `claim_graph`, `previous_claim_graph`, `claim_ids` and
`source_changes` use the existing typed V5 graph and checked-notice
traceability APIs. Select 1–24 exact current claim IDs explicitly; association
with the watch is caller-selected, not inferred equivalence. Recompute
evidence-direction assessments at the respective graph cutoffs with default
policy, compare exact claim/source/relation identity, and retain original
notice and assessment references in the preview. If a prior graph contains
claims absent from the current sample, preserve its assessment identity but
omit it from V5 prior-impact calculation rather than invent a filtered report.
Prior-only claims do not mean retracted. Checked notice candidates
do not establish authenticated publisher actions or revised truth verdicts.
No automatic graph mutation.

## Recording and limits

A digest update ID identifies the exact semantic candidate; all retained
digest batches are checked under the same V7.03 SQLite transaction lock.
Repeated local records are deduplicated across restarts. At most 12 pending
items per preview or explicit record; priority: correction/notice, other
revision/direction review, historical trigger, event membership. Remaining
pending counts are explicit; no automatic continuation. Shared daily and
global event capacities apply to evaluation and digest records together.
At most 100 recent history metadata events are returned; review considers
all retained events within existing capacity. Storage retains only IDs,
types, timing, original event/claim/notice/news receipt references,
rights-reference fingerprints and status metadata; no source
text, numeric measurements, raw documents or headline bodies. No external
metadata record without explicit `permit_external_metadata=True` and
`external_rights` mapping for every involved source: `news:<provider>`
or `claim:<source_revision_id>` to a reviewed public terms URL. The caller
attests rights for retention through the existing rule's expiry; if shorter
rights apply, do not record under that rule. Existing rule creation, explicit
expiry, secure-delete pruning, and database isolation remain. Rights are
not independently validated and hashes are not anonymization. Preview only
uses supplied permissible public data. External capture times do not prove
historical local availability; local review time is explicit.

`format_watch_digest_markdown(report)` renders a concise escaped preview;
including affected periods, provisional direction changes and escaped source
references; the JSON contains source evidence, references, counts, current evidence and
retained history. No verification of occurrence, truth, buying, demand,
independence or delivery. Independent live/held-out acceptance and actual
alert delivery remain separately gated.
