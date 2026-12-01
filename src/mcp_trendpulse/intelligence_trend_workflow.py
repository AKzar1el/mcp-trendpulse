"""V7.05: explicit bounded, synchronous research and forecast orchestration.

Default is local/plan-only. Reuse V6 canonical collection and validation,
V7 point-in-time forecasts/evaluation, existing quota-aware keyless adapters.
No inferred query, provider retry, paid inference, scheduling or retention.
"""
from __future__ import annotations

import sqlite3
from time import monotonic as _monotonic

from pydantic import Field

from mcp_trendpulse import intelligence_hn_algolia as hn
from mcp_trendpulse import intelligence_package_downloads as packages
from mcp_trendpulse import intelligence_stackexchange as stack
from mcp_trendpulse import intelligence_trend_investigate as investigation
from mcp_trendpulse import intelligence_wikimedia as wiki
from mcp_trendpulse.intelligence_trend_explain import _bounded, _fingerprint
from mcp_trendpulse.intelligence_trend_forecast import ForecastTarget, prepare_count_forecast
from mcp_trendpulse.intelligence_trend_forecast_evaluation import _origins, evaluate_count_forecasts
from mcp_trendpulse.intelligence_trend_history import _source, _stamp
from mcp_trendpulse.intelligence_trend_validate import validate_trend
from mcp_trendpulse.news_intelligence_investigate import _md
from mcp_trendpulse.news_intelligence_schema import FrozenModel, _digest

METHOD = "bounded_research_workflow_v1"
MAX_STAGE_PAYLOAD_BYTES = 3 * 1024 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024


class ResearchBudget(FrozenModel):
    """Fixed ceilings, not optimization or evidence-confidence thresholds."""

    max_provider_requests: int = Field(default=0, ge=0, le=5)
    max_seconds: int = Field(default=30, ge=1, le=120)
    stop_after_observed_sources: int | None = Field(default=None, ge=1, le=4)


class _ExecutionControl:
    """One synchronous run, no automatic retry or alternative provider.

    Guard every actual adapter transport invocation as well as dispatch.
    A denied invocation may still be counted by the legacy adapter; retain
    both accounting systems rather than rewriting the original receipt.
    """

    def __init__(self, budget, started):
        self.budget = budget
        self.started = started
        self.started_requests = 0
        self.denied_requests = 0
        self.observed_sources = 0
        self.stop_reason = None
        self.operations = []
        self.receipts = {}
        self.accepted_signals = {}
        self._active = None

    def expired(self):
        return _monotonic() - self.started >= self.budget.max_seconds

    def before(self, request, receipt):
        reason = self.stop_reason
        if reason is None and self.expired():
            reason = "deadline_reached"
        if reason is None and (self.started_requests + receipt["max_provider_requests"]
                               > self.budget.max_provider_requests):
            reason = "provider_request_budget_exhausted"
        row = {
            "source": request.source, "request_id": receipt["request_id"],
            "max_provider_requests": receipt["max_provider_requests"],
            "dispatch_status": "not_started" if reason else "started",
            "stop_reason": reason, "transport_requests_started": 0, "transport_requests_denied": 0,
            "adapter_requests_attempted": 0, "adapter_status": "planned",
        }
        self.operations.append(row)
        self.receipts[request.source] = receipt
        if reason:
            self.stop_reason = reason
            return False
        self._active = row
        return True

    def fetcher(self, source):
        # Resolve only the fixed transports already selected by V6.01.
        transport = {"wikimedia": wiki._http_get, "hn": hn._fetch, "npm": packages._http_get,
                     "pypi": packages._http_get, "stackoverflow": stack._http_get}[source]

        def guarded(*args, **kwargs):
            row = self._active
            if row is None or row["source"] != source:
                raise RuntimeError("No active authorized source operation")
            reason = self.stop_reason
            if reason is None and self.expired():
                reason = "deadline_reached"
            if reason is None and (self.started_requests >= self.budget.max_provider_requests
                                   or row["transport_requests_started"] >= row["max_provider_requests"]):
                reason = "provider_request_budget_exhausted"
            if reason:
                row["transport_requests_denied"] += 1
                self.denied_requests += 1
                row["stop_reason"] = self.stop_reason = reason
                raise RuntimeError("Local research transport budget reached")
            row["transport_requests_started"] += 1
            self.started_requests += 1
            return transport(*args, **kwargs)

        return guarded

    def after(self, request, receipt, accepted):
        row = self._active
        if row is None or row["source"] != request.source:
            raise RuntimeError("Research operation accounting mismatch")
        row.update(adapter_requests_attempted=receipt["requests_attempted"], adapter_status=receipt["status"])
        self.receipts[request.source] = receipt
        for signal in accepted:
            sid = _digest(signal)
            item = self.accepted_signals.setdefault(sid, {"signal_id": sid, "signal": signal, "request_ids": []})
            if receipt["request_id"] not in item["request_ids"]:
                item["request_ids"].append(receipt["request_id"])
        if (receipt["requests_attempted"] != row["transport_requests_started"] + row["transport_requests_denied"]
                or receipt["status"] == "invalid_adapter_receipt"):
            row["dispatch_status"] = "accounting_uncertain"
            self.stop_reason = "source_accounting_uncertain"
        elif row["transport_requests_denied"]:
            row["dispatch_status"] = "locally_interrupted_before_transport"
        else:
            row["dispatch_status"] = "completed"
            if receipt["status"] == "observed" and receipt["signal_ids"]:
                self.observed_sources += 1
            if receipt["status"] == "input_capacity_exceeded":
                self.stop_reason = "input_capacity_exhausted"
        self._active = None
        if self.stop_reason is None:
            if self.expired():
                self.stop_reason = "deadline_reached"
            elif (self.budget.stop_after_observed_sources is not None
                  and self.observed_sources >= self.budget.stop_after_observed_sources):
                self.stop_reason = "observed_source_target_reached"
        row["stop_reason"] = self.stop_reason


