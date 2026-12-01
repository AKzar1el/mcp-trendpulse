"""V7.04 local digest, revision and retention integration regressions."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from mcp_trendpulse import intelligence_trend_monitor as monitor
from mcp_trendpulse import news_intelligence_investigate as news
from mcp_trendpulse.claim_intelligence_graph import AtomicClaim, ClaimEvidenceGraph, build_claim_graph
from mcp_trendpulse.intelligence_trend_monitor_updates import (
    format_watch_digest_markdown, review_watch_updates,
)
from mcp_trendpulse.news_intelligence_schema import _digest, parse_news_capture

from tests.test_claim_intelligence_changes import make_graph, prior_graph
from tests.test_intelligence_trend_monitor import clock, evaluate, retain, setup, signal, stamp


def review(store, rule_id, db, **kwargs):
    return review_watch_updates(store, rule_id, history_path=db, **kwargs)


def test_preview_local_trigger_record_and_restart_dedup(tmp_path, monkeypatch):
    db, path, store, rid = setup(tmp_path, monkeypatch)
    first = evaluate(store, rid, db)
    state = store.get(rid)
    assert len(first["event"]["window_refs"]) == 4
    before, source_before = path.read_bytes(), db.read_bytes()
    r = review(store, rid, db)
    assert [x["kind"] for x in r["updates"]] == ["trend_local_trigger"]
    assert path.read_bytes() == before and not r["recorded"]
    assert r == review(store, rid, db)
    assert r["digest_id"] == _digest({k:v for k,v in r.items() if k != "digest_id"})
    saved = review(store, rid, db, record=True)
    assert saved["recorded"] and not saved["outbound_sent"]
    assert store.get(rid) == state and db.read_bytes() == source_before
    again = review(monitor.PersistentWatchStore(path), rid, db, record=True)
    assert not again["recorded"] and not again["updates"] and again["already_recorded_count"] == 1
    assert len(store.events(rid)) == 2


def test_late_revision_of_rolled_out_trigger_window(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    first = evaluate(store, rid, db)
    review(store, rid, db, record=True)
    for day in range(4, 9):
        retain(db, [signal(day, 20)], day+1, monkeypatch)
    assert evaluate(store, rid, db)["status"] == "rearmed"
    state = store.get(rid)
    retain(db, [signal(0, 100, capture=10)], 10, monkeypatch)
    r = review(store, rid, db, record=True)
    corrections = [x for x in r["updates"] if x["kind"] == "trend_revision_review"]
    assert len(corrections) == 1
    c = corrections[0]["details"]
    assert c["original_event_id"] == first["event"]["event_id"]
    assert c["changed_periods"][0]["later_local_ingestion_observed"]
    assert c["original_decision_rewritten"] is False
    assert store.get(rid) == state
    retain(db, [signal(0, 100, capture=11)], 11, monkeypatch)
    assert not review(store, rid, db, record=True)["recorded"]


def test_revision_before_first_digest_suppresses_original_trigger(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    evaluate(store, rid, db)
    retain(db, [signal(3, 80, capture=5)], 5, monkeypatch)
    r = review(store, rid, db)
    assert [x["kind"] for x in r["updates"]] == ["trend_revision_review"]
    assert r["current_trend_evidence"]["status"] == "conflicting_revisions"
    assert not r["monitor_trigger_state_rewritten"]


def test_missing_old_window_not_correction_or_positive_trigger(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    evaluate(store, rid, db)
    alternate = tmp_path/"alternate.sqlite3"
    retain(alternate, [signal(d, 20) for d in range(4, 8)], 8, monkeypatch)
    r = review(store, rid, alternate)
    assert not r["updates"]
    assert r["trend_window_review_counts"] == {"original_window_incomplete_or_expired": 1}


def test_legacy_event_window_unknown_and_no_reconstruction(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    event = evaluate(store, rid, db)["event"]
    with store._db(write=True) as conn:
        conn.execute("DELETE FROM monitor_events")
        event.pop("event_id")
        event.pop("window_refs")
        event.pop("event_kind")
        monitor._insert_event(conn, event)
    r = review(store, rid, db)
    assert not r["updates"] and r["trend_window_review_counts"] == {"original_window_not_available": 1}


def test_bounded_digest_batch_and_shared_budget_rollback(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch, cooldown_days=1)
    evaluate(store, rid, db)
    for d, v in [(4, 10), (5, 10), (6, 50)]:
        retain(db, [signal(d, v)], d+1, monkeypatch)
        evaluate(store, rid, db)
    assert len([e for e in store.events(rid) if e["status"] == "triggered_local"]) == 2
    r = review(store, rid, db, record=True, max_items=1)
    assert r["pending_update_count"] == 2 and r["additional_pending_count"] == 1
    monkeypatch.setattr(monitor, "MAX_EVENTS_PER_RULE_DAY", 2)
    before = store.events(rid)
    with pytest.raises(ValueError, match="daily recorded evaluation budget"):
        review(store, rid, db, record=True, max_items=1)
    assert store.events(rid) == before
    clock(monkeypatch, 8)
    assert review(store, rid, db, record=True, max_items=1)["recorded"]
    assert not review(store, rid, db, record=True)["recorded"]


def test_concurrent_digest_record_once_and_expiry(tmp_path, monkeypatch):
    db, path, store, rid = setup(tmp_path, monkeypatch)
    evaluate(store, rid, db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: review(monitor.PersistentWatchStore(path), rid, db, record=True), range(2)))
    assert sum(x["recorded"] for x in results) == 1
    clock(monkeypatch, 34)
    with pytest.raises(ValueError, match="expired"):
        review(store, rid, db)
    assert store.prune_expired() == 1


async def news_report(monkeypatch, day, title="Python release reported", *, url="1", query="python", empty=False):
    monkeypatch.setattr(news, "_now", lambda: datetime.fromisoformat(stamp(day)))
    batch = parse_news_capture(json.dumps([] if empty else [{
        "title": title, "url": "https://news.google.com/rss/articles/" + url,
        "publish_date": "2026-11-02T10:00:00Z", "meta_site_name": "Example publisher",
        "meta_data": {"content_level": "rss_headline_only", "source": "google_news_rss"},
    }]).encode(), provider="google_news_rss", captured_at=stamp(day))
    return await news.investigate_news(query, sources=(), imported_batches=[batch])


@pytest.mark.asyncio
async def test_news_membership_recapture_revision_and_external_rights(tmp_path, monkeypatch):
    db, path, store, rid = setup(tmp_path, monkeypatch)
    previous = await news_report(monkeypatch, 4)
    state = store.get(rid)
    r = review(store, rid, db, news_report=previous)
    assert [x["kind"] for x in r["updates"]] == ["news_event_candidate_update"]
    assert r["updates"][0]["details"]["members"][0]["scope"] == ["imported_unscoped"]
    before = path.read_bytes()
    with pytest.raises(ValueError, match="source-specific"):
        review(store, rid, db, news_report=previous, record=True)
    assert path.read_bytes() == before
    rights = {"news:google_news_rss": "https://example.org/news-terms"}
    args = {"record": True, "permit_external_metadata": True, "external_rights": rights}
    saved = review(store, rid, db, news_report=previous, **args)
    assert saved["record_event"]["external_rights_reference_sha256"] == {
        "news:google_news_rss": _digest(rights["news:google_news_rss"]),
    }
    clock(monkeypatch, 5)
    recapture = await news_report(monkeypatch, 5)
    assert not review(store, rid, db, news_report=recapture, **args)["updates"]
    revised = await news_report(monkeypatch, 5, title="Python release report revised")
    r = review(store, rid, db, news_report=revised, previous_news_report=previous, **args)
    assert {x["kind"] for x in r["updates"]} == {"news_report_revision_review", "news_event_candidate_update"}
    assert r["updates"][0]["kind"] == "news_report_revision_review"
    assert "Python release" not in json.dumps(store.events(rid))
    assert store.get(rid) == state
    markdown = format_watch_digest_markdown(r)
    assert "Local watch digest (not sent)" in markdown and "Python release report revised" in markdown


@pytest.mark.asyncio
async def test_news_absence_and_scope_not_false_retraction(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    prior = await news_report(monkeypatch, 4)
    clock(monkeypatch, 5)
    current = await news_report(monkeypatch, 5, empty=True)
    r = review(store, rid, db, news_report=current, previous_news_report=prior)
    assert not r["updates"]
    assert r["news_receipt"]["prior_only_article_count"] == 1
    assert not r["news_receipt"]["absence_means_deleted_or_retracted"]
    unrelated = await news_report(monkeypatch, 5, query="other")
    with pytest.raises(ValueError, match="exactly match"):
        review(store, rid, db, news_report=unrelated)
    with pytest.raises(ValueError, match="newer"):
        review(store, rid, db, news_report=prior, previous_news_report=current)


@pytest.mark.asyncio
async def test_news_tampered_receipt_and_future_rejected(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    r = await news_report(monkeypatch, 4)
    r["citations"][0]["title"] = "Changed report"
    r["run_id"] = _digest({k:v for k,v in r.items() if k != "run_id"})
    with pytest.raises(ValueError, match="citation"):
        review(store, rid, db, news_report=r)
    future = await news_report(monkeypatch, 6)
    with pytest.raises(ValueError, match="cutoff"):
        review(store, rid, db, news_report=future)


def test_claim_checked_correction_notice_and_source_specific_rights(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    graph, claim, old, notice, new, supporting, change = make_graph()
    earlier = prior_graph(graph, claim, old, supporting)
    clock(monkeypatch, 27)
    kwargs = {"claim_graph": graph, "previous_claim_graph": earlier,
              "claim_ids": [claim.claim_id], "source_changes": [change]}
    r = review(store, rid, db, **kwargs)
    assert [x["kind"] for x in r["updates"]] == ["claim_source_change_review"]
    assert r["updates"][0]["details"]["claim_status_rewritten"] is False
    with pytest.raises(ValueError, match="source-specific"):
        review(store, rid, db, record=True, permit_external_metadata=True, **kwargs)
    rights = {"claim:"+s.source_revision_id: "https://example.org/terms" for s in graph.sources}
    r = review(store, rid, db, record=True, permit_external_metadata=True, external_rights=rights, **kwargs)
    assert r["recorded"]
    assert not review(store, rid, db, record=True, **kwargs)["updates"]
    assert "Correction notice" not in json.dumps(store.events(rid))
    assert not r["monitor_trigger_state_rewritten"]


def test_claim_direction_initial_and_invalid_selection(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    graph, claim, *_ = make_graph()
    clock(monkeypatch, 27)
    r = review(store, rid, db, claim_graph=graph, claim_ids=[claim.claim_id])
    assert [x["kind"] for x in r["updates"]] == ["claim_direction_review"]
    assert r["updates"][0]["details"]["semantic_verification"] == "not_performed"
    assert r["claim_receipt"]["scope"] == "explicit_caller_selection"
    with pytest.raises(ValueError, match="explicit distinct"):
        review(store, rid, db, claim_graph=graph, claim_ids=[])
    bad = ClaimEvidenceGraph.model_construct(**{**graph.model_dump(), "graph_id": "a"*64})
    with pytest.raises(ValueError):
        review(store, rid, db, claim_graph=bad, claim_ids=[claim.claim_id])


def test_digest_clock_and_event_budget_shared_with_monitor(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    evaluate(store, rid, db)
    clock(monkeypatch, 5)
    review(store, rid, db, record=True)
    clock(monkeypatch, 4)
    with pytest.raises(ValueError, match="backward"):
        evaluate(store, rid, db)
    with pytest.raises(ValueError, match="backward"):
        review(store, rid, db)


def test_recorded_correction_suppresses_original_even_if_revision_disappears(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    first = evaluate(store, rid, db)["event"]
    retain(db, [signal(3, 80, capture=5)], 5, monkeypatch)
    revised = review(store, rid, db, record=True)
    ref = revised["record_event"]["updates"][0]["references"]
    assert ref == {"original_event_id": first["event_id"]}
    alternative = tmp_path/"alternative.sqlite3"
    retain(alternative, [signal(d, v) for d, v in enumerate([10, 10, 20, 20])], 6, monkeypatch)
    r = review(store, rid, alternative, record=True)
    assert not r["recorded"] and not r["updates"]
    assert r["trend_window_review_counts"]["prior_revision_review_recorded"] == 1
    assert store.get(rid)["state"]["phase"] == "active"


def test_claim_direction_change_and_prior_only_claims_not_retracted(tmp_path, monkeypatch):
    db, _, store, rid = setup(tmp_path, monkeypatch)
    graph, claim, old, _, _, supporting, _ = make_graph()
    prior_only = AtomicClaim(subject="Acme", predicate="produced", object="20 units",
                             polarity="affirmed", modality="allegation",
                             origin_evidence_id=old[1].evidence_id)
    earlier = build_claim_graph(
        as_of="2026-11-27T12:00:00Z", sources=[old[0], supporting[0]], evidence=[old[1], supporting[1]],
        claims=[claim, prior_only], relations=graph.relations,
        document_texts={old[0].source_revision_id: old[2], supporting[0].source_revision_id: supporting[2]},
    )
    current = build_claim_graph(
        as_of=graph.as_of, sources=[old[0]], evidence=[old[1]], claims=[claim], relations=[],
        document_texts={old[0].source_revision_id: old[2]},
    )
    clock(monkeypatch, 27)
    r = review(store, rid, db, claim_graph=current, previous_claim_graph=earlier, claim_ids=[claim.claim_id])
    assert len(r["updates"]) == 1
    update = r["updates"][0]
    assert update["kind"] == "claim_direction_review"
    assert update["details"]["previous"]["direction_status"] == "supported"
    assert update["details"]["current"]["direction_status"] != "supported"
    assert set(update["required_external_rights"]) == {
        "claim:"+old[0].source_revision_id, "claim:"+supporting[0].source_revision_id,
    }
    assert r["claim_receipt"]["prior_only_claim_count"] == 1
    assert not r["claim_receipt"]["prior_only_claims_mean_retracted"]
    assert not r["claim_receipt"]["prior_assessment_used_for_notice_review"]
