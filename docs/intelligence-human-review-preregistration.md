# V8.02 — Independent human workflow review (preregistration)

**Prepared, not executed. Actual independently verified human reviews: 0.**
This is a proposed conservative protocol and private structural receipt
audit, not a usability trial or a human acceptance result. The earlier
[assistant-operated productivity trial](qa/trendpulse-productivity-evaluation-20261123.md)
and [real-source comparison](qa/v3-release-gate-and-real-source-benchmark-20261123.md)
remain development evidence. V8.01's 500-case independent benchmark is a
separate open gate; do not expose its hidden cases in this study.

## Study design

An independent custodian chooses fresh, unfamiliar, rights-permitted real
research tasks, not the implementation agent. Minimum six blocks across
all six V8.01 task categories, at least six distinct independent human
participants. Each block contains two distinct matched-category tasks with
comparable difficulty and time budgets, two participants and two different
answer assessors. The custodian matches tasks using the source-grounded
rubrics before assignment. No hidden benchmark case, prior test fixture,
developer task or previously exposed source family. Exact duplicate input,
source bundle and leakage group fingerprints are rejected within the
study; independent semantic/non-exposure checks are still mandatory.

| Participant | Task 1 | Task 2 |
| --- | --- | --- |
| First | Arm A | Arm B |
| Second | Arm B | Arm A |

Both arms receive each task once, with different participants. Each
participant sees the task only once, uses both arms and follows the
frozen alternating order. Counterbalance order, not a randomized
population sample. Interactive UI and tool identity may be recognizable;
**do not claim a double-blind interactive trial**. Keep the candidate/
baseline identity mapping sealed from answer assessors, not necessarily
participants. Avoid coaching, altered budgets, post-hoc task replacement
or practice on measured tasks. Provide equivalent neutral familiarization
on separate development-only examples. No participant assesses any study
output; custodian is distinct from participants and assessors.

Minimum design: 12 fresh tasks, 24 assigned trials and two blinded
assessments per submitted trial. This is a feasibility-oriented minimum,
not a statistically powered estimate. Additional blocks are allowed only
before the freeze. Repeated participants and block effects limit inference.

## Freeze and conduct

- Pin the exact code, protocol digest, evaluation script, candidate and
  capable baseline configurations, task set, source snapshots, rubric,
  environment, participant/assessor assignment and budgets before
  starting. Use the actual comparable direct-source/manual workflow or
  existing supported baseline; do not intentionally hobble it. Freeze
  acceptance thresholds independently before exposure. No automatic
  speedup target or certification from this protocol.
- Private custodian holds actual source evidence, rights permission and
  retention dates, exposure inventory, identity mappings, consent and
  signed independence/receipt records. Use opaque pseudonymous IDs and
  cryptographic commitments; no actual private study data in public Git
  or developer chats. Commit A/B mapping with a private unpredictable
  256-bit nonce; keep the mapping sealed until receipts are locked.
  Hashes are not signature verification or anonymity. Protect data and
  independently verify actual roles, signatures and consent.
- Each task has a source-grounded decision, checked references, explicit
  cutoff, success rubric and caveat questions (e.g. unavailable is not
  zero, a reported claim is not verified truth, proxy is not purchasing).
  Use the same frozen source access/snapshot rights and environment for
  both arms. Study budget 1–60 minutes per task, equal within block. No
  paid inference or quota bypass. A live-source comparison with changing
  evidence is not directly comparable; record that separately.
- Start timer when the participant sees the task; stop at final submission
  or explicit unsuccessful outcome. Capture monotonic wall elapsed
  milliseconds including reading, verification, tool calls and user
  decisions; preserve start/end UTC and source-access receipt. Do not
  substitute backend latency. Record every scheduled slot including
  timeout, incomplete, unavailable, withdrawal or not started. Timeout
  consumes the full frozen budget. Check monotonic duration against UTC
  start/end within a conservative two-second consistency tolerance; a
  mismatch requires actual external investigation, not adjusted timings.
  No timing attestation for a not-started slot. Preserve permitted partial
  outputs for review and participant-reported safety issues even without an
  output. Do not retain withdrawn answer content or ratings; withdrawal
  timing/status may be retained only with appropriate permission. No
  fabricated observations for missing slots. Record participant usability and research utility (1 very poor,
  2 poor, 3 adequate, 4 good, 5 very good), plus private qualitative
  comments with consent; the validator accepts only ratings, not comments.
