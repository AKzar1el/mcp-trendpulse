"""V7.03 manual typed monitoring state, budgets and recovery tests."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import pytest

from mcp_trendpulse import intelligence_trend_history as history
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse import intelligence_trend_monitor as monitor
from mcp_trendpulse.trend_watch import WatchStore

START = date(2026, 11, 1)


def stamp(day, hour=12):
    return (START+timedelta(days=day)).isoformat()+f"T{hour:02d}:00:00Z"


def clock(monkeypatch, day, hour=12):
    for module in (history, trend):
        monkeypatch.setattr(module, "_now", lambda: datetime.fromisoformat(stamp(day, hour)))


def signal(day, value, *, capture=None, coverage="observed", country="SI"):
    d = (START+timedelta(days=day)).isoformat()
    return {
        "schema_version": 1, "source_id": "wikimedia_pageviews",
        "source_url": "https://example.org/pageviews",
        "observed_at": stamp(day+1 if capture is None else capture), "published_at": None,
        "country": country, "language": "en", "raw_term": "python", "normalized_term": "python",
        "metric_type": "wikimedia_pageviews", "metric_unit": "pageviews",
        "period": {"start_date": d, "end_date": d, "granularity": "daily"},
        "value": value, "value_label": None, "coverage_status": coverage,
        "sampling_scope": "Exact source scope",
        "provenance": {"method": "official_api", "sampling_basis": "original comparable sample",
                       "source_record_id": None, "is_observed_search_query": False},
    }


def retain(path, rows, day, monkeypatch, hour=12):
    clock(monkeypatch, day, hour)
    r = trend.investigate_trend_signals(imported_signals=rows, as_of=stamp(day, hour))
    history.record_trend_history(r, path=path, rights={"wikimedia_pageviews": "https://example.org/terms"},
                                 permit_local_retention=True)


def setup(tmp_path, monkeypatch, values=(10, 10, 20, 20), **policy):
    db = tmp_path/"history.sqlite3"
    retain(db, [signal(d, v) for d, v in enumerate(values)], len(values), monkeypatch)
    path = tmp_path/"monitor.sqlite3"
    store = monitor.PersistentWatchStore(path)
    rule = monitor.MonitorRule.from_signal(signal(0, 10), window=2, max_age_days=3, **policy)
    result = store.create(rule, permit_local_metadata=True, rights_reference="https://example.org/terms")
    return db, path, store, result["rule_id"]


def evaluate(store, rule_id, db, *, record=True):
    return store.evaluate(rule_id, history_path=db, record=record)


def test_preview_restart_duplicate_and_metadata_only(tmp_path, monkeypatch):
    db, path, store, rule_id = setup(tmp_path, monkeypatch)
    before, history_before = path.read_bytes(), db.read_bytes()
    preview = evaluate(store, rule_id, db, record=False)
    assert preview["status"] == "triggered_local" and not preview["recorded"]
    assert preview["evidence"]["growth_pct"] == 100
    assert path.read_bytes() == before and not store.events(rule_id)
    first = evaluate(store, rule_id, db)
    assert first["recorded"] and first["phase_after"] == "active"
    reopened = monitor.PersistentWatchStore(path)
    duplicate = evaluate(reopened, rule_id, db)
    assert duplicate["status"] == "duplicate_evaluation" and not duplicate["recorded"]
    assert len(reopened.events(rule_id)) == 1
    assert reopened.get(rule_id)["state"]["last_status"] == "triggered_local"
    assert db.read_bytes() == history_before
    assert first["source_budget"]["provider_requests"] == 0 and not first["outbound_sent"]
    assert "growth_pct" not in json.dumps(reopened.events(rule_id))


def test_hysteresis_rearm_cooldown_and_new_trigger(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch, cooldown_days=3)
    assert evaluate(store, rule_id, db)["status"] == "triggered_local"
    for day, value, expected in ((4, 30, "active_condition"), (5, 10, "rearmed"),
                                 (6, 10, "below_threshold"), (7, 50, "triggered_local")):
        retain(db, [signal(day, value)], day+1, monkeypatch)
        assert evaluate(store, rule_id, db)["status"] == expected
    assert len(store.events(rule_id)) == 5
    assert store.get(rule_id)["state"]["phase"] == "active"


def test_cooldown_suppresses_reentry_until_later_evidence(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch, cooldown_days=7)
    assert evaluate(store, rule_id, db)["status"] == "triggered_local"
    for day, value, expected in ((4, 10, "rearmed"), (5, 10, "below_threshold"), (6, 50, "cooldown")):
        retain(db, [signal(day, value)], day+1, monkeypatch)
        assert evaluate(store, rule_id, db)["status"] == expected
    assert store.get(rule_id)["state"]["phase"] == "armed"
    clock(monkeypatch, 11)
    assert evaluate(store, rule_id, db)["status"] == "stale_evidence"
    assert store.get(rule_id)["state"]["phase"] == "armed"


def test_same_period_recapture_and_conflicting_revision(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "triggered_local"
    retain(db, [signal(3, 20, capture=5)], 5, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "duplicate_evaluation"
    retain(db, [signal(3, 80, capture=6)], 6, monkeypatch)
    r = evaluate(store, rule_id, db)
    assert r["status"] == "conflicting_revisions" and r["phase_after"] == "active"
    assert len(store.events(rule_id)) == 2


@pytest.mark.parametrize(("values", "status"), [
    ((0, 0, 20, 20), "zero_baseline"),
    ((0, 0, 0, 0), "zero_baseline"),
    ((10, 10), "insufficient_history"),
    ((20, 20, 20, 20), "below_threshold"),
])
def test_abstention_and_measured_zero(tmp_path, monkeypatch, values, status):
    db, _, store, rule_id = setup(tmp_path, monkeypatch, values)
    r = evaluate(store, rule_id, db)
    assert r["status"] == status and r["phase_after"] == "armed"
    assert not r["missing_values_imputed"]


def test_partial_gap_and_unmatched_scope(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch)
    retain(db, [signal(4, None, coverage="unavailable")], 5, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "incomplete_or_unsafe_evidence"
    retain(db, [signal(9, 20)], 10, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "incomplete_or_unsafe_evidence"
    retain(db, [signal(10, 20), signal(11, 20), signal(12, 20, country="GB")], 13, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "incomplete_or_unsafe_evidence"
    retain(db, [signal(13, 20)], 14, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "noncontiguous_evidence"


def test_opt_in_and_schema_isolation(tmp_path, monkeypatch):
    clock(monkeypatch, 5)
    path = tmp_path/"new.sqlite3"
    store = monitor.PersistentWatchStore(path)
    rule = monitor.MonitorRule.from_signal(signal(0, 10), max_age_days=3)
    with pytest.raises(ValueError, match="permission"):
        store.create(rule, rights_reference="https://example.org/terms")
    assert not path.exists()
    legacy = WatchStore(tmp_path/"legacy")
    legacy_rule = legacy.create(keyword="python", market="SI")
    with pytest.raises(ValueError, match="schema"):
        monitor.PersistentWatchStore(tmp_path/"legacy"/"watches.sqlite3").create(
            rule, rights_reference="https://example.org/terms", permit_local_metadata=True)
    assert legacy.get(legacy_rule.id) == legacy_rule


def test_expiry_duplicate_create_delete_and_prune(tmp_path, monkeypatch):
    clock(monkeypatch, 5)
    store = monitor.PersistentWatchStore(tmp_path/"monitor.sqlite3")
    rule = monitor.MonitorRule.from_signal(signal(0, 10), max_age_days=3)
    kwargs = {"permit_local_metadata": True, "rights_reference": "https://example.org/terms", "retention_days": 1}
    created = store.create(rule, **kwargs)
    clock(monkeypatch, 5, 13)
    assert store.create(rule, **kwargs) == created
    clock(monkeypatch, 6)
    with pytest.raises(ValueError, match="expired"):
        store.get(created["rule_id"])
    assert store.prune_expired() == 1
    assert store.prune_expired() == 0
    recreated = store.create(rule, **kwargs)
    assert recreated["created_at"] != created["created_at"]
    assert store.delete(recreated["rule_id"])


def test_concurrent_record_only_once(tmp_path, monkeypatch):
    db, path, _, rule_id = setup(tmp_path, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: evaluate(monitor.PersistentWatchStore(path), rule_id, db), range(2)))
    assert {r["status"] for r in results} == {"triggered_local", "duplicate_evaluation"}
    assert sum(r["recorded"] for r in results) == 1


def test_budget_rollback_and_clock_regression(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch)
    assert evaluate(store, rule_id, db)["recorded"]
    before = store.get(rule_id)
    monkeypatch.setattr(monitor, "MAX_EVENTS", 1)
    retain(db, [signal(4, 20)], 5, monkeypatch)
    with pytest.raises(ValueError, match="capacity"):
        evaluate(store, rule_id, db)
    assert store.get(rule_id) == before and len(store.events(rule_id)) == 1
    clock(monkeypatch, 3)
    with pytest.raises(ValueError, match="backward"):
        evaluate(store, rule_id, db)


def test_metadata_integrity_failure(tmp_path, monkeypatch):
    db, path, store, rule_id = setup(tmp_path, monkeypatch)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE monitor_rules SET sha='invalid'")
    with pytest.raises(ValueError, match="metadata"):
        evaluate(store, rule_id, db)


def test_normalized_metrics_and_invalid_hysteresis_rejected():
    raw = signal(0, 10)
    with pytest.raises(ValueError, match="Exit growth"):
        monitor.MonitorRule.from_signal(raw, max_age_days=3, enter_growth_bps=100, exit_growth_bps=100)
    raw.update(metric_type="google_trends_normalized_interest", metric_unit="relative_index_0_100")
    with pytest.raises(ValueError, match="count metric"):
        monitor.MonitorRule.from_signal(raw, max_age_days=3)


def test_daily_record_budget_is_atomic_and_duplicates_are_free(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(monitor, "MAX_EVENTS_PER_RULE_DAY", 1)
    assert evaluate(store, rule_id, db)["status"] == "triggered_local"
    assert evaluate(store, rule_id, db)["status"] == "duplicate_evaluation"
    before = store.get(rule_id)
    retain(db, [signal(3, 80, capture=4)], 4, monkeypatch, hour=13)
    # Identical local capture anchor, different measured revision.
    assert evaluate(store, rule_id, db, record=False)["status"] == "conflicting_revisions"
    with pytest.raises(ValueError, match="daily recorded evaluation budget"):
        evaluate(store, rule_id, db)
    assert store.get(rule_id) == before and len(store.events(rule_id)) == 1
    clock(monkeypatch, 5)
    assert evaluate(store, rule_id, db)["status"] == "conflicting_revisions"
    assert len(store.events(rule_id)) == 2


def test_same_period_changed_window_and_older_history_do_not_retrigger(tmp_path, monkeypatch):
    db, _, store, rule_id = setup(tmp_path, monkeypatch)
    assert evaluate(store, rule_id, db)["status"] == "triggered_local"
    alternate = tmp_path/"alternate.sqlite3"
    retain(alternate, [signal(d, v) for d, v in enumerate([10, 10, 40, 40])], 5, monkeypatch)
    assert evaluate(store, rule_id, alternate)["status"] == "revision_review_required"
    older = tmp_path/"older.sqlite3"
    retain(older, [signal(d, 20) for d in range(4)], 6, monkeypatch)
    # A different same-period window cannot reset the original active phase.
    assert evaluate(store, rule_id, older)["status"] == "revision_review_required"
    assert store.get(rule_id)["state"]["phase"] == "active"
    # Advance with an eligible new complete period, then revisit the older window.
    retain(db, [signal(4, 30)], 6, monkeypatch, hour=13)
    assert evaluate(store, rule_id, db)["status"] == "active_condition"
    assert evaluate(store, rule_id, older)["status"] == "out_of_order_evidence"
    assert store.get(rule_id)["state"]["last_evidence_period_end"] == "2026-11-05"


def test_unavailable_source_family_receipt_without_target_history(tmp_path, monkeypatch):
    from mcp_trendpulse import intelligence_package_downloads as packages
    from mcp_trendpulse.intelligence_core import BudgetCache

    clock(monkeypatch, 10)
    db = tmp_path/"history.sqlite3"
    monkeypatch.setattr(packages, "_http_get", lambda *args: (503, {}))
    report = trend.investigate_trend_signals(
        execute=True, cache=BudgetCache(tmp_path),
        requests=[trend.SignalRequest(source="npm", selector="zod")],
    )
    history.record_trend_history(
        report, path=db, rights={"npm_package_downloads": "https://example.org/terms"},
        permit_local_retention=True,
    )
    raw = signal(0, 10)
    raw.update(source_id="npm_package_downloads", metric_type="npm_package_downloads", metric_unit="downloads")
    rule = monitor.MonitorRule.from_signal(raw, max_age_days=3)
    store = monitor.PersistentWatchStore(tmp_path/"monitor.sqlite3")
    rule_id = store.create(rule, permit_local_metadata=True,
                           rights_reference="https://example.org/terms")["rule_id"]
    r = evaluate(store, rule_id, db)
    assert r["status"] == "no_retained_target_history"
    assert r["source_level_receipts"][0]["status"] == "provider_rate_limited"
    assert not r["source_receipts_match_target_verified"] and not r["network_performed"]
