"""V6.05: retrospective, evidence-linked spike explanation candidates.

No causal inference, event authentication, semantic entity resolution, live
collection, historical availability claims or new dependencies. Original
source periods and publication/seen/capture semantics remain distinct.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from urllib.parse import unquote

from mcp_trendpulse.intelligence_lifecycle import MAX_SERIES, _series_key
from mcp_trendpulse.intelligence_research import _SECRET, _checked_signal
from mcp_trendpulse.intelligence_trend_compare import analyze_advanced_trends
from mcp_trendpulse.intelligence_trend_history import _prepare, _stamp
from mcp_trendpulse.news_intelligence_events import _contains, cluster_news_events
from mcp_trendpulse.news_intelligence_investigate import _md
from mcp_trendpulse.news_intelligence_schema import NewsArticle, _digest, _utc

MAX_REPORT_BYTES = 4 * 1024 * 1024
MAX_EXPLANATIONS = 24
MAX_NEWS_LINKS = 12
_METHOD = "retrospective_spike_explanations_v1"
_SCOPES = {"query_scoped_sample", "recent_context", "imported_unscoped"}


def _bounded(value, limit=MAX_REPORT_BYTES):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Invalid explanation representation") from None
    if len(raw.encode("utf-8")) > limit:
        raise ValueError("Explanation byte budget exceeded")
    if _SECRET.search(raw) or _SECRET.search(unquote(raw)):
        raise ValueError("Recognizable sensitive material in explanation input")
    return raw


def _fingerprint(report, method, field):
    _bounded(report)
    if (not isinstance(report, dict) or report.get("method") != method
            or type(report.get("schema_version")) is not int or report["schema_version"] != 1
            or report.get(field) != _digest({k: v for k, v in report.items() if k != field})):
        raise ValueError("Invalid fingerprinted explanation input")


def _news(report, cutoff):
    if report is None:
        return [], None
    # V5 can supply its original V4 news receipt. Its claim-direction labels
    # are not evidence of causal relationships and are not consumed here.
    claim_id = None
    if isinstance(report, dict) and report.get("method") == "integrated_claim_investigation_v1":
        _fingerprint(report, "integrated_claim_investigation_v1", "report_id")
        if _stamp(report["as_of"]) > cutoff:
            raise ValueError("Claim investigation after explanation cutoff")
        claim_id, report = report["report_id"], report["news"]
    _fingerprint(report, "news_investigation_v1", "run_id")
    news_cutoff = _stamp(report["as_of"])
    if news_cutoff > cutoff:
        raise ValueError("News investigation after explanation cutoff")
    snapshot = report.get("all_sample_and_context")
    event_report = (snapshot or {}).get("event_report")
    records = (event_report or {}).get("observations", [])
    if not isinstance(records, list) or len(records) > 100:
        raise ValueError("News observation budget exceeded")
    try:
        articles = [NewsArticle.model_validate_json(_bounded(row)) for row in records]
    except (ValueError, TypeError):
        raise ValueError("Invalid original news observation") from None
    by_id = {a.observation_id: a for a in articles}
    if len(by_id) != len(articles):
        raise ValueError("Duplicate original news observation")
    rebuilt = cluster_news_events(articles, as_of=report["as_of"])
    if event_report is not None and (
        rebuilt["events"] != event_report.get("events")
        or rebuilt["observations"] != records
    ):
        raise ValueError("News candidate revision mismatch")
    citations = report.get("citations")
    if not isinstance(citations, list) or len(citations) != len(by_id):
        raise ValueError("News citation coverage mismatch")
    cite = {}
    cite_ids = set()
    for c in citations:
        a = by_id.get(c.get("observation_id")) if isinstance(c, dict) else None
        if a is None or a.observation_id in cite:
            raise ValueError("Unknown or duplicate news citation")
        scope = c.get("scope")
        if (not isinstance(scope, list) or not scope or len(scope) > 3
                or any(not isinstance(s, str) or s not in _SCOPES for s in scope)
                or len(set(scope)) != len(scope)):
            raise ValueError("Invalid news citation scope")
        if (c.get("title") != a.title or c.get("url") != a.reported_url
                or c.get("provider") != a.discovery_provider or c.get("publisher_label") != a.publisher_label
                or not isinstance(c.get("citation_id"), str)
                or c["citation_id"] != f"N{sorted(by_id).index(a.observation_id)+1}"
                or c["citation_id"] in cite_ids):
            raise ValueError("News citation does not match observation")
        cite_ids.add(c["citation_id"])
        cite[a.observation_id] = c
    topical = (report.get("topical_sample") or {}).get("event_report") or {}
    topical_ids = {x["observation_id"] for x in topical.get("observations", [])}
    if topical_ids != {i for i, c in cite.items() if "query_scoped_sample" in c["scope"]}:
        raise ValueError("News topical scope mismatch")
    observations = []
    for event in rebuilt["events"]:
        for member in event["members"]:
            a = by_id[member["observation_id"]]
            c = cite[a.observation_id]
            observations.append({
                "event_revision_id": event["revision_id"], "event_id": event["event_id"],
                "mention_id": member["mention_id"], "observation_id": a.observation_id,
                "article_id": a.article_id, "citation_id": c["citation_id"],
                "title": a.title, "url": a.reported_url, "scope": sorted(c["scope"]),
                "provider": a.discovery_provider, "publisher_label": a.publisher_label,
                "link_type": a.link_type, "reported_source_country": a.reported_source_country,
                "reported_language": a.reported_language,
                "reported_publication": member["reported_publication"],
                "provider_seen_at": member["provider_seen_at"],
                "captured_at": a.captured_at,
                "headline_date_candidate": member["event_day_candidate"],
                "action_candidate": member["action"],
                "occurrence_status": "unknown", "event_occurrence_at": None,
            })
    return observations, {
        "news_run_id": report["run_id"], "claim_investigation_id": claim_id,
        "as_of": news_cutoff, "status": report["status"],
        "snapshot_status": snapshot["status"] if snapshot else None,
        "observation_count": len(observations),
        "population_coverage_verified": False, "claim_assessments_used": False,
    }


def _timing(stamp, start, end, window):
    if stamp is None:
        return None
    is_day = stamp["precision"] == "day"
    day = date.fromisoformat(stamp["value"] if is_day else _utc(stamp["value"])[:10])
    left, right = (day-start).days, (day-end).days
    return {
        "date": day.isoformat(),
        "basis": "reported_calendar_date_timezone_unknown" if is_day else "reported_timestamp_utc_date",
        "offset_from_period_start_days": left, "offset_from_period_end_days": right,
        "date_relation": "before_period" if left < 0 else "after_period" if right > 0 else "within_period",
        "within_selected_calendar_window": left >= -window and right <= window,
        "exact_temporal_precedence_established": False,
    }


def _links(observations, term, start, end, window):
    linked, undated, outside = [], 0, 0
    for row in observations:
        if not any(ch.isalnum() for ch in term) or not _contains(row["title"], term):
            continue
        publication = _timing(row["reported_publication"], start, end, window)
        seen = _timing(row["provider_seen_at"], start, end, window)
        dates = [x for x in (publication, seen) if x is not None]
        if dates and not any(x["within_selected_calendar_window"] for x in dates):
            outside += 1
            continue
        if not dates:
            undated += 1
        linked.append({
            **row, "lexical_match": "exact_casefolded_headline_term_not_entity_match",
            "publication_timing": publication, "provider_seen_timing": seen,
            "reported_timing_available": bool(dates),
            "topic_scope_verified": False, "market_scope_verified": False,
            "historical_availability_verified": False, "causal_evidence": False,
        })
    # Timed records first, then stable source identity; not causal ranking.
    linked.sort(key=lambda x: (not x["reported_timing_available"], x["observation_id"]))
    counts_by_basis = {}
    for field in ("publication_timing", "provider_seen_timing"):
        counts_by_basis[field] = {
            relation: sum(1 for row in linked if row[field] is not None
                          and row[field]["within_selected_calendar_window"]
                          and row[field]["date_relation"] == relation)
            for relation in ("before_period", "within_period", "after_period")
        }
    return linked[:MAX_NEWS_LINKS], {
        "all_matching_timestamp_record_counts": counts_by_basis,
        "matching_records_in_window_or_undated": len(linked),
        "undated_lexical_matches": undated, "outside_window_lexical_matches": outside,
        "links_omitted": max(0, len(linked)-MAX_NEWS_LINKS),
    }


def _hypothesis(code, state, for_items, against, unknown, checks):
    return {"hypothesis": code, "status": state, "observations_for": for_items,
            "counterindications": against, "unresolved": unknown,
            "required_checks": checks, "causal_verdict": None}


def _alternatives(analysis, links, counts, receipts, metric):
    earlier, later, overlap = [], [], []
    for link in links:
        for field in ("publication_timing", "provider_seen_timing"):
            timing = link[field]
            if timing is None or not timing["within_selected_calendar_window"]:
                continue
            row = {"observation_id": link["observation_id"], "timestamp_basis": field,
                   "date_relation": timing["date_relation"]}
            target = earlier if timing["date_relation"] == "before_period" else (
                later if timing["date_relation"] == "after_period" else overlap)
            target.append(row)
    totals = counts["all_matching_timestamp_record_counts"]
    has_before_or_overlap = any(x["before_period"] or x["within_period"] for x in totals.values())
    has_after_or_overlap = any(x["after_period"] or x["within_period"] for x in totals.values())
    preview_note = "Observation references use a bounded preview; all matching timestamp record counts are reported separately."
    result = [
        _hypothesis("event_related_attention_or_activity",
                    "temporal_context_only" if has_before_or_overlap else "insufficient_evidence",
                    earlier + overlap, later,
                    ["No verified event occurrence or exposure time; later reporting may describe an earlier event.",
                     "Lexical matches, source country and source language do not establish matched entity or market exposure.",
                     preview_note],
                    ["Verify primary event records and exact occurrence/exposure time.",
                     "Establish entity, audience, geographic scope and independent evidence."]),
        _hypothesis("reporting_response_or_common_external_driver",
                    "temporal_context_only" if has_after_or_overlap else "not_assessed",
                    later + overlap, [],
                    ["Publication or provider-seen dates do not establish the direction of influence.",
                     "A common external driver or reverse causality remains possible.", preview_note],
                    ["Check independent timelines, competing announcements and relevant control series."]),
    ]
    seasonal = analysis["seasonal_recurrence"]
    result.append(_hypothesis(
        "seasonal_or_recurring_pattern",
        "descriptive_candidate" if seasonal["detected"] else "not_established",
        [{"recurrence": seasonal}] if seasonal["detected"] else [],
        [] if seasonal["detected"] else [{"recurrence_detected": False, "not_proof_of_absence": True}],
        ["The existing recurrence heuristic is not seasonal adjustment or evidence of seasonal causation."],
        ["Compare matching seasonal periods across longer complete history and test residual effects."]))
    comparison = analysis["comparison"]
    direction = comparison["persistent_direction_candidate"]
    result.append(_hypothesis(
        "persistent_change_in_source_series",
        "descriptive_candidate" if direction == "up" else "not_established",
        [{"recent_comparison": comparison}] if direction == "up" else [],
        [] if direction == "up" else [{"recent_persistent_upshift_detected": False}],
        ["A recent-window shift is not necessarily the cause or continuation of an individual historical spike."],
        ["Check subsequent observations, measurement definition and stability of baseline."]))
    coverage_flags = [
        {"request_id": r["request_id"], "status": r["status"], "missing_dates": r["missing_dates"]}
        for r in receipts if r["status"] != "observed" or r["missing_dates"]
    ]
    result.append(_hypothesis(
        "sampling_coverage_or_measurement_change",
        "review_required" if coverage_flags else "not_assessed",
        coverage_flags, [{"supplied_period_grid_complete": True, "provider_coverage_verified": False}],
        ["Provider boundary coverage and changes in sampling are not established.",
         "No linked receipt is not evidence that coverage was stable."
         if not receipts else "Linked receipts describe bounded returned data, not the complete population.",
         "Relative Google indices can include sampling/privacy noise." if metric == "google_trends_normalized_interest"
         else "Source-specific reporting, counting and automated activity may change."],
        ["Audit provider definitions, capture batches, missing periods, revisions and comparable controls."]))
    result.append(_hypothesis(
        "other_confounders_or_random_variation", "not_assessed", [], [],
        ["No controlled design, statistical significance, multiple-testing correction or causal identification was performed."],
        ["Specify alternatives and pre-event trends; obtain credible counterfactual or matched controls.",
         "Check confounding, measurement changes, selection effects and independent replication."]))
    return result


def explain_trend_spikes(trend_report, *, as_of, news_report=None, window_days=7):
    """Explain source-scoped upward candidates retrospectively, using saved reports.

    No fetch, no history write and no automatic source query. Windows operate
    on reported calendar labels, not verified exposure/occurrence timestamps.
    """
    if type(window_days) is not int or not 1 <= window_days <= 30:
        raise ValueError("Explanation window must be 1–30 days")
    cutoff = _stamp(as_of)
    _bounded(trend_report)
    entries = _prepare(trend_report, cutoff)
    finished = _stamp(trend_report["completed_at"])
    signals = [item["signal"] for kind, _, _, item in entries if kind == "signal"]
    receipts = [item for kind, _, _, item in entries if kind == "receipt"]
    series_count = len({_series_key(_checked_signal(row)) for row in signals})
    expected = analyze_advanced_trends(signals, as_of=finished) if signals and series_count <= MAX_SERIES else None
    if trend_report.get("advanced_comparison") != expected:
        raise ValueError("Trend comparison does not match original observations")
    observations, news = _news(news_report, cutoff)
    candidates, abstentions, omitted_changes = [], [], 0
    for series in (expected or {}).get("series", []):
        for view in series["cohort_views"]:
            cohort = view["normalization_batch_proxy"]
            if view["analysis"] is None:
                abstentions.append({"series_id": series["series_id"], "normalization_batch_proxy": cohort,
                                    "reason": view["reason"]})
                continue
            a = view["analysis"]
            omitted_changes += a["change_candidates"]["candidates_omitted"]
            grid = dict(a["period_grid"])
            # Both point deviations and retrospective upward boundaries are
            # distinct descriptive candidates, never distinct causal events.
            descriptors = [
                ("positive_deviation", x["period_start"], grid[x["period_start"]],
                 a["recent_window"]["last_period_end"], x)
                for x in a["outlier_candidates"]["candidates"] if x["delta_original_unit"] > 0
            ] + [
                ("retrospective_upshift", x["boundary_candidate_period"], grid[x["boundary_candidate_period"]],
                 x["following_window_last_period_end"], x)
                for x in a["change_candidates"]["candidates"] if x["direction"] == "up"
            ]
            for kind, first, last, evaluated_through, details in descriptors:
                candidates.append((series, view, kind, first, last, evaluated_through, details))
    candidates.sort(key=lambda x: (x[3], x[0]["series_id"], x[1]["normalization_batch_proxy"] or "", x[2]),
                    reverse=True)
    explanations = []
    for series, view, kind, first, last, evaluated_through, details in candidates[:MAX_EXPLANATIONS]:
        matches, counts = _links(observations, series["normalized_term"],
                                 date.fromisoformat(first), date.fromisoformat(last), window_days)
        refs = set(view["signal_ids"])
        related = [r for r in receipts if refs.intersection(r["signal_ids"])]
        row = {
            "series_id": series["series_id"], "normalization_batch_proxy": view["normalization_batch_proxy"],
            "source_id": series["source_id"], "source_url": series["source_url"],
            "metric_type": series["metric_type"], "metric_unit": series["metric_unit"],
            "normalized_term": series["normalized_term"], "country": series["country"],
            "language": series["language"], "sampling_scope": series["sampling_scope"],
            "candidate_kind": kind, "candidate_period": {"start": first, "end": last},
            "evaluated_through_period_end": evaluated_through,
            "trend_capture_anchors": view["observed_at_values"],
            "original_signal_ids": view["signal_ids"], "candidate_details": details,
            "linked_source_receipts": sorted(_digest(r) for r in related),
            "news_links": matches, "news_link_counts": counts,
            "alternative_hypotheses": _alternatives(view["analysis"], matches, counts, related, series["metric_type"]),
            "status": "causal_explanation_abstained", "event_occurrence_verified": False,
            "historical_availability_verified": False, "causal_verdict": None,
        }
        row["explanation_id"] = _digest(row)
        explanations.append(row)
    result = {
        "schema_version": 1, "method": _METHOD, "as_of": cutoff,
        "trend_report_id": trend_report["report_id"],
        "comparison_report_id": expected["report_id"] if expected else None,
        "news_receipt": news, "calendar_window_days": window_days,
        "status": "descriptive_candidates" if explanations else "no_evaluable_upward_candidates",
        "series_count": series_count, "abstained_cohorts": abstentions,
        "comparison_unavailable": expected is None,
        "candidate_count_in_retained_comparison_preview": len(candidates),
        "explanations_omitted": max(0, len(candidates)-MAX_EXPLANATIONS),
        "comparison_change_candidates_omitted_all_directions": omitted_changes,
        "comparison_cohort_views_omitted": sum(
            series["cohort_views_omitted"] for series in (expected or {}).get("series", [])
        ),
        "explanations": explanations,
        "source_receipts": sorted([{"receipt_id": _digest(r), **r} for r in receipts],
                                  key=lambda r: r["receipt_id"]),
        "causal_inference_performed": False, "statistical_association_test_performed": False,
        "historical_availability_verified": False, "source_independence": "unknown",
        "network_performed": False, "paid_services_used": False,
        "limitations": [
            "Retrospective candidates require later observations; no real-time onset or historical availability is asserted.",
            "Only supplied source observations and retained comparison previews are examined; missing news is not negative evidence.",
            "News timing counts cover all matching supplied records before preview truncation, not independent sources or events.",
            "Offsets are signed date-label differences, not exact event lead/lag; source period time zones may differ.",
            "Publication, provider-seen, capture and headline literal dates are not verified event or exposure time.",
            "Lexical matches and source metadata do not establish entity, geographic or audience relevance or independent corroboration.",
            "Alternative explanations list compatible observations and counterindications, not causal proof or probability.",
            "No control series, causal identification, calibrated uncertainty or forecast was evaluated.",
        ],
    }
    result["report_id"] = _digest(result)
    _bounded(result)
    return result


def format_spike_explanations_markdown(report):
    """Render a concise, escaped, explicitly noncausal explanation preview."""
    _fingerprint(report, _METHOD, "report_id")
    lines = ["# Retrospective spike investigation", "", "Causal attribution: not established.",
             "Status: " + _md(report["status"]), ""]
    for row in report["explanations"]:
        p = row["candidate_period"]
        lines.extend(["## " + _md(row["normalized_term"]) + " — " + _md(p["start"]),
                      "Source: " + _md(row["source_id"]) + "; " + _md(row["candidate_kind"]),
                      "Evaluated through: " + _md(row["evaluated_through_period_end"]), "",
                      "Reported context (not verified occurrences):"])
        for link in row["news_links"]:
            lines.append("- " + _md(link["title"]) + " — " + _md(link["url"]))
            for label, key in (("Publication", "publication_timing"), ("Provider seen", "provider_seen_timing")):
                t = link[key]
                if t is not None:
                    lines.append("  " + label + ": " + _md(t["date"]) + "; " + _md(t["date_relation"])
                                 + "; day offset from candidate start: " + str(t["offset_from_period_start_days"]))
        if not row["news_links"]:
            lines.append("- No matching supplied reports in this preview; coverage unknown.")
        lines.extend(["", "Alternatives (not causal verdicts):"])
        lines.extend("- " + _md(h["hypothesis"]) + ": " + _md(h["status"]) for h in row["alternative_hypotheses"])
        lines.append("")
    lines.extend(["## Limitations", ""])
    lines.extend("- " + _md(x) for x in report["limitations"])
    return "\n".join(lines) + "\n"