class _Stages:
    """Preserve compact receipts even if a large detailed payload is omitted."""

    def __init__(self, control):
        self.control = control
        self.rows = []
        self.payload_bytes = 0

    def save(self, name, value):
        raw = _bounded(value)
        size = len(raw.encode("utf-8"))
        kept = self.payload_bytes + size <= MAX_STAGE_PAYLOAD_BYTES
        if kept:
            self.payload_bytes += size
        self.rows.append({
            "stage": name, "execution_status": "completed", "result_status": value["status"],
            "result_id": value.get("report_id") or value.get("forecast_id") or value.get("evaluation_id"),
            "payload_bytes": size, "payload_omitted": not kept, "result": value if kept else None,
        })
        return value

    def run(self, name, fn, *, preflight=False):
        if self.control.expired():
            self.rows.append({"stage": name, "execution_status": "skipped_deadline",
                              "result_status": None, "result_id": None, "payload_omitted": False, "result": None})
            return None
        try:
            return self.save(name, fn())
        except Exception as exc:
            if preflight:
                raise
            # Never include paths, raw provider output or exception text.
            known = isinstance(exc, (ValueError, OSError, sqlite3.Error))
            self.rows.append({"stage": name, "execution_status": "failed",
                              "result_status": ("local_stage_unavailable_or_invalid" if known
                                                else "local_stage_unexpected_error"),
                              "result_id": None, "payload_omitted": False, "result": None})
            return None


