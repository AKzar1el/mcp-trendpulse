"""V8.02 structural receipt mechanics; generated values are not human reviews."""
import pytest

from mcp_trendpulse import intelligence_human_review as review
from mcp_trendpulse.news_intelligence_schema import _digest

CAP = "2026-11-28T00:00:00Z"
PREREG = "2026-11-29T00:00:00Z"
FREEZE = "2026-11-30T00:00:00Z"
CUT = "2026-12-01T12:00:00Z"
EXP = "2026-12-20T00:00:00Z"
NONCE = _digest("synthetic-nonce")


def d(value):
    return _digest(value)


def task(n, category="news_retrieval", **kwargs):
    return review.ReviewTask(**{
        "category": category, "input_sha256": d(["input", n]), "rubric_sha256": d(["rubric", n]),
        "source_bundle_sha256": d(["source", n]), "leakage_group_id": d(["group", n]),
        "evidence_cutoff": CAP, "permission_receipt_sha256": d(["permission", n]), "retention_until": EXP,
        "independently_selected_attested": True, "unfamiliar_to_participants_attested": True,
        "separate_from_development_and_benchmark_attested": True, **kwargs,
    })


def block(n=0, category="news_retrieval", **kwargs):
    return review.ReviewBlock(**{
        "tasks": (task([n, 0], category), task([n, 1], category)),
        "participant_ids": tuple(sorted(d(["participant", n, i]) for i in range(2))),
        "assessor_ids": tuple(sorted(d(["assessor", n, i]) for i in range(2))),
        "time_budget_ms": 120_000, **kwargs,
    })


def freeze(blocks, **kwargs):
    return review.StudyFreeze(**{
        "protocol_id": review.PROTOCOL_ID, "preregistration_commit": "a"*40, "preregistered_at": PREREG,
        "frozen_at": FREEZE, "plan_sha256": review.review_plan_sha256(blocks),
        "arm_a_configuration_sha256": d("arm-a"), "arm_b_configuration_sha256": d("arm-b"),
        "arm_mapping_commitment": review.arm_mapping_commitment("A", NONCE),
        "evaluation_script_sha256": d("script"), "acceptance_thresholds_sha256": d("thresholds"),
        "matched_environment_sha256": d("environment"),
        "development_and_benchmark_exposure_inventory_sha256": d("exposure-inventory"),
        "private_custody_receipt_sha256": d("custody"), "independent_custodian_id": d("custodian"),
        "fair_baseline_attested": True, "private_tasks_and_arm_mapping_attested": True,
        "matched_sources_and_environment_attested": True, **kwargs,
    })


def trial(slot, **kwargs):
    start = f"2026-11-30T0{slot['sequence']}:00:00Z"
    end = f"2026-11-30T0{slot['sequence']}:01:00Z"
    sid, person = slot["slot_id"], slot["participant_id"]
    return review.TrialReceipt(**{
        "slot_id": sid, "participant_id": person, "status": "submitted",
        "started_at": start, "ended_at": end, "recorded_at": end,
        "elapsed_ms": 60_000, "output_sha256": d(["output", sid]),
        "source_access_receipt_sha256": d(["access", sid]), "usability": 4, "research_utility": 5,
        "participant_signed_receipt_sha256": d(["trial-signature", sid]),
        "independence_attestation_sha256": d(["independence", person]),
        "human_participant_attested": True, "independent_of_implementation_attested": True,
        "actual_workflow_timed_attested": True, **kwargs,
    })


def grade(t, assessor, **kwargs):
    return review.BlindedAssessment(**{
        "slot_id": t.slot_id, "assessor_id": assessor, "output_sha256": t.output_sha256,
        "blinded_packet_sha256": d(["packet", t.slot_id]), "assessed_at": "2026-11-30T12:00:00Z",
        "accuracy": 2, "caveat_comprehension": 2, "evidence_supported": True,
        "signed_receipt_sha256": d(["grade-signature", t.slot_id, assessor]),
        "independence_attestation_sha256": d(["independence", assessor]),
        "human_assessor_attested": True, "independent_of_implementation_attested": True,
        "blinded_to_arm_and_other_assessor_attested": True, **kwargs,
    })


