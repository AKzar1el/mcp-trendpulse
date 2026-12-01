"""V6.01: plan-first orchestration of existing source-scoped M00 signals.

No new transport, credentials, normalization method, score, or MCP surface.
Only explicit keyless source selections can execute. Imports remain unverified
caller-supplied records; original provider quotas and caches still apply.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import unquote

from pydantic import Field, model_validator

from mcp_trendpulse.intelligence_hn_algolia import discover_hn_discussions
from mcp_trendpulse.intelligence_lifecycle import MAX_SERIES, _series_key, analyze_lifecycle
from mcp_trendpulse.intelligence_package_downloads import discover_package_downloads
from mcp_trendpulse.intelligence_research import (
    MAX_INPUT_BYTES, MAX_INPUT_SIGNALS, _SECRET, _checked_signal, synthesize_public_research,
)
from mcp_trendpulse.intelligence_signal import TrendSignal
from mcp_trendpulse.intelligence_stackexchange import discover_stackoverflow_questions
from mcp_trendpulse.intelligence_trend_compare import analyze_advanced_trends
from mcp_trendpulse.intelligence_trend_dimensions import analyze_evidence_dimensions
from mcp_trendpulse.intelligence_wikimedia import discover_pageviews
from mcp_trendpulse.news_intelligence_schema import FrozenModel, _digest, _text, _utc

MAX_OPERATIONS = 4
_METHOD = "bounded_trend_signal_investigation_v1"
_METRICS = {
    "wikimedia": "wikimedia_pageviews",
    "hn": "hacker_news_story_mentions",
    "npm": "npm_package_downloads",
    "pypi": "pypi_package_downloads",
    "stackoverflow": "stackexchange_question_mentions",
}
_OK = frozenset({"observed", "observed_partial", "no_data"})
_FAILURES = frozenset({
    "unavailable", "provider_cooldown", "provider_rate_limited", "provider_unavailable",
    "provider_error", "local_daily_budget_exhausted", "local_budget_unavailable",
    "local_cooldown_unavailable", "response_too_large", "metadata_unavailable",
    "source_unavailable", "zero_or_not_loaded_unknown", "package_not_found_or_data_unavailable",
    "invalid_source_shape", "invalid_source_scope", "invalid_source_window",
    "invalid_source_metadata", "article_not_found", "invalid_article_metadata",
    "redirect_requires_canonical_title", "canonical_title_mismatch", "disambiguation_requires_article",
})


def _now():
    return datetime.now(timezone.utc)


def _screen(value):
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if _SECRET.search(encoded) or _SECRET.search(unquote(encoded)):
        raise ValueError("Recognizable sensitive material in public trend inputs")


class SignalRequest(FrozenModel):
    """One explicit, literal public source selection; no inferred entity match."""

    source: Literal["wikimedia", "hn", "npm", "pypi", "stackoverflow"]
    selector: str
    days: int = Field(default=7, ge=1, le=30, strict=True)
    project: str | None = None
    term: str = ""
    end_date: str | None = None
    limit: int = Field(default=10, ge=1, le=20, strict=True)

    @model_validator(mode="after")
    def _check(self):
        _text(self.selector, 180)
        if self.source == "wikimedia":
            if self.project is None or self.term or self.limit != 10:
                raise ValueError("Wikimedia requires explicit project and article")
        elif self.project is not None or self.end_date is not None:
            raise ValueError("Project and end date are Wikimedia-only")
        if self.source != "stackoverflow" and self.term:
            raise ValueError("Secondary term is Stack Overflow-only")
        if self.source in ("npm", "pypi") and (self.days not in (7, 30) or self.limit != 10):
            raise ValueError("Package window is 7 or 30 days")
        _screen(self.model_dump(mode="json"))
        return self


def _dispatch(request, *, execute, observed, cache, fetcher=None):
    common = dict(days=request.days, execute=execute, observed_at=observed, cache=cache)
    if fetcher is not None:
        common["fetcher"] = fetcher
    if request.source == "wikimedia":
        return discover_pageviews(article_title=request.selector, project=request.project,
                                  end_date=request.end_date, **common)
    if request.source == "hn":
        return discover_hn_discussions(query=request.selector, tag="story", limit=request.limit, **common)
    if request.source == "stackoverflow":
        return discover_stackoverflow_questions(tag=request.selector, term=request.term,
                                                limit=request.limit, **common)
    return discover_package_downloads(ecosystem=request.source, package=request.selector, **common)


def _capacity(request):
    if request.source == "wikimedia":
        return request.days * 2
    if request.source in ("npm", "pypi"):
        return request.days
    return request.limit


def _scope_fields(request):
    if request.source == "wikimedia":
        return ("project", "article_title", "language", "country", "window", "access", "agent", "granularity")
    if request.source in ("npm", "pypi"):
        return ("ecosystem", "package", "days", "country", "language", "mirror_handling")
    if request.source == "hn":
        return ("query", "tag", "window", "limit", "country", "language")
    return ("tag", "term", "site", "window", "limit", "country", "language")


def _safe_signal(raw, cutoff):
    # Revalidate model instances as serialized representations; model_copy
    # updates cannot bypass M00 or M14 validation in this entrypoint.
    if isinstance(raw, TrendSignal):
        raw = raw.model_dump(mode="json")
    signal = _checked_signal(raw)
    if signal.observed_at > cutoff or signal.period.end_date > signal.observed_at.date():
        raise ValueError("Signal is outside the observation cutoff")
    data = signal.model_dump(mode="json")
    _screen(data)
    return signal, data


def _payload_bytes(rows):
    return len(json.dumps(rows, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8"))


def _plan_receipt(request, plan):
    scope = {k: plan[k] for k in _scope_fields(request)}
    receipt = {
        "request": request.model_dump(mode="json"), "source_id": plan["source"],
        "source_url": plan["source_url"], "scope": scope, "status": "planned",
        "max_signal_records": _capacity(request),
        "max_provider_requests": 2 if request.source == "wikimedia" else 1,
        "requests_attempted": 0, "network_performed": False, "cache_hit": False,
        "observed_at": None, "source_window": None, "signal_ids": [],
        "missing_dates": None, "source_rows_received": None, "source_rows_rejected": None,
        "input_capacity_omission": False, "source_coverage": None,
    }
    receipt["request_id"] = _digest([receipt["request"], receipt["source_id"], receipt["scope"]])
    _screen(receipt)
    return receipt


def _window(request, plan, result, observed):
    # Validate only the source-specific bounded window metadata we consume.
    if request.source in ("npm", "pypi"):
        window = result.get("window")
        if window is None and result["status"] == "no_data":
            return None, None, None
        if not isinstance(window, dict) or set(window) != {"start", "end", "days_expected"}:
            raise ValueError("Invalid package observation window")
        first, last = date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
        if (window["days_expected"] != request.days or (last - first).days + 1 != request.days
                or last >= observed.date()):
            raise ValueError("Invalid package observation window")
        return {"start": first.isoformat(), "end": last.isoformat(), "days_expected": request.days}, first, last
    window = plan["window"]
    if request.source == "wikimedia":
        return window, date.fromisoformat(window["previous_start_date"]), date.fromisoformat(window["end_date"])
    first = datetime.fromtimestamp(window["start_epoch_inclusive"], tz=timezone.utc).date()
    last = datetime.fromtimestamp(window["end_epoch_exclusive"] - 1, tz=timezone.utc).date()
    return window, first, last


def _count(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _source_coverage(request, result):
    """Retain bounded provider coverage metadata without copying raw bodies."""
    if request.source == "wikimedia":
        verified = result.get("article_verification")
        return {"canonical_article_verified": verified == "verified_canonical_article"}
    if request.source in ("npm", "pypi"):
        return {key: _count(result.get(key))
                for key in ("source_lag_days", "source_rows_all_history")}
    if request.source == "hn":
        more = result.get("source_other_pages_present")
        return {
            "source_total_matches_reported": _count(result.get("source_total_matches_reported")),
            "matching_hits_not_fetched_reported": _count(result.get("matching_hits_not_fetched_reported")),
            "source_other_pages_present": more if type(more) is bool else None,
            "first_page_only": True,
        }
    more = result.get("has_more")
    return {"has_more": more if type(more) is bool else None, "first_page_only": True,
            "quota_remaining": _count(result.get("quota_remaining")),
            "backoff_seconds": _count(result.get("backoff_seconds"))}


def _accept(request, plan, receipt, result, cutoff):
    """Project adapter receipts and only accept matching typed observations."""
    out = dict(receipt)
    out.update(status="invalid_adapter_receipt", network_performed=None, requests_attempted=None, cache_hit=None)
    if not isinstance(result, dict):
        return out, []
    attempts = result.get("requests_attempted")
    network, cached = result.get("network_performed"), result.get("cache_hit")
    if (type(attempts) is not int or not 0 <= attempts <= out["max_provider_requests"]
            or type(network) is not bool or network != bool(attempts)
            or type(cached) is not bool or (cached and network)):
        return out, []
    out.update(requests_attempted=attempts, network_performed=network, cache_hit=cached)
    status = result.get("status")
    if (result.get("source") != plan["source"] or result.get("source_url") != plan["source_url"]
            or result.get("paid_services_used") is not False
            or any(result.get(k) != plan[k] for k in _scope_fields(request))):
        return out, []
    if not isinstance(status, str) or status not in _OK:
        out["status"] = status if isinstance(status, str) and status in _FAILURES else "other_source_unavailable"
        return out, []
    if not (network or cached):
        return out, []
    if request.source == "wikimedia" and result.get("article_verification") != "verified_canonical_article":
        return out, []
    try:
        observed = datetime.fromisoformat(_utc(result.get("observed_at")))
        if observed > cutoff:
            raise ValueError("Adapter timestamp after cutoff")
        window, first, last = _window(request, plan, result, observed)
        rows = result.get("signals")
        if (not isinstance(rows, list) or len(rows) > _capacity(request)
                or (status == "no_data") != (not rows)):
            raise ValueError("Invalid adapter signal collection")
        selected = []
        days = set()
        for raw in rows:
            signal, data = _safe_signal(raw, cutoff)
            term = (plan["article_title"] if request.source == "wikimedia" else
                    plan["package"] if request.source in ("npm", "pypi") else
                    plan["query"] if request.source == "hn" else plan["term"] or plan["tag"])
            if (signal.source_id != plan["source"] or signal.source_url != plan["source_url"]
                    or signal.metric_type != _METRICS[request.source]
                    or signal.raw_term != term or signal.normalized_term != term.casefold()
                    or signal.country != plan["country"] or signal.language != plan["language"]
                    or signal.observed_at != observed or signal.provenance.is_observed_search_query
                    or signal.period.granularity != "daily"
                    or signal.period.start_date != signal.period.end_date
                    or signal.coverage_status not in ("observed", "partial")
                    or first is None or not first <= signal.period.start_date <= last
                    or signal.period.start_date in days):
                raise ValueError("Adapter signal scope mismatch")
            if request.source in ("hn", "stackoverflow") and signal.coverage_status != "partial":
                raise ValueError("Discussion first-page measurements must remain partial")
            days.add(signal.period.start_date)
            selected.append(data)
        missing = result.get("missing_dates")
        if missing is not None:
            if not isinstance(missing, list) or len(missing) > _capacity(request):
                raise ValueError("Invalid missing period list")
            missing = sorted({date.fromisoformat(d).isoformat() for d in missing})
            if any(first is None or not first <= date.fromisoformat(d) <= last
                   or date.fromisoformat(d) in days for d in missing):
                raise ValueError("Invalid missing period scope")
        if request.source in ("npm", "pypi", "wikimedia") and first is not None:
            expected = {(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)}
            actual_missing = sorted(expected - {d.isoformat() for d in days})
            if missing != actual_missing or (status == "observed" and actual_missing):
                raise ValueError("Inconsistent source coverage")
    except (ValueError, TypeError, KeyError, OverflowError):
        return out, []
    out.update(status=status, observed_at=observed.isoformat(), source_window=window,
               missing_dates=missing, source_rows_received=_count(result.get("source_rows_received")),
               source_rows_rejected=_count(result.get("source_rows_rejected")),
               source_coverage=_source_coverage(request, result))
    return out, selected


def investigate_trend_signals(*, requests=(), imported_signals=(), execute=False, as_of=None, cache=None,
                              context_snapshots=(), research_goal="trend_validation", _execution_control=None):
    """Collect at most four explicitly selected existing keyless source adapters.

    Historical as_of is replay/plan only. Live requests use a single UTC start
    for the existing adapters' observation anchors. Finish time is separate.
    No imported terms automatically become live requests.
    """
    if _execution_control is not None and not execute:
        raise ValueError("Execution control requires explicit live collection")
    if type(execute) is not bool or (execute and as_of is not None):
        raise ValueError("Live collection requires explicit opt-in and current observation time")
    if not isinstance(requests, (list, tuple)) or len(requests) > MAX_OPERATIONS:
        raise ValueError("Source operation budget exceeded")
    if not isinstance(imported_signals, (list, tuple)) or len(imported_signals) > MAX_INPUT_SIGNALS:
        raise ValueError("Imported signal budget exceeded")
    start = _now() if as_of is None else datetime.fromisoformat(_utc(as_of))
    if start > _now():
        raise ValueError("Investigation cutoff is in the future")
    clean = []
    for request in requests:
        if not isinstance(request, SignalRequest):
            raise ValueError("Expected typed signal request")
        clean.append(SignalRequest.model_validate_json(request.model_dump_json()))
    if len({r.source for r in clean}) != len(clean) or (execute and not clean):
        raise ValueError("Select distinct source types for explicit collection")
    if len(imported_signals) + sum(_capacity(r) for r in clean) > MAX_INPUT_SIGNALS:
        raise ValueError("Combined signal capacity exceeds M14 input budget")
    records, origins = {}, {}

    def add(data, origin):
        sid = _digest(data)
        records[sid] = data
        origins.setdefault(sid, set()).add(origin)
        return sid

    for raw in imported_signals:
        _, data = _safe_signal(raw, start)
        add(data, "caller_import")
    if _payload_bytes(list(records.values())) > MAX_INPUT_BYTES:
        raise ValueError("Imported signals exceed M14 byte budget")

    # Validate all optional saved evidence and ranking policy before live I/O.
    dimensions = analyze_evidence_dimensions(
        [records[k] for k in sorted(records)], as_of=start.isoformat(),
        context_snapshots=context_snapshots, research_goal=research_goal,
    )
    # Preflight every source and request before any live operation.
    plans = []
    for request in sorted(clean, key=lambda x: x.source):
        plan = _dispatch(request, execute=False, observed=start, cache=cache)
        receipt = _plan_receipt(request, plan)
        plans.append((request, plan, receipt))

    receipts = []
    for request, plan, receipt in plans:
        if not execute:
            receipts.append(receipt)
            continue
        if _execution_control is not None and not _execution_control.before(request, receipt):
            receipts.append(receipt)
            continue
        if _execution_control is None:
            result = _dispatch(request, execute=True, observed=start, cache=cache)
            out, accepted = _accept(request, plan, receipt, result, _now())
        else:
            try:
                result = _dispatch(request, execute=True, observed=start, cache=cache,
                                   fetcher=_execution_control.fetcher(request.source))
                out, accepted = _accept(request, plan, receipt, result, _now())
            except Exception:
                # A failed controlled operation must not erase completed
                # receipts or leak exception text. Unknown accounting stops
                # subsequent operations in the orchestration controller.
                out, accepted = dict(receipt), []
                out.update(status="other_source_unavailable", network_performed=None,
                           requests_attempted=None, cache_hit=None)
        candidate = {**records, **{_digest(row): row for row in accepted}}
        if _payload_bytes(list(candidate.values())) > MAX_INPUT_BYTES:
            out.update(status="input_capacity_exceeded", input_capacity_omission=True)
        else:
            out["signal_ids"] = sorted({add(row, out["request_id"]) for row in accepted})
        receipts.append(out)
        if _execution_control is not None:
            _execution_control.after(request, out, [records[i] for i in out["signal_ids"]])

    rows = [records[k] for k in sorted(records)]
    # Existing analysis surfaces retain their own limits and semantics.
    research = synthesize_public_research(rows) if rows else None
    series_count = len({_series_key(_checked_signal(row)) for row in rows})
    lifecycle = analyze_lifecycle(rows) if rows and series_count <= MAX_SERIES else None
    finished = _now() if execute else start
    advanced = analyze_advanced_trends(rows, as_of=finished.isoformat()) if lifecycle is not None else None
    if execute:
        dimensions = analyze_evidence_dimensions(rows, as_of=finished.isoformat(),
                                                 context_snapshots=context_snapshots, research_goal=research_goal)
    network_flags = [r["network_performed"] for r in receipts]
    counts = [r["requests_attempted"] for r in receipts]
    report = {
        "schema_version": 1, "method": _METHOD, "execute_requested": execute,
        "as_of": start.isoformat(), "completed_at": finished.isoformat(),
        "status": ("offline_replay" if rows else "planned") if not execute else (
            "observed_partial" if any(r["status"] not in _OK or r["status"] == "observed_partial" for r in receipts)
            and any(r["status"] in _OK for r in receipts) else
            "observed" if any(r["status"] == "observed" for r in receipts) else
            "no_data" if all(r["status"] == "no_data" for r in receipts) else "unavailable"
        ),
        "source_receipts": receipts,
        "signals": [{"signal_id": sid, "origins": sorted(origins[sid]), "signal": records[sid],
                     "normalization_batch_proxy": records[sid]["observed_at"]
                     if records[sid]["metric_type"] == "google_trends_normalized_interest" else None}
                    for sid in sorted(records)],
        "signal_count": len(rows), "imported_signal_count": len(imported_signals),
        "research_report": research,
        "lifecycle_report": lifecycle,
        "advanced_comparison": advanced,
        "evidence_dimensions": dimensions,
        "lifecycle_status": "analyzed" if lifecycle is not None else "series_budget_exceeded" if rows else "no_signals",
        "lifecycle_series_count": series_count,
        "provider_requests_attempted": None if None in counts else sum(counts),
        "network_performed": True if True in network_flags else None if None in network_flags else False,
        "paid_services_used": False, "automatic_retries": False,
        "cross_source_metric_comparison_performed": False,
        "source_independence": "unknown", "market_demand_score": None,
        "limitations": [
            "M00 source observations remain original units and exact scope; imports are caller-supplied, not re-authenticated.",
            "Requests select explicit source entities; no cross-provider entity equivalence or independent users are verified.",
            "M13/M14 are existing source-specific analyses, not an aggregate demand score or forecast.",
            "Observed_at is the original adapter capture anchor, not publication time or independently verified availability time.",
            "The original Google normalization cohort proxy is observed_at with source and scope; no cross-batch rescaling is attempted.",
            "M14 summary uses its legacy source identity and bounded previews; full exact input representations are retained separately.",
            "No data, unavailable, partial and measured zero are distinct; absence of signals does not establish zero activity.",
            "Source adapter caches, quota and public-source rights remain applicable; no paid or credentialed fallback.",
        ],
    }
    _screen(report)
    report["report_id"] = _digest(report)
    return report
