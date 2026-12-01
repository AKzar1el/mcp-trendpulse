"""V6.04 synthetic SQLite retention, revision and historical availability gates."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from mcp_trendpulse import intelligence_package_downloads as packages
from mcp_trendpulse import intelligence_trend_history as history
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse.news_intelligence_schema import _digest

DAY1 = "2026-11-28T12:00:00Z"
DAY2 = "2026-11-29T12:00:00Z"
DAY3 = "2026-11-30T12:00:00Z"
RIGHTS = {"npm_package_downloads": "https://example.org/terms"}


def clock(monkeypatch, value):
    monkeypatch.setattr(history, "_now", lambda: datetime.fromisoformat(value))
    monkeypatch.setattr(trend, "_now", lambda: datetime.fromisoformat(value))


def signal(value=10, *, capture=DAY1):
    return {
        "schema_version": 1, "source_id": "npm_package_downloads",
        "source_url": "https://example.org/downloads", "observed_at": capture,
        "published_at": None, "country": None, "language": None,
        "raw_term": "example-package", "normalized_term": "example-package",
        "metric_type": "npm_package_downloads", "metric_unit": "downloads",
        "period": {"start_date": "2026-11-20", "end_date": "2026-11-20", "granularity": "daily"},
        "value": value, "value_label": None, "sampling_scope": "Original package scope",
        "coverage_status": "observed" if value is not None else "unavailable",
        "provenance": {"method": "official_api", "sampling_basis": "Original provider basis",
                       "source_record_id": None, "is_observed_search_query": False},
    }


def report(*rows, as_of=DAY1):
    return trend.investigate_trend_signals(imported_signals=list(rows), as_of=as_of)


def record(db, value, **kw):
    return history.record_trend_history(value, path=db, rights=RIGHTS,
                                        permit_local_retention=True, **kw)


def export(db, cutoff=DAY1, **kw):
    return history.export_trend_history(path=db, as_of=cutoff, **kw)


def test_opt_in_and_rights_preflight_no_disk_side_effects(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "subdir" / "history.sqlite3"
    r = report(signal())
    with pytest.raises(ValueError, match="permission"):
        history.record_trend_history(r, path=db, rights=RIGHTS)
    with pytest.raises(ValueError, match="Missing local retention rights"):
        history.record_trend_history(r, path=db, rights={}, permit_local_retention=True)
    with pytest.raises(ValueError, match="Retention days"):
        record(db, r, retention_days=91)
    assert not db.parent.exists()
    assert record(db, report())["status"] == "nothing_to_record"
    assert not db.parent.exists()


def test_asof_no_lookahead_immutable_revisions_and_replay(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    first = report(signal())
    assert record(db, first)["inserted"] == 1
    old = export(db)
    assert old["snapshot_id"] == _digest({k: v for k, v in old.items() if k != "snapshot_id"})
    clock(monkeypatch, DAY2)
    assert record(db, first)["existing"] == 1
    assert export(db) == old
    # Old observed date but first local availability is today.
    second = report(signal(20), as_of=DAY1)
    assert record(db, second)["inserted"] == 1
    assert export(db) == old
    latest = export(db, DAY2)
    assert len(latest["signals"]) == 2
    assert len({x["content"]["observation_id"] for x in latest["signals"]}) == 1
    assert len({x["record_id"] for x in latest["signals"]}) == 2
    assert {x["content"]["signal"]["value"] for x in latest["signals"]} == {10, 20}
    assert all(x["available_at"] == x["ingested_at"] for x in latest["signals"])
    assert all(x["content"]["provider_available_at"] is None for x in latest["signals"])
    assert not latest["latest_revision_selected"]


def test_late_import_does_not_rewrite_observed_at_and_missing_is_not_zero(tmp_path, monkeypatch):
    clock(monkeypatch, DAY2)
    db = tmp_path / "history.sqlite3"
    record(db, report(signal(0), signal(None), as_of=DAY1))
    assert not export(db)["signals"]
    rows = export(db, DAY2)["signals"]
    assert {x["content"]["signal"]["value"] for x in rows} == {0, None}
    assert all(x["content"]["observed_at"].startswith("2026-11-28") for x in rows)
    assert all(x["ingested_at"].startswith("2026-11-29") for x in rows)


def test_retention_replay_does_not_extend_and_expired_rows_not_exported(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    first = report(signal())
    record(db, first, retention_days=2)
    before = export(db)
    clock(monkeypatch, DAY2)
    assert record(db, first, retention_days=90)["existing"] == 1
    assert export(db) == before
    clock(monkeypatch, DAY3)
    assert export(db)["signals"] == []
    assert history.prune_trend_history(path=db)["expired_purged"] == 1
    assert history.prune_trend_history(path=db)["expired_purged"] == 0


def test_schema_version_unrelated_db_and_read_only_missing_path(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    with pytest.raises(ValueError, match="does not exist"):
        export(db)
    assert not db.exists()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE cache (id TEXT)")
    with pytest.raises(ValueError, match="schema"):
        record(db, report(signal()))
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("cache",)]
    other = tmp_path / "other.sqlite3"
    record(other, report(signal()))
    with sqlite3.connect(other) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == history.SCHEMA_VERSION
        conn.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="schema"):
        export(other)


def test_tampered_body_and_backward_clock_fail_closed(tmp_path, monkeypatch):
    clock(monkeypatch, DAY2)
    db = tmp_path / "history.sqlite3"
    record(db, report(signal()))
    clock(monkeypatch, DAY1)
    with pytest.raises(ValueError, match="clock moved backward"):
        record(db, report(signal(20)))
    clock(monkeypatch, DAY2)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE history_entries SET body='{}'")
    with pytest.raises(ValueError, match="integrity"):
        export(db, DAY2)


def test_atomic_row_budget_and_bounded_export(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    record(db, report(signal()))
    monkeypatch.setattr(history, "MAX_ROWS", 2)
    with pytest.raises(ValueError, match="row capacity"):
        record(db, report(signal(20), signal(30)))
    assert len(export(db)["signals"]) == 1
    record(db, report(signal(20)))
    monkeypatch.setattr(history, "MAX_INPUT_SIGNALS", 1)
    with pytest.raises(ValueError, match="narrow"):
        export(db)


def test_reject_modified_report_future_cutoff_and_symlink(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    r = report(signal())
    r["signals"][0]["signal"]["value"] = 999
    with pytest.raises(ValueError, match="fingerprinted"):
        record(db, r)
    assert not db.exists()
    with pytest.raises(ValueError, match="future"):
        export(db, DAY2)
    record(db, report(signal()))
    link = tmp_path / "symlink.sqlite3"
    try:
        link.symlink_to(db)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="symlink"):
        export(link)


def test_real_saved_fixture_reuses_original_exact_observations(tmp_path, monkeypatch):
    clock(monkeypatch, DAY2)
    path = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload if isinstance(payload, list) else payload["signals"]
    r = report(*rows)
    db = tmp_path / "history.sqlite3"
    rights = {x["source_id"]: "https://example.org/terms" for x in rows}
    out = history.record_trend_history(r, path=db, rights=rights, permit_local_retention=True)
    assert out["inserted"] == 42
    saved = export(db, DAY2)
    assert {x["record_id"] for x in saved["signals"]} == {x["signal_id"] for x in r["signals"]}
    replay = report(*(x["content"]["signal"] for x in saved["signals"]))
    assert replay["signals"] == r["signals"]


def test_actual_source_receipt_preserves_failure_and_cache_scope(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    request = trend.SignalRequest(source="npm", selector="example-package")
    actual = trend._dispatch

    def fake(req, *, execute, observed, cache):
        planned = actual(req, execute=False, observed=observed, cache=cache)
        if not execute:
            return planned
        return {**planned, "status": "provider_cooldown", "requests_attempted": 0,
                "network_performed": False, "cache_hit": False}

    monkeypatch.setattr(trend, "_dispatch", fake)
    r = trend.investigate_trend_signals(requests=[request], execute=True)
    db = tmp_path / "history.sqlite3"
    assert record(db, r)["inserted"] == 1
    saved = export(db)
    assert saved["signals"] == []
    receipt = saved["source_receipts"][0]["content"]
    assert receipt["status"] == "provider_cooldown" and receipt["observed_at"] is None
    assert receipt["missing_dates"] is None and receipt["signal_ids"] == []
    assert receipt["scope"] == r["source_receipts"][0]["scope"]
    assert receipt["provider_available_at"] is None
    assert saved["missing_values_imputed"] is False


def test_cache_replay_retains_original_observation_and_local_availability(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    request = trend.SignalRequest(source="npm", selector="example-package")
    calls = []

    class Cache:
        body = None

        def cached(self, key):
            return self.body

        def blocked(self, source):
            return False

        def reserve(self, source, cap):
            pass

        def save(self, key, body, ttl):
            self.body = body

    def fetch(url, ecosystem):
        calls.append(url)
        return 200, {"package": "example-package", "start": "2026-11-20", "end": "2026-11-26",
                     "downloads": [{"day": f"2026-11-{20+i}", "downloads": i}
                                   for i in range(7) if i != 3]}

    monkeypatch.setattr(packages, "_http_get", fetch)
    cache = Cache()
    live = trend.investigate_trend_signals(requests=[request], execute=True, cache=cache)
    assert live["source_receipts"][0]["status"] == "observed_partial"
    assert live["source_receipts"][0]["missing_dates"] == ["2026-11-23"]
    db = tmp_path / "history.sqlite3"
    assert record(db, live)["inserted"] == 7
    earlier = export(db)
    # Same-day cached replay (existing cache key is anchored to UTC day).
    later = "2026-11-28T13:00:00Z"
    clock(monkeypatch, later)
    cached = trend.investigate_trend_signals(requests=[request], execute=True, cache=cache)
    assert len(calls) == 1 and cached["source_receipts"][0]["cache_hit"]
    assert cached["signals"] == live["signals"]
    assert record(db, cached)["existing"] == 6
    assert export(db) == earlier
    saved = export(db, later)
    assert len(saved["signals"]) == 6 and len(saved["source_receipts"]) == 2
    assert all(x["ingested_at"].startswith("2026-11-28T12:00:00") for x in saved["signals"])
    assert {x["content"]["cache_hit"] for x in saved["source_receipts"]} == {True, False}
    assert all(x["content"]["missing_dates"] == ["2026-11-23"] for x in saved["source_receipts"])
    assert not saved["receipt_links_not_in_export"]
    filtered = export(db, later, ingested_from=later)
    assert filtered["signals"] == [] and len(filtered["receipt_links_not_in_export"]) == 6


def test_reingestion_after_expiry_does_not_restore_old_local_availability(tmp_path, monkeypatch):
    clock(monkeypatch, DAY1)
    db = tmp_path / "history.sqlite3"
    r = report(signal())
    record(db, r, retention_days=1)
    clock(monkeypatch, DAY2)
    result = record(db, r, retention_days=1)
    assert result["expired_purged"] == result["inserted"] == 1
    assert export(db)["signals"] == []
    assert export(db, DAY2)["signals"][0]["available_at"].startswith("2026-11-29")

