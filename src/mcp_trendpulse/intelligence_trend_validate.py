"""V6.07: bounded offline trend validation over original source evidence.

Compose the existing investigation, lifecycle, evidence, local history and
explanation contracts. No new provider, credentials, network or tool surface.
"""
from __future__ import annotations

from collections import defaultdict

from mcp_trendpulse.intelligence_lifecycle import MAX_SERIES, analyze_lifecycle
from mcp_trendpulse.intelligence_research import synthesize_public_research
from mcp_trendpulse.intelligence_trend_dimensions import analyze_evidence_dimensions
from mcp_trendpulse.intelligence_trend_explain import (
    _bounded, _fingerprint, explain_trend_spikes,
)
from mcp_trendpulse.intelligence_trend_history import _prepare, _receipt, _stamp, export_trend_history
from mcp_trendpulse.intelligence_trend_investigate import _now, investigate_trend_signals
from mcp_trendpulse.news_intelligence_investigate import _md
from mcp_trendpulse.news_intelligence_schema import _digest

METHOD = "integrated_trend_validation_v1"
_MEASURED = {"observed", "observed_partial"}
_KNOWN_RECEIPT_STATUSES = _MEASURED | {"planned", "no_data"}


def _directions(comparison):
    """Report only opposing descriptive shifts on matching lexical/date labels.

    No pooling, entity resolution, equality of populations, or independence.
    Unknown country/language is not matching geography/language evidence.
    """
    groups = defaultdict(list)
    evaluated = 0
    for series in (comparison or {}).get("series", []):
        for view in series["cohort_views"]:
            analysis = view["analysis"]
            if analysis is None:
                continue
            evaluated += 1
            direction = analysis["comparison"]["persistent_direction_candidate"]
            if (direction not in ("up", "down") or not series["country"] or not series["language"]
                    or series["provenance_method"] in ("operator_supplied", "derived")):
                continue
            width = analysis["minimum_history_periods"]
            grid = tuple(tuple(p) for p in analysis["period_grid"][-width:])
            key = (series["normalized_term"], series["country"], series["language"], series["granularity"], grid)
            groups[key].append({
                "series_id": series["series_id"], "source_id": series["source_id"],
                "source_url": series["source_url"], "metric_type": series["metric_type"],
                "metric_unit": series["metric_unit"], "sampling_scope": series["sampling_scope"],
                "sampling_basis": series["sampling_basis"],
                "normalization_batch_proxy": view["normalization_batch_proxy"],
                "direction_candidate": direction, "signal_ids": view["signal_ids"],
            })
    disagreements = []
    for key, items in sorted(groups.items()):
        up = {r["source_id"] for r in items if r["direction_candidate"] == "up"}
        down = {r["source_id"] for r in items if r["direction_candidate"] == "down"}
        if not any(a != b for a in up for b in down):
            continue
        row = {
            "topic": key[0], "country": key[1], "language": key[2], "granularity": key[3],
            "matched_period_grid": [list(p) for p in key[4]], "series_directions": items,
            "interpretation": "Opposing descriptive source directions on matching lexical and period labels.",
            "entity_equivalence_verified": False, "source_independence_verified": False,
            "contradictory_facts_established": False, "numeric_cross_source_comparison": False,
        }
        row["disagreement_id"] = _digest(row)
        disagreements.append(row)
    return disagreements, evaluated


def _next_steps(dimensions, receipts, disagreements, explanations):
    queue = list(dimensions["validation_queue"])
    for r in receipts:
        status = r["status"]
        if status != "observed" or r["missing_dates"]:
            queue.append({
                "priority_tier": 5 if status == "planned" else 2,
                "scope_id": r["request_id"],
                "action": "review_planned_source" if status == "planned" else "inspect_source_coverage_or_failure",
                "reason": "Review the original source scope, status and gaps; no automatic retry or imputed zero.",
                "evidence_ids": [r["receipt_id"]],
            })
    for row in disagreements:
        queue.append({
            "priority_tier": 3, "scope_id": row["disagreement_id"],
            "action": "investigate_divergent_source_directions",
            "reason": "Check entity, timing, measurement scope and alternative explanations before any conclusion.",
            "evidence_ids": sorted({i for s in row["series_directions"] for i in s["signal_ids"]}),
        })
    if explanations["explanations"]:
        queue.append({
            "priority_tier": 3, "scope_id": explanations["report_id"],
            "action": "check_spike_alternatives_and_original_news",
            "reason": "Retrospective timing and lexical association do not establish causes.",
            "evidence_ids": [x["explanation_id"] for x in explanations["explanations"]],
        })
    if not queue:
        queue.append({
            "priority_tier": 5, "scope_id": dimensions["report_id"],
            "action": "supply_bounded_source_observations",
            "reason": "No comparable evidence is established by an empty input or missing source.",
            "evidence_ids": [],
        })
    return sorted(queue, key=lambda a: (a["priority_tier"], a["scope_id"], a["action"]))


