# V8.01 — Independent held-out benchmark preregistration

**Status: protocol and private-manifest admission tooling only; independently
verified held-out examples: 0/500.** No real held-out inputs, gold labels,
human signatures or reviewer independence have been supplied to the
implementation agent. Unit tests deliberately exercise fabricated metadata
and must never count as benchmark observations.

This document freezes a proposed conservative protocol before independent
case collection or scoring. Its exact code revision and protocol digest
must be pinned by the independent custodian. Amendments require a new
version and a fresh unexposed holdout, not retroactive changes after scores.

## Existing evidence inventory (not accepted heldout)

| Existing artifact | Appropriate use / limitation |
| --- | --- |
| [MJAU v3 workflow holdout preregistration](mjau-v3/workflow-holdout-preregister-20261122.md) and [results](mjau-v3/workflow-holdout-results-20261122.json) | Independent-of-adapter scoring of original source responses; explicitly no independent human review. 14 Wikidata queries, 12 scored; 8 OSV scored. Different task scope; not new independent V8 labels. |
| [V3 real-source release gate](qa/v3-release-gate-and-real-source-benchmark-20261123.md) | Nine source-comparison scenarios, explicitly influenced by previous tasks; not a blind novel human holdout. |
| [Productivity evaluation](qa/trendpulse-productivity-evaluation-20261123.md) | Assistant-selected and rated scenarios, not independent human study. |
| [V7 forecast evaluation](intelligence-trend-forecast-evaluation.md) | Rolling-origin mechanics and descriptive baseline metrics; caller-selected splits, no independently verified holdout. |
| Existing CI, test fixtures and saved examples | Development and regression evidence; no case is presumed unexposed or independently labeled. |

These assets do not establish an independently reviewed 500-case manifest.
The custodian must include all known development exposures (including
historical chats, code, tests, documents, previous experiments and source
items) in a private development inventory before sampling holdout cases.

## Sampling allocation and label rubric

Exactly 500 minimum eligible cases across the six categories; overcollection
is allowed to accommodate unresolved/expired cases, but do not replace bad
model outputs or hard cases after scoring. Freeze the final evaluation cohort
before candidate/baseline outputs are obtained. One case is one frozen task
unit, not each returned article, labeler, model, retry or forecast point.

| Task | Minimum | Unit and reference label vocabulary |
| --- | ---: | --- |
| News retrieval | 90 | Fixed query, time/locale scope and judged article candidate: relevant / irrelevant / insufficient |
| Duplicates | 90 | Fixed article pair, exact/near-copy evidence: duplicate / distinct / insufficient |
| Multilingual events | 90 | Two articles in distinct languages, same occurrence rather than broad topic: same_event / different_event / insufficient |
| Claim direction | 90 | Exact claim, source revision(s), evidence and scope: supports / contradicts / both / insufficient |
| Temporal trends | 80 | Exact source series, units, grain and preregistered adjacent windows: up / down / stable / conflicting / insufficient |
| Source outages | 60 | Real captured source outcome at declared scope and time: observed / partial / no_data / rate_limited / unavailable / invalid |

At least 20% of each quota must be difficult (preassigned controlled
difficulty tags), at least five eligible cases per task-specific label,
at least three distinct language codes and three distinct language pairs in
multilingual cases. Source outages use actual permitted capture receipts,
not fault injection or invented HTTP status. Each heldout leakage group
contributes at most five cases. Group related stories, source revisions,
translations, same-incident reports and temporal series/window families
before splitting; cross-category near-duplicates also share a group.
Do not declare two related records independent just because IDs differ.
Real duplicate and multilingual-event tasks require at least two distinct
original source item IDs, and each original label and adjudication must
reference evidence for both. The audit also rejects reuse of a single
independence-attestation digest across different reviewer IDs.

For news relevance, judge the supplied candidate against exact query,
time and locale; absence in the returned pool is not evidence that an
article does not exist. Duplicate labels require content/source lineage
evidence; common topic alone is insufficient. Event identity requires
same occurrence and compatible time/place/entities, not just translated
terms. Claim labels concern evidence direction, not authenticated truth;
preserve contradictory evidence. Trend labels use only comparable closed
periods at the case cutoff, with explicit window definition, thresholds,
units and zero/missing distinction in the private task input; labelers use
a source-derived rubric independent of TrendPulse outputs. Outage labels
refer to the original documented capture, not today's provider health.
`insufficient` is a substantive reference label, not a missing annotation.

## Independent custody and labeling workflow

1. An independent custodian, not an implementation agent, chooses real,
   rights-permitted cases from previously unexposed material. Preserve
   source URL, canonical original item identity digest, exact capture
   SHA-256, capture time, source-specific permission receipt and retention
   deadline. Freeze the exact private input bytes and case cutoff. Do not
   include private data, unlicensed text or credentials. Keep raw source
   material, gold labels, reviewer identity mapping and signed receipts
   outside Git, shared development chats and model training or tuning.
2. Commit a private manifest of metadata using
   `benchmark_manifest_sha256(cases)`; attest the complete development
   inventory, private custody, protocol commit and freeze time.
   Reuse grouping across all tasks and partitions. Check semantic leakage
   manually, including paraphrases, translations, linked captures and
   indirect exposure; exact hash checks alone are not sufficient.
