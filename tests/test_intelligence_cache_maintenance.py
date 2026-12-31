"""V8.04a: expiry maintenance against the actual legacy BudgetCache schema."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from mcp_trendpulse import intelligence_cache_maintenance as maintenance
from mcp_trendpulse.intelligence_core import BudgetCache, DailyBudgetExceeded, IntelligenceError

NOW = 1_800_000_000


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance.time, "time", lambda: NOW)
    return BudgetCache(tmp_path)


def rows(store, table):
    # Tests only: assert exact preserved rows, not just public status fields.
    with closing(store._connect()) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


def test_preview_is_read_only_and_deletion_preserves_budget_cooldown_and_live_payloads(store):
    store.save("old", {"payload": "expired confidential fixture"}, -1)
    store.save("boundary", {"payload": "expires now"}, 0)
    store.save("fresh", {"payload": "live"}, 60)
    store.reserve("provider", 1)
    store.stop_after_rate_limit("provider")
    before = store.db.read_bytes()
    budget, cooldown = rows(store, "budget"), rows(store, "cooldown")
    preview = maintenance.prune_expired_request_cache(store.db)
    assert preview["status"] == "preview_only" and preview["expired_candidates_in_batch"] == 2
    assert preview["expired_rows_deleted"] == 0 and store.db.read_bytes() == before
    assert "confidential" not in str(preview)
    applied = maintenance.prune_expired_request_cache(store.db, apply=True)
    assert applied["expired_rows_deleted"] == 2 and applied["secure_delete_requested_for_batch"]
    assert not applied["filesystem_or_backup_erasure_verified"]
    assert rows(store, "cache") == [("fresh", NOW+60, '{"payload": "live"}')]
    assert rows(store, "budget") == budget and rows(store, "cooldown") == cooldown
    reopened = BudgetCache(store.db.parent)
    assert reopened.cached("fresh") == {"payload": "live"} and reopened.cached("old") is None
    assert reopened.blocked("provider")
    with pytest.raises(DailyBudgetExceeded):
        reopened.reserve("provider", 1)


def test_batch_order_cap_and_idempotent_followup(store):
    for i in range(7):
        store.save(f"old-{i}", {"i": i}, -100+i)
    store.save("future", {}, 1)
    first = maintenance.prune_expired_request_cache(store.db, apply=True, limit=3)
    assert first["expired_rows_deleted"] == 3 and first["more_expired_rows_at_cutoff"]
    assert not first["expired_population_fully_counted"]
    assert {r[0] for r in rows(store, "cache")} == {"old-3", "old-4", "old-5", "old-6", "future"}
    second = maintenance.prune_expired_request_cache(store.db, apply=True, limit=3)
    assert second["expired_rows_deleted"] == 3 and second["more_expired_rows_at_cutoff"]
    third = maintenance.prune_expired_request_cache(store.db, apply=True, limit=3)
    assert third["expired_rows_deleted"] == 1 and not third["more_expired_rows_at_cutoff"]
    fourth = maintenance.prune_expired_request_cache(store.db, apply=True)
    assert fourth["status"] == "no_expired_rows" and fourth["expired_rows_deleted"] == 0
    assert store.cached("future") == {}


def test_expired_malformed_payload_removed_without_deserializing(store):
    with closing(store._connect()) as conn:
        conn.execute("INSERT INTO cache VALUES (?, ?, ?)", ("broken", NOW-1, "not json"))
    assert maintenance.prune_expired_request_cache(store.db, apply=True)["expired_rows_deleted"] == 1


@pytest.mark.parametrize("value", ["not-a-timestamp", float("inf")])
def test_malformed_expiry_fails_closed(store, value):
    store.save("old", {}, -1)
    with closing(store._connect()) as conn:
        conn.execute("INSERT INTO cache VALUES (?, ?, ?)", ("invalid", value, "{}"))
    before = rows(store, "cache")
    with pytest.raises(IntelligenceError, match="invalid expiry"):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    assert rows(store, "cache") == before


def test_no_implicit_creation_wrong_database_or_trigger_execution(tmp_path):
    missing = tmp_path/"missing"/"intelligence.sqlite3"
    with pytest.raises(IntelligenceError):
        maintenance.prune_expired_request_cache(missing, apply=True)
    assert not missing.parent.exists()
    cache = BudgetCache(tmp_path/"valid")
    cache.save("expired", {}, -1)
    with closing(cache._connect()) as conn:
        conn.execute("CREATE TRIGGER forbid_delete BEFORE DELETE ON cache BEGIN DELETE FROM budget; END")
    before = rows(cache, "cache")
    with pytest.raises(IntelligenceError, match="schema"):
        maintenance.prune_expired_request_cache(cache.db, apply=True)
    assert rows(cache, "cache") == before


def test_wrong_application_version_and_existing_journal_refused(store):
    store.save("old", {}, -1)
    with closing(store._connect()) as conn:
        conn.execute("PRAGMA user_version=1")
    with pytest.raises(IntelligenceError, match="version"):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    with closing(store._connect()) as conn:
        conn.execute("PRAGMA user_version=0")
    journal = Path(str(store.db)+"-journal")
    journal.write_bytes(b"synthetic existing sidecar")
    with pytest.raises(IntelligenceError, match="journal"):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    assert journal.read_bytes() == b"synthetic existing sidecar"


def test_hardlink_and_symlink_paths_refused(store, tmp_path):
    store.save("old", {}, -1)
    other = tmp_path/"copy"
    other.mkdir()
    hard = other/"intelligence.sqlite3"
    try:
        hard.hardlink_to(store.db)
    except OSError:
        pytest.skip("Filesystem hardlinks unavailable")
    try:
        with pytest.raises(IntelligenceError):
            maintenance.prune_expired_request_cache(hard, apply=True)
        with pytest.raises(IntelligenceError):
            maintenance.prune_expired_request_cache(store.db, apply=True)
    finally:
        hard.unlink()
    try:
        hard.symlink_to(store.db)
    except OSError:
        pytest.skip("Filesystem symlinks unavailable")
    with pytest.raises(IntelligenceError):
        maintenance.prune_expired_request_cache(hard, apply=True)
    assert len(rows(store, "cache")) == 1


@pytest.mark.parametrize("kwargs", [{"apply": 1}, {"limit": True}, {"limit": 0}, {"limit": 513}])
def test_strict_explicit_mutation_and_limit(store, kwargs):
    with pytest.raises(IntelligenceError, match="bounded expiry batch"):
        maintenance.prune_expired_request_cache(store.db, **kwargs)


def test_oversized_database_fails_without_mutation(store, monkeypatch):
    store.save("old", {}, -1)
    monkeypatch.setattr(maintenance, "MAX_DB_BYTES", 1)
    with pytest.raises(IntelligenceError, match="byte budget"):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    assert len(rows(store, "cache")) == 1


def test_atomic_rollback_after_delete_failure(store, monkeypatch):
    store.save("old", {}, -1)
    store.save("fresh", {}, 10)
    original = maintenance._delete_batch

    def fail_after_delete(conn, selected, cutoff):
        assert original(conn, selected, cutoff) == 1
        raise sqlite3.OperationalError("synthetic transaction failure")

    monkeypatch.setattr(maintenance, "_delete_batch", fail_after_delete)
    before = rows(store, "cache")
    with pytest.raises(IntelligenceError, match="unavailable or interrupted"):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    assert rows(store, "cache") == before


def test_busy_writer_is_not_reset_or_bypassed(store, monkeypatch):
    store.save("old", {}, -1)
    monkeypatch.setattr(maintenance, "SQLITE_BUSY_SECONDS", 0.01)
    with closing(store._connect()) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(IntelligenceError):
                maintenance.prune_expired_request_cache(store.db, apply=True)
        finally:
            writer.rollback()
    assert len(rows(store, "cache")) == 1


def test_concurrent_expiry_batches_do_not_double_delete(store):
    for i in range(8):
        store.save(str(i), {}, -1)
    store.reserve("provider", 2)
    before = rows(store, "budget")

    def attempt():
        try:
            return maintenance.prune_expired_request_cache(store.db, apply=True, limit=4)
        except IntelligenceError:
            # The conservative sidecar/lock check may refuse a busy cache.
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    successful = [r for r in results if r is not None]
    removed = sum(r["expired_rows_deleted"] for r in successful)
    assert 4 <= removed <= 8
    assert len(rows(store, "cache")) == 8-removed
    assert rows(store, "budget") == before
    final = maintenance.prune_expired_request_cache(store.db, apply=True)
    assert removed+final["expired_rows_deleted"] == 8


def test_work_deadline_rolls_back(store, monkeypatch):
    store.save("old", {}, -1)
    monkeypatch.setattr(maintenance, "SQLITE_WORK_SECONDS", 0)
    with pytest.raises(IntelligenceError):
        maintenance.prune_expired_request_cache(store.db, apply=True)
    assert len(rows(store, "cache")) == 1
