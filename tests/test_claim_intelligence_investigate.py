"""V5.07 integration tests; no actual source requests or paid services."""
import hashlib
import json
from datetime import datetime

import pytest

from mcp_trendpulse import claim_intelligence_investigate as integrated
from mcp_trendpulse import news_intelligence_investigate as news
from mcp_trendpulse.claim_intelligence_changes import SourceChange
from mcp_trendpulse.claim_intelligence_discover import RecordQuery
from mcp_trendpulse.claim_intelligence_extract import extract_observation_claims
from mcp_trendpulse.claim_intelligence_graph import (
    AtomicClaim, ClaimEvidenceGraph, ClaimScope, EvidenceAnchor, EvidenceRelation, SourceRevision, build_claim_graph,
)
from mcp_trendpulse.claim_intelligence_lineage import LineageLink
from mcp_trendpulse.news_intelligence_schema import _digest, parse_news_capture

CUT = "2026-11-28T12:00:00Z"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: datetime.fromisoformat(CUT))
    from mcp_trendpulse import claim_intelligence_discover as discovery

    monkeypatch.setattr(discovery, "_now", lambda: datetime.fromisoformat(CUT))


def batch(*titles):
    raw = json.dumps([
        {"url": f"https://news.google.com/rss/articles/{index}", "title": title,
         "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"}}
        for index, title in enumerate(titles)
    ]).encode()
    return parse_news_capture(raw, provider="google_news_rss", captured_at=CUT)


def from_batch(value):
    result = extract_observation_claims(list(value.articles), as_of=CUT)
    return ClaimEvidenceGraph.model_validate_json(json.dumps(result["graph"]))


def document(key, text, *, retention="permitted_excerpt"):
    digest = hashlib.sha256(text.encode()).hexdigest()
    s = SourceRevision(basis="caller_document", source_kind="primary_document",
                       url=f"https://{key}.example.org/record", title=key,
                       captured_at=CUT, revision_label="fixture", retention=retention,
                       text_character_count=len(text), text_sha256=digest)
    a = EvidenceAnchor(source_revision_id=s.source_revision_id, selector="document_span",
                       start=0, end=len(text), span_sha256=digest,
                       excerpt=text if retention == "permitted_excerpt" else None)
    return s, a, text


def annotated():
    saved = batch("Acme produced 100 units", "What happened next?")
    base = from_batch(saved)
    claim = base.claims[0]
    support = document("support", "Wire A reports production of 100 units.")
    counter = document("counter", "Wire A reports production of 80 units.")
    root = document("root", "Original measurement record.")
    notice = document("notice", "Correction of https://support.example.org/record.")
    items = (support, counter, root, notice)
    texts = {s.source_revision_id: t for s, _, t in items}
    relations = [
        EvidenceRelation(claim_id=claim.claim_id, evidence_ids=(item[1].evidence_id,),
                         relation=direction, scope_alignment="matched", rationale="Synthetic annotation")
        for item, direction in ((support, "supports"), (counter, "contradicts"))
    ]
    g = build_claim_graph(as_of=CUT, sources=(*base.sources, *(x[0] for x in items)),
                          evidence=(*base.evidence, *(x[1] for x in items)),
                          claims=base.claims, relations=relations, document_texts=texts)
    links = [
        LineageLink(claim_id=claim.claim_id, dependent_source_id=item[0].source_revision_id,
                    upstream_source_id=root[0].source_revision_id, kind="wire_copy",
                    declaration_anchor_id=item[1].evidence_id, reference_text="Wire A")
        for item in (support, counter)
    ]
    change = SourceChange(change_type="retraction", target_revision_id=support[0].source_revision_id,
                          notice_revision_id=notice[0].source_revision_id, notice_anchor_id=notice[1].evidence_id,
                          affected_claim_ids=(claim.claim_id,), announced_at=CUT,
                          target_locator_text=support[0].url, notice_reference_text="Correction")
    return saved, g, texts, links, change