def validate_trend(*, as_of, trend_report=None, history_path=None, history_source_id=None,
                   history_ingested_from=None, context_snapshots=(), news_report=None,
                   research_goal="trend_validation", window_days=7):
    """Validate a saved V6.01 report OR a read-only V6.04 local history snapshot.

    Original context snapshots must be resupplied when replaying a report that
    used them. For local history only trend observations/receipts are constrained
    by first local ingestion; separately supplied news/context are not.
    """
    cutoff = _stamp(as_of)
    if cutoff > _stamp(_now().isoformat()):
        raise ValueError("Validation cutoff is in the future")
    if (trend_report is None) == (history_path is None):
        raise ValueError("Select exactly one investigation report or local history")
    if history_path is None and (history_source_id is not None or history_ingested_from is not None):
        raise ValueError("History filters require a local history path")
    if research_goal not in ("trend_validation", "commercial_validation"):
        raise ValueError("Unknown research goal")
    snapshot = None
    if history_path is not None:
        snapshot = export_trend_history(path=history_path, as_of=cutoff, source_id=history_source_id,
                                        ingested_from=history_ingested_from)
        trend_report = investigate_trend_signals(
            imported_signals=[x["content"]["signal"] for x in snapshot["signals"]],
            as_of=cutoff, context_snapshots=context_snapshots, research_goal=research_goal,
        )

    # Revalidate typed evidence, original scopes, fingerprints, cutoff, source
    # receipts and references. Never trust a saved derived verdict by its hash.
    _bounded(trend_report)
    entries = _prepare(trend_report, cutoff)
    signals = {ident: content for kind, ident, _, content in entries if kind == "signal"}
    rows = [s["signal"] for s in signals.values()]
    finished = _stamp(trend_report["completed_at"])
    lifecycle = analyze_lifecycle(rows) if rows and trend_report["lifecycle_series_count"] <= MAX_SERIES else None
    research = synthesize_public_research(rows) if rows else None
    dimensions = analyze_evidence_dimensions(rows, as_of=finished, context_snapshots=context_snapshots,
                                             research_goal=research_goal)
    if (trend_report.get("lifecycle_report") != lifecycle
            or trend_report.get("research_report") != research
            or trend_report.get("evidence_dimensions") != dimensions):
        raise ValueError("Derived evidence differs from original observations or context inputs")
    explanations = explain_trend_spikes(trend_report, as_of=cutoff, news_report=news_report,
                                        window_days=window_days)
    # The explanation contract recomputes the original advanced comparison.
    comparison = trend_report["advanced_comparison"]
    if trend_report["lifecycle_series_count"] != explanations["series_count"]:
        raise ValueError("Investigation series count mismatch")
    receipts = [{"receipt_id": ident, **content} for kind, ident, _, content in entries if kind == "receipt"]
    for raw in trend_report["source_receipts"]:
        if raw["status"] == "planned":
            item = _receipt(raw, _stamp(trend_report["as_of"]), finished, signals)
            receipts.append({"receipt_id": _digest(item), **item})
    if snapshot is not None:
        receipts.extend({"receipt_id": x["record_id"], **x["content"]} for x in snapshot["source_receipts"])
    receipts.sort(key=lambda r: r["receipt_id"])
    disagreements, evaluated = _directions(comparison)
    conflicts = sorted({i for scope in dimensions["scopes"]
                        for i in scope["evidence_quality"].get("conflicting_revision_signal_ids", [])})
    unavailable = [r["receipt_id"] for r in receipts if r["status"] not in _KNOWN_RECEIPT_STATUSES]
    partial = [r["receipt_id"] for r in receipts if r["status"] == "observed_partial" or r["missing_dates"]]
    result = {
        "schema_version": 1, "method": METHOD, "as_of": cutoff,
        "analysis_cutoff": finished, "research_goal": research_goal,
        "investigation_report_id": trend_report["report_id"],
        "history_snapshot": snapshot,
        "status": ("conflicting_evidence_requires_review" if conflicts or disagreements else
                   "descriptive_evidence_available" if evaluated else "insufficient_comparable_evidence"),
        "signals": [{"signal_id": i, **s} for i, s in signals.items()],
        "source_receipts": receipts,
        "unavailable_source_receipt_ids": unavailable,
        "partial_source_receipt_ids": partial,
        "no_data_source_receipt_ids": [r["receipt_id"] for r in receipts if r["status"] == "no_data"],
        "planned_source_receipt_ids": [r["receipt_id"] for r in receipts if r["status"] == "planned"],
        "official_google_trends_alpha": {
            "status": "access_cost_and_rights_not_verified", "required": False,
            "requested": False, "measured_observations": 0,
        },
        "lifecycle": lifecycle, "advanced_comparison": comparison, "research_report": research,
        "evidence_dimensions": dimensions, "spike_explanations": explanations,
        "evaluated_cohort_views": evaluated,
        "conflicting_revision_signal_ids": conflicts,
        "divergent_source_directions": disagreements,
        "next_validation_steps": _next_steps(dimensions, receipts, disagreements, explanations),
        "network_performed": False, "history_written": False, "paid_services_used": False,
        "global_trend_verdict": None, "market_demand_score": None, "success_probability": None,
        "causal_verdict": None, "payment_verified": False, "missing_values_imputed": False,
        "limitations": [
            "All conclusions are descriptive within-source heuristics, not empirically calibrated trend validation.",
            "A caller-supplied report and its fingerprints do not authenticate the provider or historical availability.",
            "Local history restricts retained trend records by first local ingestion, not original provider availability.",
            "History retention, scope filters and omitted receipt links can remove evidence; separately supplied news/context lack local ingestion proof.",
            "For history replay, caller-import labels describe the replay; original origins, rights and receipts remain in the snapshot.",
            "Different sources can describe different populations and units even on equal lexical/date labels. Divergence is not factual contradiction.",
            "Coverage gaps, no data, planned and unavailable sources do not mean measured zero or weak demand.",
            "Only retained cohort previews are examined; missing, truncated, low-base and incomparable series are not evidence of no trend.",
            "The official alpha is not requested; project approval, cost and redistribution rights remain unverified.",
            "No new network, history writes, automatic source queries, retry, causal, purchasing or predictive claims.",
        ],
    }
    _bounded(result)
    result["report_id"] = _digest(result)
    return result


