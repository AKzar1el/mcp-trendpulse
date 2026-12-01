"""V6.03 source-scoped dimensions, context and policy ranking."""
import json
from pathlib import Path

import pytest

from mcp_trendpulse.intelligence_signal import METRIC_DEFINITIONS
from mcp_trendpulse.intelligence_trend_dimensions import METRIC_DIMENSIONS, analyze_evidence_dimensions
from mcp_trendpulse.news_intelligence_schema import _digest

CUT = "2026-11-28T12:00:00Z"


def signal(metric="npm_package_downloads", *, value=10, **extra):
    row = {
        "schema_version": 1, "source_id": metric, "source_url": "https://example.org/data",
        "observed_at": CUT, "published_at": None, "country": "SI", "language": "en",
        "raw_term": "python", "normalized_term": "python", "metric_type": metric,
        "metric_unit": METRIC_DEFINITIONS[metric][0], "value": value, "value_label": None,
        "period": {"start_date": "2026-11-20", "end_date": "2026-11-20", "granularity": "daily"},
        "coverage_status": "observed", "sampling_scope": "source scope",
        "provenance": {"method": "official_api", "sampling_basis": "bounded original sample",
                       "source_record_id": None, "is_observed_search_query": False},
    }
    return {**row, **extra}


def analyze(rows=(), **kwargs):
    return analyze_evidence_dimensions(list(rows), as_of=CUT, **kwargs)


def dims(scope):
    return {x["dimension"]: x for x in scope["dimensions"]}


def snapshot(source, sample, *, capture=CUT, status="observed"):
    return {"topic": "python", "snapshot": {
        "source": source, "status": status, "retrieved_at": capture,
        "source_url": "https://example.org/source",
        "observations": {"record_count": len(sample), "sample": sample},
        "data": {"body": "RAW_BODY_SHOULD_NOT_APPEAR"},
    }}


def test_complete_metric_mapping_and_real_saved_replay():
    assert set(METRIC_DIMENSIONS) == set(METRIC_DEFINITIONS)
    path = Path(__file__).resolve().parents[1] / "docs/examples/mjau-m14-real-multisource-signals.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload if isinstance(payload, list) else payload["signals"]
    r = analyze(rows)
    assert r["input_signal_count"] == 42
    ids = [i for group in r["scopes"] for d in group["dimensions"] for i in d["signal_ids"]]
    assert len(set(ids)) == len(ids) == r["distinct_signal_count"]
    assert r["report_id"] == _digest({k: v for k, v in r.items() if k != "report_id"})
    assert r == analyze(rows[::-1])
    assert r["market_demand_score"] is None and r["success_probability"] is None
    assert r["source_independence"] == "unknown" and not r["network_performed"]


def test_separate_dimensions_and_unknown_geographic_scope():
    r = analyze([
        signal("google_trends_normalized_interest", value=50),
        signal("bing_keyword_impressions", value=1000),
        signal("wikimedia_pageviews"), signal("news_mention_count"),
        signal("hacker_news_story_mentions"), signal("github_issue_mentions"),
        signal("stackexchange_question_mentions"), signal(), signal("pypi_package_downloads"),
        signal(country=None),
    ])
    assert len(r["scopes"]) == 2
    scoped = next(x for x in r["scopes"] if x["country"] == "SI")
    d = dims(scoped)
    assert d["search_interest"]["metric_units"] == ["impressions", "relative_index_0_100"]
    assert len(d["adoption_proxies"]["signal_ids"]) == 2
    assert len(d["developer_problem_proxies"]["signal_ids"]) == 2
    assert len(d["developer_discussion"]["signal_ids"]) == 1
    assert d["media_attention"]["status"] == d["public_attention"]["status"] == "source_measurements_supplied"
    assert d["research_activity"]["status"] == "not_supplied"
    assert d["purchasing_spending"]["status"] == "not_supplied"
    assert not r["cross_metric_aggregation_performed"]


def test_missing_partial_zero_and_derived_records_remain_distinct():
    hypothesis = signal("generated_keyword_candidate", value=None, coverage_status="not_measured",
                        provenance={"method": "derived", "sampling_basis": "generated lexical idea"})
    r = analyze([signal(value=0), signal("pypi_package_downloads", value=None, coverage_status="unavailable"),
                 signal("github_issue_mentions", coverage_status="partial"), hypothesis])
    d = dims(r["scopes"][0])
    q = r["scopes"][0]["evidence_quality"]
    assert len(d["adoption_proxies"]["measured_zero_signal_ids"]) == 1
    assert len(q["partial_signal_ids"]) == len(q["missing_signal_ids"]) == 1
    assert d["unmeasured_hypotheses"]["status"] == "hypotheses_only"
    assert len(q["operator_or_derived_signal_ids"]) == 1
    assert r["validation_queue"][0]["priority_tier"] == 2


