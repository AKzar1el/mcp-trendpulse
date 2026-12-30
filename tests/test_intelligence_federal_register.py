"""Federal Register fixed-origin planning, cautious evidence, and explicit lookup."""
from __future__ import annotations

from datetime import datetime, timezone
import random
import string
from urllib.parse import parse_qs, urlsplit

import pytest

from mcp_trendpulse.intelligence_core import (
    IntelligenceError, collect, plan_source, source_catalog,
)
from mcp_trendpulse.intelligence_evidence import (
    UnexpectedSourceShape, evidence_projection,
)
from mcp_trendpulse import intelligence_discovery as discovery


def _doc(number="2026-12345", title="Artificial Intelligence Safety Rules"):
    return {
        "document_number": number,
        "title": title,
        "publication_date": datetime.now(timezone.utc).date().isoformat(),
        "type": "Proposed Rule",
        "html_url": (
            "https://www.federalregister.gov/documents/"
            f"{datetime.now(timezone.utc).date():%Y/%m/%d}/{number}/artificial-intelligence-safety-rules"
        ),
        "abstract": "Do not retain whole document bodies.",
        "email": "should-not-appear@example.com",
    }


def test_catalog_registers_legal_context_and_not_an_extra_tool():
    sources = {s["id"]: s for s in source_catalog()}
    assert sources["federal_register"]["access"] == "public/no-key"
    assert sources["federal_register"]["wave"] == 1
    from mcp_trendpulse.intelligence_opportunities import SOURCE_KIND
    assert SOURCE_KIND["federal_register"] == "legal_metadata"


def test_federal_register_plan_is_keyless_fixed_origin_and_bounded():
    plan = plan_source(
        "federal_register", keyword="artificial intelligence",
        limit=8, lookback_days=30, env={},
    )
    parsed = urlsplit(plan.url)
    q = parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.hostname == "www.federalregister.gov"
    assert parsed.path == "/api/v1/documents.json"
    assert q["conditions[term]"] == ["artificial intelligence"]
    assert q["per_page"] == ["8"]
    assert q["order"] == ["newest"]
    assert "publication_date" in " ".join(q["fields[]"])
    assert plan.body is None and plan.method == "GET"
    assert not plan.headers and plan.budget_per_day == 20
    assert collect(plan, fetch=False)["network_performed"] is False


@pytest.mark.parametrize("bad", [
    "", " ", "topic\nInjected", "topic&per_page=1000",
    "topic?order=oldest", "topic#frag", "💣", "a" * 81, "\nprivacy", "privacy\n", " " * 80 + "a",
])
def test_federal_register_unsafe_topic_rejected_before_network(bad):
    with pytest.raises(IntelligenceError):
        plan_source("federal_register", keyword=bad, env={})


@pytest.mark.parametrize("lookback", [0, 6, 91, True, "14"])
def test_federal_register_rejects_bad_lookback(lookback):
    with pytest.raises(IntelligenceError):
        plan_source("federal_register", keyword="machine learning",
                    lookback_days=lookback, env={})


def test_valid_official_proposal_is_not_an_enacted_regulation():
    observations = evidence_projection(
        "federal_register", {"results": [_doc(), _doc()], "count": 2},
    )
    assert observations["record_count"] == 1
    row = observations["sample"][0]
    assert row["proposed_rule_not_effective_rule"] is True
    assert row["legal_effect_verified"] is False
    assert "abstract" not in row and "email" not in row
    assert row["html_url"].startswith("https://www.federalregister.gov/documents/")


def test_correction_doc_prefix_is_valid_original_official_identity():
    row = _doc(number="C1-2026-15326")
    row["html_url"] = (
        f"https://www.federalregister.gov/documents/{datetime.now(timezone.utc).date():%Y/%m/%d}/"
        "C1-2026-15326/agency-information-collection-activities"
    )
    result = evidence_projection("federal_register", {"results": [row], "count": 1})
    assert result["record_count"] == 1
    assert result["sample"][0]["document_number"] == "C1-2026-15326"
    assert result["sample"][0]["legal_effect_verified"] is False


def test_zero_count_without_results_is_valid_empty_response_not_source_failure():
    result = evidence_projection("federal_register", {"count": 0})
    assert result["record_count"] == 0
    assert result["sample"] == []


def test_invalid_zero_count_envelope_does_not_silently_pass():
    with pytest.raises(UnexpectedSourceShape):
        evidence_projection("federal_register", {"count": 5})


def test_empty_collection_is_bounded_observation_not_a_no_regulation_claim():
    result = evidence_projection("federal_register", {"results": [], "count": 0})
    assert result["record_count"] == 0
    assert result["sample"] == []
    assert "not current legal obligations" in result["unit"]


@pytest.mark.parametrize("payload", [
    {}, {"results": "not-array"}, {"status": "error", "results": []},
    {"results": [{"title": "No document identity"}]},
    {"results": [{**_doc(), "html_url": "https://evil.example/documents/abc"}]},
    {"results": [{**_doc(), "publication_date": "not-a-date"}]},
    {"results": [{**_doc(), "title": "Broken " + chr(0xD800) + " Unicode"}]},
    {"count": False},
    {"results": [{**_doc(), "html_url": "https://www.federalregister.gov.evil.example/documents/abc"}]},
    {"results": [{**_doc(), "html_url": "https://[::1/documents/bad"}]},
])
def test_malformed_and_untrusted_records_are_not_valid_evidence(payload):
    with pytest.raises(UnexpectedSourceShape):
        evidence_projection("federal_register", payload)