def receipts(blocks):
    by_id = {b.block_id: b for b in blocks}
    trials, grades = [], []
    for slot in review.review_assignments(blocks):
        t = trial(slot)
        trials.append(t)
        grades.extend(grade(t, a) for a in by_id[slot["block_id"]].assessor_ids)
    return trials, grades


def reveal(trials, assessments, **kwargs):
    return review.ArmReveal(**{
        "candidate_arm": "A", "nonce_sha256": NONCE,
        "locked_receipts_sha256": review.review_receipts_sha256(trials, assessments),
        "revealed_at": CUT, "custodian_signed_receipt_sha256": d("reveal-signature"), **kwargs,
    })


def audit(blocks, trials=(), assessments=(), **kwargs):
    return review.audit_human_review(
        blocks=blocks, freeze=kwargs.pop("freeze", freeze(blocks)), trials=trials,
        assessments=assessments, as_of=kwargs.pop("as_of", CUT), **kwargs,
    )


def test_empty_review_never_certifies():
    r = audit([])
    assert r["assigned_trials"] == 0 and r["independent_human_reviews_verified"] == 0
    assert r["arm_summaries"]["A"]["receipt_supported_completion_fraction"] is None
    assert not r["human_acceptance_met"] and not r["release_approved"]


def test_counterbalanced_assignments_use_fresh_tasks_per_participant():
    b = block()
    slots = review.review_assignments([b])
    assert len(slots) == 4
    for person in b.participant_ids:
        own = sorted((s for s in slots if s["participant_id"] == person), key=lambda s: s["sequence"])
        assert [x["task_id"] for x in own] == [t.task_id for t in b.tasks]
        assert {x["arm"] for x in own} == {"A", "B"}
    for t in b.tasks:
        pair = [s for s in slots if s["task_id"] == t.task_id]
        assert {s["arm"] for s in pair} == {"A", "B"}
        assert len({s["participant_id"] for s in pair}) == 2


def test_full_structural_receipts_never_claim_human_validation():
    blocks = [block(n, cat) for n, cat in enumerate(review.PROTOCOL["required_task_categories"])]
    trials, grades = receipts(blocks)
    r = audit(blocks, trials, grades, reveal=reveal(trials, grades))
    assert r["status"] == "external_verification_required" and not r["unmet_structural_requirements"]
    assert r["assigned_trials"] == 24 and r["paired_task_count"] == 12
    assert r["arm_summaries"]["A"]["receipt_supported_full_answers"] == 12
    assert r["mean_paired_budget_penalty_a_minus_b_ms"] == 0
    assert r["independent_human_reviews_verified"] == 0 and not r["human_acceptance_met"]
    assert not r["human_productivity_improvement_verified"] and not r["signed_receipts_verified"]
    assert r == audit(blocks[::-1], trials[::-1], grades[::-1], reveal=reveal(trials, grades))
    assert r["audit_id"] == d({k: v for k, v in r.items() if k != "audit_id"})
    assert trials[0].participant_id not in str(r) and blocks[0].tasks[0].task_id not in str(r)


def test_missing_assessment_and_missing_trial_keep_denominator():
    b = block()
    slots = review.review_assignments([b])
    s = next(x for x in slots if x["arm"] == "A" and x["sequence"] == 1)
    t = trial(s)
    r = audit([b], [t], [grade(t, b.assessor_ids[0])])
    a = r["arm_summaries"]["A"]
    assert a["assigned_trials"] == 2 and a["trial_status_counts"]["missing_receipt"] == 1
    assert a["receipt_supported_full_answers"] == 0 and a["mean_budget_penalized_elapsed_ms"] == 120_000
    assert a["median_successful_elapsed_ms"] is None
    assert "missing_blinded_assessments" in r["unmet_structural_requirements"]
    assert "missing_trial_receipts" in r["unmet_structural_requirements"]


