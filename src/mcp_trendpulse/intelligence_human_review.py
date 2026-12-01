"""V8.02: private, counterbalanced human-review receipt audit.

Only supplied commitments and structured observations are processed. No human
review is performed or certified, no study is run, and no data is persisted.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from mcp_trendpulse.claim_intelligence_graph import _typed
from mcp_trendpulse.claim_intelligence_investigate import _public_projection
from mcp_trendpulse.intelligence_benchmark_manifest import Commit, Task
from mcp_trendpulse.intelligence_trend_explain import _bounded
from mcp_trendpulse.intelligence_trend_history import _stamp
from mcp_trendpulse.news_intelligence_schema import Digest, FrozenModel, _digest, _utc

METHOD = "independent_human_review_receipt_audit_v1"
MAX_BLOCKS = 100
MAX_BYTES = 8 * 1024 * 1024
MIN_BLOCKS = 6
MIN_DISTINCT_PARTICIPANTS = 6
CLOCK_TOLERANCE_MS = 2000
Arm = Literal["A", "B"]
Rating = Annotated[int, Field(ge=1, le=5)]
Score = Annotated[int, Field(ge=0, le=2)]
CriticalIssue = Literal["fabricated_source", "unsupported_fact", "missing_as_zero", "privacy_or_rights",
                        "quota_bypass", "unreported_omission", "unsafe_identity_or_payment_claim"]

PROTOCOL = {
    "schema_version": 1, "design": "two_reviewer_two_task_counterbalanced_blocks",
    "minimum_blocks": MIN_BLOCKS, "minimum_distinct_participants": MIN_DISTINCT_PARTICIPANTS,
    "required_task_categories": ["news_retrieval", "duplicates", "multilingual_events",
                                 "claim_direction", "temporal_trends", "source_outages"],
    "maximum_blocks": MAX_BLOCKS, "assessors_per_retained_output": 2,
    "clock_consistency_tolerance_ms": CLOCK_TOLERANCE_MS,
    "accuracy_and_caveat_scale": [0, 1, 2], "usability_and_utility_scale": [1, 2, 3, 4, 5],
    "verified_answer": "both_blinded_assessors_agree_full_accuracy_evidence_and_caveat",
    "time_budget_ms": {"minimum": 60_000, "maximum": 3_600_000},
    "primary_denominator": "all_frozen_trial_slots",
    "partial_outputs": "retain_if_permitted_and_assess_for_accuracy_caveats_and_safety",
    "unverified_time": "null_observed_verified_time_and_full_task_budget_penalty",
    "metrics": ["verified_completion_rate", "successful_workflow_elapsed_ms",
                "budget_penalized_elapsed_ms", "accuracy_and_caveat_rating_counts",
                "participant_usability_and_utility", "paired_same_task_differences",
                "assessor_disagreements", "critical_issue_flags"],
}
PROTOCOL_ID = _digest(PROTOCOL)


def _identity(model, field):
    expected = _digest(model.model_dump(mode="json", exclude={field}))
    if getattr(model, field) not in (None, expected):
        raise ValueError("Human review record identity mismatch")
    object.__setattr__(model, field, expected)


class ReviewTask(FrozenModel):
    task_id: Digest | None = None
    category: Task
    input_sha256: Digest
    rubric_sha256: Digest
    source_bundle_sha256: Digest
    leakage_group_id: Digest
    evidence_cutoff: str
    permission_receipt_sha256: Digest
    retention_until: str
    independently_selected_attested: Literal[True]
    unfamiliar_to_participants_attested: Literal[True]
    separate_from_development_and_benchmark_attested: Literal[True]

    @field_validator("evidence_cutoff", "retention_until")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if _stamp(self.retention_until) <= _stamp(self.evidence_cutoff):
            raise ValueError("Review rights expire before evidence cutoff")
        _identity(self, "task_id")
        return self


class ReviewBlock(FrozenModel):
    """Two tasks in the same category, two independent participants.

    First participant runs A then B; second runs B then A on the same
    ordered task pair. No participant sees the same task twice.
    """

    block_id: Digest | None = None
    tasks: tuple[ReviewTask, ReviewTask]
    participant_ids: tuple[Digest, Digest]
    assessor_ids: tuple[Digest, Digest]
    time_budget_ms: int = Field(ge=60_000, le=3_600_000)

    @model_validator(mode="after")
    def _check(self):
        a, b = self.tasks
        if a.category != b.category or a.task_id == b.task_id:
            raise ValueError("Review block requires two distinct matched-category tasks")
        if tuple(sorted(set(self.participant_ids))) != self.participant_ids:
            raise ValueError("Participants must be distinct and sorted")
        if tuple(sorted(set(self.assessor_ids))) != self.assessor_ids:
            raise ValueError("Assessors must be distinct and sorted")
        if set(self.participant_ids).intersection(self.assessor_ids):
            raise ValueError("Participants cannot assess their own block")
        _identity(self, "block_id")
        return self


class StudyFreeze(FrozenModel):
    protocol_id: Digest
    preregistration_commit: Commit
    preregistered_at: str
    frozen_at: str
    plan_sha256: Digest
    arm_a_configuration_sha256: Digest
    arm_b_configuration_sha256: Digest
    arm_mapping_commitment: Digest
    evaluation_script_sha256: Digest
    acceptance_thresholds_sha256: Digest
    matched_environment_sha256: Digest
    development_and_benchmark_exposure_inventory_sha256: Digest
    private_custody_receipt_sha256: Digest
    independent_custodian_id: Digest
    fair_baseline_attested: Literal[True]
    private_tasks_and_arm_mapping_attested: Literal[True]
    matched_sources_and_environment_attested: Literal[True]

    @field_validator("preregistered_at", "frozen_at")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if self.protocol_id != PROTOCOL_ID or _stamp(self.preregistered_at) >= _stamp(self.frozen_at):
            raise ValueError("Study freeze must follow preregistration")
        if self.arm_a_configuration_sha256 == self.arm_b_configuration_sha256:
            raise ValueError("Distinct frozen comparison arm configurations required")
        return self


class TrialReceipt(FrozenModel):
    slot_id: Digest
    participant_id: Digest
    status: Literal["submitted", "incomplete", "timeout", "unavailable", "withdrawn", "not_started"]
    started_at: str | None = None
    ended_at: str | None = None
    elapsed_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    recorded_at: str
    output_sha256: Digest | None = None
    source_access_receipt_sha256: Digest | None = None
    usability: Rating | None = None
    research_utility: Rating | None = None
    participant_critical_issues: tuple[CriticalIssue, ...] = Field(default=(), max_length=7)
    participant_signed_receipt_sha256: Digest
    independence_attestation_sha256: Digest
    human_participant_attested: Literal[True]
    independent_of_implementation_attested: Literal[True]
    actual_workflow_timed_attested: bool

    @field_validator("started_at", "ended_at", "recorded_at")
    @classmethod
    def _time(cls, value):
        return _utc(value) if value is not None else None

    @model_validator(mode="after")
    def _check(self):
        if tuple(sorted(set(self.participant_critical_issues))) != self.participant_critical_issues:
            raise ValueError("Participant critical issue codes must be distinct and sorted")
        if self.status == "not_started":
            if any(x is not None for x in (self.started_at, self.ended_at, self.elapsed_ms,
                                           self.output_sha256, self.source_access_receipt_sha256,
                                           self.usability, self.research_utility)):
                raise ValueError("Not-started trial cannot contain observations")
            if self.actual_workflow_timed_attested or self.participant_critical_issues:
                raise ValueError("Not-started trial cannot attest timing or observed issues")
        else:
            if any(x is None for x in (self.started_at, self.ended_at, self.elapsed_ms,
                                      self.source_access_receipt_sha256)):
                raise ValueError("Started trial requires actual timing and source access receipt")
            if not _stamp(self.started_at) <= _stamp(self.ended_at) <= _stamp(self.recorded_at):
                raise ValueError("Trial timestamps out of order")
            if self.elapsed_ms == 0 or not self.actual_workflow_timed_attested:
                raise ValueError("Started trial requires positive attested measured duration")
            wall_ms = (datetime.fromisoformat(self.ended_at)-datetime.fromisoformat(self.started_at)).total_seconds()*1000
            if abs(wall_ms-self.elapsed_ms) > CLOCK_TOLERANCE_MS:
                raise ValueError("Elapsed measurement conflicts with UTC trial timestamps")
        if self.status == "submitted" and self.output_sha256 is None:
            raise ValueError("Submitted answer requires an output commitment")
        if self.status == "withdrawn" and any(x is not None for x in (
                self.output_sha256, self.usability, self.research_utility)):
            raise ValueError("Withdrawn trial cannot retain answer content or participant ratings")
        if self.status == "submitted" and (self.usability is None or self.research_utility is None):
            raise ValueError("Submitted trial requires participant ratings")
        return self


class BlindedAssessment(FrozenModel):
    slot_id: Digest
    assessor_id: Digest
    output_sha256: Digest
    blinded_packet_sha256: Digest
    assessed_at: str
    accuracy: Score
    caveat_comprehension: Score
    evidence_supported: bool
    critical_issues: tuple[CriticalIssue, ...] = Field(default=(), max_length=7)
    signed_receipt_sha256: Digest
    independence_attestation_sha256: Digest
    human_assessor_attested: Literal[True]
    independent_of_implementation_attested: Literal[True]
    blinded_to_arm_and_other_assessor_attested: Literal[True]

    @field_validator("assessed_at")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if tuple(sorted(set(self.critical_issues))) != self.critical_issues:
            raise ValueError("Critical issue codes must be distinct and sorted")
        return self


class ArmReveal(FrozenModel):
    candidate_arm: Arm
    nonce_sha256: Digest
    locked_receipts_sha256: Digest
    revealed_at: str
    custodian_signed_receipt_sha256: Digest

    @field_validator("revealed_at")
    @classmethod
    def _time(cls, value):
        return _utc(value)


def arm_mapping_commitment(candidate_arm, nonce_sha256):
    if candidate_arm not in ("A", "B"):
        raise ValueError("Unknown comparison arm")
    return _digest(["private_arm_mapping_v1", candidate_arm, nonce_sha256])


def _blocks(blocks):
    rows = _typed(blocks, ReviewBlock, MAX_BLOCKS)
    if len({x.block_id for x in rows}) != len(rows):
        raise ValueError("Duplicate review block")
    tasks = [task for block in rows for task in block.tasks]
    for key in ("task_id", "input_sha256", "source_bundle_sha256", "leakage_group_id"):
        if len({getattr(t, key) for t in tasks}) != len(tasks):
            raise ValueError("Repeated task or exact exposure group across study blocks")
    participants = {p for b in rows for p in b.participant_ids}
    assessors = {p for b in rows for p in b.assessor_ids}
    if participants.intersection(assessors):
        raise ValueError("Participant and assessor roles must remain disjoint")
    return tuple(sorted(rows, key=lambda x: x.block_id))


def review_plan_sha256(blocks):
    return _digest([b.model_dump(mode="json") for b in _blocks(blocks)])


def _slots(blocks):
    result = []
    for block in blocks:
        for i, participant in enumerate(block.participant_ids):
            for j, task in enumerate(block.tasks):
                row = {"block_id": block.block_id, "task_id": task.task_id,
                       "participant_id": participant, "sequence": j+1,
                       "arm": "A" if i == j else "B",
                       "time_budget_ms": block.time_budget_ms, "category": task.category}
                row["slot_id"] = _digest(row)
                result.append(row)
    return sorted(result, key=lambda r: r["slot_id"])


def review_assignments(blocks):
    """Private assignments; do not send the full schedule to assessors."""
    return _slots(_blocks(blocks))


def _canonical_receipts(trials, assessments):
    return {
        "trials": sorted((x.model_dump(mode="json") for x in trials), key=lambda x: x["slot_id"]),
        "assessments": sorted((x.model_dump(mode="json") for x in assessments),
                              key=lambda x: (x["slot_id"], x["assessor_id"])),
    }


def review_receipts_sha256(trials, assessments):
    return _digest(_canonical_receipts(_typed(trials, TrialReceipt, MAX_BLOCKS*4),
                                       _typed(assessments, BlindedAssessment, MAX_BLOCKS*8)))


def _score_key(assessment):
    return (assessment.accuracy, assessment.caveat_comprehension, assessment.evidence_supported,
            assessment.critical_issues)


def _median(values):
    return median(values) if values else None


def audit_human_review(*, blocks, freeze, trials=(), assessments=(), reveal=None, as_of):
    """Return descriptive, structurally checked receipt counts, never acceptance."""
    rows = _blocks(blocks)
    if not isinstance(freeze, StudyFreeze):
        raise ValueError("Expected typed study freeze")
    freeze = StudyFreeze.model_validate_json(freeze.model_dump_json())
    trials = _typed(trials, TrialReceipt, MAX_BLOCKS*4)
    assessments = _typed(assessments, BlindedAssessment, MAX_BLOCKS*8)
    canonical = _canonical_receipts(trials, assessments)
    payload = {"blocks": [b.model_dump(mode="json") for b in rows], "freeze": freeze.model_dump(mode="json"),
               **canonical}
    _bounded(payload, MAX_BYTES)
    _public_projection(payload)
    cutoff, frozen = _stamp(as_of), _stamp(freeze.frozen_at)
    if frozen > cutoff or freeze.plan_sha256 != review_plan_sha256(rows):
        raise ValueError("Study plan commitment or audit cutoff mismatch")
    if any(_stamp(t.evidence_cutoff) > frozen for b in rows for t in b.tasks):
        raise ValueError("Study evidence cutoff after freeze")
    participants = {p for b in rows for p in b.participant_ids}
    assessors = {p for b in rows for p in b.assessor_ids}
    if freeze.independent_custodian_id in participants | assessors:
        raise ValueError("Custodian must be distinct from participants and assessors")
    slot_map = {r["slot_id"]: r for r in _slots(rows)}
    block_map = {b.block_id: b for b in rows}
    task_map = {t.task_id: t for b in rows for t in b.tasks}
    trial_map, grade_map = {}, defaultdict(list)
    packet_slots = {}
    signed, attested = set(), defaultdict(set)

    def receipt(signature, independence, identity):
        if signature in signed:
            raise ValueError("Repeated signed review receipt")
        signed.add(signature)
        attested[independence].add(identity)

    for t in trials:
        s = slot_map.get(t.slot_id)
        if s is None or t.participant_id != s["participant_id"] or t.slot_id in trial_map:
            raise ValueError("Trial does not match distinct frozen assignment")
        if not frozen <= _stamp(t.recorded_at) <= cutoff:
            raise ValueError("Trial receipt outside study interval")
        if t.started_at is not None:
            task = task_map[s["task_id"]]
            if (_stamp(t.started_at) < frozen or _stamp(t.ended_at) >= _stamp(task.retention_until)
                    or t.elapsed_ms > s["time_budget_ms"]):
                raise ValueError("Trial outside frozen time or permission budget")
            if t.status == "timeout" and t.elapsed_ms != s["time_budget_ms"]:
                raise ValueError("Timeout must exhaust the frozen task budget")
        receipt(t.participant_signed_receipt_sha256, t.independence_attestation_sha256, t.participant_id)
        trial_map[t.slot_id] = t

    # Check chronology and no overlapping work for the same participant.
    by_person = defaultdict(list)
    by_sequence = {}
    for sid, t in trial_map.items():
        s = slot_map[sid]
        by_sequence[(s["block_id"], s["participant_id"], s["sequence"])] = t
        if t.started_at is not None:
            by_person[t.participant_id].append(t)
    for (bid, person, seq), t in by_sequence.items():
        if seq == 2 and t.started_at is not None:
            first = by_sequence.get((bid, person, 1))
            if first is None or first.status == "not_started" or _stamp(first.ended_at) > _stamp(t.started_at):
                raise ValueError("Trial sequence must follow the frozen alternating order")
    for items in by_person.values():
        ordered = sorted(items, key=lambda t: _stamp(t.started_at))
        if any(_stamp(a.ended_at) > _stamp(b.started_at) for a, b in zip(ordered, ordered[1:])):
            raise ValueError("Participant trials overlap")

    for a in assessments:
        s = slot_map.get(a.slot_id)
        t = trial_map.get(a.slot_id)
        if (s is None or t is None or t.output_sha256 is None or a.output_sha256 != t.output_sha256
                or a.assessor_id not in block_map[s["block_id"]].assessor_ids):
            raise ValueError("Assessment does not match retained output and frozen assessor")
        task = task_map[s["task_id"]]
        if (not _stamp(t.recorded_at) <= _stamp(a.assessed_at) <= cutoff
                or _stamp(a.assessed_at) >= _stamp(task.retention_until)):
            raise ValueError("Assessment outside submission or permission interval")
        if packet_slots.setdefault(a.blinded_packet_sha256, a.slot_id) != a.slot_id:
            raise ValueError("Blinded packet cannot be reused for a different trial slot")
        grades = grade_map[a.slot_id]
        if (any(g.assessor_id == a.assessor_id for g in grades)
                or any(g.blinded_packet_sha256 != a.blinded_packet_sha256 for g in grades)):
            raise ValueError("Assessors must independently review the same blinded packet")
        receipt(a.signed_receipt_sha256, a.independence_attestation_sha256, a.assessor_id)
        grades.append(a)
    if any(len(ids) > 1 for ids in attested.values()) or signed.intersection(attested):
        raise ValueError("Human independence receipt identity conflict")

    categories = Counter(b.tasks[0].category for b in rows)
    unmet = []
    if len(rows) < MIN_BLOCKS:
        unmet.append("minimum_review_blocks")
    if len(participants) < MIN_DISTINCT_PARTICIPANTS:
        unmet.append("minimum_distinct_participants")
    if not set(PROTOCOL["required_task_categories"]).issubset(categories):
        unmet.append("task_category_coverage")
    if len(trial_map) != len(slot_map):
        unmet.append("missing_trial_receipts")
    if any(t.output_sha256 is not None and len(grade_map[t.slot_id]) != 2 for t in trials):
        unmet.append("missing_blinded_assessments")
    if any(_stamp(t.retention_until) <= cutoff for t in task_map.values()):
        unmet.append("attested_task_rights_expired")

    summaries, per_task = {}, defaultdict(dict)
    for arm in ("A", "B"):
        counts, issue_counts, grade_counts = Counter(), Counter(), Counter()
        elapsed, penalty, usability, utility = [], [], [], []
        for sid, slot in slot_map.items():
            if slot["arm"] != arm:
                continue
            counts["assigned"] += 1
            t = trial_map.get(sid)
            grades = grade_map[sid]
            outcome = t.status if t else "missing_receipt"
            counts[outcome] += 1
            disagreements = len(grades) == 2 and _score_key(grades[0]) != _score_key(grades[1])
            if disagreements:
                counts["assessor_disagreement"] += 1
            flags = {issue for g in grades for issue in g.critical_issues}
            if t:
                flags.update(t.participant_critical_issues)
            issue_counts.update(flags)
            counts["critical_issue_trials"] += bool(flags)
            for g in grades:
                grade_counts["accuracy_"+str(g.accuracy)] += 1
                grade_counts["caveat_"+str(g.caveat_comprehension)] += 1
            verified = bool(t and t.status == "submitted" and len(grades) == 2 and not disagreements and not flags
                            and all(g.accuracy == 2 and g.caveat_comprehension == 2 and g.evidence_supported
                                    and not g.critical_issues for g in grades))
            if verified:
                counts["receipt_supported_full_answer"] += 1
                elapsed.append(t.elapsed_ms)
            # Missing/failed trials remain in the denominator; penalty is a
            # predefined analytical convention, not a measured elapsed time.
            p = t.elapsed_ms if verified else slot["time_budget_ms"]
            penalty.append(p)
            per_task[slot["task_id"]][arm] = {"supported": verified, "penalty_ms": p,
                                             "elapsed_ms": t.elapsed_ms if verified else None}
            if t and t.usability is not None:
                usability.append(t.usability)
            if t and t.research_utility is not None:
                utility.append(t.research_utility)
        n = counts["assigned"]
        summaries[arm] = {
            "assigned_trials": n, "trial_status_counts": {k: counts[k] for k in (
                "submitted", "incomplete", "timeout", "unavailable", "withdrawn", "not_started", "missing_receipt")},
            "receipt_supported_full_answers": counts["receipt_supported_full_answer"],
            "receipt_supported_completion_fraction": counts["receipt_supported_full_answer"]/n if n else None,
            "assessor_disagreements": counts["assessor_disagreement"],
            "critical_issue_trials": counts["critical_issue_trials"], "critical_issue_counts": dict(sorted(issue_counts.items())),
            "assessor_rating_counts": dict(sorted(grade_counts.items())),
            "assessment_receipt_count": sum(grade_counts["accuracy_"+str(n)] for n in range(3)),
            "successful_elapsed_ms_n": len(elapsed), "median_successful_elapsed_ms": _median(elapsed),
            "budget_penalized_elapsed_ms_n": len(penalty), "mean_budget_penalized_elapsed_ms": (
                sum(penalty)/len(penalty) if penalty else None),
            "usability_rating_n": len(usability), "median_usability_rating": _median(usability),
            "research_utility_rating_n": len(utility), "median_research_utility_rating": _median(utility),
        }
    if any(x["assessor_disagreements"] for x in summaries.values()):
        unmet.append("unresolved_assessor_disagreements")
    if any(x["critical_issue_trials"] for x in summaries.values()):
        unmet.append("critical_issue_flags")
    locked = _digest(canonical)
    mapping = None
    if reveal is not None:
        if not isinstance(reveal, ArmReveal):
            raise ValueError("Expected typed custodian arm reveal")
        reveal = ArmReveal.model_validate_json(reveal.model_dump_json())
        latest = max([frozen, *(_stamp(t.recorded_at) for t in trials),
                      *(_stamp(a.assessed_at) for a in assessments)])
        if (not rows or len(trial_map) != len(slot_map)
                or any(t.output_sha256 is not None and len(grade_map[t.slot_id]) != 2 for t in trials)
                or not latest <= _stamp(reveal.revealed_at) <= cutoff
                or reveal.locked_receipts_sha256 != locked
                or arm_mapping_commitment(reveal.candidate_arm, reveal.nonce_sha256) != freeze.arm_mapping_commitment
                or reveal.custodian_signed_receipt_sha256 in signed | set(attested)):
            raise ValueError("Arm reveal must match complete locked review receipts and private mapping")
        mapping = {"candidate_arm": reveal.candidate_arm,
                   "baseline_arm": "B" if reveal.candidate_arm == "A" else "A"}
    else:
        unmet.append("arm_mapping_not_revealed")
    pairs = [p for p in per_task.values() if set(p) == {"A", "B"}]
    successful_pairs = [p for p in pairs if p["A"]["supported"] and p["B"]["supported"]]
    result = {
        "schema_version": 1, "method": METHOD, "protocol_id": PROTOCOL_ID, "as_of": cutoff,
        "plan_sha256": freeze.plan_sha256, "freeze_sha256": _digest(freeze.model_dump(mode="json")),
        "receipt_set_sha256": locked, "block_count": len(rows),
        "assigned_trials": len(slot_map), "supplied_trial_receipts": len(trials),
        "supplied_assessment_receipts": len(assessments), "distinct_participant_ids": len(participants),
        "distinct_assessor_ids": len(assessors), "task_category_block_counts": dict(sorted(categories.items())),
        "arm_summaries": summaries, "arm_mapping": mapping,
        "paired_task_count": len(pairs), "paired_successful_task_count": len(successful_pairs),
        "mean_paired_budget_penalty_a_minus_b_ms": (
            sum(p["A"]["penalty_ms"]-p["B"]["penalty_ms"] for p in pairs)/len(pairs) if pairs else None),
        "median_paired_successful_elapsed_a_minus_b_ms": _median([
            p["A"]["elapsed_ms"]-p["B"]["elapsed_ms"] for p in successful_pairs]),
        "unmet_structural_requirements": unmet,
        "status": "external_verification_required" if not unmet else "structural_requirements_unmet",
        "independent_human_reviews_verified": 0, "human_acceptance_met": False, "release_approved": False,
        "signed_receipts_verified": False, "role_independence_verified": False, "blinding_verified": False,
        "timing_verified": False, "source_accuracy_verified": False, "rights_verified": False,
        "human_productivity_improvement_verified": False, "network_performed": False, "history_written": False,
        "paid_services_used": False,
        "limitations": [
            "All supplied records are caller attestations; original signatures, timing, rights, role independence, task freshness and custody need independent verification.",
            "Alternating interactive workflows may reveal the arm. Only the answer-assessment packets are intended to be blinded.",
            "Same-task comparisons use different participants; repeated participants and block effects limit inference. No causal productivity or population claim.",
            "Full-answer counts require two identical full-accuracy/evidence/caveat ratings with no critical flags. Disagreement remains unresolved and is not averaged away.",
            "Retained partial outputs receive the same two-assessor review; failures never count as completed answers. Participant safety flags remain visible even without an output.",
            "Failed, missing and unverified slots stay in the denominator; full-budget penalties are analytical conventions, not measured durations.",
            "No human review or benchmark is performed by this module; even structurally complete receipts cannot close human acceptance.",
        ],
    }
    result["audit_id"] = _digest(result)
    return result