- For all retained outputs, including permitted incomplete or timed-out
  answers, independently prepare two identical blinded
  answer packets (same task, output and rubric), removing arm branding
  and metadata without changing substantive evidence, omissions or
  caveats. Preserve original output and blinded packet commitments.
  Two independent human assessors, blind to arm mapping and each other's
  rating, sign receipt: accuracy 0 incorrect/unsupported, 1 partial,
  2 fully correct for the rubric; caveat comprehension 0 incorrect or
  absent, 1 partial, 2 complete; evidence-supported boolean and any
  critical issue codes. Caveat comprehension is assessed from the
  participant's actual response to rubric questions, not inferred from
  tool prose. Verify cited original sources. Preserve both scores and
  all disagreements. Do not average away disagreement; unresolved
  disagreement blocks acceptance. Independent signed resolution or
  fresh preregistered review is needed outside this v1 audit.
- Lock all trial and assessment receipts before revealing the arms.
  Explicit signed custodian reveal binds the mapping commitment, receipt
  set digest and reveal time. Missing scheduled slots and missing
  assessments cannot be silently removed or bypassed. Genuine independent
  review/authorization remains external even with a structurally valid
  locked record.

## Measures and limits

A receipt-supported full answer requires two matching complete accuracy
and caveat ratings, both evidence checks true and no participant or assessor
critical issue flags. Failed trials never count as full answers even when
partial output is retained and independently assessed.
Report counts and fractions over every assigned slot. This is only
structural interpretation of supplied ratings, not independent source
verification. Report full workflow elapsed duration for those answers
(median and denominator); incomplete or unverified answers have no
observed verified-answer time. Report the separately named budget-penalized
time convention (successful actual elapsed; otherwise full task budget)
over all frozen slots. This penalty is not a measured time. Report actual
participant rating medians and denominators, both assessor rating counts,
disagreements, critical flags and outcome statuses. Compare same-task
paired differences between A/B, not unmatched arms; successful-only time
has selection bias. No pooled causal speedup, p-value or population
generalization. Independent evaluator must review task/category/block
strata and actual qualitative findings before accepting. A critical
issue (fabricated source, unsupported fact, missing-as-zero, privacy/rights,
quota bypass, omitted evidence, unsafe identity/payment assertion)
blocks release regardless of scores. Structural audit cannot verify
absence of unreported issues or adjudicate factual disputes.

## Private receipt audit

```python
from mcp_trendpulse.intelligence_human_review import (
    ReviewTask, ReviewBlock, StudyFreeze, TrialReceipt, BlindedAssessment,
    ArmReveal, review_plan_sha256, review_assignments, review_receipts_sha256,
    arm_mapping_commitment, audit_human_review, PROTOCOL_ID,
)

# Only in an independent custodian's private environment with genuine records.
plan_digest = review_plan_sha256(private_blocks)
assignments = review_assignments(private_blocks)
audit = audit_human_review(
    blocks=private_blocks, freeze=private_freeze,
    trials=private_actual_trial_receipts,
    assessments=private_signed_blinded_assessments,
    reveal=private_custodian_reveal, as_of=explicit_cutoff,
)
```

Typed inputs, max 100 blocks/400 trial receipts/800 assessments, 8 MiB
serialized input, exact task/arm/output/schedule matching, unique receipts,
disjoint roles and chronological/retention checks. Aggregate report only;
no case, participant or assessor IDs, raw outputs, original signatures
or private source text. No raw-data acquisition, network, automatic
recruitment, file writes, paid services, new dependencies or tool surface.
No actual review results or independent signature verification performed.
Actual signed external evidence is required before V8.02 can close.
