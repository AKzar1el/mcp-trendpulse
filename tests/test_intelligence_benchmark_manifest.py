"""V8.01 structural-only acceptance checks; all cases and receipts synthetic."""
import pytest

from mcp_trendpulse import intelligence_benchmark_manifest as bench
from mcp_trendpulse.news_intelligence_schema import _digest

CAP = "2026-11-28T00:00:00Z"
PREREG = "2026-11-29T00:00:00Z"
FREEZE = "2026-11-30T00:00:00Z"
LABEL_AT = "2026-11-30T12:00:00Z"
CUT = "2026-12-01T12:00:00Z"
EXP = "2026-12-20T00:00:00Z"


def d(value):
    return _digest(value)


def evidence(n, **kwargs):
    return bench.EvidenceReceipt(**{
        "source_url": "https://example.org/source", "source_item_id": d(["item", n]),
        "capture_sha256": d(["capture", n]), "captured_at": CAP,
        "rights_reference_url": "https://example.org/terms", "permission_receipt_sha256": d(["permission", n]),
        "permission_scope": "private_benchmark_review", "retention_until": EXP, **kwargs,
    })


def case(n, task="news_retrieval", **kwargs):
    return bench.BenchmarkCase(**{
        "task": task, "partition": "heldout", "input_sha256": d(["input", n]),
        "leakage_group_id": d(["group", n]), "origin": "real_source_capture",
        "previously_exposed": False, "evidence_as_of": CAP,
        "languages": ("de", "en") if task == "multilingual_events" else ("en",),
        "evidence": ((evidence([n, 0]), evidence([n, 1])) if task in ("duplicates", "multilingual_events")
                     else (evidence(n),)), **kwargs,
    })


def freeze(rows, **kwargs):
    return bench.ManifestFreeze(**{
        "protocol_id": bench.PROTOCOL_ID, "preregistration_commit": "a"*40, "preregistered_at": PREREG,
        "frozen_at": FREEZE, "case_manifest_sha256": bench.benchmark_manifest_sha256(rows),
        "development_inventory_sha256": d("dev-inventory"), "custodian_id": d("custodian"),
        "custody_receipt_sha256": d("custody"), "heldout_private_attested": True,
        "development_inventory_complete_attested": True, **kwargs,
    })


def label(c, reviewer, result=None, **kwargs):
    return bench.IndependentLabel(**{
        "case_id": c.case_id, "reviewer_id": d(["reviewer", reviewer]),
        "label": result or bench.LABELS[c.task][0], "reviewed_at": LABEL_AT,
        "evidence_ids": tuple(sorted(r.evidence_id for r in c.evidence)),
        "signed_receipt_sha256": d([c.case_id, reviewer, "label"]),
        "independence_attestation_sha256": d([reviewer, "independence"]),
        "human_reviewer_attested": True, "independent_of_implementation_attested": True,
        "blinded_to_candidate_outputs_attested": True, **kwargs,
    })


def audit(rows, labels=(), adjudications=(), **kwargs):
    return bench.audit_benchmark_manifest(cases=rows, freeze=kwargs.pop("freeze", freeze(rows)),
                                          labels=labels, adjudications=adjudications,
                                          as_of=kwargs.pop("as_of", CUT), **kwargs)


def test_empty_manifest_never_credits_independent_examples():
    r = audit([])
    assert r["structural_candidate_count"] == 0
    assert r["independent_verified_count"] == 0 and not r["independent_acceptance_met"]
    assert r["status"] == "structural_requirements_unmet"
    assert not r["metrics_run"] and not r["network_performed"]


def test_protocol_quota_and_deterministic_commitment():
    assert sum(bench.QUOTAS.values()) == 500
    a, b = case(1), case(2, partition="development")
    labels = [label(a, 1), label(a, 2)]
    r = audit([a, b], labels)
    assert r == audit([b, a], labels[::-1])
    assert r["structural_candidate_count"] == 1
    assert r["audit_id"] == d({k: v for k, v in r.items() if k != "audit_id"})
    assert not r["signed_receipts_verified"] and not r["reviewer_independence_verified"]
    assert a.case_id not in str(r) and labels[0].reviewer_id not in str(r)


