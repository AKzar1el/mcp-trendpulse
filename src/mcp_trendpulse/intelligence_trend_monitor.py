"""V7.03: manual, persistent typed Watch rules over retained local evidence.

No provider access, polling, outbound notifications, background scheduling or
raw evidence storage. Separate opt-in metadata store; existing Watch unchanged.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from fractions import Fraction

from pydantic import Field, model_validator

from mcp_trendpulse.intelligence_lifecycle import _expected_gap_dates, _period_shape, _series_key
from mcp_trendpulse.intelligence_research import _checked_signal
from mcp_trendpulse.intelligence_signal import METRIC_DEFINITIONS, MetricType, MetricUnit
from mcp_trendpulse.intelligence_trend_forecast import MAX_EXACT_COUNT, _COUNT_UNITS, _SHAPES
from mcp_trendpulse.intelligence_trend_history import (
    _connect, _current, _id, _json, _public_url, _screen, export_trend_history,
)
from mcp_trendpulse.news_intelligence_schema import FrozenModel, _digest
from mcp_trendpulse.trend_watch import _window_means

APPLICATION_ID = 0x54505731
SCHEMA_VERSION = 1
MAX_RULES = 32
MAX_EVENTS = 4096
MAX_EVENTS_PER_RULE_DAY = 12
MAX_METADATA_BYTES = 16 * 1024
METHOD = "local_typed_watch_v1"
_TABLES = {
    "monitor_rules": """CREATE TABLE monitor_rules (
        rule_id TEXT PRIMARY KEY, body TEXT NOT NULL, sha TEXT NOT NULL
    )""",
    "monitor_events": """CREATE TABLE monitor_events (
        event_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
        body TEXT NOT NULL, sha TEXT NOT NULL
    )""",
}


class MonitorRule(FrozenModel):
    """One exact original count series; thresholds are integer basis points."""

    series_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_term_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,59}$")
    metric_type: MetricType
    metric_unit: MetricUnit
    granularity: str
    window: int = Field(default=4, ge=2, le=12)
    enter_growth_bps: int = Field(default=3000, ge=1, le=100000)
    exit_growth_bps: int = Field(default=1000, ge=-10000, le=99999)
    minimum_current_count: int = Field(default=20, ge=0, le=MAX_EXACT_COUNT)
    cooldown_days: int = Field(default=7, ge=1, le=90)
    max_age_days: int = Field(ge=1, le=90)

    @model_validator(mode="after")
    def _consistent(self):
        if (self.metric_unit not in _COUNT_UNITS or METRIC_DEFINITIONS[self.metric_type][0] != self.metric_unit
                or self.granularity not in _SHAPES):
            raise ValueError("Monitor requires a comparable original count metric and period grain")
        if self.exit_growth_bps >= self.enter_growth_bps:
            raise ValueError("Exit growth threshold must be lower than entry threshold")
        return self

    @classmethod
    def from_signal(cls, raw, **policy):
        signal = _checked_signal(raw)
        if signal.provenance.method in ("operator_supplied", "derived"):
            raise ValueError("Unsupported monitor evidence provenance")
        return cls(
            series_id=_digest(_series_key(signal)), raw_term_id=_digest(signal.raw_term),
            source_id=signal.source_id, metric_type=signal.metric_type, metric_unit=signal.metric_unit,
            granularity=signal.period.granularity, **policy,
        )


def _schema(conn, *, initialize):
    app = conn.execute("PRAGMA application_id").fetchone()[0]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    objects = set(conn.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
    if initialize and (app, version, objects) == (0, 0, set()):
        for sql in _TABLES.values():
            conn.execute(sql)
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    elif (app != APPLICATION_ID or version != SCHEMA_VERSION
          or objects != {("table", table) for table in _TABLES}):
        raise ValueError("Unknown or unsupported monitor database schema")
    for table, expected in (("monitor_rules", ("rule_id", "body", "sha")),
                            ("monitor_events", ("event_id", "rule_id", "recorded_at", "body", "sha"))):
        if tuple(x[1] for x in conn.execute(f"PRAGMA table_info({table})")) != expected:
            raise ValueError("Invalid monitor database columns")


def _encode(body):
    _screen(body)
    return _json(body, MAX_METADATA_BYTES), _digest(body)


def _decode(raw, checksum):
    try:
        if len(raw.encode("utf-8")) > MAX_METADATA_BYTES:
            raise ValueError("Monitor metadata too large")
        body = json.loads(raw)
        if _digest(body) != checksum:
            raise ValueError("Monitor metadata fingerprint mismatch")
        _screen(body)
        return body
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Invalid monitor metadata representation") from None


def _load(conn, rule_id):
    _id(rule_id)
    row = conn.execute("SELECT body,sha FROM monitor_rules WHERE rule_id=?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown monitor rule")
    body = _decode(*row)
    if body["rule_id"] != rule_id or _digest(body["policy"]) != rule_id:
        raise ValueError("Monitor rule identity mismatch")
    rule = MonitorRule.model_validate_json(_json(body["policy"]["rule"], MAX_METADATA_BYTES))
    return body, rule


def _evidence(rule, snapshot, now):
    """Evaluate the last two complete, aligned, source-scoped windows.

    Exact semantic period/value hashes exclude recaptures of the same value.
    No source receipts are assigned to a target by source family alone.
    """
    rows = []
    for entry in snapshot["signals"]:
        s = _checked_signal(entry["content"]["signal"])
        if _digest(_series_key(s)) != rule.series_id:
            continue
        if (s.source_id, s.metric_type, s.metric_unit, s.period.granularity) != (
            rule.source_id, rule.metric_type, rule.metric_unit, rule.granularity,
        ):
            raise ValueError("Monitor rule scope mismatch")
        if entry["available_at"] > now:
            raise ValueError("Monitor evidence after local cutoff")
        rows.append((entry, s))
    result = {
        "status": "no_retained_target_history", "evidence_period_end": None, "evidence_id": None,
        "record_ids": [], "baseline_mean": None, "current_mean": None, "growth_pct": None,
        "entry_met": None, "exit_met": None, "window_refs": [],
    }
    if not rows:
        return result
    groups = defaultdict(list)
    for entry, s in rows:
        groups[(s.period.start_date, s.period.end_date)].append((entry, s))
    recent = sorted(groups)[-2 * rule.window:]
    selected = [item for key in recent for item in groups[key]]
    result["evidence_period_end"] = max(k[1] for k in recent).isoformat()
    result["record_ids"] = sorted(e["record_id"] for e, _ in selected)
    # Invalid evidence may be revised; use exact record IDs for those cases.
    result["evidence_id"] = _digest(result["record_ids"])
    if any(_digest(s.raw_term) != rule.raw_term_id
           or s.provenance.method in ("operator_supplied", "derived") for _, s in selected):
        result["status"] = "incompatible_evidence_scope"
        return result
    if any(s.coverage_status != "observed" or s.value is None or s.value > MAX_EXACT_COUNT
           for _, s in selected):
        result["status"] = "incomplete_or_unsafe_evidence"
        return result
    if any(_period_shape(s) != _SHAPES[rule.granularity]
           or s.period.end_date >= s.observed_at.date() for _, s in selected):
        result["status"] = "open_or_unaligned_period"
        return result
    if any(len({s.value for _, s in groups[key]}) != 1 for key in recent):
        result["status"] = "conflicting_revisions"
        return result
    distinct = [groups[key][0][1] for key in recent]
    values = [int(s.value) for s in distinct]
    result["evidence_id"] = _digest([
        [s.period.start_date.isoformat(), s.period.end_date.isoformat(), v] for s, v in zip(distinct, values)
    ])
    _, gaps, aligned = _expected_gap_dates(distinct, rule.granularity)
    if not aligned or gaps:
        result["status"] = "noncontiguous_evidence"
        return result
    if len(recent) < 2 * rule.window:
        result["status"] = "insufficient_history"
        return result
    if (date.fromisoformat(now[:10]) - date.fromisoformat(result["evidence_period_end"])).days > rule.max_age_days:
        result["status"] = "stale_evidence"
        return result
    result["window_refs"] = [
        {"period_start": s.period.start_date.isoformat(), "period_end": s.period.end_date.isoformat(),
         "value_id": _digest([s.period.start_date.isoformat(), s.period.end_date.isoformat(), v])}
        for s, v in zip(distinct, values)
    ]
    before, after = _window_means(values, rule.window, average=lambda xs: Fraction(sum(xs), len(xs)))
    result.update(baseline_mean=float(before), current_mean=float(after))
    if before == 0:
        result["status"] = "zero_baseline"
        return result
    growth = 10000 * (after-before) / before
    result.update(
        status="comparable", growth_pct=float(growth/100),
        entry_met=growth >= rule.enter_growth_bps and after >= rule.minimum_current_count,
        exit_met=growth <= rule.exit_growth_bps or after < rule.minimum_current_count,
    )
    return result


def _decision(rule, state, evidence, now):
    next_state = dict(state)
    status = evidence["status"]
    signature = _digest([status, evidence["evidence_period_end"], evidence["evidence_id"]])
    if signature == state["last_input_id"]:
        return "duplicate_evaluation", state, False
    last = state["last_evidence_period_end"]
    latest = evidence["evidence_period_end"]
    if status in ("comparable", "zero_baseline"):
        if last is not None and latest < last:
            status = "out_of_order_evidence"
        elif latest == last:
            status = ("unchanged_period" if evidence["evidence_id"] == state["last_evidence_id"]
                      else "revision_review_required")
        else:
            next_state.update(last_evidence_period_end=latest, last_evidence_id=evidence["evidence_id"])
            if status == "comparable":
                if state["phase"] == "active":
                    if evidence["exit_met"]:
                        next_state["phase"] = "armed"
                        status = "rearmed"
                    else:
                        status = "active_condition"
                elif evidence["entry_met"]:
                    last_trigger = state["last_triggered_at"]
                    if (last_trigger is not None and datetime.fromisoformat(now)-datetime.fromisoformat(last_trigger)
                            < timedelta(days=rule.cooldown_days)):
                        status = "cooldown"
                    else:
                        next_state.update(phase="active", last_triggered_at=now)
                        status = "triggered_local"
                else:
                    status = "below_threshold"
    next_state.update(last_input_id=signature, last_status=status, last_recorded_at=now)
    return status, next_state, True


def _event_clock(conn, rule_id, now):
    latest = conn.execute("SELECT MAX(recorded_at) FROM monitor_events WHERE rule_id=?", (rule_id,)).fetchone()[0]
    if latest is not None and latest > now:
        raise ValueError("Monitor clock moved backward")


def _reserve_event(conn, rule_id, now):
    if conn.execute("SELECT COUNT(*) FROM monitor_events").fetchone()[0] >= MAX_EVENTS:
        raise ValueError("Monitor event capacity exceeded; explicitly prune or delete")
    count = conn.execute(
        "SELECT COUNT(*) FROM monitor_events WHERE rule_id=? AND substr(recorded_at,1,10)=?",
        (rule_id, now[:10]),
    ).fetchone()[0]
    if count >= MAX_EVENTS_PER_RULE_DAY:
        raise ValueError("Monitor daily recorded evaluation budget exceeded")


def _insert_event(conn, event):
    event["event_id"] = _digest(event)
    raw, sha = _encode(event)
    conn.execute("INSERT INTO monitor_events VALUES (?,?,?,?,?)",
                 (event["event_id"], event["rule_id"], event["recorded_at"], raw, sha))


def _read_events(conn, rule_id, limit):
    rows = conn.execute(
        "SELECT event_id,recorded_at,body,sha FROM monitor_events WHERE rule_id=? "
        "ORDER BY recorded_at DESC,rowid DESC LIMIT ?", (rule_id, limit),
    ).fetchall()
    result = []
    for event_id, recorded_at, raw, sha in rows:
        event = _decode(raw, sha)
        if (event["event_id"] != event_id or event["recorded_at"] != recorded_at
                or event["rule_id"] != rule_id
                or _digest({k: v for k, v in event.items() if k != "event_id"}) != event_id):
            raise ValueError("Monitor event identity mismatch")
        result.append(event)
    return result


class PersistentWatchStore:
    """Explicit local typed monitoring extension of manual Watch.

    Separate schema and file from legacy Watch and history. Constructor has
    no filesystem side effects. Persist only rule policy and decision metadata.
    """

    def __init__(self, path):
        self.path = path

    def _db(self, *, write=False, create=False):
        return _connect(self.path, write=write, create=create, schema_checker=_schema)

    def create(self, rule, *, permit_local_metadata=False, rights_reference, retention_days=30):
        if permit_local_metadata is not True:
            raise ValueError("Explicit local monitoring metadata permission required")
        if not isinstance(rule, MonitorRule):
            raise ValueError("Expected typed MonitorRule")
        rule = MonitorRule.model_validate_json(rule.model_dump_json())
        _public_url(rights_reference)
        if type(retention_days) is not int or not 1 <= retention_days <= 90:
            raise ValueError("Monitor metadata retention must be 1-90 days")
        policy = {"rule": rule.model_dump(mode="json"), "rights_reference": rights_reference,
                  "retention_days": retention_days, "rights_basis": "caller_attested_local_metadata_only"}
        rule_id = _digest(policy)
        with self._db(write=True, create=True) as conn:
            now = _current()
            if conn.execute("SELECT 1 FROM monitor_rules WHERE rule_id=?", (rule_id,)).fetchone():
                body, _ = _load(conn, rule_id)
                if now >= body["expires_at"]:
                    raise ValueError("Expired monitor rule; explicitly prune or delete")
                if now < body["created_at"] or (body["state"]["last_recorded_at"]
                                               and now < body["state"]["last_recorded_at"]):
                    raise ValueError("Monitor clock moved backward")
                return body
            if conn.execute("SELECT COUNT(*) FROM monitor_rules").fetchone()[0] >= MAX_RULES:
                raise ValueError("Monitor rule capacity exceeded")
            body = {
                "rule_id": rule_id, "policy": policy, "created_at": now,
                "expires_at": (datetime.fromisoformat(now)+timedelta(days=retention_days)).isoformat(
                    timespec="microseconds"),
                "state": {"phase": "armed", "last_status": None, "last_recorded_at": None,
                          "last_triggered_at": None, "last_evidence_period_end": None,
                          "last_evidence_id": None, "last_input_id": None},
            }
            raw, sha = _encode(body)
            conn.execute("INSERT INTO monitor_rules VALUES (?,?,?)", (rule_id, raw, sha))
            return body

    def get(self, rule_id):
        with self._db() as conn:
            body, _ = _load(conn, rule_id)
            if _current() >= body["expires_at"]:
                raise ValueError("Monitor metadata expired; explicitly prune or delete")
            return body

    def evaluate(self, rule_id, *, history_path, record=False):
        if type(record) is not bool:
            raise ValueError("Explicit boolean record option required")
        with self._db(write=record) as conn:
            body, rule = _load(conn, rule_id)
            now = _current()
            state = body["state"]
            if now >= body["expires_at"]:
                raise ValueError("Monitor metadata expired; explicitly prune or delete")
            if now < body["created_at"] or (state["last_recorded_at"] and now < state["last_recorded_at"]):
                raise ValueError("Monitor clock moved backward")
            _event_clock(conn, rule_id, now)
            snapshot = export_trend_history(path=history_path, as_of=now, source_id=rule.source_id)
            evidence = _evidence(rule, snapshot, now)
            status, new_state, changed = _decision(rule, state, evidence, now)
            event = None
            if record and changed:
                _reserve_event(conn, rule_id, now)
                event = {
                    "rule_id": rule_id, "rule_created_at": body["created_at"], "recorded_at": now,
                    "status": status, "prior_status": state["last_status"],
                    "prior_phase": state["phase"], "phase": new_state["phase"],
                    "evidence_period_end": evidence["evidence_period_end"], "evidence_id": evidence["evidence_id"],
                    "input_id": new_state["last_input_id"], "history_snapshot_id": snapshot["snapshot_id"],
                    "event_kind": "trend_evaluation", "window_refs": evidence["window_refs"],
                    "outbound_sent": False,
                }
                _insert_event(conn, event)
                body["state"] = new_state
                raw, sha = _encode(body)
                conn.execute("UPDATE monitor_rules SET body=?,sha=? WHERE rule_id=?", (raw, sha, rule_id))
            return {
                "schema_version": 1, "method": METHOD, "rule_id": rule_id, "as_of": now,
                "status": status, "prior_status": state["last_status"],
                "phase_before": state["phase"], "phase_after": new_state["phase"],
                "record_requested": record, "recorded": event is not None, "event": event,
                "evidence": evidence, "history_snapshot_id": snapshot["snapshot_id"],
                "source_level_receipts": [
                    {"receipt_id": r["record_id"], "status": r["content"]["status"],
                     "observed_at": r["content"]["observed_at"]}
                    for r in snapshot["source_receipts"]
                ],
                "source_receipts_match_target_verified": False,
                "source_budget": {"provider_requests": 0, "local_history_exports": 1,
                                  "max_recorded_evaluations_per_rule_utc_day": MAX_EVENTS_PER_RULE_DAY},
                "network_performed": False, "history_written": False, "outbound_sent": False,
                "paid_services_used": False, "missing_values_imputed": False,
                "provider_authentication_verified": False, "market_demand_verified": False,
                "note": "Local preview/record only; source-level receipts are not target-specific failure proof.",
            }

    def events(self, rule_id, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Monitor event preview limit must be 1-100")
        with self._db() as conn:
            body, _ = _load(conn, rule_id)
            if _current() >= body["expires_at"]:
                raise ValueError("Monitor metadata expired; explicitly prune or delete")
            return _read_events(conn, rule_id, limit)

    @staticmethod
    def _delete(conn, rule_id):
        conn.execute("DELETE FROM monitor_events WHERE rule_id=?", (rule_id,))
        return bool(conn.execute("DELETE FROM monitor_rules WHERE rule_id=?", (rule_id,)).rowcount)

    def delete(self, rule_id):
        with self._db(write=True) as conn:
            _load(conn, rule_id)
            return self._delete(conn, rule_id)

    def prune_expired(self):
        with self._db(write=True) as conn:
            now = _current()
            ids = [row[0] for row in conn.execute("SELECT rule_id FROM monitor_rules ORDER BY rule_id")]
            bodies = [_load(conn, rule_id)[0] for rule_id in ids]
            if any(now < b["created_at"] or (b["state"]["last_recorded_at"]
                                            and now < b["state"]["last_recorded_at"]) for b in bodies):
                raise ValueError("Monitor clock moved backward")
            return sum(self._delete(conn, b["rule_id"]) for b in bodies if now >= b["expires_at"])
