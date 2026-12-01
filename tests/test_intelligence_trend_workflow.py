"""V7.05 bounded orchestration against actual adapter and local history contracts."""
import pytest

from mcp_trendpulse import intelligence_package_downloads as packages
from mcp_trendpulse import intelligence_trend_investigate as trend
from mcp_trendpulse import intelligence_trend_workflow as workflow
from mcp_trendpulse import intelligence_wikimedia as wiki
from mcp_trendpulse.intelligence_trend_forecast import ForecastTarget
from mcp_trendpulse.news_intelligence_schema import _digest

from tests.test_intelligence_trend_monitor import clock, retain, signal, stamp

CUT = stamp(28)


@pytest.fixture(autouse=True)
def fixed_clock(tmp_path, monkeypatch):
    clock(monkeypatch, 28)
    monkeypatch.setenv("TRENDPULSE_INTEL_CACHE_DIR", str(tmp_path/"shared-cache"))


def stages(r):
    return {x["stage"]: x for x in r["stages"]}


def package_requests():
    return [trend.SignalRequest(source="pypi", selector="pydantic"),
            trend.SignalRequest(source="npm", selector="zod")]


def npm_payload():
    return {"package": "zod", "start": "2026-11-21", "end": "2026-11-27",
            "downloads": [{"day": f"2026-11-{21+i}", "downloads": i} for i in range(7)]}


