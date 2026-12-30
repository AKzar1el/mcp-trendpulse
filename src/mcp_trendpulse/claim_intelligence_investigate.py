"""V5.07: bounded evidence investigation, composed from V4 and V5.

Live discovery is opt-in. Imported documents and annotations must be public,
permitted, and non-sensitive. Candidate results never create evidence edges.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from urllib.parse import unquote

from mcp_trendpulse.claim_intelligence_assess import assess_claim_evidence
from mcp_trendpulse.claim_intelligence_changes import track_source_changes
from mcp_trendpulse.claim_intelligence_discover import discover_claim_evidence
from mcp_trendpulse.claim_intelligence_extract import extract_observation_claims
from mcp_trendpulse.claim_intelligence_graph import (
    MAX_CLAIMS, MAX_EVIDENCE, MAX_SOURCES, ClaimEvidenceGraph, build_claim_graph,
)
from mcp_trendpulse.claim_intelligence_lineage import analyze_source_lineage
from mcp_trendpulse.news_intelligence_extract import ArticleExtraction
from mcp_trendpulse.news_intelligence_investigate import DEFAULT_SOURCES, _md, investigate_news
from mcp_trendpulse.news_intelligence_schema import NewsArticle, _digest

_METHOD = "integrated_claim_investigation_v1"
# Defense in depth, not a general DLP classifier. Never include a matched
# value in errors. Do not retain raw bodies, cookies or provider exceptions.
_SENSITIVE = re.compile(
    r"(?i)(?:\bsk-(?:proj-|svcacct-)?[a-z0-9_-]{20,}"
    r"|\bgh[pousr]_[a-z0-9]{20,}|\bgithub_pat_[a-z0-9_]{20,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bBearer +[a-z0-9._~+/-]{20,}"
    r"|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b)"
)


def _public_projection(value):
    """Fail closed on recognizable credentials/contact emails in output."""
    # Inputs are already bounded typed records/projections. Decode percent
    # encoding once to catch obvious sensitive values in retained URL strings.
    serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if _SENSITIVE.search(serialized) or _SENSITIVE.search(unquote(serialized)):
        raise ValueError("Recognizable sensitive material in public investigation")


def _caller_graph(graph):
    if graph is None:
        return None
    if not isinstance(graph, ClaimEvidenceGraph):
        raise ValueError("Expected typed caller evidence graph")
    try:
        clean = ClaimEvidenceGraph.model_validate_json(graph.model_dump_json())
    except (ValueError, TypeError):
        raise ValueError("Invalid caller evidence graph") from None
    _public_projection(clean.model_dump(mode="json"))
    return clean


def _merge(first, second, key):
    """Deduplicate exact immutable records, never override another record."""
    merged = {}
    for value in (*first, *second):
        identifier = getattr(value, key)
        if identifier in merged and merged[identifier] != value:
            raise ValueError("Conflicting immutable investigation record")
        merged[identifier] = value
    return tuple(merged[k] for k in sorted(merged))


def _event_report(news):
    return (news["all_sample_and_context"] or {}).get("event_report") or {}


def _compose(news, caller, document_texts, policies, links, ownership_hints,
             changes, previous_assessment):
    cutoff = news["as_of"]
    if caller and datetime.fromisoformat(caller.as_of) > datetime.fromisoformat(cutoff):
        raise ValueError("Caller graph after news cutoff")
    observations = [
        NewsArticle.model_validate_json(json.dumps(row, allow_nan=False))
        for row in _event_report(news).get("observations", ())
    ]
    extraction = extract_observation_claims(observations, as_of=cutoff)
    auto = ClaimEvidenceGraph.model_validate_json(json.dumps(extraction["graph"]))
    graph = build_claim_graph(
        as_of=cutoff,
        sources=_merge(auto.sources, caller.sources if caller else (), "source_revision_id"),
        evidence=_merge(auto.evidence, caller.evidence if caller else (), "evidence_id"),
        claims=_merge(auto.claims, caller.claims if caller else (), "claim_id"),
        relations=caller.relations if caller else (),
        document_texts=document_texts,
    )
    # Rebuild graph anchors against supplied bytes; do not promote extracted
    # publisher metadata or retained hashes into checked document evidence.
    receipts = [
        ArticleExtraction.model_validate_json(json.dumps(row, allow_nan=False))
        for row in news["extraction_receipts"]
    ]
    lineage = analyze_source_lineage(
        graph, links=links, ownership_hints=ownership_hints, extractions=receipts,
    )
    assessment = assess_claim_evidence(graph, as_of=cutoff, policies=policies, lineage_report=lineage)
    revision = track_source_changes(
        graph, as_of=cutoff, changes=changes, previous_assessment=previous_assessment,
    )
    return graph, extraction, lineage, assessment, revision


def _source_citations(graph, news, caller):
    by_observation = {c["observation_id"]: c for c in news["citations"]}
    caller_ids = {s.source_revision_id for s in caller.sources} if caller else set()
    rows = []
    for index, source in enumerate(graph.sources, start=1):
        observation = source.observation
        original = by_observation.get(observation.observation_id) if observation else None
        scope = list(original["scope"]) if original else []
        if source.source_revision_id in caller_ids:
            scope.append("caller_supplied")
        rows.append({
            "citation_id": f"S{index}",
            "source_revision_id": source.source_revision_id,
            "url": source.url, "title": source.title, "basis": source.basis,
            "source_kind": source.source_kind, "scope": sorted(set(scope)),
            "observation_id": observation.observation_id if observation else None,
            "news_citation_id": original["citation_id"] if original else None,
            "link_type": observation.link_type if observation else "caller_document",
            "discovery_provider": observation.discovery_provider if observation else None,
            "publisher_label": observation.publisher_label if observation else None,
            "captured_at": source.captured_at,
            "reported_publication": observation.published_at.model_dump(mode="json")
                if observation and observation.published_at else None,
            "provider_seen_at": observation.provider_seen_at.model_dump(mode="json")
                if observation and observation.provider_seen_at else None,
            "event_occurrence_at": None,
        })
    return rows


def _claim_table(graph, news, assessment, revision, citations, discovery):
    by_source = {r["source_revision_id"]: r for r in citations}
    anchors = {a.evidence_id: a for a in graph.evidence}
    assessments = {a["claim_id"]: a for a in assessment["assessments"]}
    impacts = {r["claim_id"]: r for r in revision["affected_claims"]}
    events = defaultdict(set)
    for event in _event_report(news).get("events", ()):
        for member in event["members"]:
            events[member["observation_id"]].add(event["revision_id"])

    def refs(source_ids):
        return sorted(by_source[s]["citation_id"] for s in source_ids)

    rows = []
    for claim in graph.claims:
        origin = anchors[claim.origin_evidence_id]
        cite = by_source[origin.source_revision_id]
        assessed = assessments[claim.claim_id]
        impact = impacts.get(claim.claim_id)
        directional = assessed["supporting_source_revision_ids"] + assessed["contradicting_source_revision_ids"]
        missing = ["semantic_evidence_assessment_not_performed", "independence_not_established"]
        if not directional:
            missing.append("checked_directional_document_relation_missing")
        if not assessed["source_kind_counts"]["primary_document"]:
            missing.append("primary_document_directional_relation_missing")
        if assessed["freshness_status"] in ("unknown", "not_assessed", "stale"):
            missing.append("freshness_" + assessed["freshness_status"])
        if not any((claim.scope.geography, claim.scope.period_start, claim.scope.period_end, claim.scope.qualifiers)):
            missing.append("explicit_claim_scope_missing")
        if impact:
            missing.append("declared_source_change_requires_review")
        matching_discovery = discovery is not None and discovery["claim_id"] == claim.claim_id
        if matching_discovery:
            missing.append("discovery_candidates_not_matched_to_claim")
        rows.append({
            "claim_id": claim.claim_id, "proposition_id": claim.proposition_id,
            "claim_parts": assessed["claim_text_parts"],
            "extraction_method": claim.extraction_method,
            "origin_evidence_id": claim.origin_evidence_id,
            "origin_source_revision_id": origin.source_revision_id,
            "origin_citation_id": cite["citation_id"],
            "origin_scope": cite["scope"],
            "event_candidate_revision_ids": sorted(events[cite["observation_id"]]),
            "evidence_direction_status": assessed["status"],
            "status_reason": assessed["status_reason"],
            "supporting_citation_ids": refs(assessed["supporting_source_revision_ids"]),
            "contradicting_citation_ids": refs(assessed["contradicting_source_revision_ids"]),
            "context_citation_ids": refs(assessed["context_source_revision_ids"]),
            "insufficient_citation_ids": refs(assessed["insufficient_source_revision_ids"]),
            "supporting_relation_ids": [r["relation_id"] for r in assessed["supporting_evidence_bundles"]],
            "contradicting_relation_ids": [r["relation_id"] for r in assessed["contradicting_evidence_bundles"]],
            "freshness_status": assessed["freshness_status"],
            "dependency_review_pair_count": assessed["dependency_review_pair_count"],
            "declared_change_ids": [c["change_id"] for c in impact["changes"]] if impact else [],
            "change_review_required": impact is not None,
            "discovery_report_id": discovery["report_id"] if matching_discovery else None,
            "missing_evidence": missing,
            "truth_verdict": None,
            "source_independence": "unknown",
        })
    return rows


def _assemble(news, composed, caller, discovery):
    graph, extraction, lineage, assessment, revision = composed
    citations = _source_citations(graph, news, caller)
    network = (news["network_performed"], discovery["network_performed"] if discovery else False)
    report = {
        "schema_version": 1, "method": _METHOD,
        "query": news["query"], "graph_as_of": graph.as_of,
        "as_of": max((graph.as_of, discovery["as_of"]), key=datetime.fromisoformat) if discovery else graph.as_of,
        "news_status": news["status"],
        "news": news,
        "graph": graph.model_dump(mode="json"),
        # Preserve the complete V5.02 receipt so its fingerprint is replayable.
        "extraction": extraction,
        "lineage": lineage, "assessment": assessment, "source_changes": revision,
        "discovery": discovery, "source_citations": citations,
        "claim_table": _claim_table(graph, news, assessment, revision, citations, discovery),
        "network_performed": True if True in network else None if None in network else False,
        "paid_services_used": False, "semantic_verification": "not_performed",
        "source_authentication": "not_performed", "source_independence": "unknown",
        "limitations": [
            "News samples, event candidates and extracted headline claims are not verified occurrences or evidence of demand.",
            "Caller evidence annotations are not automated semantic evaluation. Supported/contradicted are evidence-direction labels.",
            "Only supplied observations and permitted document representations are reviewed. Imported/context/caller scope is not query relevance.",
            "Publication, provider-seen and capture timestamps are not event occurrence timestamps; no occurrence time is inferred.",
            "Discovery and third-party fact-check metadata remain candidates; no automatic evidence relations or verdicts.",
            "Declared corrections flag review without rewriting past or current assessments.",
            "Public, non-sensitive inputs and retention rights are required. Recognizable credential/contact patterns are rejected, not general DLP.",
            "Fingerprints detect changes to representations, not authenticity. Independent real-world evaluation remains required.",
        ],
    }
    _public_projection(report)
    report["report_id"] = _digest(report)
    return report


async def investigate_claims(
    phrase, *, news_sources=DEFAULT_SOURCES, days=3, limit=10,
    execute_news=False, extract_limit=0, imported_batches=(), timeline_as_of=None,
    caller_graph=None, document_texts=None, policies=(), links=(), ownership_hints=(),
    changes=(), previous_assessment=None, discovery_claim_id=None, record_queries=(),
    discovery_news_phrase=None, review_captures=(), permit_review_metadata=False,
    execute_discovery=False, cache=None,
):
    """Plan-first V4/V5 investigation; one explicitly selected V5.04 claim.

    Caller graph annotations must refer to already known source/claim IDs.
    Newly fetched observations can be annotated on a later invocation. No
    query is generated from source text, no retries, and no new transports.
    """
    if type(execute_news) is not bool or type(execute_discovery) is not bool:
        raise ValueError("Explicit execution booleans required")
    if type(extract_limit) is not int or not 0 <= extract_limit <= 2 or (extract_limit and not execute_news):
        raise ValueError("Invalid extraction execution budget")
    if discovery_claim_id is None and (record_queries or discovery_news_phrase is not None
                                      or review_captures or execute_discovery):
        raise ValueError("Explicit discovery claim selection required")
    if execute_discovery and not record_queries and discovery_news_phrase is None:
        raise ValueError("Discovery execution requires an explicit source query")
    if execute_news and not news_sources:
        raise ValueError("News execution requires an explicit source selection")
    _public_projection([phrase, discovery_news_phrase])
    caller = _caller_graph(caller_graph)

    # Plan and replay imports before any network operation; validate caller
    # annotations, review permissions and worst-case combined graph capacity.
    news_args = dict(sources=news_sources, days=days, limit=limit, imported_batches=imported_batches,
                     timeline_as_of=timeline_as_of, cache=cache)
    plan = await investigate_news(phrase, **news_args)
    composed = _compose(plan, caller, document_texts, policies, links, ownership_hints,
                        changes, previous_assessment)
    graph = composed[0]
    reserve = sum(r["source"] != "gdelt_timeline" for r in plan["source_receipts"]) * limit if execute_news else 0
    if (len(graph.sources) + reserve > MAX_SOURCES or len(graph.claims) + reserve > MAX_CLAIMS
            or len(graph.evidence) + reserve > MAX_EVIDENCE):
        raise ValueError("Combined investigation graph capacity exceeded")

    async def discover(target_graph, execute):
        if discovery_claim_id is None:
            return None
        return await discover_claim_evidence(
            target_graph, claim_id=discovery_claim_id, queries=record_queries,
            news_phrase=discovery_news_phrase, review_captures=review_captures,
            permit_review_metadata=permit_review_metadata, execute=execute, cache=cache,
        )

    candidate_plan = await discover(graph, False)
    preflight = _assemble(plan, composed, caller, candidate_plan)
    if not execute_news and not execute_discovery:
        return preflight
    if execute_news:
        # Keep the planned GDELT window fixed during the actual request.
        gdelt = next((r["scope"]["as_of"] for r in plan["source_receipts"]
                      if r["source"].startswith("gdelt_")), None)
        news_args["timeline_as_of"] = gdelt
        news = await investigate_news(phrase, execute=True, extract_limit=extract_limit, **news_args)
        composed = _compose(news, caller, document_texts, policies, links, ownership_hints,
                            changes, previous_assessment)
        graph = composed[0]
    else:
        news = plan
    # Check all newly retained public output before any further source calls.
    _assemble(news, composed, caller, None)
    discovery = await discover(graph, execute_discovery) if execute_news or execute_discovery else candidate_plan
    return _assemble(news, composed, caller, discovery)


def format_claim_investigation_markdown(report):
    """Render a bounded investigation as inert Markdown, not active source markup."""
    if not isinstance(report, dict) or report.get("method") != _METHOD:
        raise ValueError("Expected integrated claim investigation")
    if report.get("report_id") != _digest({k: v for k, v in report.items() if k != "report_id"}):
        raise ValueError("Investigation fingerprint mismatch")
    _public_projection(report)
    lines = ["# Evidence investigation", "", "Query: " + _md(report["query"]),
             "News collection: " + _md(report["news_status"]),
             "Graph cutoff: " + _md(report["graph_as_of"]),
             "Semantic verification: not performed.", "", "## Source outcomes", ""]
    for receipt in report["news"]["source_receipts"]:
        lines.append("- " + _md(receipt["source"]) + ": " + _md(receipt["status"])
                     + (" (" + _md(receipt["reason"]) + ")" if receipt["reason"] else ""))
    lines.extend(["", "## Claims and evidence direction", "",
                  "| Claim decomposition (unverified) | Direction (annotation only) | Origin | Supports | Contradicts | Missing evidence / review |",
                  "| --- | --- | --- | --- | --- | --- |"])
    for row in report["claim_table"]:
        parts = row["claim_parts"]
        text = " ".join(parts[k] for k in ("subject", "predicate", "object"))
        scope = parts["scope"]
        labels = ["polarity: " + parts["polarity"], "modality: " + parts["modality"],
                  "attribution: " + (parts["attribution"] or "not supplied")]
        for key in ("geography", "period_start", "period_end"):
            if scope[key] is not None:
                labels.append(key.replace("_", " ") + ": " + scope[key])
        if scope["qualifiers"]:
            labels.append("qualifiers: " + ", ".join(scope["qualifiers"]))
        lines.append("| " + " | ".join(_md(x) for x in (
            text + " (" + "; ".join(labels) + ")",
            row["evidence_direction_status"], row["origin_citation_id"],
            ", ".join(row["supporting_citation_ids"]) or "none",
            ", ".join(row["contradicting_citation_ids"]) or "none",
            ", ".join(row["missing_evidence"]),
        )) + " |")
    if not report["claim_table"]:
        lines.append("\nNo claim candidates or caller annotations. This is not a finding of falsehood or absence.")
    lines.extend(["", "## Original citations and reported timeline", ""])
    for cite in report["source_citations"]:
        lines.append("- " + _md(cite["citation_id"]) + ": " + _md(cite["title"]) + " (" + _md(", ".join(cite["scope"])) + ")")
        lines.append("  URL: " + _md(cite["url"]))
        lines.append("  Publication: " + _md((cite["reported_publication"] or {}).get("value", "unknown"))
                     + "; provider seen: " + _md((cite["provider_seen_at"] or {}).get("value", "unknown"))
                     + "; capture: " + _md(cite["captured_at"] or "unknown") + "; occurrence: unknown")
    lines.extend(["", "## Declared source changes (review, not revised verdicts)", ""])
    for change in report["source_changes"]["change_ledger"]:
        lines.append("- " + _md(change["announced_at"]) + ": " + _md(change["change_type"])
                     + "; notice URL: " + _md(change["notice_url"]))
    if report["discovery"] is not None:
        lines.extend(["", "## Discovery candidates (not matched evidence)", ""])
        for receipt in report["discovery"]["official_record_receipts"]:
            lines.append("- " + _md(receipt["source"]) + ": " + _md(receipt["status"]))
            for record in receipt["records"]:
                lines.append("  Record URL: " + _md(record["record_url"]))
        for receipt in report["discovery"]["imported_review_receipts"]:
            for review in receipt["reviews"]:
                lines.append("- " + _md(review["review_publisher"]) + ": " + _md(review["review_url"]))
        reporting = report["discovery"]["reporting_candidates"]
        if reporting:
            for cite in reporting["citations"]:
                lines.append("- " + _md(cite["title"]) + ": " + _md(cite["url"]))
    lines.extend(["", "## Limitations", ""])
    lines.extend("- " + _md(limitation) for limitation in report["limitations"])
    return "\n".join(lines) + "\n"
