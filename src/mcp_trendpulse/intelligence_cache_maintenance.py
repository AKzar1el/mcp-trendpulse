"""V8.04a: explicit local request-cache expiry maintenance.

No implicit cleanup, provider requests, cache initialization, schema migration,
quota reset, cooldown reset, history deletion, VACUUM or backup manipulation.
Only the existing legacy BudgetCache table is eligible. A trusted operator
must choose the exact existing database and authorize any deletion.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from mcp_trendpulse.intelligence_core import IntelligenceError, _BUDGET_CACHE_SCHEMA
from mcp_trendpulse.intelligence_trend_history import _path

MAX_DB_BYTES = 128 * 1024 * 1024
MAX_BATCH = 512
DEFAULT_BATCH = 128
SQLITE_BUSY_SECONDS = 1.0
SQLITE_WORK_SECONDS = 3.0
# Year 9999 ceiling, not a policy allowing retention until that date.
MAX_VALID_EPOCH = 253402300799
METHOD = "request_cache_expiry_maintenance_v1"


def _canonical_sql(value):
    return re.sub(r"\s+", " ", value.strip()).lower().replace(" if not exists ", " ")


def _check_database(conn):
    if (conn.execute("PRAGMA application_id").fetchone()[0] != 0
            or conn.execute("PRAGMA user_version").fetchone()[0] != 0
            or conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete"):
        raise IntelligenceError("Unsupported request-cache version or journal mode")
    objects = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    # Do not execute DELETE against views, triggers, virtual tables, renamed
    # or extended databases. The legacy schema has only these three tables.
    expected = {("table", n, _canonical_sql(s)) for n, s in _BUDGET_CACHE_SCHEMA.items()}
    if any(not isinstance(sql, str) for _, _, sql in objects):
        raise IntelligenceError("Unexpected request-cache schema")
    actual = {(kind, n, _canonical_sql(sql)) for kind, n, sql in objects}
    if actual != expected:
        raise IntelligenceError("Unexpected request-cache schema")
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    if pages * page_size > MAX_DB_BYTES:
        raise IntelligenceError("Request cache exceeds maintenance byte budget")


def _database_path(path):
    try:
        db = _path(path)
    except (OSError, ValueError):
        raise IntelligenceError("Explicit safe request-cache database path required") from None
    if db.name != "intelligence.sqlite3" or not db.is_file():
        raise IntelligenceError("Existing intelligence.sqlite3 database required")
    if db.stat().st_size > MAX_DB_BYTES:
        raise IntelligenceError("Request cache exceeds maintenance byte budget")
    # Reject active/hot rollback journals rather than opening a database
    # that could need recovery. Never remove sidecars or bypass SQLite locks.
    if Path(str(db) + "-journal").exists():
        raise IntelligenceError("Request cache has an existing rollback journal")
    return db


def _select_expired(conn, cutoff, limit):
    # A malformed expiry must not become an accidental deletion candidate.
    invalid = conn.execute(
        "SELECT 1 FROM cache WHERE typeof(until) NOT IN ('integer','real') OR until < ? OR until > ? LIMIT 1",
        (-MAX_VALID_EPOCH, MAX_VALID_EPOCH),
    ).fetchone()
    if invalid is not None:
        raise IntelligenceError("Request cache has invalid expiry metadata")
    return conn.execute(
        "SELECT rowid FROM cache WHERE until<=? ORDER BY until,rowid LIMIT ?",
        (cutoff, limit+1),
    ).fetchall()


def _delete_batch(conn, selected, cutoff):
    # Retain the same expiry predicate inside the single write transaction.
    # No payload is selected, parsed, returned or moved to another store.
    deleted = conn.executemany("DELETE FROM cache WHERE rowid=? AND until<=?",
                               ((rowid, cutoff) for (rowid,) in selected)).rowcount
    if deleted != len(selected):
        raise IntelligenceError("Request-cache expiry selection changed")
    return deleted


def prune_expired_request_cache(path, *, apply=False, limit=DEFAULT_BATCH):
    """Preview or explicitly remove a bounded batch of already-expired rows.

    Current clock is sampled inside the transaction. Preview uses mode=ro
    and query_only; apply uses mode=rw, BEGIN IMMEDIATE and secure_delete.
    No caller-controlled future cutoff, TTL extension, or source-specific
    retention claim. This legacy schema has no authoritative source column.
    Run on a trusted operator-owned database after quiescing its writers.
    """
    if type(apply) is not bool or type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise IntelligenceError("Expected explicit apply flag and bounded expiry batch")
    db = _database_path(path)
    started = time.monotonic()
    deadline = started + SQLITE_WORK_SECONDS
    mode = "rw" if apply else "ro"
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True,
                                     timeout=SQLITE_BUSY_SECONDS, isolation_level=None)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            if not apply:
                conn.execute("PRAGMA query_only=ON")
            # With isolation_level=None, explicitly begin and use the
            # connection context manager for atomic commit/rollback.
            with conn:
                conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
                try:
                    _check_database(conn)
                    cutoff = time.time()
                    if not math.isfinite(cutoff) or not 0 < cutoff <= MAX_VALID_EPOCH:
                        raise IntelligenceError("Invalid system expiry clock")
                    candidates = _select_expired(conn, cutoff, limit)
                    selected = candidates[:limit]
                    deleted = 0
                    if apply and selected:
                        if conn.execute("PRAGMA secure_delete=ON").fetchone()[0] != 1:
                            raise IntelligenceError("Unable to enable SQLite secure deletion")
                        deleted = _delete_batch(conn, selected, cutoff)
                    if time.monotonic() >= deadline:
                        raise IntelligenceError("Request-cache maintenance work deadline reached")
                finally:
                    # Remove the deadline handler before commit or rollback,
                    # including error paths and expired-deadline exceptions.
                    conn.set_progress_handler(None, 0)
    except sqlite3.Error:
        raise IntelligenceError("Request-cache maintenance unavailable or interrupted; no successful batch reported") from None
    return {
        "schema_version": 1, "method": METHOD, "status": "expired_batch_removed" if deleted else (
            "preview_only" if not apply else "no_expired_rows"),
        "apply_requested": apply, "batch_limit": limit,
        "expiry_cutoff_epoch": cutoff, "expired_candidates_in_batch": len(selected),
        "expired_rows_deleted": deleted,
        "more_expired_rows_at_cutoff": len(candidates) > limit,
        "expired_population_fully_counted": len(candidates) <= limit,
        "active_cache_entries_preserved": True,
        "budget_rows_modified": False, "cooldown_rows_modified": False,
        "network_performed": False, "payloads_returned": False, "database_created": False,
        "source_specific_rights_verified": False, "secure_delete_requested_for_batch": bool(deleted),
        "filesystem_or_backup_erasure_verified": False, "hard_wall_clock_deadline_guaranteed": False,
        "limitations": [
            "The supplied path must be the trusted existing legacy request cache; schema validation is not file ownership proof.",
            "Only numeric TTL-expired cache rows are eligible; no caller-provided cutoff or source-specific rights enforcement.",
            "Bounded SQLite work and lock timeout are not a guaranteed wall-clock deadline or storage I/O bound.",
            "SQLite secure_delete is requested for deleted rows, not secure filesystem erasure, backup deletion or removal of historical free pages.",
            "No automatic scheduling, provider quota reset, cooldown clearing, history or watch-store maintenance.",
        ],
    }