def format_trend_validation_markdown(report):
    """Escaped concise preview; original signals and receipts stay in JSON."""
    _fingerprint(report, METHOD, "report_id")
    lines = ["# Integrated trend validation", "", "Status: " + _md(report["status"]),
             "No global trend, purchasing or causal verdict.", "",
             "## Source-scoped lifecycle and directions", ""]
    for series in (report["advanced_comparison"] or {}).get("series", []):
        lines.append("- " + _md(series["normalized_term"]) + " — " + _md(series["source_id"])
                     + " / " + _md(series["metric_unit"]) + " — " + _md(series["status"]))
        for view in series["cohort_views"]:
            a = view["analysis"]
            detail = (a["comparison"]["persistent_direction_candidate"] or a["comparison"]["status"]
                      if a is not None else view["reason"])
            lines.append("  - " + _md(view["legacy_lifecycle"]) + ": " + _md(detail or "unknown"))
    lines.extend(["", "## Conflicts and coverage", "",
                  "Conflicting revision records: " + str(len(report["conflicting_revision_signal_ids"])),
                  "Divergent source-direction groups: " + str(len(report["divergent_source_directions"])),
                  "Official Google Trends alpha: not requested; access/cost/rights unverified."])
    for r in report["source_receipts"]:
        lines.append("- " + _md(r["source_id"]) + ": " + _md(r["status"]))
    lines.extend(["", "## Next validation steps", ""])
    lines.extend("- " + _md(a["action"]) + " — " + _md(a["reason"])
                 for a in report["next_validation_steps"])
    lines.extend(["", "## Limitations", ""])
    lines.extend("- " + _md(x) for x in report["limitations"])
    return "\n".join(lines) + "\n"