def test_seeded_offline_input_fuzz_never_escapes_fixed_host():
    rng = random.Random(20261123)
    alphabet = string.ascii_letters + string.digits + " &?=/#<>\\n\\t%'()"
    safe = 0
    for _ in range(300):
        term = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 100)))
        try:
            plan = plan_source("federal_register", keyword=term, env={})
        except IntelligenceError:
            continue
        parsed = urlsplit(plan.url)
        params = parse_qs(parsed.query)
        assert parsed.scheme == "https" and parsed.netloc == "www.federalregister.gov"
        assert parsed.path == "/api/v1/documents.json"
        assert params["conditions[term]"] == [" ".join(term.split())]
        assert params["order"] == ["newest"]
        safe += 1
    assert safe > 0


def test_real_collector_cache_and_bounded_projection_end_to_end(monkeypatch, tmp_path):
    import json
    from mcp_trendpulse import intelligence_core as core
    calls = []
    class Response:
        headers = {"Content-Type": "application/json"}
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def read(self, _limit):
            return json.dumps({"results": [_doc()], "count": 1}).encode("utf-8")
    class Opener:
        def open(self, request, timeout=None):
            calls.append((request.full_url, timeout))
            return Response()
    monkeypatch.setattr(core, "build_opener", lambda *_a: Opener())
    store = core.BudgetCache(tmp_path)
    plan = core.plan_source(
        "federal_register", keyword="artificial intelligence", limit=2, env={},
    )
    first = core.collect(plan, fetch=True, cache=store, env={})
    second = core.collect(plan, fetch=True, cache=store, env={})
    assert first["status"] == "observed"
    assert first["cache_hit"] is False
    assert second["status"] == "observed" and second["cache_hit"] is True
    assert first["observations"]["record_count"] == 1
    assert first["data"]["results"] == first["observations"]["sample"]
    assert not any("abstract" in row or "email" in row for row in first["data"]["results"])
    assert len(calls) == 1
    assert first["source"] == second["source"] == "federal_register"


def test_real_collector_429_cooldown_and_no_automatic_retry(monkeypatch, tmp_path):
    from urllib.error import HTTPError
    from mcp_trendpulse import intelligence_core as core
    calls = []
    class Opener:
        def open(self, request, timeout=None):
            calls.append(request.full_url)
            raise HTTPError(request.full_url, 429, "rate limited", {
                "Retry-After": "60",
            }, None)
    monkeypatch.setattr(core, "build_opener", lambda *_a: Opener())
    store = core.BudgetCache(tmp_path)
    plan = core.plan_source("federal_register", keyword="privacy", env={})
    one = core.collect(plan, fetch=True, cache=store, env={})
    two = core.collect(plan, fetch=True, cache=store, env={})
    assert one["status"] == "unavailable" and one["http_status"] == 429
    assert two["status"] == "unavailable" and two["cache_hit"] is True
    assert store.blocked("federal_register") is True
    assert len(calls) == 1


def test_discovery_baseline_unchanged_without_opt_in():
    plan = discovery.discover_current(execute=False, env={})
    assert plan["request_count"] == 3
    assert "regulatory_context" not in plan
    assert all(p["source"] != "federal_register" for p in plan["plans"])


@pytest.mark.parametrize("payload", [
    {"count": 2, "results": []}, {"count": False, "results": []},
    {"count": 0, "results": [_doc()]},
    {"results": [{**_doc(), "html_url": "https://www.federalregister.gov/documents/2026/01/01/2026-99999/other"}]},
])
def test_contradictory_or_misattributed_envelope_is_not_observed(payload):
    with pytest.raises(UnexpectedSourceShape):
        evidence_projection("federal_register", payload)


def test_explicit_cli_plan_without_auto_enrichment(monkeypatch):
    import json
    from click.testing import CliRunner
    from mcp_trendpulse.cli import cli
    from mcp_trendpulse import intelligence_core as core
    monkeypatch.setattr(core, "build_opener", lambda *_: pytest.fail("Plan attempted network"))
    result = CliRunner().invoke(cli, ["intelligence", "query", "--source",
        "federal_register", "--keyword", "data privacy"])
    assert result.exit_code == 0, result.output
    response = json.loads(result.output)
    assert response["source"] == "federal_register"
    assert response["network_performed"] is False
    assert "regulatory_context" not in discovery.discover_current(execute=False, env={})


@pytest.mark.parametrize("filters", [{"company": "example"}, {"dataset": "example"},
                                    {"country": "US"}, {"identifier": "example"}])
def test_unimplemented_source_filters_are_not_silently_ignored(filters):
    with pytest.raises(IntelligenceError):
        plan_source("federal_register", keyword="data privacy", env={}, **filters)


@pytest.mark.parametrize("suffix", ["../2026-99999/other", "%2e%2e/other", "legitimate%2fother", "legitimate/other"])
def test_document_url_cannot_escape_attributed_identity(suffix):
    row = _doc()
    row["html_url"] = row["html_url"].rsplit("/", 1)[0] + "/" + suffix
    with pytest.raises(UnexpectedSourceShape):
        evidence_projection("federal_register", {"results": [row]})