def test_assessor_disagreement_and_critical_flags_not_averaged():
    b = block()
    trials, grades = receipts([b])
    target = trials[0]
    idx = next(i for i, g in enumerate(grades) if g.slot_id == target.slot_id)
    grades[idx] = grade(target, grades[idx].assessor_id, accuracy=1, critical_issues=("unsupported_fact",))
    r = audit([b], trials, grades)
    assert "unresolved_assessor_disagreements" in r["unmet_structural_requirements"]
    assert "critical_issue_flags" in r["unmet_structural_requirements"]
    assert sum(x["receipt_supported_full_answers"] for x in r["arm_summaries"].values()) == 3
    assert sum(x["critical_issue_trials"] for x in r["arm_summaries"].values()) == 1


def test_timeout_and_not_started_are_not_measured_verified_answers():
    b = block()
    slots = review.review_assignments([b])
    s = next(x for x in slots if x["sequence"] == 1 and x["arm"] == "A")
    t = trial(s, status="timeout", elapsed_ms=120_000, ended_at="2026-11-30T01:02:00Z",
              recorded_at="2026-11-30T01:02:00Z", output_sha256=None, usability=None, research_utility=None)
    other = next(x for x in slots if x["sequence"] == 1 and x["arm"] == "B")
    not_started = trial(other, status="not_started", started_at=None, ended_at=None, elapsed_ms=None,
                        output_sha256=None, source_access_receipt_sha256=None, usability=None, research_utility=None,
                        actual_workflow_timed_attested=False)
    r = audit([b], [t, not_started])
    assert r["arm_summaries"]["A"]["trial_status_counts"]["timeout"] == 1
    assert r["arm_summaries"]["B"]["trial_status_counts"]["not_started"] == 1
    assert r["arm_summaries"]["A"]["median_successful_elapsed_ms"] is None
    with pytest.raises(ValueError, match="Timeout"):
        audit([b], [t.model_copy(update={"elapsed_ms": 60_000, "ended_at": "2026-11-30T01:01:00Z"})])


def test_plan_commitment_and_task_exposure():
    b = block()
    with pytest.raises(ValueError, match="commitment"):
        audit([b], freeze=freeze([]))
    with pytest.raises(ValueError, match="Repeated task"):
        review.review_plan_sha256([b, block(2, tasks=b.tasks)])
    with pytest.raises(ValueError, match="Repeated task"):
        review.review_plan_sha256([b, block(2, tasks=(
            task(3, leakage_group_id=b.tasks[0].leakage_group_id), task(4)))])
    with pytest.raises(ValueError, match="disjoint"):
        review.review_plan_sha256([b, block(2, assessor_ids=b.participant_ids)])


def test_assignment_output_packet_and_assessor_roles():
    b = block()
    trials, grades = receipts([b])
    t = trials[0]
    with pytest.raises(ValueError, match="assignment"):
        audit([b], [*trials, t])
    with pytest.raises(ValueError, match="retained output"):
        audit([b], trials, [grade(t, d("outsider"))])
    with pytest.raises(ValueError, match="retained output"):
        audit([b], trials, [grade(t, b.assessor_ids[0], output_sha256=d("different"))])
    with pytest.raises(ValueError, match="same blinded packet"):
        audit([b], trials, [grade(t, b.assessor_ids[0]),
                            grade(t, b.assessor_ids[1], blinded_packet_sha256=d("different"))])


def test_signed_receipt_and_independence_collision():
    b = block()
    trials, grades = receipts([b])
    first, second = trials[:2]
    with pytest.raises(ValueError, match="Repeated signed"):
        audit([b], [first, second.model_copy(
            update={"participant_signed_receipt_sha256": first.participant_signed_receipt_sha256})])
    g = grades[0]
    with pytest.raises(ValueError, match="independence receipt"):
        audit([b], trials, [g.model_copy(
            update={"independence_attestation_sha256": trials[0].independence_attestation_sha256})])