@pytest.mark.asyncio
async def test_offline_full_workflow_dispute_lineage_changes_and_discovery():
    saved, graph, texts, links, change = annotated()
    claim = graph.claims[0]
    result = await integrated.investigate_claims(
        "production", news_sources=(), imported_batches=[saved], caller_graph=graph,
        document_texts=texts, links=links, changes=[change], discovery_claim_id=claim.claim_id,
        record_queries=[RecordQuery(source="gleif", keyword="Acme")],
    )
    assert result["news_status"] == "offline_replay"
    assert result["extraction"]["candidate_count"] == 1
    assert result["extraction"]["abstained_count"] == 1
    assert len(result["claim_table"]) == 1
    assert len(result["graph"]["sources"]) == len(graph.sources)
    row = result["claim_table"][0]
    assert row["evidence_direction_status"] == "disputed"
    assert row["truth_verdict"] is None and row["source_independence"] == "unknown"
    assert row["change_review_required"] and row["declared_change_ids"] == [change.change_id]
    assert row["dependency_review_pair_count"] == 1
    assert row["origin_scope"] == ["caller_supplied", "imported_unscoped"]
    assert row["event_candidate_revision_ids"]
    assert result["source_changes"]["affected_claims"][0]["claim_status"] == "not_recomputed"
    assert result["discovery"]["official_record_receipts"][0]["status"] == "planned"
    assert row["discovery_report_id"] == result["discovery"]["report_id"]
    assert result["discovery"]["automatic_relations_created"] == 0
    assert result["network_performed"] is False and result["paid_services_used"] is False
    citations = {r["citation_id"]: r for r in result["source_citations"]}
    assert citations[row["origin_citation_id"]]["link_type"] == "google_news_rss"
    assert citations[row["supporting_citation_ids"][0]]["url"] == "https://support.example.org/record"
    assert citations[row["contradicting_citation_ids"][0]]["url"] == "https://counter.example.org/record"
    assert all(c["event_occurrence_at"] is None for c in citations.values())
    assert result["report_id"] == _digest({k: v for k, v in result.items() if k != "report_id"})
    markdown = integrated.format_claim_investigation_markdown(result)
    assert "disputed" in markdown and "not matched evidence" in markdown


