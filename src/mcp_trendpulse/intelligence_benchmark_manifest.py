"""V8.01: structural admission audit for a privately held benchmark.

No benchmark content acquisition, label generation, scoring, signature
verification, publication, network, persistence or release approval.
Independent review and custody remain external human responsibilities.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from mcp_trendpulse.claim_intelligence_graph import _typed
from mcp_trendpulse.claim_intelligence_investigate import _public_projection
from mcp_trendpulse.intelligence_trend_explain import _bounded
from mcp_trendpulse.news_intelligence_schema import Digest, FrozenModel, _digest, _url, _utc

METHOD = "benchmark_manifest_admission_v1"
MAX_CASES = 2000
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_GROUP_CASES = 5
Task = Literal["news_retrieval", "duplicates", "multilingual_events", "claim_direction",
               "temporal_trends", "source_outages"]
Commit = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
Language = Annotated[str, Field(pattern=r"^[a-z]{2,3}$")]
QUOTAS = {
    "news_retrieval": 90, "duplicates": 90, "multilingual_events": 90,
    "claim_direction": 90, "temporal_trends": 80, "source_outages": 60,
}
LABELS = {
    "news_retrieval": ("relevant", "irrelevant", "insufficient"),
    "duplicates": ("duplicate", "distinct", "insufficient"),
    "multilingual_events": ("same_event", "different_event", "insufficient"),
    "claim_direction": ("supports", "contradicts", "both", "insufficient"),
    "temporal_trends": ("up", "down", "stable", "conflicting", "insufficient"),
    "source_outages": ("observed", "partial", "no_data", "rate_limited", "unavailable", "invalid"),
}
MIN_PER_LABEL = 5
MIN_LANGUAGE_PAIRS = 3
MIN_LANGUAGES = 3
PROTOCOL = {
    "schema_version": 1, "quota": QUOTAS, "label_vocabulary": LABELS,
    "minimum_total": sum(QUOTAS.values()), "minimum_per_label_per_task": MIN_PER_LABEL,
    "minimum_difficult_per_task": {k: (v+4)//5 for k, v in QUOTAS.items()},
    "maximum_heldout_cases_per_leakage_group": MAX_GROUP_CASES,
    "minimum_multilingual_language_pairs": MIN_LANGUAGE_PAIRS,
    "minimum_multilingual_languages": MIN_LANGUAGES,
    "labels_per_case": 2, "adjudication": "distinct_third_reviewer_on_disagreement",
    "pair_tasks_minimum_distinct_source_items": 2,
    "grouped_bootstrap": {"resamples": 2000, "seed": 20261201, "percentiles": [2.5, 97.5],
                          "minimum_groups": 20, "minimum_defined_replicate_fraction": 0.95},
    "metrics": ["per_task_confusion_matrix", "per_task_macro_f1", "per_class_precision_recall_support",
                "exact_accuracy", "abstention_and_missing_output_rates", "coverage_and_selective_accuracy",
                "grouped_uncertainty_intervals", "difficult_case_strata", "critical_safety_error_counts"],
    "comparison_unit": "frozen_case; group_resampling_for_uncertainty",
    "forecast_performance": "separate_v7_rolling_origin_protocol",
}
PROTOCOL_ID = _digest(PROTOCOL)


def _identity(model, field):
    expected = _digest(model.model_dump(mode="json", exclude={field}))
    if getattr(model, field) not in (None, expected):
        raise ValueError("Benchmark record identity mismatch")
    object.__setattr__(model, field, expected)


class EvidenceReceipt(FrozenModel):
    """Reference to original captured evidence in private custody; no body."""

    evidence_id: Digest | None = None
    source_url: str = Field(max_length=2048)
    source_item_id: Digest
    capture_sha256: Digest
    captured_at: str
    rights_reference_url: str = Field(max_length=2048)
    permission_receipt_sha256: Digest
    permission_scope: Literal["private_benchmark_review"]
    retention_until: str

    @field_validator("source_url", "rights_reference_url")
    @classmethod
    def _public_url(cls, value):
        _url(value)
        _public_projection(value)
        return value

    @field_validator("captured_at", "retention_until")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if _stamp(self.retention_until) <= _stamp(self.captured_at):
            raise ValueError("Evidence retention must extend beyond capture")
        _identity(self, "evidence_id")
        return self


def _stamp(value):
    # Reuse the canonical fixed-width UTC format for chronological comparisons.
    from mcp_trendpulse.intelligence_trend_history import _stamp as stamp

    return stamp(value)


class BenchmarkCase(FrozenModel):
    case_id: Digest | None = None
    task: Task
    partition: Literal["development", "heldout"]
    input_sha256: Digest
    leakage_group_id: Digest
    origin: Literal["real_source_capture", "synthetic", "assistant_selected", "previously_exposed"]
    previously_exposed: bool
    evidence_as_of: str
    languages: tuple[Language, ...] = Field(min_length=1, max_length=4)
    difficulty_tags: tuple[Literal["ambiguity", "conflicting_sources", "sparse_coverage", "near_duplicate",
                                   "translation", "revision", "scope_mismatch", "provider_failure",
                                   "time_boundary"], ...] = Field(default=(), max_length=9)
    evidence: tuple[EvidenceReceipt, ...] = Field(default=(), max_length=8)

    @field_validator("evidence_as_of")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        for field in ("languages", "difficulty_tags"):
            items = getattr(self, field)
            if tuple(sorted(set(items))) != items:
                raise ValueError("Benchmark language and difficulty tags must be unique and sorted")
        if self.task == "multilingual_events" and len(self.languages) != 2:
            raise ValueError("Multilingual event case requires two distinct language codes")
        if self.origin == "real_source_capture" and not self.evidence:
            raise ValueError("Real case requires captured source evidence")
        if (self.origin == "real_source_capture" and self.task in ("duplicates", "multilingual_events")
                and len({r.source_item_id for r in self.evidence}) < 2):
            raise ValueError("Real pair task requires two distinct source items")
        if len({r.evidence_id for r in self.evidence}) != len(self.evidence):
            raise ValueError("Duplicate benchmark evidence receipt")
        if any(_stamp(r.captured_at) > _stamp(self.evidence_as_of) for r in self.evidence):
            raise ValueError("Evidence captured after case cutoff")
        object.__setattr__(self, "evidence", tuple(sorted(self.evidence, key=lambda r: r.evidence_id)))
        _identity(self, "case_id")
        return self


class ManifestFreeze(FrozenModel):
    protocol_id: Digest
    preregistration_commit: Commit
    preregistered_at: str
    frozen_at: str
    case_manifest_sha256: Digest
    development_inventory_sha256: Digest
    custodian_id: Digest
    custody_receipt_sha256: Digest
    heldout_private_attested: Literal[True]
    development_inventory_complete_attested: Literal[True]

    @field_validator("preregistered_at", "frozen_at")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if self.protocol_id != PROTOCOL_ID or _stamp(self.preregistered_at) >= _stamp(self.frozen_at):
            raise ValueError("Manifest must follow the frozen benchmark protocol")
        return self


class IndependentLabel(FrozenModel):
    case_id: Digest
    reviewer_id: Digest
    label: str = Field(min_length=1, max_length=32)
    reviewed_at: str
    evidence_ids: tuple[Digest, ...] = Field(min_length=1, max_length=8)
    signed_receipt_sha256: Digest
    independence_attestation_sha256: Digest
    human_reviewer_attested: Literal[True]
    independent_of_implementation_attested: Literal[True]
    blinded_to_candidate_outputs_attested: Literal[True]

    @field_validator("reviewed_at")
    @classmethod
    def _time(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def _check(self):
        if tuple(sorted(set(self.evidence_ids))) != self.evidence_ids:
            raise ValueError("Label evidence references must be unique and sorted")
        if self.signed_receipt_sha256 == self.independence_attestation_sha256:
            raise ValueError("Label and independence receipts must be distinct")
        return self


class Adjudication(IndependentLabel):
    """Third reviewer resolves a disagreement; source labels are never overwritten."""

    original_label_receipts: tuple[Digest, Digest]

    @model_validator(mode="after")
    def _distinct(self):
        if tuple(sorted(set(self.original_label_receipts))) != self.original_label_receipts:
            raise ValueError("Adjudication needs both distinct original label receipts")
        return self


def _cases(items):
    rows = _typed(items, BenchmarkCase, MAX_CASES)
    if len({r.case_id for r in rows}) != len(rows):
        raise ValueError("Duplicate benchmark case ID")
    return tuple(sorted(rows, key=lambda r: r.case_id))


def _manifest(rows):
    return _digest([r.model_dump(mode="json") for r in rows])


def benchmark_manifest_sha256(cases):
    """Canonical commitment to case metadata, before labeling or evaluation."""
    rows = _cases(cases)
    values = [r.model_dump(mode="json") for r in rows]
    _bounded(values, MAX_INPUT_BYTES)
    _public_projection(values)
    return _manifest(rows)


def _check_label(label, cases, frozen, cutoff):
    case = cases.get(label.case_id)
    if case is None or case.partition != "heldout":
        raise ValueError("Label must reference a frozen heldout case")
    if label.label not in LABELS[case.task]:
        raise ValueError("Label is outside the preregistered task vocabulary")
    if not frozen <= _stamp(label.reviewed_at) <= cutoff:
        raise ValueError("Label time outside frozen manifest review interval")
    if not set(label.evidence_ids).issubset({r.evidence_id for r in case.evidence}):
        raise ValueError("Label references evidence outside frozen case")
    if (case.origin == "real_source_capture" and case.task in ("duplicates", "multilingual_events")
            and len({r.source_item_id for r in case.evidence if r.evidence_id in label.evidence_ids}) < 2):
        raise ValueError("Pair label must reference both distinct source items")
    if any(_stamp(r.retention_until) <= _stamp(label.reviewed_at) for r in case.evidence
           if r.evidence_id in label.evidence_ids):
        raise ValueError("Label references evidence outside attested retention")
    return case


def _leakage(rows):
    """Conservative exact-key audit; no inferred semantic deduplication."""
    keys = defaultdict(list)
    for row in rows:
        keys[("input", row.input_sha256)].append(row)
        keys[("group", row.leakage_group_id)].append(row)
        for receipt in row.evidence:
            keys[("source_item", receipt.source_item_id)].append(row)
            keys[("capture", receipt.capture_sha256)].append(row)
    overlaps, inconsistent, repeated = [], [], []
    for (kind, ident), members in sorted(keys.items()):
        member_ids = sorted({r.case_id for r in members})
        partitions = {r.partition for r in members}
        groups = {r.leakage_group_id for r in members}
        if len(partitions) > 1:
            overlaps.append((kind, ident, member_ids))
        if kind in ("source_item", "capture") and len(groups) > 1:
            inconsistent.append((kind, ident, member_ids))
        if kind == "input" and len(member_ids) > 1:
            repeated.append((kind, ident, member_ids))
    return overlaps, inconsistent, repeated


def audit_benchmark_manifest(*, cases, freeze, labels=(), adjudications=(), as_of):
    """Audit structural eligibility only, never certify independent evidence.

    Inputs are private, caller-attested commitments. External custody, signed
    original receipts, rights, role independence, semantic leakage and labels
    require a separate authorized review outside the implementation agent.
    """
    rows = _cases(cases)
    if not isinstance(freeze, ManifestFreeze):
        raise ValueError("Expected typed private manifest freeze")
    freeze = ManifestFreeze.model_validate_json(freeze.model_dump_json())
    # Reject subclass mixing before generic typed revalidation.
    if not isinstance(labels, (list, tuple)) or any(type(x) is not IndependentLabel for x in labels):
        raise ValueError("Expected separate original independent label receipts")
    clean = _typed(labels, IndependentLabel, MAX_CASES*2)
    resolutions = _typed(adjudications, Adjudication, MAX_CASES)
    serialized = {"cases": [x.model_dump(mode="json") for x in rows],
                  "freeze": freeze.model_dump(mode="json"), "labels": [x.model_dump(mode="json") for x in clean],
                  "adjudications": [x.model_dump(mode="json") for x in resolutions]}
    _bounded(serialized, MAX_INPUT_BYTES)
    _public_projection(serialized)
    cutoff, frozen = _stamp(as_of), _stamp(freeze.frozen_at)
    if frozen > cutoff or freeze.case_manifest_sha256 != _manifest(rows):
        raise ValueError("Frozen manifest commitment or audit cutoff mismatch")
    if any(_stamp(x.evidence_as_of) > frozen for x in rows):
        raise ValueError("Case evidence cutoff after manifest freeze")
    case_map = {r.case_id: r for r in rows}
    by_case, decisions = defaultdict(list), {}
    receipts = [x.signed_receipt_sha256 for x in (*clean, *resolutions)]
    if len(set(receipts)) != len(receipts):
        raise ValueError("Duplicate signed label or adjudication receipt")
    receipt_reviewers = defaultdict(set)
    for item in (*clean, *resolutions):
        receipt_reviewers[item.independence_attestation_sha256].add(item.reviewer_id)
    if any(len(ids) > 1 for ids in receipt_reviewers.values()) or set(receipts).intersection(receipt_reviewers):
        raise ValueError("Independence attestation receipt identity conflict")
    for item in clean:
        _check_label(item, case_map, frozen, cutoff)
        by_case[item.case_id].append(item)
    for cid, items in by_case.items():
        if len(items) > 2 or len({x.reviewer_id for x in items}) != len(items):
            raise ValueError("Each case requires at most two distinct original reviewers")
    for item in resolutions:
        _check_label(item, case_map, frozen, cutoff)
        originals = by_case[item.case_id]
        if (item.case_id in decisions or len(originals) != 2 or originals[0].label == originals[1].label
                or item.reviewer_id in {x.reviewer_id for x in originals}
                or set(item.original_label_receipts) != {x.signed_receipt_sha256 for x in originals}
                or _stamp(item.reviewed_at) < max(_stamp(x.reviewed_at) for x in originals)):
            raise ValueError("Invalid independent disagreement adjudication")
        decisions[item.case_id] = item

    overlaps, inconsistent, repeated = _leakage(rows)
    contaminated = {cid for issue in (*overlaps, *inconsistent, *repeated) for cid in issue[2]}
    group_sizes = Counter(r.leakage_group_id for r in rows if r.partition == "heldout")
    counts = {task: Counter() for task in QUOTAS}
    label_counts = {task: Counter() for task in QUOTAS}
    language_pairs, exclusions = set(), Counter()
    candidate_ids = []
    disagreements = 0
    for case in rows:
        c = counts[case.task]
        c[case.partition] += 1
        if case.partition != "heldout":
            continue
        items = by_case[case.case_id]
        if len(items) == 2 and items[0].label != items[1].label:
            disagreements += 1
            c["label_disagreements"] += 1
        reason = None
        if case.origin != "real_source_capture" or case.previously_exposed:
            reason = "not_unexposed_real_source_case"
        elif case.case_id in contaminated:
            reason = "exact_leakage_or_duplicate"
        elif group_sizes[case.leakage_group_id] > MAX_GROUP_CASES:
            reason = "group_capacity_exceeded"
        elif any(_stamp(r.retention_until) <= cutoff for r in case.evidence):
            reason = "attested_rights_expired"
        elif len(items) != 2:
            reason = "missing_two_labels"
        elif items[0].label != items[1].label and case.case_id not in decisions:
            reason = "unresolved_disagreement"
        if reason is not None:
            exclusions[reason] += 1
            continue
        final = decisions[case.case_id].label if case.case_id in decisions else items[0].label
        candidate_ids.append(case.case_id)
        c["structural_candidates"] += 1
        c["difficult_candidates"] += bool(case.difficulty_tags)
        c["adjudicated_candidates"] += case.case_id in decisions
        label_counts[case.task][final] += 1
        if case.task == "multilingual_events":
            language_pairs.add(case.languages)

    task_rows = {}
    unmet = []
    for task, quota in QUOTAS.items():
        c = counts[task]
        distribution = {label: label_counts[task][label] for label in LABELS[task]}
        task_rows[task] = {
            "required_cases": quota, "development_cases": c["development"], "heldout_cases": c["heldout"],
            "structural_candidate_count": c["structural_candidates"],
            "required_difficult_cases": PROTOCOL["minimum_difficult_per_task"][task],
            "difficult_candidate_count": c["difficult_candidates"],
            "label_disagreements": c["label_disagreements"],
            "adjudicated_candidate_count": c["adjudicated_candidates"],
            "candidate_label_counts": distribution,
        }
        if c["structural_candidates"] < quota:
            unmet.append(task + ":case_quota")
        if c["difficult_candidates"] < PROTOCOL["minimum_difficult_per_task"][task]:
            unmet.append(task + ":difficult_quota")
        if any(n < MIN_PER_LABEL for n in distribution.values()):
            unmet.append(task + ":label_coverage")
    languages = sorted({lang for pair in language_pairs for lang in pair})
    if len(language_pairs) < MIN_LANGUAGE_PAIRS or len(languages) < MIN_LANGUAGES:
        unmet.append("multilingual_events:language_coverage")
    if not any(r.partition == "development" for r in rows):
        unmet.append("development_inventory_missing")
    if overlaps or inconsistent or repeated:
        unmet.append("exact_leakage_or_duplicate_detected")

    result = {
        "schema_version": 1, "method": METHOD, "protocol_id": PROTOCOL_ID,
        "as_of": cutoff, "manifest_sha256": freeze.case_manifest_sha256,
        "freeze_sha256": _digest(freeze.model_dump(mode="json")),
        "label_manifest_sha256": _digest(sorted((x.model_dump(mode="json") for x in clean),
                                                     key=lambda x: (x["case_id"], x["reviewer_id"]))),
        "adjudication_manifest_sha256": _digest(sorted((x.model_dump(mode="json") for x in resolutions),
                                                      key=lambda x: x["case_id"])),
        "case_count": len(rows), "development_count": sum(r.partition == "development" for r in rows),
        "heldout_count": sum(r.partition == "heldout" for r in rows),
        "structural_candidate_count": len(candidate_ids),
        "structural_candidate_set_sha256": _digest(sorted(candidate_ids)),
        "independent_verified_count": 0,
        "independent_acceptance_met": False, "release_approved": False,
        "status": "external_verification_required" if not unmet else "structural_requirements_unmet",
        "task_coverage": task_rows, "excluded_case_counts": dict(sorted(exclusions.items())),
        "original_label_count": len(clean), "disagreement_count": disagreements,
        "adjudication_count": len(resolutions), "multilingual_language_pair_count": len(language_pairs),
        "multilingual_languages": languages, "unmet_structural_requirements": unmet,
        "leakage_audit": {
            "cross_partition_exact_key_count": len(overlaps),
            "inconsistent_evidence_group_key_count": len(inconsistent),
            "repeated_input_key_count": len(repeated),
            "affected_case_count": len(contaminated),
            "over_capacity_group_count": sum(n > MAX_GROUP_CASES for n in group_sizes.values()),
            "semantic_leakage_verified_absent": False, "development_inventory_verified_complete": False,
        },
        "signed_receipts_verified": False, "reviewer_independence_verified": False,
        "rights_verified": False, "source_authentication_verified": False,
        "heldout_custody_verified": False, "metrics_run": False, "network_performed": False,
        "paid_services_used": False, "history_written": False,
        "limitations": [
            "Structural candidates are caller-attested metadata, not independently verified examples.",
            "Exact fingerprint/group collision checks cannot detect semantic paraphrases, omitted development exposures or false receipts.",
            "Private custodian must verify original sources, source-specific permission, complete development inventory, reviewer identities, independence, signatures and blind custody.",
            "Original labels and disagreements remain in the private manifest; no case content, source links, reviewer IDs or gold label rows are exported by this audit.",
            "A structurally complete manifest is only eligible for external verification; no score, empirical acceptance or release decision is produced.",
        ],
    }
    result["audit_id"] = _digest(result)
    return result