def test_reveal_requires_complete_locked_receipts_and_correct_mapping():
    b = block()
    trials, grades = receipts([b])
    assert audit([b], trials, grades)["arm_mapping"] is None
    for bad in (reveal(trials, grades, candidate_arm="B"),
                reveal(trials, grades, locked_receipts_sha256=d("wrong")),
                reveal(trials, grades, revealed_at=FREEZE)):
        with pytest.raises(ValueError, match="Arm reveal"):
            audit([b], trials, grades, reveal=bad)
    with pytest.raises(ValueError, match="Arm reveal"):
        audit([b], trials, grades[:-1], reveal=reveal(trials, grades[:-1]))


def test_time_sequence_budget_and_rights_enforced():
    b = block()
    slots = review.review_assignments([b])
    first = next(x for x in slots if x["sequence"] == 1)
    second = next(x for x in slots if x["sequence"] == 2 and x["participant_id"] == first["participant_id"])
    with pytest.raises(ValueError, match="alternating order"):
        audit([b], [trial(second)])
    with pytest.raises(ValueError, match="time or permission budget"):
        audit([b], [trial(first, elapsed_ms=130_000, ended_at="2026-11-30T01:02:10Z",
                            recorded_at="2026-11-30T01:02:10Z")])
    with pytest.raises(ValueError, match="outside study interval"):
        audit([b], [trial(first, recorded_at=EXP)])
    short = block(tasks=(task(1, retention_until="2026-11-30T01:00:00Z"), task(2)))
    slot = next(s for s in review.review_assignments([short]) if s["sequence"] == 1)
    with pytest.raises(ValueError, match="permission budget"):
        audit([short], [trial(slot)])


def test_invalid_scores_and_role_attestation_rejected():
    b = block()
    t = trial(next(x for x in review.review_assignments([b]) if x["sequence"] == 1))
    with pytest.raises(ValueError):
        grade(t, b.assessor_ids[0], accuracy=True)
    with pytest.raises(ValueError):
        grade(t, b.assessor_ids[0], blinded_to_arm_and_other_assessor_attested=False)
    with pytest.raises(ValueError):
        trial(next(x for x in review.review_assignments([b])), usability=6)


def test_partial_output_assessment_and_participant_safety_flags():
    b = block()
    slot = next(s for s in review.review_assignments([b]) if s["arm"] == "A" and s["sequence"] == 1)
    t = trial(slot, status="incomplete", participant_critical_issues=("missing_as_zero",))
    r = audit([b], [t])
    assert "missing_blinded_assessments" in r["unmet_structural_requirements"]
    assert "critical_issue_flags" in r["unmet_structural_requirements"]
    grades = [grade(t, a) for a in b.assessor_ids]
    r = audit([b], [t], grades)
    a = r["arm_summaries"]["A"]
    assert a["receipt_supported_full_answers"] == 0 and a["assessment_receipt_count"] == 2
    assert a["critical_issue_counts"] == {"missing_as_zero": 1}
    assert "missing_blinded_assessments" not in r["unmet_structural_requirements"]


def test_timing_consistency_and_withdrawal_privacy():
    b = block()
    slot = next(s for s in review.review_assignments([b]) if s["sequence"] == 1)
    with pytest.raises(ValueError, match="UTC trial timestamps"):
        trial(slot, elapsed_ms=10_000)
    with pytest.raises(ValueError, match="Withdrawn trial"):
        trial(slot, status="withdrawn")
    with pytest.raises(ValueError, match="Not-started trial"):
        trial(slot, status="not_started", started_at=None, ended_at=None, elapsed_ms=None,
              output_sha256=None, source_access_receipt_sha256=None, usability=None, research_utility=None)
    t = trial(slot, status="withdrawn", output_sha256=None, usability=None, research_utility=None)
    r = audit([b], [t])
    assert r["arm_summaries"][slot["arm"]]["trial_status_counts"]["withdrawn"] == 1


def test_blinded_packet_cannot_be_reused_across_slots():
    b = block()
    trials, grades = receipts([b])
    a = grades[0]
    other = next(g for g in grades if g.slot_id != a.slot_id)
    with pytest.raises(ValueError, match="different trial slot"):
        audit([b], trials, [a, other.model_copy(update={"blinded_packet_sha256": a.blinded_packet_sha256})])