@pytest.mark.parametrize("origin", ["synthetic", "assistant_selected", "previously_exposed"])
def test_nonindependent_origins_excluded_even_with_two_attested_labels(origin):
    a = case(1, origin=origin)
    r = audit([a], [label(a, 1), label(a, 2)])
    assert r["excluded_case_counts"] == {"not_unexposed_real_source_case": 1}


def test_previously_exposed_real_capture_excluded():
    a = case(1, previously_exposed=True)
    assert audit([a], [label(a, 1), label(a, 2)])["structural_candidate_count"] == 0


@pytest.mark.parametrize("key", ["input", "group", "source_item", "capture"])
def test_exact_cross_partition_leakage(key):
    a = case(1, partition="development")
    fields = {
        "input": {"input_sha256": a.input_sha256},
        "group": {"leakage_group_id": a.leakage_group_id},
        "source_item": {"evidence": (evidence(2, source_item_id=a.evidence[0].source_item_id),)},
        "capture": {"evidence": (evidence(2, capture_sha256=a.evidence[0].capture_sha256),)},
    }[key]
    b = case(2, **fields)
    r = audit([a, b], [label(b, 1), label(b, 2)])
    assert r["leakage_audit"]["cross_partition_exact_key_count"] >= 1
    assert r["structural_candidate_count"] == 0
    assert "exact_leakage_or_duplicate_detected" in r["unmet_structural_requirements"]


def test_same_partition_repeated_input_and_inconsistent_group_excluded():
    a = case(1)
    b = case(2, input_sha256=a.input_sha256)
    c = case(3, evidence=a.evidence)
    r = audit([a, b, c], [label(x, y) for x in (a, b, c) for y in (1, 2)])
    assert r["structural_candidate_count"] == 0
    assert r["leakage_audit"]["repeated_input_key_count"] == 1
    assert r["leakage_audit"]["inconsistent_evidence_group_key_count"] == 2


def test_over_capacity_group_not_counted():
    rows = [case(n, leakage_group_id=d("one-group")) for n in range(6)]
    r = audit(rows, [label(x, y) for x in rows for y in (1, 2)])
    assert r["excluded_case_counts"] == {"group_capacity_exceeded": 6}
    assert r["leakage_audit"]["over_capacity_group_count"] == 1


def test_unresolved_disagreement_and_third_reviewer():
    a = case(1)
    l1, l2 = label(a, 1), label(a, 2, "irrelevant")
    assert audit([a], [l1, l2])["excluded_case_counts"] == {"unresolved_disagreement": 1}
    third = label(a, 3, "insufficient", reviewed_at=CUT)
    resolved = bench.Adjudication(**third.model_dump(),
                                  original_label_receipts=tuple(sorted([l1.signed_receipt_sha256,
                                                                        l2.signed_receipt_sha256])))
    r = audit([a], [l1, l2], [resolved])
    assert r["disagreement_count"] == r["adjudication_count"] == r["structural_candidate_count"] == 1
    assert r["task_coverage"][a.task]["candidate_label_counts"]["insufficient"] == 1
    bad = resolved.model_copy(update={"reviewer_id": l1.reviewer_id})
    with pytest.raises(ValueError, match="adjudication"):
        audit([a], [l1, l2], [bad])


def test_receipt_reuse_and_duplicate_reviewers_refused():
    a, b = case(1), case(2)
    l1 = label(a, 1)
    with pytest.raises(ValueError, match="Duplicate signed"):
        audit([a, b], [l1, label(b, 2, signed_receipt_sha256=l1.signed_receipt_sha256)])
    with pytest.raises(ValueError, match="distinct original"):
        audit([a], [l1, label(a, 1, signed_receipt_sha256=d("different"))])


