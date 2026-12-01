"""V6.03: separate evidence dimensions and ordered validation work.

Retain exact M00 record references and existing public-snapshot projections.
A lexical cohort is not an entity match. Priorities order research actions,
not candidate businesses, popularity, revenue, or predicted success.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from urllib.parse import unquote

from mcp_trendpulse.intelligence_lifecycle import _series_key
from mcp_trendpulse.intelligence_observations import observe_source_snapshots
from mcp_trendpulse.intelligence_research import MAX_INPUT_BYTES, MAX_INPUT_SIGNALS, _SECRET, _checked_signal
from mcp_trendpulse.intelligence_signal import validate_public_source_url
from mcp_trendpulse.news_intelligence_schema import _digest, _text, _utc

MAX_CONTEXT_SNAPSHOTS = 12
MAX_CONTEXT_BYTES = 220_000
METHOD = "separate_evidence_dimensions_v1"

METRIC_DIMENSIONS = {
    "google_trends_normalized_interest": "search_interest",
    "google_trending_traffic_bucket": "search_interest",
    "google_bigquery_rank": "search_interest",
    "bing_keyword_impressions": "search_interest",
    "wikimedia_pageviews": "public_attention",
    "news_mention_count": "media_attention",
    "npm_package_downloads": "adoption_proxies",
    "pypi_package_downloads": "adoption_proxies",
    "hacker_news_story_mentions": "developer_discussion",
    "github_issue_mentions": "developer_problem_proxies",
    "stackexchange_question_mentions": "developer_problem_proxies",
    "generated_keyword_candidate": "unmeasured_hypotheses",
}
CONTEXT_DIMENSIONS = {
    "openalex": "research_activity", "cordis": "research_activity",
    "usaspending": "purchasing_spending", "ted": "purchasing_spending",
    "github_issues": "developer_problem_proxies",
}
DIMENSIONS = (
    "search_interest", "public_attention", "media_attention", "adoption_proxies",
    "developer_discussion", "developer_problem_proxies", "purchasing_spending",
    "research_activity", "unmeasured_hypotheses",
)
NOTES = {
    "search_interest": "Original provider-specific indices, ranks, buckets or impressions; not one search-volume measure.",
    "public_attention": "Pageviews are requests, not independent people or purchases.",
    "media_attention": "Mention counts are not independently confirmed events.",
    "adoption_proxies": "Package downloads include repeated or automated requests; active users and customers are unknown.",
    "developer_discussion": "Story mentions do not establish operational pain.",
    "developer_problem_proxies": "Issue and question records require quality and workflow review; not verified buyers or costs.",
    "purchasing_spending": "Notices and reported award amounts are not verified payments, software budgets or customer revenue.",
    "research_activity": "Publications and project records are research context, not deployment or purchasing.",
    "unmeasured_hypotheses": "Generated candidates are not observations.",
}


def _bounded_json(value, limit):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("Invalid public evidence input") from None
    if len(raw.encode("utf-8")) > limit:
        raise ValueError("Evidence input byte budget exceeded")
    return raw


def _screen(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if _SECRET.search(raw) or _SECRET.search(unquote(raw)):
        raise ValueError("Recognizable sensitive material in evidence dimensions")


def _dimension(name, *, signals=(), contexts=(), receipts=()):
    signals = list(signals)
    contexts = list(contexts)
    receipts = list(receipts)
    counts = Counter(s.coverage_status for _, s in signals)
    measured = counts["observed"] + counts["partial"]
    if measured:
        status = "source_measurements_supplied"
    elif contexts:
        status = "unverified_context_candidates"
    elif counts["not_measured"]:
        status = "hypotheses_only"
    elif counts or receipts:
        status = "no_usable_measurement_supplied"
    else:
        status = "not_supplied"
    return {
        "dimension": name, "status": status,
        "signal_ids": sorted(i for i, _ in signals),
        "metric_types": sorted({s.metric_type for _, s in signals}),
        "metric_units": sorted({s.metric_unit for _, s in signals}),
        "source_ids": sorted({s.source_id for _, s in signals} | {r["source"] for r in receipts}),
        "series_ids": sorted({_digest(_series_key(s)) for _, s in signals}),
        "coverage_record_counts": dict(sorted(counts.items())),
        "measured_zero_signal_ids": sorted(i for i, s in signals if s.value == 0),
        "context_record_ids": sorted(x["context_record_id"] for x in contexts),
        "context_receipt_ids": sorted(x["context_receipt_id"] for x in receipts),
        "caveat": NOTES[name],
    }


def _quality(records):
    # Use the same exact scope key as M13 and keep normalized batches separate.
    periods = defaultdict(list)
    for i, s in records:
        cohort = s.observed_at.isoformat() if s.metric_unit == "relative_index_0_100" else None
        periods[(_series_key(s), cohort, s.period.start_date, s.period.end_date)].append((i, s))
    conflicting = set()
    for group in periods.values():
        values = {(s.value, s.value_label) for _, s in group if s.coverage_status in ("observed", "partial")}
        if len(values) > 1:
            conflicting.update(i for i, _ in group)
    partial = sorted(i for i, s in records if s.coverage_status == "partial")
    missing = sorted(i for i, s in records if s.coverage_status in ("unavailable", "no_data"))
    open_period = sorted(i for i, s in records if s.period.granularity != "point_in_time"
                         and s.period.end_date == s.observed_at.date())
    unsafe = sorted(i for i, s in records if s.metric_unit in (
        "rank", "impressions", "pageviews", "stories", "issues", "downloads", "questions", "mentions"
    ) and s.value is not None and s.value > 2**53 - 1)
    return {
        "distinct_record_count": len(records),
        "repeated_scope_period_records": len(records) - len(periods),
        "conflicting_revision_signal_ids": sorted(conflicting),
        "partial_signal_ids": partial, "missing_signal_ids": missing,
        "potentially_open_period_signal_ids": open_period, "unsafe_precision_signal_ids": unsafe,
        "operator_or_derived_signal_ids": sorted(
            i for i, s in records if s.provenance.method in ("operator_supplied", "derived")
        ),
        "original_source_authentication": "not_performed",
        "source_independence": "unknown", "population_coverage_verified": False,
        "repeated_records_are_independent": False,
    }


def _contexts(entries, cutoff):
    """Reuse the existing bounded observation projection, never raw bodies.

    Context stays caller-selected and geographically unscoped. An observed
    collector capture must predate the cutoff; failure receipts may have no
    capture timestamp, which does not establish historical availability.
    """
    if not isinstance(entries, (tuple, list)) or len(entries) > MAX_CONTEXT_SNAPSHOTS:
        raise ValueError("Context snapshot budget exceeded")
    _bounded_json(entries, MAX_CONTEXT_BYTES)
    seen = set()
    groups = defaultdict(list)
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"topic", "snapshot"}:
            raise ValueError("Expected explicit topic and collector snapshot")
        topic = _text(entry["topic"], 100)
        _screen(topic)
        snap = entry["snapshot"]
        if not isinstance(snap, dict) or snap.get("source") not in CONTEXT_DIMENSIONS:
            raise ValueError("Unsupported context snapshot source")
        src = snap["source"]
        if (topic, src) in seen:
            raise ValueError("Only one context capture per exact topic and source")
        seen.add((topic, src))
        capture = None
        if snap.get("retrieved_at") is not None:
            capture = _utc(snap["retrieved_at"])
            if datetime.fromisoformat(capture) > cutoff:
                raise ValueError("Context capture after cutoff")
        url = snap.get("source_url")
        if snap.get("status") == "observed" and (capture is None or url is None):
            raise ValueError("Observed context requires original capture time and source URL")
        if url is not None:
            validate_public_source_url(url)
            if len(url) > 600:
                raise ValueError("Context source URL exceeds bound")
            _screen(url)
        # Reuse MJAU projection on a single receipt to avoid its multi-source
        # 40-record preview truncating the maximum 20-record sample. Do not
        # pass cached raw data or source-specific body/author fields.
        stripped = {k: snap[k] for k in (
            "source", "status", "observations", "cache_hit", "http_status", "reason",
        ) if k in snap}
        projection = observe_source_snapshots(
            topic, [stripped],
            as_of=(datetime.fromisoformat(capture) if capture else cutoff).date().isoformat(),
        )
        records = []
        for record in projection["sample_records"]:
            row = {
                "record": record, "source": src, "captured_at": capture,
                "topic_match": "not_assessed", "country": None, "language": None,
                "payment_verified": False,
            }
            row["context_record_id"] = _digest([topic, url, row])
            records.append(row)
        receipt = {
            "topic": topic, "source": src, "dimension": CONTEXT_DIMENSIONS[src],
            "source_url": url, "captured_at": capture,
            "capture_time_known": capture is not None, "coverage": projection["source_coverage"][0],
            "discarded_records": projection["discarded_records"],
            "records": sorted(records, key=lambda x: x["context_record_id"]),
            "scope": "caller_selected_topic_unscoped",
            "source_authentication": "not_performed", "semantic_match": "not_assessed",
        }
        receipt["context_receipt_id"] = _digest(receipt)
        _screen(receipt)
        groups[topic].append(receipt)
    return groups


def _priorities(group, goal):
    result = []
    dims = {d["dimension"]: d for d in group["dimensions"]}
    quality = group["evidence_quality"]

    def add(tier, action, reason, refs=()):
        result.append({
            "priority_tier": tier, "scope_id": group["scope_id"], "action": action,
            "reason": reason, "evidence_ids": sorted(set(refs)),
        })

    if quality.get("conflicting_revision_signal_ids"):
        add(1, "resolve_conflicting_source_revisions",
            "Same source/cohort/period has conflicting measured values; do not select a convenient revision.",
            quality["conflicting_revision_signal_ids"])
    incomplete = (quality.get("partial_signal_ids", []) + quality.get("missing_signal_ids", [])
                  + quality.get("potentially_open_period_signal_ids", []) + quality.get("unsafe_precision_signal_ids", []))
    context_failures = quality.get("context_receipts_requiring_review", [])
    if incomplete or context_failures:
        add(2, "inspect_coverage_and_source_receipts",
            "Partial, missing, potentially open, unsafe-precision or failed source observations require coverage review.",
            incomplete + context_failures)
    if quality.get("operator_or_derived_signal_ids"):
        add(3, "check_operator_claims_and_hypotheses",
            "Operator-supplied and derived records do not establish independently observed evidence.",
            quality["operator_or_derived_signal_ids"])
    context_ids = [i for d in dims.values() for i in d["context_record_ids"]]
    if context_ids:
        add(3, "verify_original_context_and_topic_scope",
            "Saved context samples are not authenticated or semantically matched to the topic/market.", context_ids)
    measured = [d for d in dims.values() if d["status"] == "source_measurements_supplied"]
    if measured:
        add(3, "establish_entity_and_comparable_source_scope",
            "Equal lexical labels or different source families do not prove entity equivalence, full coverage or independence.",
            [i for d in measured for i in d["signal_ids"]])
    if goal == "commercial_validation":
        add(4, "verify_actual_payment_and_named_budget_owner",
            "Actual purchasing/payment evidence is not established by this workflow.",
            dims["purchasing_spending"]["context_record_ids"])
        if dims["adoption_proxies"]["status"] != "source_measurements_supplied":
            add(5, "collect_adoption_evidence", "No measured adoption proxy supplied for this scope.")
        if dims["developer_problem_proxies"]["status"] != "source_measurements_supplied":
            add(5, "review_reported_workflow_problems", "No measured problem proxy supplied for this scope.",
                dims["developer_problem_proxies"]["context_record_ids"])
    if dims["research_activity"]["context_record_ids"]:
        add(4, "check_research_dates_and_sampling",
            "Publication/project samples lack complete comparable activity denominators.",
            dims["research_activity"]["context_record_ids"])
    if goal == "trend_validation":
        add(5, "seek_distinct_scoped_observations",
            "Check missing evidence dimensions and comparable periods separately; do not convert unlike units into a score.")
    return result


def analyze_evidence_dimensions(payload, *, as_of, context_snapshots=(), research_goal="trend_validation"):
    """Build deterministic evidence groups and a policy-ordered validation queue."""
    if research_goal not in ("trend_validation", "commercial_validation"):
        raise ValueError("Unknown research goal")
    cutoff = datetime.fromisoformat(_utc(as_of))
    if not isinstance(payload, list) or len(payload) > MAX_INPUT_SIGNALS:
        raise ValueError("Expected bounded M00 source observations")
    _bounded_json(payload, MAX_INPUT_BYTES)
    _screen(payload)
    records = {}
    groups = defaultdict(list)
    for raw in payload:
        s = _checked_signal(raw)
        if s.observed_at > cutoff or s.period.end_date > s.observed_at.date():
            raise ValueError("Signal outside observation cutoff")
        ident = _digest(s.model_dump(mode="json"))
        records[ident] = s
    for i, s in sorted(records.items()):
        groups[(s.normalized_term, s.country or "", s.language or "")].append((i, s))

    outputs = []
    for key, items in sorted(groups.items()):
        dimensions = [
            _dimension(name, signals=[(i, s) for i, s in items if METRIC_DIMENSIONS[s.metric_type] == name])
            for name in DIMENSIONS
        ]
        outputs.append({
            "scope_id": _digest(["exact_lexical_scope", key]),
            "scope_type": "exact_lexical_scope_not_entity_match", "topic": key[0],
            "country": key[1] or None, "language": key[2] or None,
            "dimensions": dimensions, "evidence_quality": _quality(items),
            "verified_purchasing_spending": "not_established",
        })
    # Never attach a context search page to a geography-specific M00 series
    # or claim an entity match merely because its label is equal.
    for topic, receipts in sorted(_contexts(context_snapshots, cutoff).items()):
        receipts.sort(key=lambda r: r["source"])
        outputs.append({
            "scope_id": _digest(["caller_selected_context", topic]),
            "scope_type": "caller_selected_context_unscoped", "topic": topic,
            "country": None, "language": None,
            "dimensions": [
                _dimension(name, contexts=[x for r in receipts if r["dimension"] == name for x in r["records"]],
                           receipts=[r for r in receipts if r["dimension"] == name])
                for name in DIMENSIONS
            ],
            "context_receipts": receipts,
            "evidence_quality": {
                "context_receipts_requiring_review": sorted(r["context_receipt_id"] for r in receipts
                    if r["coverage"]["status"] != "observed" or not r["capture_time_known"]
                    or r["discarded_records"] or not r["records"]),
                "original_source_authentication": "not_performed",
                "source_independence": "unknown", "population_coverage_verified": False,
            },
            "verified_purchasing_spending": "not_established",
        })
    queue = [a for group in outputs for a in _priorities(group, research_goal)]
    queue.sort(key=lambda a: (a["priority_tier"], a["scope_id"], a["action"]))
    result = {
        "schema_version": 1, "method": METHOD, "as_of": cutoff.isoformat(),
        "research_goal": research_goal, "input_signal_count": len(payload),
        "distinct_signal_count": len(records), "exact_signal_replays_collapsed": len(payload) - len(records),
        "input_context_snapshot_count": len(context_snapshots),
        "scopes": outputs, "validation_queue": queue,
        "ranking_policy": {
            "1": "Conflicting revisions", "2": "Measurement quality and coverage",
            "3": "Attribution, entity and topic scope", "4": "Goal-relevant primary evidence checks",
            "5": "Additional evidence collection",
            "tie_break": "Stable scope digest and action code; equal tier is equal priority.",
        },
        "cross_metric_aggregation_performed": False, "source_independence": "unknown",
        "market_demand_score": None, "success_probability": None,
        "payment_verification_performed": False,
        "network_performed": False, "paid_services_used": False,
        "limitations": [
            "Evidence dimensions are not independent-source counts or a composite score.",
            "Signal IDs reference exact canonical M00 input records; original units, values and dates remain in the caller's inputs or V6 investigation report.",
            "Missing dimensions do not mean zero activity or negative evidence; all source records are structurally checked, not authenticated.",
            "Context snapshots are bounded caller-selected samples, not verified scope matches, complete trend series or proof of payments.",
            "Research actions are policy-ordered, not empirical market rankings. No verified purchase, customer or forecast is inferred.",
        ],
    }
    _screen(result)
    result["report_id"] = _digest(result)
    return result