3. Two independent human reviewers label each frozen heldout case without
   seeing candidate/baseline outputs or each other's labels. Each signs
   the original case ID, decision, evidence IDs, time and independence
   attestation. Custodian retains actual signatures and reviewer role
   evidence; receipt digests are references, not verified signatures.
   A separate third reviewer resolves disagreement against both signed
   labels. Preserve both originals and the resolution, including genuinely
   insufficient evidence. Unresolved disagreement is ineligible, not a
   silently dropped negative. Track missing and expired cases before scoring.
4. Run the internal metadata admission audit in the custodian's private
   environment. Verify every structural candidate's actual original
   source, rights, group, reviewer identity/independence, signature and
   complete non-exposure independently. Only independently verified
   candidates count toward the 500-example gate. Publish aggregate
   counts and a signed custody/admission receipt, not hidden cases or
   labels. This module cannot perform that external verification.
5. Freeze candidate and baseline commit/version, configuration, source
   snapshot IDs, private case/label commitments and scoring script before
   opening the holdout. Evaluate once in an isolated offline runner over
   the same frozen inputs. Keep per-case outcomes private and report all
   failures; any development informed by results requires a fresh holdout.

```python
from mcp_trendpulse.intelligence_benchmark_manifest import (
    BenchmarkCase, ManifestFreeze, IndependentLabel, Adjudication,
    benchmark_manifest_sha256, audit_benchmark_manifest, PROTOCOL_ID,
)

# In the independent custodian's private environment, using actual typed
# records and actual signed receipts. Do not generate fake label records.
commitment = benchmark_manifest_sha256(private_cases)
audit = audit_benchmark_manifest(
    cases=private_cases, freeze=private_manifest_freeze,
    labels=private_original_labels, adjudications=private_resolutions,
    as_of=explicit_audit_cutoff,
)
```

The audit returns aggregate structural counts, exact-key overlap and
duplicate counts, group cap, task/label/difficulty/language coverage,
exclusion reasons, disagreement counts and content commitments. A
structurally eligible case is **not** an independently verified case.
The verified count is intentionally zero even for structurally valid
attestations: only actual external signed evidence can close the gate.
No raw inputs, gold label rows, source URLs, reviewer IDs or signatures
are returned. No file/network operations, retention, dependencies or
MCP/CLI surface changes. Limits: 2,000 manifest cases, eight evidence
receipts per case, two original labels and one adjudication per heldout
case, 16 MiB bounded serialized input. Caller must protect private data
and honor retention; this is not comprehensive DLP.

## Preregistered metrics and evaluation reporting

Do not run these metrics until V8.01 external admission is complete.
Predeclare the exact scorer and comparison arms before revealing any
heldout labels. Record unscored/missing/malformed outputs explicitly and
treat them as unsuccessful in end-to-end accuracy (not as correct
abstentions). An explicit `insufficient` prediction is correct only when
the reference is insufficient; report abstention frequency separately.

- Per task: full confusion matrix with missing-output column; exact
  accuracy over all frozen eligible cases; per-class precision, recall,
  support and macro-F1 over the fixed vocabulary. Zero-denominator metrics
  are undefined and reported with counts, never silently zeroed or omitted
  from comparisons. Report macro-F1 only when all class F1s are defined;
  disclose undefined classes. For selective accuracy report answered
  accuracy and answered coverage, with insufficient/abstention explicit.
- News retrieval: judged candidate relevance precision/recall/F1 on the
  fixed candidate pool (not web-wide recall). If ranking exists, freeze
  the candidate pool and rank cutoff before scoring; report separately.
- Duplicates and multilingual event pairs: per-class metrics including
  false merge and false split counts, plus pairwise positive precision
  and recall. Pairwise labels are not a full clustering validation; no
  claim of cluster-wide performance without a separately frozen gold
  partition and matching cluster metric.
- Claim direction: per-class metrics including both/insufficient; record
  unsupported truth/authenticity claims separately as critical errors.
- Trends: exact directional label accuracy/coverage, false direction
  changes on incomplete/conflicting inputs. Forecast accuracy is not
  measured by this categorical suite: retain V7.02 chronological,
  non-overlapping origin/target MAE/MASE and interval coverage with
  matched baselines and verified local availability. No cross-unit pooling.
- Outages: per-status confusion matrix, false zero, silent fallback,
  and incorrect successful measurement counts. Separate real captured
  outcomes from deterministic fault-injection regression tests.
- Report task and difficult-case strata, raw denominators, label agreement
  before adjudication, disagreements and unresolved/expired exclusions.
  Report descriptive paired differences between candidate/baseline on the
  same cases. For uncertainty, use 2,000 grouped bootstrap resamples
  (fixed seed 20261201, sampling leakage groups with replacement within
  task; 2.5/97.5 percentiles, explicitly record undefined replicates).
  Require at least 20 eligible leakage groups per task and at least 95%
  defined replicates for a reported interval; otherwise report no interval.
  These intervals do not establish random population sampling.
- Zero tolerance for fabricated source receipts, unsupported verified
  facts/identity/market claims, missing-as-zero, privacy/rights violations,
  quota bypass or unreported evidence omission. Any critical error
  blocks release regardless of aggregate score. No numerical superiority
  target is asserted until baseline and acceptance thresholds are frozen
  by the independent evaluator **before** the holdout is revealed.
  V8.02 independent blinded human utility review is a separate gate.

No live source collection, reviewer outreach, human signatures, actual
benchmark scores, commercial rights approval, production changes or release
authorization result from this protocol. The 500-example independent gate
remains open.