def test_freeze_commitment_and_time_bounds():
    a, b = case(1), case(2)
    with pytest.raises(ValueError, match="commitment"):
        audit([a], freeze=freeze([a, b]))
    with pytest.raises(ValueError, match="cutoff"):
        audit([a], as_of=CAP)
    with pytest.raises(ValueError, match="review interval"):
        audit([a], [label(a, 1, reviewed_at=CAP)])
    with pytest.raises(ValueError, match="review interval"):
        audit([a], [label(a, 1, reviewed_at=EXP)])
    with pytest.raises(ValueError, match="case cutoff"):
        case(3, evidence=(evidence(3, captured_at=LABEL_AT),))


def test_expired_rights_and_missing_labels_are_explicit():
    a, b = case(1, evidence=(evidence(1, retention_until="2026-12-01T00:00:00Z"),)), case(2)
    r = audit([a, b], [label(a, 1), label(a, 2), label(b, 1)])
    assert r["excluded_case_counts"] == {"attested_rights_expired": 1, "missing_two_labels": 1}


def test_wrong_label_scope_and_development_label_rejected():
    a, b = case(1), case(2, partition="development")
    with pytest.raises(ValueError, match="vocabulary"):
        audit([a], [label(a, 1, "duplicate")])
    with pytest.raises(ValueError, match="outside frozen case"):
        audit([a, b], [label(a, 1, evidence_ids=(b.evidence[0].evidence_id,))])
    with pytest.raises(ValueError, match="heldout"):
        audit([a, b], [label(b, 1)])


def test_heldout_can_never_be_self_certified_even_at_full_structural_quota():
    # Generated metadata exists solely in this unit test, never a gold dataset.
    rows = [case("dev", partition="development", origin="synthetic", evidence=())]
    labels = []
    for task, quota in bench.QUOTAS.items():
        for i in range(quota):
            lang = (("de", "en"), ("en", "sl"), ("de", "sl"))[i % 3]
            c = case((task, i), task, languages=lang if task == "multilingual_events" else ("en",),
                     difficulty_tags=("ambiguity",) if i % 5 == 0 else ())
            rows.append(c)
            value = bench.LABELS[task][i % len(bench.LABELS[task])]
            labels.extend((label(c, 1, value), label(c, 2, value)))
    r = audit(rows, labels)
    assert r["structural_candidate_count"] == 500
    assert r["status"] == "external_verification_required"
    assert r["unmet_structural_requirements"] == []
    assert r["independent_verified_count"] == 0 and not r["independent_acceptance_met"]
    assert not r["release_approved"] and not r["heldout_custody_verified"]


def test_private_urls_and_tampered_ids_rejected():
    with pytest.raises(ValueError):
        evidence(1, source_url="https://127.0.0.1/private")
    a = case(1)
    with pytest.raises(ValueError):
        bench.benchmark_manifest_sha256([a.model_copy(update={"input_sha256": d("tampered")})])
    with pytest.raises(ValueError, match="Duplicate benchmark"):
        bench.benchmark_manifest_sha256([a, a])


@pytest.mark.parametrize("task", ["duplicates", "multilingual_events"])
def test_real_pair_tasks_require_distinct_items_and_both_label_refs(task):
    with pytest.raises(ValueError, match="two distinct source items"):
        case(1, task, evidence=(evidence(1),))
    with pytest.raises(ValueError, match="two distinct source items"):
        case(1, task, evidence=(evidence(1), evidence(2, source_item_id=evidence(1).source_item_id)))
    a = case(1, task)
    with pytest.raises(ValueError, match="both distinct source items"):
        audit([a], [label(a, 1, evidence_ids=(a.evidence[0].evidence_id,))])


def test_independence_receipt_cannot_be_shared_across_reviewer_ids():
    a = case(1)
    first = label(a, 1)
    second = label(a, 2, independence_attestation_sha256=first.independence_attestation_sha256)
    with pytest.raises(ValueError, match="attestation receipt identity conflict"):
        audit([a], [first, second])
