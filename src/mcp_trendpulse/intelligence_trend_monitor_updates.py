"""V7.04: local correction-aware watch review and digest previews.

No polling, notifications, source fetching, automatic state reset or raw
document retention. Reuse typed V4/V5 evidence contracts and V7.03 budgets.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from mcp_trendpulse.claim_intelligence_assess import assess_claim_evidence
from mcp_trendpulse.claim_intelligence_changes import track_source_changes
from mcp_trendpulse.claim_intelligence_graph import ClaimEvidenceGraph
from mcp_trendpulse.claim_intelligence_investigate import _public_projection
from mcp_trendpulse.intelligence_lifecycle import _period_shape, _series_key
from mcp_trendpulse.intelligence_research import _checked_signal
from mcp_trendpulse.intelligence_trend_explain import _bounded, _fingerprint, _news
from mcp_trendpulse.intelligence_trend_forecast import MAX_EXACT_COUNT, _SHAPES
from mcp_trendpulse.intelligence_trend_history import (
    _current, _id, _public_url, _stamp, export_trend_history,
)
from mcp_trendpulse.intelligence_trend_monitor import (
    MAX_EVENTS, PersistentWatchStore, _event_clock, _evidence, _insert_event, _load, _read_events, _reserve_event,
)
from mcp_trendpulse.news_intelligence_investigate import _md
from mcp_trendpulse.news_intelligence_schema import _digest

METHOD = "correction_aware_watch_digest_v1"
MAX_DIGEST_ITEMS = 12
MAX_RIGHTS = 320
_PRIORITY = {
    "trend_revision_review": 1, "claim_source_change_review": 1, "news_report_revision_review": 2,
    "claim_direction_review": 2, "trend_local_trigger": 3, "news_event_candidate_update": 4,
}


def _item(kind, identity, details, *, rights=()):
    return {
        "update_id": _digest([kind, identity]), "kind": kind, "priority": _PRIORITY[kind],
        "details": details, "required_external_rights": sorted(set(rights)),
        "verified_fact": False, "outbound_sent": False,
    }


def _trend_review(rule, snapshot, events):
    by_period = defaultdict(list)
    for entry in snapshot["signals"]:
        s = _checked_signal(entry["content"]["signal"])
        if _digest(_series_key(s)) == rule.series_id:
            by_period[(s.period.start_date.isoformat(), s.period.end_date.isoformat())].append((entry, s))
    previously_flagged = {
        x["references"]["original_event_id"] for event in events if event.get("event_kind") == "digest_review"
        for x in event["updates"] if x["kind"] == "trend_revision_review"
        and x.get("references", {}).get("original_event_id")
    }
    updates, counts = [], Counter()
    for event in events:
        if event.get("event_kind", "trend_evaluation") != "trend_evaluation":
            continue
        refs = event.get("window_refs", [])
        if not refs:
            counts["original_window_not_available"] += 1
            continue
        if not isinstance(refs, list) or len(refs) != 2 * rule.window:
            raise ValueError("Invalid recorded monitoring window")
        changed, unavailable = [], []
        for ref in refs:
            key = (ref["period_start"], ref["period_end"])
            _id(ref["value_id"])
            rows = by_period[key]
            eligible = [(entry, s) for entry, s in rows
                        if _digest(s.raw_term) == rule.raw_term_id
                        and s.coverage_status == "observed" and s.value is not None and s.value <= MAX_EXACT_COUNT
                        and _period_shape(s) == _SHAPES[rule.granularity]
                        and s.period.end_date < s.observed_at.date()
                        and s.provenance.method not in ("operator_supplied", "derived")]
            values = {_digest([*key, int(s.value)]) for _, s in eligible}
            different = sorted(values - {ref["value_id"]})
            if different:
                changed.append({
                    **ref, "different_value_ids": different,
                    "current_record_ids": sorted(entry["record_id"] for entry, _ in eligible),
                    "later_local_ingestion_observed": any(
                        entry["available_at"] > event["recorded_at"]
                        and _digest([*key, int(s.value)]) in different for entry, s in eligible
                    ),
                })
            overlapping = any(other != key and other[0] <= key[1] and other[1] >= key[0]
                              for other in by_period)
            if not rows or len(eligible) != len(rows) or ref["value_id"] not in values or overlapping:
                unavailable.append(list(key))
        if changed:
            counts["revision_review_required"] += 1
            identity = [event["event_id"], [[x["period_start"], x["period_end"], x["different_value_ids"]]
                                            for x in changed]]
            updates.append(_item("trend_revision_review", identity, {
                "original_event_id": event["event_id"], "original_status": event["status"],
                "original_recorded_at": event["recorded_at"], "changed_periods": changed,
                "unavailable_original_periods": unavailable,
                "interpretation": "Different retained measurement representation; review the original decision.",
                "original_decision_rewritten": False,
            }))
        elif unavailable:
            counts["original_window_incomplete_or_expired"] += 1
        else:
            counts["original_window_unchanged_in_retained_history"] += 1
            if event["event_id"] in previously_flagged:
                counts["prior_revision_review_recorded"] += 1
            elif event["status"] == "triggered_local":
                updates.append(_item("trend_local_trigger", event["event_id"], {
                    "original_event_id": event["event_id"], "evidence_period_end": event["evidence_period_end"],
                    "recorded_at": event["recorded_at"], "historical_trigger_only": True,
                }))
    return updates, dict(sorted(counts.items()))


def _news_projection(report, rule, now):
    _fingerprint(report, "news_investigation_v1", "run_id")
    if _digest(report["query"]) != rule.raw_term_id:
        raise ValueError("News query must exactly match the monitored original term")
    rows, receipt = _news(report, now)
    receipts = report["source_receipts"]
    if not isinstance(receipts, list) or len(receipts) > 4:
        raise ValueError("News source receipt budget exceeded")
    status = []
    for x in receipts:
        if (not isinstance(x, dict) or x.get("source") not in
                ("google_news_rss", "gdelt_articles", "gdelt_timeline", "nasa_rss")
                or not isinstance(x.get("status"), str) or not 1 <= len(x["status"]) <= 80):
            raise ValueError("Invalid news source receipt projection")
        status.append({"source": x["source"], "status": x["status"]})
    # The reused V4 contract verifies article identities, candidate membership
    # and citation coverage, not external provider authentication.
    groups, articles = defaultdict(list), defaultdict(dict)
    for r in rows:
        semantic = _digest([r[k] for k in (
            "article_id", "title", "publisher_label", "reported_publication",
            "provider_seen_at", "reported_language", "reported_source_country",
        )])
        item = {**r, "semantic_revision_id": semantic}
        groups[r["event_id"]].append(item)
        articles[r["article_id"]][semantic] = item
    events = {}
    for members in groups.values():
        key = _digest(sorted({(m["article_id"], m["semantic_revision_id"]) for m in members}))
        events[key] = members
    return events, articles, {**receipt, "source_statuses": status}


def _news_updates(current, previous, rule, now):
    if current is None:
        if previous is not None:
            raise ValueError("Prior news requires current news")
        return [], None
    events, articles, receipt = _news_projection(current, rule, now)
    old_events, old_articles, old_receipt = ({}, {}, None) if previous is None else _news_projection(previous, rule, now)
    if old_receipt is not None and old_receipt["as_of"] > receipt["as_of"]:
        raise ValueError("Prior news snapshot is newer than current snapshot")
    updates = []
    for aid, revisions in sorted(articles.items()):
        prior = old_articles.get(aid)
        if prior is None or set(prior) == set(revisions):
            continue
        for revision, row in sorted(revisions.items()):
            if revision in prior:
                continue
            updates.append(_item("news_report_revision_review", [aid, revision], {
                "article_id": aid, "previous_revision_ids": sorted(prior), "current": row,
                "news_run_id": receipt["news_run_id"],
                "interpretation": "Changed supplied reporting metadata, not an authenticated correction.",
            }, rights=["news:" + row["provider"]]))
    for identity, members in sorted(events.items()):
        if identity in old_events:
            continue
        member_ids = {m["article_id"] for m in members}
        overlapping = sorted(k for k, rows in old_events.items()
                             if member_ids & {r["article_id"] for r in rows})
        updates.append(_item("news_event_candidate_update", identity, {
            "candidate_membership_id": identity, "prior_overlapping_membership_ids": overlapping,
            "news_run_id": receipt["news_run_id"],
            "members": members, "occurrence_verified": False, "query_relevance_verified": False,
        }, rights=["news:" + m["provider"] for m in members] + [
            "news:" + m["provider"] for k in overlapping for m in old_events[k]
        ]))
    return updates, {
        "current": receipt, "previous": old_receipt,
        "previous_memberships_not_in_current_sample": len(set(old_events)-set(events)),
        "prior_only_article_count": len(set(old_articles)-set(articles)),
        "absence_means_deleted_or_retracted": False,
    }


def _claim_graph(graph, now):
    if not isinstance(graph, ClaimEvidenceGraph):
        raise ValueError("Expected typed claim graph")
    _bounded(graph.model_dump(mode="json"))
    clean = ClaimEvidenceGraph.model_validate_json(graph.model_dump_json())
    if _stamp(clean.as_of) > now:
        raise ValueError("Claim graph after local review cutoff")
    _public_projection(clean.model_dump(mode="json"))
    return clean


def _claim_sources(graph, cid):
    claim = next(c for c in graph.claims if c.claim_id == cid)
    anchors = {a.evidence_id: a.source_revision_id for a in graph.evidence}
    return sorted({anchors[claim.origin_evidence_id]} | {
        anchors[eid] for relation in graph.relations if relation.claim_id == cid for eid in relation.evidence_ids
    })


def _claim_state(graph, assessment, cid):
    sources = _claim_sources(graph, cid)
    return {
        "claim_id": cid, "direction_status": assessment["status"],
        "freshness_status": assessment["freshness_status"],
        "relation_ids": sorted(r.relation_id for r in graph.relations if r.claim_id == cid),
        "source_revision_ids": sources,
    }


def _claim_updates(graph, previous, selected, changes, now):
    if graph is None:
        if previous is not None or selected or changes:
            raise ValueError("Claim updates require typed current graph")
        return [], None
    graph = _claim_graph(graph, now)
    if (not isinstance(selected, (list, tuple)) or not 1 <= len(selected) <= 24
            or any(not isinstance(cid, str) for cid in selected) or len(set(selected)) != len(selected)
            or not set(selected).issubset({c.claim_id for c in graph.claims})):
        raise ValueError("Select explicit distinct current claim IDs (1-24)")
    previous = _claim_graph(previous, now) if previous is not None else None
    if previous is not None and _stamp(previous.as_of) > _stamp(graph.as_of):
        raise ValueError("Prior claim graph is newer than current graph")
    prior = assess_claim_evidence(previous, as_of=previous.as_of) if previous is not None else None
    current = assess_claim_evidence(graph, as_of=graph.as_of)
    old = {a["claim_id"]: a for a in prior["assessments"]} if prior else {}
    new = {a["claim_id"]: a for a in current["assessments"]}
    updates = []
    for cid in sorted(selected):
        state = _claim_state(graph, new[cid], cid)
        earlier = _claim_state(previous, old[cid], cid) if cid in old else None
        if state != earlier:
            rights = state["source_revision_ids"] + (earlier["source_revision_ids"] if earlier else [])
            updates.append(_item("claim_direction_review", state, {
                "current": state, "previous": earlier, "graph_id": graph.graph_id,
                "assessment_id": current["report_id"], "semantic_verification": "not_performed",
                "watch_claim_scope": "explicit_caller_selection_not_verified_equivalence",
            }, rights=["claim:" + sid for sid in rights]))
    # Re-run the checked-notice contract, not an untrusted summary of a ledger.
    # V5's prior-assessment contract requires all prior claims to be present
    # in the current graph. A narrower current sample is not a retraction.
    prior_for_ledger = prior if set(old).issubset(new) else None
    ledger = track_source_changes(graph, as_of=graph.as_of, changes=changes, previous_assessment=prior_for_ledger)
    _bounded(ledger)
    _public_projection(ledger)
    for notice in ledger["change_ledger"]:
        affected = sorted(set(notice["affected_claim_ids"]) & set(selected))
        if not affected:
            continue
        refs = {notice["target_revision_id"], notice["notice_revision_id"]}
        if notice["successor_revision_id"]:
            refs.add(notice["successor_revision_id"])
        for cid in affected:
            refs.update(_claim_sources(graph, cid))
            if cid in old:
                refs.update(_claim_sources(previous, cid))
        updates.append(_item("claim_source_change_review", [notice["change_id"], affected], {
            "change": notice, "selected_affected_claim_ids": affected, "ledger_id": ledger["report_id"],
            "claim_status_rewritten": False,
        }, rights=["claim:" + sid for sid in refs]))
    return updates, {
        "graph_id": graph.graph_id, "assessment_id": current["report_id"], "change_ledger_id": ledger["report_id"],
        "prior_graph_id": previous.graph_id if previous else None, "selected_claim_ids": sorted(selected),
        "prior_assessment_id": prior["report_id"] if prior else None,
        "prior_assessment_used_for_notice_review": prior_for_ledger is not None,
        "prior_only_claim_count": len(set(old)-set(new)), "prior_only_claims_mean_retracted": False,
        "semantic_verification": "not_performed", "source_authentication": "not_performed",
        "scope": "explicit_caller_selection",
    }


def _metadata_item(item):
    """Retain compact source/decision references, never document or measurement content."""
    kind, d = item["kind"], item["details"]
    if kind.startswith("trend_"):
        refs = {"original_event_id": d["original_event_id"]}
    elif kind == "claim_direction_review":
        refs = {"claim_id": d["current"]["claim_id"], "graph_id": d["graph_id"],
                "assessment_id": d["assessment_id"]}
    elif kind == "claim_source_change_review":
        refs = {"change_id": d["change"]["change_id"], "ledger_id": d["ledger_id"]}
    elif kind == "news_report_revision_review":
        refs = {"article_id": d["article_id"], "semantic_revision_id": d["current"]["semantic_revision_id"],
                "observation_id": d["current"]["observation_id"], "news_run_id": d["news_run_id"]}
    else:
        refs = {"candidate_membership_id": d["candidate_membership_id"], "news_run_id": d["news_run_id"]}
    for value in refs.values():
        _id(value)
    return {"update_id": item["update_id"], "kind": kind, "references": refs,
            "required_external_rights": item["required_external_rights"]}


def _rights_map(rights):
    if not isinstance(rights, dict) or len(rights) > MAX_RIGHTS:
        raise ValueError("Invalid bounded external metadata rights map")
    for key, url in rights.items():
        if not isinstance(key, str):
            raise ValueError("Invalid metadata rights source identity")
        if key.startswith("claim:"):
            _id(key[6:])
        elif key not in {"news:google_news_rss", "news:gdelt_articles", "news:nasa_rss"}:
            raise ValueError("Unknown metadata rights source identity")
        _public_url(url)
    return rights


def review_watch_updates(store, rule_id, *, history_path, record=False, max_items=MAX_DIGEST_ITEMS,
                         news_report=None, previous_news_report=None, claim_graph=None, previous_claim_graph=None,
                         claim_ids=(), source_changes=(), permit_external_metadata=False, external_rights=None):
    """Preview or explicitly record one deduplicated local digest batch.

    Recording external metadata requires caller-attested source-specific
    rights through the existing rule's expiry. No raw content persisted;
    no delivery, automatic correction, truth verdict or history write.
    """
    if not isinstance(store, PersistentWatchStore):
        raise ValueError("Expected PersistentWatchStore")
    if type(record) is not bool or type(permit_external_metadata) is not bool:
        raise ValueError("Expected explicit boolean permission options")
    if type(max_items) is not int or not 1 <= max_items <= MAX_DIGEST_ITEMS:
        raise ValueError("Digest item limit must be 1-12")
    rights = _rights_map({} if external_rights is None else external_rights)
    with store._db(write=record) as conn:
        body, rule = _load(conn, rule_id)
        now = _current()
        if now >= body["expires_at"]:
            raise ValueError("Monitor metadata expired; explicitly prune or delete")
        if now < body["created_at"]:
            raise ValueError("Monitor clock moved backward")
        _event_clock(conn, rule_id, now)
        events = _read_events(conn, rule_id, MAX_EVENTS+1)
        if len(events) > MAX_EVENTS:
            raise ValueError("Monitor history exceeds event budget")
        snapshot = export_trend_history(path=history_path, as_of=now, source_id=rule.source_id)
        trend, revision_counts = _trend_review(rule, snapshot, events)
        news, news_receipts = _news_updates(news_report, previous_news_report, rule, now)
        claims, claim_receipts = _claim_updates(claim_graph, previous_claim_graph, claim_ids, source_changes, now)
        seen = {x["update_id"] for e in events if e.get("event_kind") == "digest_review"
                for x in e["updates"]}
        candidates = {}
        for item in trend + news + claims:
            candidates.setdefault(item["update_id"], item)
        pending = sorted((x for k, x in candidates.items() if k not in seen),
                         key=lambda x: (x["priority"], x["kind"], x["update_id"]))
        batch = pending[:max_items]
        event = None
        if record and batch:
            required = {key for item in batch for key in item["required_external_rights"]}
            if required and (not permit_external_metadata or not required.issubset(rights)):
                raise ValueError("Explicit source-specific external metadata rights required through rule expiry")
            _reserve_event(conn, rule_id, now)
            event = {
                "event_kind": "digest_review", "rule_id": rule_id, "rule_created_at": body["created_at"],
                "recorded_at": now, "status": "local_digest_recorded", "outbound_sent": False,
                "expires_at": body["expires_at"], "history_snapshot_id": snapshot["snapshot_id"],
                "updates": [_metadata_item(x) for x in batch],
                "external_rights_reference_sha256": {key: _digest(rights[key]) for key in sorted(required)},
                "rights_basis": "caller_attested_local_metadata_through_rule_expiry",
            }
            _insert_event(conn, event)
        current = _evidence(rule, snapshot, now)
        result = {
            "schema_version": 1, "method": METHOD, "rule_id": rule_id, "as_of": now,
            "status": "updates_pending" if batch else "no_new_updates_in_supplied_evidence",
            "record_requested": record, "recorded": event is not None, "record_event": event,
            "monitor_state": body["state"], "current_trend_evidence": current,
            "history_snapshot_id": snapshot["snapshot_id"],
            "trend_window_review_counts": revision_counts,
            "source_level_receipts": [{"receipt_id": r["record_id"], "status": r["content"]["status"],
                                       "observed_at": r["content"]["observed_at"]} for r in snapshot["source_receipts"]],
            "source_receipts_match_target_verified": False,
            "news_receipt": news_receipts, "claim_receipt": claim_receipts,
            "updates": batch, "pending_update_count": len(pending), "already_recorded_count": len(candidates)-len(pending),
            "additional_pending_count": len(pending)-len(batch),
            "watch_history_count": len(events) + int(event is not None),
            "recent_watch_history": ([event] if event else []) + events[:99 if event else 100],
            "network_performed": False, "provider_requests": 0, "paid_services_used": False,
            "outbound_sent": False, "history_written": False, "monitor_trigger_state_rewritten": False,
            "limitations": [
                "Only retained source records and supplied prior/current receipts are reviewed; no absence establishes a retraction or zero.",
                "Trend revisions flag earlier complete windows, including windows that have since rolled out; old events without window refs cannot be reconstructed.",
                "Different retained values may be alternate snapshots, not authenticated provider corrections. Original phase and cooldown are not rewritten.",
                "News event memberships and metadata are candidates, not verified occurrences or automatic claim evidence.",
                "Claim scope is explicitly caller-selected; source changes are checked against supplied notice text, not authenticated publisher actions.",
                "External input timestamps are caller/provider metadata, not independently verified local historical availability; recorded_at anchors this local review.",
                "Local digest recording deduplicates retained update identities, not confirmed alert delivery. No outbound transport exists.",
                "Rights references and fingerprints are caller attestations and integrity checks, not verified licenses or anonymization.",
            ],
        }
        _bounded(result)
        _public_projection(result)
        result["digest_id"] = _digest(result)
        return result


def format_watch_digest_markdown(report):
    """Inert local preview; full source detail and history remain in JSON."""
    _fingerprint(report, METHOD, "digest_id")
    lines = ["# Local watch digest (not sent)", "", "Status: " + _md(report["status"]),
             "Current trend evidence: " + _md(report["current_trend_evidence"]["status"]),
             "Pending: " + str(report["pending_update_count"]), "",
             "## Updates requiring review", ""]
    for item in report["updates"]:
        kind, details = item["kind"], item["details"]
        lines.append("- " + _md(kind) + " — " + _md(item["update_id"]))
        if kind == "trend_revision_review":
            lines.append("  Original decision: " + _md(details["original_status"])
                         + "; changed periods: " + _md(", ".join(
                             p["period_start"] + ".." + p["period_end"] for p in details["changed_periods"])))
        elif kind == "trend_local_trigger":
            lines.append("  Historical trigger through " + _md(details["evidence_period_end"]))
        elif kind == "claim_direction_review":
            old = (details["previous"] or {}).get("direction_status", "not previously supplied")
            lines.append("  Evidence direction only: " + _md(old) + " → "
                         + _md(details["current"]["direction_status"]))
        elif kind == "claim_source_change_review":
            change = details["change"]
            lines.append("  Declared notice: " + _md(change["change_type"]) + "; URL: " + _md(change["notice_url"]))
        elif kind in ("news_report_revision_review", "news_event_candidate_update"):
            members = [details["current"]] if kind == "news_report_revision_review" else details["members"]
            for row in members[:3]:
                lines.append("  Reported headline: " + _md(row["title"]) + "; URL: " + _md(row["url"])
                             + "; scope: " + _md(", ".join(row["scope"])))
            if len(members) > 3:
                lines.append("  Additional candidate members in JSON: " + str(len(members)-3))
    if not report["updates"]:
        lines.append("No new update in supplied evidence; coverage may be incomplete.")
    if report["additional_pending_count"]:
        lines.append("Additional pending: " + str(report["additional_pending_count"]))
    lines.extend(["", "## Source outcomes", ""])
    for receipt in report["source_level_receipts"]:
        lines.append("- Trend source family: " + _md(receipt["status"]))
    for receipt in ((report["news_receipt"] or {}).get("current") or {}).get("source_statuses", []):
        lines.append("- " + _md(receipt["source"]) + ": " + _md(receipt["status"]))
    lines.extend(["", "## Limitations", ""])
    lines.extend("- " + _md(x) for x in report["limitations"])
    return "\n".join(lines) + "\n"