def run_research_workflow(*, requests=(), imported_signals=(), history_path=None, history_source_id=None,
                          forecast_target=None, calibration_origins=(), evaluation_origins=(),
                          context_snapshots=(), news_report=None, research_goal="trend_validation", window_days=7,
                          execute=False, budget=None, as_of=None):
    """One explicit, bounded workflow; all forecast inputs are retained history.

    Forecast/evaluation use the initial UTC cutoff, independent of live
    collection. No automatic ingestion of new observations. Local history
    validation is a separate stage, not relabeled as fresh source data.
    """
    started = _monotonic()
    if type(execute) is not bool or (execute and as_of is not None):
        raise ValueError("Live research requires explicit opt-in and current cutoff")
    if budget is not None and not isinstance(budget, ResearchBudget):
        raise ValueError("Expected typed ResearchBudget")
    budget = ResearchBudget.model_validate_json((budget or ResearchBudget()).model_dump_json())
    if execute and (not requests or budget.max_provider_requests == 0):
        raise ValueError("Live research requires selected sources and positive explicit request budget")
    if history_path is None and (history_source_id is not None or forecast_target is not None):
        raise ValueError("History filter and forecasts require explicit retained local history")
    if history_source_id is not None:
        _source(history_source_id)
    if forecast_target is not None:
        if not isinstance(forecast_target, ForecastTarget):
            raise ValueError("Expected typed ForecastTarget")
        forecast_target = ForecastTarget.model_validate_json(forecast_target.model_dump_json())
    if not isinstance(calibration_origins, (list, tuple)) or not isinstance(evaluation_origins, (list, tuple)):
        raise ValueError("Expected explicit chronological origin lists")
    if (calibration_origins or evaluation_origins) and (forecast_target is None or not evaluation_origins):
        raise ValueError("Forecast evaluation requires target and evaluation origins")
    cutoff = _stamp(as_of if as_of is not None else investigation._now().isoformat())
    if evaluation_origins:
        _origins(calibration_origins, evaluation_origins, cutoff, forecast_target.horizon_periods)
    control = _ExecutionControl(budget, started)
    stages = _Stages(control)
    common = {"context_snapshots": context_snapshots, "research_goal": research_goal}
    validation = {**common, "news_report": news_report, "window_days": window_days}

    # The canonical V6 preflight validates every explicit request, combined
    # input capacity and context before any provider I/O. Preserve the plan
    # even if the remaining deadline expires before further stages.
    plan = stages.save("collection_plan", investigation.investigate_trend_signals(
        requests=requests, imported_signals=imported_signals, as_of=cutoff, **common,
    ))
    local = stages.run("supplied_evidence_validation", lambda: validate_trend(
        trend_report=plan, as_of=cutoff, **validation,
    ), preflight=True)
    if history_path is not None:
        stages.run("retained_history_validation", lambda: validate_trend(
            history_path=history_path, history_source_id=history_source_id, as_of=cutoff, **validation,
        ))
    if forecast_target is not None:
        stages.run("forecast_preview", lambda: prepare_count_forecast(
            target=forecast_target, history_path=history_path, as_of=cutoff,
        ))
    if evaluation_origins:
        stages.run("forecast_evaluation", lambda: evaluate_count_forecasts(
            target=forecast_target, history_path=history_path, calibration_origins=calibration_origins,
            evaluation_origins=evaluation_origins, evaluation_as_of=cutoff,
        ))

    collected = None
    if execute and local is not None:
        collected = stages.run("live_collection", lambda: investigation.investigate_trend_signals(
            requests=requests, imported_signals=imported_signals, execute=True,
            _execution_control=control, **common,
        ))
        if collected is not None:
            stages.run("collected_evidence_validation", lambda: validate_trend(
                trend_report=collected, as_of=collected["completed_at"], **validation,
            ))
    elif execute:
        stages.rows.append({"stage": "live_collection", "execution_status": "skipped_deadline",
                            "result_status": None, "result_id": None, "payload_omitted": False, "result": None})
    receipts = (collected["source_receipts"] if collected is not None else [
        control.receipts.get(r["request"]["source"], r) for r in plan["source_receipts"]
    ])
    recovered_signals = ([] if collected is not None else [
        control.accepted_signals[i] for i in sorted(control.accepted_signals)
    ])
    # Preserve the explicit plan even when a stage payload is omitted. For an
    # uncompleted live report, operations still expose exact transport counts
    # and attempted source outcomes; do not present plan rows as observations.
    operation_ids = {row["source"] for row in control.operations}
    for receipt in receipts:
        request = receipt["request"]
        if request["source"] not in operation_ids:
            control.operations.append({
                "source": request["source"], "request_id": receipt["request_id"],
                "max_provider_requests": receipt["max_provider_requests"],
                "dispatch_status": "not_started", "stop_reason": (
                    "plan_only" if not execute else "deadline_reached" if control.expired()
                    else "collection_not_completed"),
                "transport_requests_started": 0, "transport_requests_denied": 0,
                "adapter_requests_attempted": 0, "adapter_status": "planned",
            })
    if control.expired() and control.stop_reason is None:
        control.stop_reason = "deadline_reached"
    elapsed = max(0.0, _monotonic()-started)
    skipped = any(x["execution_status"] != "completed" or x["payload_omitted"] for x in stages.rows)
    source_incomplete = execute and (
        collected is None or any(r["status"] != "observed" for r in receipts)
    )
    result = {
        "schema_version": 1, "method": METHOD, "as_of": cutoff,
        "status": "partial_workflow" if skipped or source_incomplete else (
            "live_workflow_completed" if execute else "local_workflow_completed"),
        "budget": budget.model_dump(mode="json"), "execute_requested": execute,
        "elapsed_seconds": round(elapsed, 6), "deadline_reached": elapsed >= budget.max_seconds,
        "hard_wall_clock_deadline_guaranteed": False,
        "stop_reason": control.stop_reason or ("plan_only" if not execute else "authorized_sources_exhausted"),
        "provider_requests_started": control.started_requests, "provider_requests_denied": control.denied_requests,
        "observed_complete_sources": control.observed_sources,
        "source_operations": control.operations, "source_receipts": receipts,
        "collection_report_id": collected["report_id"] if collected is not None else None,
        "source_receipts_from_completed_live_report": collected is not None,
        "recovered_collection_signals": recovered_signals,
        "recovered_signals_fully_synthesized": False,
        "collection_plan_id": plan["report_id"], "stages": stages.rows,
        "stage_payload_bytes": stages.payload_bytes,
        "network_performed": (True if control.started_requests else None
                              if control.stop_reason == "source_accounting_uncertain" else False),
        "paid_services_used": False,
        "automatic_retries": False, "automatic_followup_queries": False,
        "history_written": False, "monitor_state_written": False, "outbound_sent": False,
        "predictive_superiority_verified": False, "global_trend_verdict": None,
        "market_demand_score": None, "business_success_probability": None, "causal_verdict": None,
        "limitations": [
            "The workflow executes only explicit source requests in canonical source order; no inferred query or fallback.",
            "The request ceiling counts actual fixed adapter transport invocations, including failed attempts.",
            "A local denial may appear as an attempted request in the original adapter receipt; orchestration accounting distinguishes it.",
            "Monotonic deadline prevents starting further stages or transport calls; an active synchronous operation may finish after it.",
            "Existing provider connect/read timeouts, response caps, shared cache, daily quotas and backoff remain in force.",
            "The observed-source stopping target counts complete source receipts, not source independence or adequate evidence.",
            "Forecasts and optional evaluation use only retained history at the initial cutoff, never newly fetched or backdated imports.",
            "Source failures, omitted detail, planned sources and stage abstentions are not negative evidence or zero measurements.",
            "If live report synthesis fails, completed projected receipts and accepted transport signals are retained separately; not a validated report.",
            "No prospective forecast issuance, independently verified holdout, causation, purchasing or commercial prediction is established.",
        ],
    }
    _bounded(result, MAX_OUTPUT_BYTES)
    result["workflow_id"] = _digest(result)
    return result


def format_research_workflow_markdown(report):
    """Compact escaped stage/receipt summary; complete retained details in JSON."""
    _fingerprint(report, METHOD, "workflow_id")
    lines = ["# Bounded research workflow", "", "Status: " + _md(report["status"]),
             "Stop: " + _md(report["stop_reason"]),
             "Provider requests started: " + str(report["provider_requests_started"]), "", "## Stages", ""]
    for stage in report["stages"]:
        lines.append("- " + _md(stage["stage"]) + ": " + _md(stage["execution_status"])
                     + (" / " + _md(stage["result_status"]) if stage["result_status"] else "")
                     + (" (detail omitted by output budget)" if stage["payload_omitted"] else ""))
    lines.extend(["", "## Source operations", ""])
    for row in report["source_operations"]:
        lines.append("- " + _md(row["source"]) + ": " + _md(row["dispatch_status"])
                     + " / " + _md(row["adapter_status"]))
    lines.extend(["", "## Limitations", ""])
    lines.extend("- " + _md(x) for x in report["limitations"])
    return "\n".join(lines) + "\n"