def test_duplicates_conflicts_and_normalized_cohorts():
    a = signal()
    b = signal(value=20, observed_at="2026-11-27T12:00:00Z")
    n = signal("google_trends_normalized_interest", value=20)
    n2 = {**n, "value": 90, "observed_at": "2026-11-27T12:00:00Z"}
    r = analyze([a, a, b, n, n2])
    q = r["scopes"][0]["evidence_quality"]
    assert r["exact_signal_replays_collapsed"] == 1
    assert q["repeated_scope_period_records"] == 1
    assert len(q["conflicting_revision_signal_ids"]) == 2
    assert r["validation_queue"][0]["action"] == "resolve_conflicting_source_revisions"
    assert not q["repeated_records_are_independent"]


def test_research_and_awards_are_unscoped_candidates_not_verified_spending():
    inputs = [
        snapshot("openalex", [{"id": "https://openalex.org/W2741809807", "display_name": "Python research",
                              "publication_date": "2026-11-20"}]),
        snapshot("cordis", [{"id": "101123330", "title": "Python research project"}]),
        snapshot("usaspending", [{"Award ID": "TEST123", "Awarding Agency": "Example agency",
                                 "Recipient Name": "Example supplier", "Award Amount": 1500,
                                 "Description": "Python software", "Last Modified Date": "2026-11-21"}]),
        snapshot("ted", [{"publication-number": "123456-2026", "notice-title": "Python tender",
                          "buyer-name": "Example authority", "estimated-value-proc": 1000,
                          "estimated-value-cur-proc": "EUR"}]),
    ]
    r = analyze([signal()], context_snapshots=inputs, research_goal="commercial_validation")
    assert len(r["scopes"]) == 2
    scope = next(x for x in r["scopes"] if x["scope_type"] == "caller_selected_context_unscoped")
    d = dims(scope)
    assert scope["country"] is None and len(d["research_activity"]["context_record_ids"]) == 2
    assert len(d["purchasing_spending"]["context_record_ids"]) == 2
    assert d["purchasing_spending"]["status"] == "unverified_context_candidates"
    assert scope["verified_purchasing_spending"] == "not_established"
    award = next(x for x in scope["context_receipts"] if x["source"] == "usaspending")["records"][0]
    assert award["record"]["reported_award_amount_usd"] == 1500
    assert award["record"]["buyer_name"] == "Example agency"
    assert award["record"]["supplier_name"] == "Example supplier"
    assert award["record"]["date_semantics"] == "record_last_modified_not_award_date"
    assert award["payment_verified"] is False
    assert "RAW_BODY_SHOULD_NOT_APPEAR" not in json.dumps(r)
    assert any(a["action"] == "verify_actual_payment_and_named_budget_owner" for a in r["validation_queue"])
    assert not r["payment_verification_performed"]
    assert r == analyze([signal()], context_snapshots=inputs[::-1], research_goal="commercial_validation")


def test_failure_without_capture_and_missing_dimension_do_not_become_zero():
    r = analyze(context_snapshots=[snapshot("openalex", [], capture=None, status="unavailable")])
    scope = r["scopes"][0]
    assert dims(scope)["research_activity"]["status"] == "no_usable_measurement_supplied"
    assert scope["context_receipts"][0]["capture_time_known"] is False
    assert r["validation_queue"][0]["action"] == "inspect_coverage_and_source_receipts"


def test_invalid_context_temporal_and_sensitive_inputs():
    invalid = snapshot("openalex", [], capture="2026-11-29T12:00:00Z")
    with pytest.raises(ValueError, match="after cutoff"):
        analyze(context_snapshots=[invalid])
    with pytest.raises(ValueError, match="capture time"):
        analyze(context_snapshots=[snapshot("openalex", [], capture=None)])
    same = snapshot("openalex", [])
    with pytest.raises(ValueError, match="one context capture"):
        analyze(context_snapshots=[same, same])
    with pytest.raises(ValueError, match="sensitive"):
        analyze([signal(source_url="https://example.org/?q=test%40example.org")])
    with pytest.raises(ValueError, match="outside observation cutoff"):
        analyze([signal(observed_at="2026-11-29T12:00:00Z")])


def test_priority_is_policy_based_not_magnitude_based():
    a = analyze([signal(value=10)], research_goal="commercial_validation")
    b = analyze([signal(value=1000000)], research_goal="commercial_validation")
    def policy(r):
        return [(x["priority_tier"], x["scope_id"], x["action"]) for x in r["validation_queue"]]
    assert policy(a) == policy(b)
    assert not any(x["action"] == "verify_actual_payment_and_named_budget_owner"
                   for x in analyze([signal()])["validation_queue"])