def test_default_local_plan_and_original_signal_no_cache_creation(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected transport")
    monkeypatch.setattr(packages, "_http_get", forbidden)
    r = workflow.run_research_workflow(requests=package_requests(), imported_signals=[signal(20, 0)], as_of=CUT)
    assert r["status"] == "local_workflow_completed" and r["stop_reason"] == "plan_only"
    assert all(x["status"] == "planned" for x in r["source_receipts"])
    assert r["provider_requests_started"] == 0 and not r["network_performed"]
    assert not (tmp_path/"shared-cache").exists()
    assert stages(r)["supplied_evidence_validation"]["result"]["signals"][0]["signal"]["value"] == 0
    assert r["workflow_id"] == _digest({k:v for k,v in r.items() if k != "workflow_id"})
    assert "Bounded research workflow" in workflow.format_research_workflow_markdown(r)


def test_partial_live_collection_preserves_success_and_failure(tmp_path, monkeypatch):
    calls = []

    def fetch(url, ecosystem):
        calls.append(ecosystem)
        return (200, npm_payload()) if ecosystem == "npm" else (503, {})

    monkeypatch.setattr(packages, "_http_get", fetch)
    r = workflow.run_research_workflow(requests=package_requests(), execute=True,
                                      budget=workflow.ResearchBudget(max_provider_requests=2))
    assert calls == ["npm", "pypi"] and r["provider_requests_started"] == 2
    assert r["status"] == "partial_workflow"
    assert [x["status"] for x in r["source_receipts"]] == ["observed", "provider_rate_limited"]
    assert r["observed_complete_sources"] == 1
    assert r["source_receipts_from_completed_live_report"]
    validation = stages(r)["collected_evidence_validation"]["result"]
    assert len(validation["signals"]) == 7 and len(validation["unavailable_source_receipt_ids"]) == 1
    assert (tmp_path/"shared-cache"/"intelligence.sqlite3").exists()
    assert not r["history_written"] and not r["automatic_retries"]
    # Existing shared durable cooldown applies to a second explicit run.
    again = workflow.run_research_workflow(requests=[package_requests()[0]], execute=True,
                                          budget=workflow.ResearchBudget(max_provider_requests=1))
    assert again["provider_requests_started"] == 0
    assert again["source_receipts"][0]["status"] == "provider_cooldown"
    assert calls == ["npm", "pypi"]


@pytest.mark.parametrize(("budget", "reason"), [
    (workflow.ResearchBudget(max_provider_requests=1), "provider_request_budget_exhausted"),
    (workflow.ResearchBudget(max_provider_requests=2, stop_after_observed_sources=1),
     "observed_source_target_reached"),
])
def test_explicit_stop_leaves_remaining_receipt_planned(monkeypatch, budget, reason):
    calls = []

    def fetch(url, ecosystem):
        calls.append(ecosystem)
        return 200, npm_payload()

    monkeypatch.setattr(packages, "_http_get", fetch)
    r = workflow.run_research_workflow(requests=package_requests(), execute=True, budget=budget)
    assert calls == ["npm"] and r["stop_reason"] == reason
    assert r["source_receipts"][1]["status"] == "planned"
    assert r["source_operations"][1]["dispatch_status"] == "not_started"
    assert r["status"] == "partial_workflow"


def test_wikimedia_second_transport_denied_after_deadline(monkeypatch):
    seconds = [0]
    monkeypatch.setattr(workflow, "_monotonic", lambda: seconds[0])
    calls = []

    def fetch(url, params):
        calls.append(url)
        assert params
        seconds[0] = 3
        return 200, {"query": {"pages": [{"pageid": 123, "ns": 0, "title": "Python", "pageprops": {}}]}}

    monkeypatch.setattr(wiki, "_http_get", fetch)
    r = workflow.run_research_workflow(
        requests=[trend.SignalRequest(source="wikimedia", selector="Python", project="en.wikipedia.org", days=2)],
        execute=True, budget=workflow.ResearchBudget(max_provider_requests=2, max_seconds=2),
    )
    assert len(calls) == r["provider_requests_started"] == 1
    assert r["provider_requests_denied"] == 1
    op = r["source_operations"][0]
    assert op["adapter_requests_attempted"] == 2
    assert op["dispatch_status"] == "locally_interrupted_before_transport"
    assert r["deadline_reached"] and not r["hard_wall_clock_deadline_guaranteed"]
    assert r["stop_reason"] == "deadline_reached"
    assert stages(r)["collected_evidence_validation"]["execution_status"] == "skipped_deadline"


def test_worst_case_source_budget_blocks_partial_dispatch(monkeypatch):
    monkeypatch.setattr(wiki, "_http_get", lambda *args: pytest.fail("Unexpected transport"))
    r = workflow.run_research_workflow(
        requests=[trend.SignalRequest(source="wikimedia", selector="Python", project="en.wikipedia.org")],
        execute=True, budget=workflow.ResearchBudget(max_provider_requests=1),
    )
    assert r["provider_requests_started"] == 0
    assert r["source_receipts"][0]["status"] == "planned"
    assert r["source_operations"][0]["stop_reason"] == "provider_request_budget_exhausted"


def test_preflight_invalid_late_source_and_news_before_network(monkeypatch):
    monkeypatch.setattr(packages, "_http_get", lambda *args: pytest.fail("Unexpected transport"))
    budget = workflow.ResearchBudget(max_provider_requests=2)
    with pytest.raises(ValueError):
        workflow.run_research_workflow(
            requests=[package_requests()[1], trend.SignalRequest(source="pypi", selector="bad/package")],
            execute=True, budget=budget,
        )
    with pytest.raises(ValueError):
        workflow.run_research_workflow(requests=package_requests(), execute=True, budget=budget,
                                       news_report={"method": "untrusted"})
    with pytest.raises(ValueError):
        workflow.run_research_workflow(requests=package_requests(), execute=True)


def test_retained_forecast_not_trained_on_imports_or_new_collection(tmp_path, monkeypatch):
    db = tmp_path/"history.sqlite3"
    retain(db, [signal(d, 10+d, capture=28) for d in range(7, 28)], 28, monkeypatch)
    before = db.read_bytes()
    target = ForecastTarget.from_signal(signal(7, 17), horizon_periods=2)
    monkeypatch.setattr(packages, "_http_get", lambda *args: (200, npm_payload()))
    r = workflow.run_research_workflow(
        history_path=db, forecast_target=target, imported_signals=[signal(27, 999, capture=28)],
        requests=[package_requests()[1]], execute=True, budget=workflow.ResearchBudget(max_provider_requests=1),
    )
    forecast = stages(r)["forecast_preview"]["result"]
    assert forecast["status"] == "baseline_previews_available"
    assert forecast["training_periods"][-1]["value"] == 37
    assert len(forecast["training_records"]) == 21
    assert db.read_bytes() == before and not r["history_written"]
    assert not forecast["accuracy_evaluated"] and not r["predictive_superiority_verified"]
    assert r["provider_requests_started"] == 1


def test_forecast_evaluation_abstains_for_late_history(tmp_path, monkeypatch):
    db = tmp_path/"history.sqlite3"
    retain(db, [signal(d, 10+d, capture=28) for d in range(14)], 28, monkeypatch)
    target = ForecastTarget.from_signal(signal(0, 10), horizon_periods=1)
    r = workflow.run_research_workflow(history_path=db, forecast_target=target,
                                       evaluation_origins=[stamp(14)], as_of=CUT)
    result = stages(r)["forecast_evaluation"]["result"]
    assert result["status"] == "insufficient_eligible_outcomes"
    assert result["folds"][0]["reason"] == "no_retained_target_history"
    assert not result["independent_holdout_verified"]


def test_missing_history_stage_failure_preserves_supplied_validation(tmp_path):
    r = workflow.run_research_workflow(history_path=tmp_path/"absent.sqlite3",
                                       imported_signals=[signal(20, 10)], as_of=CUT)
    assert r["status"] == "partial_workflow"
    assert stages(r)["retained_history_validation"]["execution_status"] == "failed"
    assert stages(r)["supplied_evidence_validation"]["execution_status"] == "completed"
    assert not (tmp_path/"absent.sqlite3").exists()


def test_output_budget_keeps_receipts_and_explicit_omissions(monkeypatch):
    monkeypatch.setattr(workflow, "MAX_STAGE_PAYLOAD_BYTES", 1)
    r = workflow.run_research_workflow(requests=package_requests(), as_of=CUT)
    assert r["status"] == "partial_workflow"
    assert all(x["payload_omitted"] and x["result_id"] for x in r["stages"])
    assert len(r["source_receipts"]) == 2 and r["stage_payload_bytes"] == 0


def test_unknown_adapter_accounting_stops_remaining_sources(monkeypatch):
    monkeypatch.setattr(trend, "discover_package_downloads",
                        lambda **kw: {} if kw["execute"] else packages.discover_package_downloads(**kw))
    r = workflow.run_research_workflow(requests=package_requests(), execute=True,
                                      budget=workflow.ResearchBudget(max_provider_requests=2))
    assert r["stop_reason"] == "source_accounting_uncertain"
    assert r["source_operations"][0]["dispatch_status"] == "accounting_uncertain"
    assert r["source_receipts"][1]["status"] == "planned"
    assert r["provider_requests_started"] == 0


def test_invalid_budget_and_origin_plan():
    for value in (True, -1, 6):
        with pytest.raises(ValueError):
            workflow.ResearchBudget(max_provider_requests=value)
    with pytest.raises(ValueError):
        workflow.run_research_workflow(evaluation_origins=[CUT], as_of=CUT)
    with pytest.raises(ValueError):
        workflow.run_research_workflow(requests=package_requests(), execute=True, as_of=CUT,
                                       budget=workflow.ResearchBudget(max_provider_requests=2))


def test_deadline_before_live_dispatch_retains_plan(monkeypatch):
    ticks = iter([0, 2, 2, 2, 2, 2, 2])
    monkeypatch.setattr(workflow, "_monotonic", lambda: next(ticks, 2))
    r = workflow.run_research_workflow(requests=package_requests(), execute=True,
                                      budget=workflow.ResearchBudget(max_provider_requests=2, max_seconds=1))
    assert r["status"] == "partial_workflow" and r["stop_reason"] == "deadline_reached"
    assert r["provider_requests_started"] == 0 and all(x["status"] == "planned" for x in r["source_receipts"])


def test_synthesis_failure_preserves_completed_live_source_receipts(monkeypatch):
    monkeypatch.setattr(packages, "_http_get", lambda *args: (200, npm_payload()))
    original = trend.synthesize_public_research

    def fail_on_downloads(rows):
        if any(s["source_id"] == "npm_package_downloads" for s in rows):
            raise RuntimeError("Internal synthesis error with private diagnostic text")
        return original(rows)

    monkeypatch.setattr(trend, "synthesize_public_research", fail_on_downloads)
    r = workflow.run_research_workflow(
        requests=[package_requests()[1]], execute=True, budget=workflow.ResearchBudget(max_provider_requests=1),
    )
    assert r["status"] == "partial_workflow"
    assert stages(r)["live_collection"]["result_status"] == "local_stage_unexpected_error"
    assert r["source_receipts"][0]["status"] == "observed"
    assert r["source_receipts_from_completed_live_report"] is False
    assert len(r["recovered_collection_signals"]) == 7
    assert {s["signal_id"] for s in r["recovered_collection_signals"]} == set(r["source_receipts"][0]["signal_ids"])
    assert not r["recovered_signals_fully_synthesized"]
    assert r["provider_requests_started"] == 1 and r["network_performed"] is True


def test_cache_hit_reuses_original_capture_without_transport(monkeypatch):
    calls = []

    def fetch(*args):
        calls.append(True)
        return 200, npm_payload()

    monkeypatch.setattr(packages, "_http_get", fetch)
    args = {"requests": [package_requests()[1]], "execute": True,
            "budget": workflow.ResearchBudget(max_provider_requests=1)}
    first = workflow.run_research_workflow(**args)
    second = workflow.run_research_workflow(**args)
    assert len(calls) == 1 and first["provider_requests_started"] == 1
    assert second["provider_requests_started"] == 0 and not second["network_performed"]
    assert second["source_receipts"][0]["cache_hit"]
    assert second["source_receipts"][0]["observed_at"] == first["source_receipts"][0]["observed_at"]
    assert second["source_receipts"][0]["signal_ids"] == first["source_receipts"][0]["signal_ids"]