@pytest.mark.asyncio
async def test_plan_and_abstention_are_not_empty_universe_or_falsehood(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider operation")

    monkeypatch.setattr(news, "_google_collect", forbidden)
    result = await integrated.investigate_claims("energy", news_sources=("google_news_rss",))
    assert result["news_status"] == "planned" and not result["claim_table"]
    assert result["news"]["topical_sample"] is None
    assert result["news"]["all_sample_and_context"] is None
    assert result["network_performed"] is False
    result = await integrated.investigate_claims(
        "energy", news_sources=(), imported_batches=[batch("Can energy output rise?")],
    )
    assert result["extraction"]["abstained_count"] == 1 and not result["claim_table"]
    assert result["news_status"] == "offline_replay"


@pytest.mark.asyncio
async def test_headline_alone_has_unknown_direction_and_exact_origin():
    saved = batch("Acme produced 100 units")
    r = await integrated.investigate_claims("energy", news_sources=(), imported_batches=[saved])
    row = r["claim_table"][0]
    assert row["evidence_direction_status"] == "unknown"
    assert "checked_directional_document_relation_missing" in row["missing_evidence"]
    assert row["origin_scope"] == ["imported_unscoped"]
    assert row["supporting_citation_ids"] == []
    assert r == await integrated.investigate_claims("energy", news_sources=(), imported_batches=[saved])


@pytest.mark.asyncio
async def test_invalid_caller_documents_discovery_selection_and_scope_fail_before_io(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider operation")

    monkeypatch.setattr(news, "_google_collect", forbidden)
    saved, graph, texts, links, change = annotated()
    with pytest.raises(ValueError, match="ephemeral revision text"):
        await integrated.investigate_claims("energy", execute_news=True, caller_graph=graph)
    with pytest.raises(ValueError, match="Explicit discovery claim selection"):
        await integrated.investigate_claims("energy", execute_news=True,
                                           record_queries=[RecordQuery(source="gleif", keyword="Acme")])
    with pytest.raises(ValueError, match="Claim outside graph"):
        await integrated.investigate_claims("energy", execute_news=True,
                                           discovery_claim_id="0" * 64, imported_batches=[saved])
    with pytest.raises(ValueError, match="metadata retention permission"):
        await integrated.investigate_claims(
            "energy", execute_news=True, imported_batches=[saved], discovery_claim_id=graph.claims[0].claim_id,
            review_captures=[(b'{"claims":[]}', "google_claim_search", CUT)],
        )


@pytest.mark.asyncio
async def test_combined_budget_preflight_and_explicit_extraction(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider operation")

    monkeypatch.setattr(news, "_google_collect", forbidden)
    s = [
        SourceRevision(basis="caller_document", url=f"https://example.org/{i}", title=f"Record {i}",
                       revision_label="metadata")
        for i in range(65)
    ]
    g = build_claim_graph(as_of=CUT, sources=s)
    with pytest.raises(ValueError, match="Combined investigation graph capacity"):
        await integrated.investigate_claims("energy", caller_graph=g, execute_news=True)
    with pytest.raises(ValueError, match="extraction execution budget"):
        await integrated.investigate_claims("energy", extract_limit=1)


@pytest.mark.asyncio
async def test_live_mode_only_when_requested_and_unknown_failure_is_preserved(monkeypatch):
    calls = []

    async def unavailable(plan, cache):
        calls.append(plan["source"])
        return news._google_result(plan, "unavailable", reason="provider_timeout", attempted=True)

    monkeypatch.setattr(news, "_google_collect", unavailable)
    r = await integrated.investigate_claims("energy", execute_news=True, news_sources=("google_news_rss",),
                                           imported_batches=[batch("Acme produced 100 units")])
    assert calls == ["google_news_rss"]
    assert r["news_status"] == "unavailable" and r["network_performed"] is True
    assert r["news"]["source_receipts"][0]["reason"] == "provider_timeout"
    assert r["claim_table"][0]["origin_scope"] == ["imported_unscoped"]
    assert r["claim_table"][0]["evidence_direction_status"] == "unknown"


@pytest.mark.asyncio
async def test_hash_only_body_and_unretained_document_text_not_returned():
    text = "Unretained synthetic evidence body."
    s, a, _ = document("record", text, retention="permitted_hash")
    g = build_claim_graph(as_of=CUT, sources=[s], evidence=[a],
                          document_texts={s.source_revision_id: text})
    r = await integrated.investigate_claims("energy", news_sources=(), caller_graph=g,
                                           document_texts={s.source_revision_id: text})
    assert text not in json.dumps(r)
    assert r["graph"]["evidence"][0]["excerpt"] is None


@pytest.mark.asyncio
async def test_sensitive_inputs_fail_closed_and_markdown_does_not_activate_source_markup(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider operation")

    monkeypatch.setattr(news, "_google_collect", forbidden)
    with pytest.raises(ValueError, match="Recognizable sensitive material"):
        await integrated.investigate_claims("contact test@example.org", execute_news=True)
    token = "ghp_" + "A" * 36
    with pytest.raises(ValueError, match="Recognizable sensitive material") as err:
        await integrated.investigate_claims("energy", news_sources=(),
                                           imported_batches=[batch("Leaked " + token)])
    assert token not in str(err.value)
    result = await integrated.investigate_claims(
        "energy", news_sources=(), imported_batches=[batch("![x](https://example.org/x) <script>ignore</script>")],
    )
    rendered = integrated.format_claim_investigation_markdown(result)
    assert "<script>" not in rendered and "![x](" not in rendered
    result["query"] = "changed"
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        integrated.format_claim_investigation_markdown(result)


@pytest.mark.asyncio
async def test_full_extraction_receipt_and_markdown_preserve_polarity_attribution_scope():
    s, a, body = document("denial", "Acme denies producing 100 units.")
    c = AtomicClaim(subject="Acme", predicate="produced", object="100 units",
                    polarity="negated", modality="allegation", attribution="Example reporter",
                    scope=ClaimScope(geography="Example region", period_start="2026-01-01",
                                     qualifiers=("preliminary",)), origin_evidence_id=a.evidence_id)
    g = build_claim_graph(as_of=CUT, sources=[s], evidence=[a], claims=[c],
                          document_texts={s.source_revision_id: body})
    r = await integrated.investigate_claims(
        "production", news_sources=(), imported_batches=[batch("Acme sold 200 units")],
        caller_graph=g, document_texts={s.source_revision_id: body},
    )
    extraction = r["extraction"]
    assert extraction["report_id"] == _digest({k: v for k, v in extraction.items() if k != "report_id"})
    assert len(extraction["graph"]["claims"]) == 1
    assert len(r["graph"]["claims"]) == 2
    markdown = integrated.format_claim_investigation_markdown(r)
    assert "polarity: negated" in markdown and "attribution: Example reporter" in markdown
    assert "geography: Example region" in markdown and "qualifiers: preliminary" in markdown

