"""V6.04: opt-in, bounded local history for canonical trend observations.

Separate from request-cache TTL and quotas. Local availability is first
ingestion, never a backdated publication or cache timestamp. No background
collection, provider calls, raw documents, or automatic storage.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

from mcp_trendpulse.intelligence_lifecycle import _series_key
from mcp_trendpulse.intelligence_research import MAX_INPUT_BYTES, MAX_INPUT_SIGNALS, _SECRET, _checked_signal
from mcp_trendpulse.intelligence_signal import validate_public_source_url
from mcp_trendpulse.news_intelligence_schema import _digest, _utc

SCHEMA_VERSION = 1
APPLICATION_ID = 0x54504831
MAX_RETENTION_DAYS = 90
MAX_ROWS = 4096
MAX_DB_BYTES = 16 * 1024 * 1024
MAX_REPORT_BYTES = 4 * 1024 * 1024
MAX_ENTRY_BYTES = 16 * 1024
MAX_EXPORT_BYTES = 1024 * 1024
MAX_EXPORT_RECEIPTS = 120
_SOURCE_ID = re.compile(r"[a-z][a-z0-9_]{1,59}")
_ID = re.compile(r"[0-9a-f]{64}")
_METHOD = "bounded_trend_signal_investigation_v1"
_TABLE = """CREATE TABLE history_entries (
    kind TEXT NOT NULL CHECK(kind IN ('signal','receipt')),
    record_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    body TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    PRIMARY KEY(kind, record_id)
)"""
_INDEX = "CREATE INDEX history_ingestion ON history_entries(ingested_at, source_id)"


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    """Fixed-width UTC strings are safely orderable in SQLite."""
    return datetime.fromisoformat(_utc(value)).isoformat(timespec="microseconds")


def _current():
    return _stamp(_now().isoformat())


def _json(value, limit):
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("Invalid history representation") from None
    if len(text.encode("utf-8")) > limit:
        raise ValueError("History representation exceeds byte budget")
    return text


def _screen(value):
    text = _json(value, MAX_ENTRY_BYTES)
    if _SECRET.search(text) or _SECRET.search(unquote(text)) or re.search(
        r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgithub_pat_[A-Za-z0-9_]{20,}"
        r"|\bgh[ousr]_[A-Za-z0-9]{20,}|\bBearer +[A-Za-z0-9._~+/-]{20,})",
        unquote(text),
    ):
        raise ValueError("Recognizable sensitive material in history")
    return text


def _source(value):
    if not isinstance(value, str) or _SOURCE_ID.fullmatch(value) is None:
        raise ValueError("Invalid history source ID")
    return value


def _id(value):
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("Invalid history fingerprint")
    return value


def _public_url(value):
    validate_public_source_url(value)
    if len(value) > 600:
        raise ValueError("History URL exceeds bound")
    _screen(value)
    return value


def _path(path):
    if not isinstance(path, (str, Path)):
        raise ValueError("Explicit local history path required")
    db = Path(path)
    if not db.is_absolute() or ".." in db.parts:
        raise ValueError("History requires an absolute non-symlink path")
    for item in (db, *db.parents, *(Path(str(db) + s) for s in ("-journal", "-wal", "-shm"))):
        if item.is_symlink():
            raise ValueError("History path may not contain symlinks")
    for item in (db, *(Path(str(db) + s) for s in ("-journal", "-wal", "-shm"))):
        if item.exists() and (not item.is_file() or item.stat().st_nlink != 1):
            raise ValueError("History requires a regular unshared database file")
    if any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm")):
        raise ValueError("Unexpected history WAL sidecars")
    return db


def _check_schema(conn, *, initialize):
    app = conn.execute("PRAGMA application_id").fetchone()[0]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    objects = set(conn.execute(
        "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ))
    if initialize and (app, version, objects) == (0, 0, set()):
        # Transactional migration from an empty database only. Do not treat
        # an unrelated TTL cache or unknown schema as a history database.
        conn.execute(_TABLE)
        conn.execute(_INDEX)
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    elif (app != APPLICATION_ID or version != SCHEMA_VERSION or objects != {
        ("table", "history_entries"), ("index", "history_ingestion"),
    }):
        raise ValueError("Unknown or unsupported history database schema")
    columns = tuple(x[1] for x in conn.execute("PRAGMA table_info(history_entries)"))
    if columns != ("kind", "record_id", "source_id", "ingested_at", "expires_at", "body", "body_sha256"):
        raise ValueError("Invalid history database schema")


@contextmanager
def _connect(path, *, write=False, create=False, schema_checker=_check_schema):
    db = _path(path)
    if write and create and not db.exists():
        db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        _path(db)
        try:
            fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    _path(db)
    if not db.is_file():
        raise ValueError("History database does not exist")
    if db.stat().st_size > MAX_DB_BYTES:
        raise ValueError("History database exceeds physical size budget")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True, timeout=5)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if not write:
            conn.execute("PRAGMA query_only=ON")
        with conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            schema_checker(conn, initialize=write and create)
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            max_pages = MAX_DB_BYTES // page_size
            if conn.execute("PRAGMA page_count").fetchone()[0] > max_pages:
                raise ValueError("History database exceeds physical size budget")
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("Unexpected history journal mode")
            if write:
                conn.execute(f"PRAGMA max_page_count={max_pages}")
                conn.execute("PRAGMA secure_delete=ON")
            yield conn


def _signal(raw, cutoff):
    sig = _checked_signal(raw)
    if sig.observed_at > datetime.fromisoformat(cutoff) or sig.period.end_date > sig.observed_at.date():
        raise ValueError("Historical signal outside original capture cutoff")
    data = sig.model_dump(mode="json")
    _screen(data)
    # M13 scope plus exact source period and normalization cohort. A revised
    # value or recapture does not overwrite the preceding representation.
    cohort = sig.observed_at.isoformat() if sig.metric_unit == "relative_index_0_100" else None
    oid = _digest([_series_key(sig), cohort, sig.period.start_date.isoformat(), sig.period.end_date.isoformat()])
    return {
        "signal_id": _digest(data), "observation_id": oid, "signal": data,
        "observed_at": _stamp(sig.observed_at.isoformat()),
        "published_at": _stamp(sig.published_at.isoformat()) if sig.published_at else None,
        "provider_available_at": None,
        "normalization_batch_proxy": cohort,
    }


def _receipt(row, start, completed, signals):
    # Reuse the original adapter plan-only contract; no cache or I/O. Import
    # here to keep the independent storage surface free of an import cycle.
    from mcp_trendpulse.intelligence_trend_investigate import (
        _FAILURES, _METRICS, _OK, SignalRequest, _dispatch, _plan_receipt,
    )

    if not isinstance(row, dict):
        raise ValueError("Invalid source receipt")
    request = SignalRequest.model_validate_json(_json(row.get("request"), MAX_ENTRY_BYTES))
    plan = _dispatch(request, execute=False, observed=datetime.fromisoformat(start), cache=None)
    expected = _plan_receipt(request, plan)
    for k in ("request", "source_id", "source_url", "scope", "request_id",
              "max_signal_records", "max_provider_requests"):
        if row.get(k) != expected[k]:
            raise ValueError("History receipt scope mismatch")
    status = row.get("status")
    if not isinstance(status, str) or status not in _OK | _FAILURES | {
        "planned", "invalid_adapter_receipt", "other_source_unavailable", "input_capacity_exceeded",
    }:
        raise ValueError("Unknown source receipt status")
    ids = row.get("signal_ids")
    if (not isinstance(ids, list) or len(ids) > expected["max_signal_records"]
            or any(not isinstance(i, str) or i not in signals for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid receipt signal references")
    observed = _stamp(row["observed_at"]) if row.get("observed_at") is not None else None
    if observed is not None and observed > completed:
        raise ValueError("Receipt observed after report completion")
    term = (plan["article_title"] if request.source == "wikimedia" else
            plan["package"] if request.source in ("npm", "pypi") else
            plan["query"] if request.source == "hn" else plan["term"] or plan["tag"])
    periods = set()
    for i in ids:
        s = signals[i]
        sig = s["signal"]
        period = sig["period"]
        if (sig["source_id"] != expected["source_id"]
                or sig["source_url"] != expected["source_url"]
                or s["observed_at"] != observed
                or expected["request_id"] not in s["origins"]
                or sig["metric_type"] != _METRICS[request.source]
                or sig["raw_term"] != term or sig["normalized_term"] != term.casefold()
                or sig["country"] != plan["country"] or sig["language"] != plan["language"]
                or sig["provenance"]["is_observed_search_query"]
                or sig["coverage_status"] not in ("observed", "partial")
                or (request.source in ("hn", "stackoverflow") and sig["coverage_status"] != "partial")
                or period["granularity"] != "daily" or period["start_date"] != period["end_date"]
                or period["start_date"] in periods):
            raise ValueError("Receipt references a mismatched observation")
        periods.add(period["start_date"])
    cached, network, attempts = (row.get(k) for k in ("cache_hit", "network_performed", "requests_attempted"))
    if (any(x is not None and type(x) is not bool for x in (cached, network))
            or (attempts is not None and (type(attempts) is not int
                                        or not 0 <= attempts <= expected["max_provider_requests"]))
            or (cached is True and network is True)
            or (attempts is not None and network is not None and network != bool(attempts))):
        raise ValueError("Invalid receipt collection metadata")
    if status in _OK and (observed is None or not (cached is True or network is True)):
        raise ValueError("Ungrounded successful source receipt")
    if bool(ids) != (status in ("observed", "observed_partial")):
        raise ValueError("Invalid receipt measurement status")
    missing = row.get("missing_dates")
    if missing is not None:
        if not isinstance(missing, list) or len(missing) > expected["max_signal_records"]:
            raise ValueError("Invalid source gap list")
        try:
            missing = sorted({date.fromisoformat(d).isoformat() for d in missing})
        except (ValueError, TypeError):
            raise ValueError("Invalid source gap date") from None
        if observed is None or any(d > observed[:10] for d in missing):
            raise ValueError("Source gap after receipt capture")
    # Keep a bounded, typed projection, not the full provider response.
    # Scope is reconstructed, not copied from arbitrary receipt text.
    result = {
        "request_id": expected["request_id"], "source_id": expected["source_id"],
        "source_url": expected["source_url"], "scope": expected["scope"],
        "status": status, "observed_at": observed, "report_completed_at": completed,
        "provider_available_at": None, "cache_hit": cached, "network_performed": network,
        "requests_attempted": attempts, "signal_ids": sorted(ids), "missing_dates": missing,
        "source_window": None, "original_receipt_sha256": _digest(row),
        "population_coverage_verified": False,
    }
    # Reuse adapter window validation for the exact bounded source window.
    if status in _OK:
        from mcp_trendpulse.intelligence_trend_investigate import _window

        window, first, last = _window(request, plan, {"window": row.get("source_window"), "status": status},
                                      datetime.fromisoformat(observed))
        if window != row.get("source_window"):
            raise ValueError("History receipt window mismatch")
        if any(first is None or not first <= date.fromisoformat(d) <= last for d in periods):
            raise ValueError("Observation outside receipt window")
        if missing is not None and any(first is None or not first <= date.fromisoformat(d) <= last
                                       or d in periods for d in missing):
            raise ValueError("Source gap outside receipt window or overlaps measurement")
        if request.source in ("npm", "pypi", "wikimedia") and first is not None:
            expected_days = {(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)}
            if missing != sorted(expected_days - periods) or (status == "observed" and missing):
                raise ValueError("Inconsistent source gap coverage")
        result["source_window"] = window
    _screen(result)
    return result


def _prepare(report, now):
    _json(report, MAX_REPORT_BYTES)
    if (not isinstance(report, dict) or report.get("method") != _METHOD
            or type(report.get("schema_version")) is not int or report["schema_version"] != 1
            or report.get("report_id") != _digest({k: v for k, v in report.items() if k != "report_id"})):
        raise ValueError("Expected fingerprinted V6 trend investigation")
    start, completed = _stamp(report["as_of"]), _stamp(report["completed_at"])
    if not start <= completed <= now:
        raise ValueError("Investigation completion outside local ingestion cutoff")
    rows, receipts = report.get("signals"), report.get("source_receipts")
    if (not isinstance(rows, list) or len(rows) > MAX_INPUT_SIGNALS
            or not isinstance(receipts, list) or len(receipts) > 4
            or report.get("signal_count") != len(rows)):
        raise ValueError("Invalid bounded trend investigation")
    signals = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"signal_id", "signal", "origins", "normalization_batch_proxy"}:
            raise ValueError("Invalid history signal record")
        item = _signal(row["signal"], completed)
        i = item["signal_id"]
        origins = row["origins"]
        if (i != row["signal_id"] or i in signals
                or not isinstance(origins, list) or not 1 <= len(origins) <= 5
                or any(not isinstance(x, str) or (x != "caller_import" and _ID.fullmatch(x) is None)
                       for x in origins) or len(set(origins)) != len(origins)):
            raise ValueError("History signal identity or origin mismatch")
        item["origins"] = sorted(origins)
        signals[i] = item
    _json([x["signal"] for x in signals.values()], MAX_INPUT_BYTES)
    projected = [_receipt(row, start, completed, signals) for row in receipts]
    linked = {x["request_id"]: set(x["signal_ids"]) for x in projected}
    if len(linked) != len(projected):
        raise ValueError("Duplicate history request identity")
    for i, item in signals.items():
        if any(o != "caller_import" and i not in linked.get(o, ()) for o in item["origins"]):
            raise ValueError("History signal origin lacks matching receipt")
    return [("signal", i, item["signal"]["source_id"], item) for i, item in sorted(signals.items())] + [
        ("receipt", _digest(row), row["source_id"], row) for row in projected if row["status"] != "planned"
    ]


def _envelope(kind, record_id, source, item, *, now, expires, reference, report_id):
    return {
        "kind": kind, "record_id": record_id, "source_id": source, "content": item,
        "ingested_at": now, "available_at": now, "expires_at": expires,
        "availability_basis": "first_local_ingestion_not_provider_availability",
        "first_ingestion_report_id": report_id,
        "rights": {"basis": "caller_attested_local_retention_only", "reference": reference},
    }


def _read_row(row):
    kind, record_id, source, ingested, expires, body, checksum = row
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_ENTRY_BYTES:
        raise ValueError("Invalid stored history representation")
    try:
        item = json.loads(body)
        if (_digest(item) != checksum or item["kind"] != kind or item["record_id"] != record_id
                or item["source_id"] != source or item["ingested_at"] != ingested
                or item["available_at"] != ingested or item["expires_at"] != expires
                or _stamp(ingested) != ingested or _stamp(expires) != expires or expires <= ingested
                or expires > _stamp((datetime.fromisoformat(ingested) + timedelta(days=MAX_RETENTION_DAYS)).isoformat())
                or item["availability_basis"] != "first_local_ingestion_not_provider_availability"
                or item["rights"]["basis"] != "caller_attested_local_retention_only"):
            raise ValueError("Stored history fingerprint or index mismatch")
        _source(source)
        _id(record_id)
        _id(item["first_ingestion_report_id"])
        _public_url(item["rights"]["reference"])
        content = item["content"]
        if kind == "signal":
            rebuilt = _signal(content["signal"], ingested)
            if (any(content.get(k) != v for k, v in rebuilt.items())
                    or record_id != rebuilt["signal_id"] or source != rebuilt["signal"]["source_id"]):
                raise ValueError("Stored signal revision mismatch")
        elif kind != "receipt" or _digest(content) != record_id or content["source_id"] != source:
            raise ValueError("Stored source receipt mismatch")
        _screen(item)
        return item
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("History record failed integrity validation") from None


def _purge(conn, now):
    return conn.execute("DELETE FROM history_entries WHERE expires_at<=?", (now,)).rowcount


def record_trend_history(report, *, path, rights, permit_local_retention=False, retention_days=90):
    """Explicitly ingest a complete bounded V6 report, with per-source rights references.

    Replays of still-retained revisions do not extend retention or change availability.
    Imported rights references and provider provenance are caller declarations,
    not independently verified licenses or timestamps.
    """
    if permit_local_retention is not True:
        raise ValueError("Explicit local retention permission required")
    if type(retention_days) is not int or not 1 <= retention_days <= MAX_RETENTION_DAYS:
        raise ValueError("Retention days outside permitted bound")
    if not isinstance(rights, dict) or len(rights) > MAX_INPUT_SIGNALS + 4:
        raise ValueError("Provide bounded per-source local retention rights references")
    for source, url in rights.items():
        _source(source)
        _public_url(url)
    preflight_at = _current()
    entries = _prepare(report, preflight_at)
    if any(source not in rights for _, _, source, _ in entries):
        raise ValueError("Missing local retention rights for source")
    def envelope_rows(now):
        expiry = _stamp((datetime.fromisoformat(now) + timedelta(days=retention_days)).isoformat())
        result = []
        for kind, i, source, content in entries:
            item = _envelope(kind, i, source, content, now=now, expires=expiry,
                             reference=rights[source], report_id=report["report_id"])
            result.append((kind, i, source, now, expiry, _screen(item), _digest(item)))
        return result

    # Validate envelope size and rights before any disk operation.
    if not envelope_rows(preflight_at):
        return {"status": "nothing_to_record", "inserted": 0, "existing": 0, "expired_purged": 0}
    with _connect(path, write=True, create=True) as conn:
        # Local transaction timestamp is obtained only after the write lock,
        # not before validation or waiting for competing writers.
        now = _current()
        latest = conn.execute("SELECT MAX(ingested_at) FROM history_entries").fetchone()[0]
        if now < preflight_at or (latest is not None and latest > now):
            raise ValueError("Local ingestion clock moved backward")
        pending = envelope_rows(now)
        purged = _purge(conn, now)
        inserted = existing = 0
        for row in pending:
            previous = conn.execute(
                "SELECT kind,record_id,source_id,ingested_at,expires_at,body,body_sha256 "
                "FROM history_entries WHERE kind=? AND record_id=?", row[:2],
            ).fetchone()
            if previous is not None:
                _read_row(previous)
                existing += 1
                continue
            conn.execute("INSERT INTO history_entries VALUES (?,?,?,?,?,?,?)", row)
            inserted += 1
        if conn.execute("SELECT COUNT(*) FROM history_entries").fetchone()[0] > MAX_ROWS:
            raise ValueError("History row capacity exceeded; prune or use a narrower separate ledger")
    return {"status": "locally_recorded", "inserted": inserted, "existing": existing,
            "expired_purged": purged, "ingested_at": now, "retention_days": retention_days,
            "network_performed": False, "paid_services_used": False}


def export_trend_history(*, path, as_of, source_id=None, ingested_from=None):
    """Export a stable, bounded as-of snapshot of currently retained entries.

    No historical lookahead: only first local ingestions at/before cutoff are
    eligible. Rights expiry is enforced at actual export time too.
    """
    cutoff, now = _stamp(as_of), _current()
    if cutoff > now:
        raise ValueError("History export cutoff is in the future")
    lower = _stamp(ingested_from) if ingested_from is not None else None
    if lower is not None and lower > cutoff:
        raise ValueError("Invalid history ingestion range")
    if source_id is not None:
        _source(source_id)
    where = ["ingested_at<=?", "expires_at>?"]
    params = [cutoff, now]
    if lower is not None:
        where.append("ingested_at>=?")
        params.append(lower)
    if source_id is not None:
        where.append("source_id=?")
        params.append(source_id)
    sql = " FROM history_entries WHERE " + " AND ".join(where)
    with _connect(path) as conn:
        latest = conn.execute("SELECT MAX(ingested_at) FROM history_entries").fetchone()[0]
        if latest is not None and latest > now:
            raise ValueError("Local ingestion clock moved backward")
        counts = dict(conn.execute("SELECT kind,COUNT(*)" + sql + " GROUP BY kind", params))
        if counts.get("signal", 0) > MAX_INPUT_SIGNALS or counts.get("receipt", 0) > MAX_EXPORT_RECEIPTS:
            raise ValueError("History export exceeds record budget; narrow source or ingestion range")
        rows = conn.execute(
            "SELECT kind,record_id,source_id,ingested_at,expires_at,body,body_sha256" + sql
            + " ORDER BY kind,record_id", params,
        ).fetchall()
        entries = [_read_row(row) for row in rows]
    signals = [x for x in entries if x["kind"] == "signal"]
    receipts = [x for x in entries if x["kind"] == "receipt"]
    _json([x["content"]["signal"] for x in signals], MAX_INPUT_BYTES)
    retained = {x["record_id"] for x in signals}
    result = {
        "schema_version": SCHEMA_VERSION, "method": "local_trend_history_snapshot_v1",
        "as_of": cutoff, "source_filter": source_id, "ingested_from": lower,
        "signals": signals, "source_receipts": receipts,
        "receipt_links_not_in_export": sorted({i for r in receipts for i in r["content"]["signal_ids"] if i not in retained}),
        "retention_limited": True, "historical_population_complete": False,
        "missing_values_imputed": False, "latest_revision_selected": False,
        "network_performed": False, "paid_services_used": False,
        "limitations": [
            "Only retained local ingestions at or before cutoff; source availability before ingestion is unknown.",
            "Expired records are excluded even for earlier as-of dates; export before expiry for reproducibility.",
            "Ingestion timestamps are trusted local transaction anchors, not independently certified exact commit times.",
            "Multiple source revisions and cache observations are not independent samples.",
            "No data or missing receipt links do not establish zero activity; scope or retention can exclude records.",
            "Caller-attested retention rights and fingerprints do not authenticate providers or authorize redistribution.",
        ],
    }
    result["snapshot_id"] = _digest(result)
    _json(result, MAX_EXPORT_BYTES)
    return result


def prune_trend_history(*, path):
    """Explicitly remove expired local entries; never change retained revisions."""
    with _connect(path, write=True) as conn:
        now = _current()
        latest = conn.execute("SELECT MAX(ingested_at) FROM history_entries").fetchone()[0]
        if latest is not None and latest > now:
            raise ValueError("Local ingestion clock moved backward")
        deleted = _purge(conn, now)
    return {"expired_purged": deleted, "network_performed": False}
