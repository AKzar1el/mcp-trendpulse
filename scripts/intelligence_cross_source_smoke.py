"""Real, read-only multi-source evidence *compatibility* smoke via MCP stdio.

Do not treat multiple public records as proof of commercial demand. Uses one
single-topic probe across three different evidence classes with no credentials,
no model inference, no unattended schedulers, and no changes to the main MCP.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TOPIC = "battery"
# These are source *classes*, not votes or scores. Geographic coverage differs.
CASES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("cordis", "funded_research", {"source": "cordis", "keyword": TOPIC, "limit": 2}),
    ("cellar", "legal_metadata", {"source": "cellar", "keyword": TOPIC, "limit": 2}),
    ("usaspending", "public_awards", {"source": "usaspending", "keyword": TOPIC, "limit": 2}),
)
# Keep the independent client's expectations explicit rather than trusting
# provenance returned by the server under test.
SOURCE_PROVENANCE = {
    "cordis": (
        "https://cordis.europa.eu/datalab/sparql/query",
        "https://cordis.europa.eu/about/sparql",
    ),
    "cellar": (
        "https://publications.europa.eu/webapi/rdf/sparql",
        "https://op.europa.eu/en/web/cellar/cellar-data/metadata/knowledge-graph",
    ),
    "usaspending": (
        "https://api.usaspending.gov/api/v2/search/spending_by_award/",
        "https://api.usaspending.gov/docs/endpoints",
    ),
}


def assess(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Produce a bounded, *non-predictive* coverage status, never a demand score.

    Neither a topic match nor multiple independent publishers proves that any
    business will pay. Different jurisdictions and dates must not be combined
    into one growth rate or financial market-size estimate.
    """
    if not observations:
        raise ValueError("Need at least one source observation")
    seen = set()
    normalized = []
    for item in observations:
        source = item["source"]
        if source in seen:
            raise ValueError("Duplicate source may not inflate cross-source coverage")
        seen.add(source)
        if item["source_class"] not in {"funded_research", "legal_metadata", "public_awards"}:
            raise ValueError("Unrecognized evidence class")
        if item["record_count"] < 0:
            raise ValueError("Negative observation count")
        normalized_row = {
            "source": source,
            "evidence_class": item["source_class"],
            "status": item["status"],
            "records_in_bounded_sample": item["record_count"],
            "topic_seen_in_sample": item["topic_seen_in_sample"],
            "cache_replayed": item["cache_replayed"],
            "source_url": item["source_url"],
            "retrieved_at": item["retrieved_at"],
        }
        if item["status"] != "observed":
            normalized_row["failure_reason"] = item["failure_reason"]
            if "http_status" in item:
                normalized_row["http_status"] = item["http_status"]
            if item.get("access_gate") == "authentication_required":
                normalized_row["access_gate"] = "authentication_required"
        normalized.append(normalized_row)
    valid = [x for x in normalized if x["status"] == "observed"
             and x["records_in_bounded_sample"] > 0]
    classes = {x["evidence_class"] for x in valid}
    topic_classes = {x["evidence_class"] for x in valid
                     if x["topic_seen_in_sample"]}
    return {
        "topic": TOPIC,
        "sources_observed": len(valid),
        "distinct_evidence_classes": len(classes),
        "classes_with_topic_in_sample": len(topic_classes),
        "technical_cross_source_compatible": len(classes) >= 2,
        "semantic_topic_overlap_observed": len(topic_classes) >= 2,
        "customer_purchasing_intent_validated": False,
        "opportunity_rankable": False,
        "time_periods_normalized": False,
        "jurisdictions_comparable": False,
        "reason": (
            "Research, legal metadata and US award observations are different "
            "evidence classes and cannot establish demand without dated events, "
            "common entities, comparable units, buyer budgets and external validation."
        ),
        "sources": normalized,
    }


def offline_safety_tests() -> int:
    example = {
        "source": "cordis", "source_class": "funded_research",
        "record_count": 2, "status": "observed",
        "topic_seen_in_sample": True, "cache_replayed": True,
        "source_url": "https://cordis.europa.eu/datalab/sparql/query",
        "retrieved_at": "2026-11-18T00:00:00+00:00",
    }
    second = {
        **example, "source": "cellar", "source_class": "legal_metadata",
        "source_url": "https://publications.europa.eu/webapi/rdf/sparql",
        "topic_seen_in_sample": False,
    }
    assert not assess([example])["technical_cross_source_compatible"]
    result = assess([example, second])
    assert result["technical_cross_source_compatible"]
    assert not result["semantic_topic_overlap_observed"]
    assert not result["opportunity_rankable"]
    assert result["customer_purchasing_intent_validated"] is False
    assert result["jurisdictions_comparable"] is False
    try:
        assess([example, example])
    except ValueError:
        pass
    else:
        raise AssertionError("Duplicate source was incorrectly counted")
    try:
        assess([example, {**second, "source_class": "unknown"}])
    except ValueError:
        pass
    else:
        raise AssertionError("Unsupported evidence class was accepted")
    # A failed first provider must not hide later healthy providers or pass CI.
    from types import SimpleNamespace

    class FakeSession:
        def __init__(self, unavailable: bool, failure=None):
            self.unavailable = unavailable
            self.failure = failure or {}
            self.calls: list[str] = []

        async def call_tool(self, name, arguments, **kwargs):
            source = arguments["source"]
            replay = source in self.calls
            self.calls.append(source)
            payload = {
                "source": source,
                "status": "unavailable" if self.unavailable and source == "cordis" else "observed",
                "evidence_level": "public_source_snapshot_not_purchasing_validation",
                "source_documentation": SOURCE_PROVENANCE[source][1],
                "retrieved_at": example["retrieved_at"],
                "observations": {"record_count": 1, "sample": [{"topic": TOPIC}]},
                "source_url": SOURCE_PROVENANCE[source][0],
                "cache_hit": replay,
            }
            if self.unavailable and source == "cordis":
                payload.update(self.failure)
            return SimpleNamespace(isError=False, structuredContent=payload)

    with tempfile.TemporaryDirectory(prefix="cross-source-offline-") as root:
        report = Path(root) / "report.json"
        session = FakeSession(unavailable=True)
        rows = asyncio.run(probe_sources(session))
        assert session.calls == ["cordis", "cellar", "cellar", "usaspending", "usaspending"]
        assert finish_live_report(rows, report) == 1
        diagnostic = json.loads(report.read_text(encoding="utf-8"))
        assert diagnostic["unavailable_sources"] == ["cordis"]
        assert diagnostic["sources_observed"] == 2
        assert diagnostic["status"] == "failed"
        assert diagnostic["cache_replay_all"] is False
        assert not diagnostic["customer_purchasing_intent_validated"]

        session = FakeSession(unavailable=True, failure={
            "reason": "HTTPError", "http_status": 302, "access_gate": "authentication_required",
        })
        rows = asyncio.run(probe_sources(session))
        assert finish_live_report(rows, report) == 1
        diagnostic = json.loads(report.read_text(encoding="utf-8"))
        assert diagnostic["sources"][0]["failure_reason"] == "HTTPError"
        assert diagnostic["sources"][0]["http_status"] == 302
        assert diagnostic["sources"][0]["access_gate"] == "authentication_required"

        session = FakeSession(unavailable=True, failure={
            "status": "invalid_source_shape", "reason": "untrusted payload", "http_status": True,
            "access_gate": "untrusted payload",
        })
        rows = asyncio.run(probe_sources(session))
        assert finish_live_report(rows, report) == 1
        diagnostic = json.loads(report.read_text(encoding="utf-8"))
        assert diagnostic["sources"][0]["status"] == "invalid_source_shape"
        assert diagnostic["sources"][0]["failure_reason"] == "invalid_source_shape"
        assert "http_status" not in diagnostic["sources"][0]
        assert "access_gate" not in diagnostic["sources"][0]
        assert "untrusted payload" not in report.read_text(encoding="utf-8")
        assert diagnostic["failed_sources"] == ["cordis"]
        assert diagnostic["unavailable_sources"] == []

        session = FakeSession(unavailable=True, failure={"source": "cellar"})
        try:
            asyncio.run(probe_sources(session))
        except AssertionError as exc:
            assert str(exc) == "Source identity mismatch"
        else:
            raise AssertionError("Mismatched failed source was incorrectly accepted")

        session = FakeSession(unavailable=False)
        rows = asyncio.run(probe_sources(session))
        assert finish_live_report(rows, report) == 0
        assert json.loads(report.read_text(encoding="utf-8"))["status"] == "passed"

    print(json.dumps({"mode": "offline", "status": "passed",
                      "cases": 11, "spurious_opportunity_scores": 0}), flush=True)
    return 0


def unpack(result: Any) -> dict[str, Any]:
    if result.isError:
        raise AssertionError("MCP returned an unsuccessful result")
    payload = result.structuredContent
    if payload is None:
        texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        if len(texts) != 1:
            raise AssertionError("MCP returned no usable structured result")
        payload = json.loads(texts[0])
    if isinstance(payload, dict) and set(payload) == {"result"}:
        payload = payload["result"]
    if not isinstance(payload, dict):
        raise AssertionError("Expected MCP object response")
    return payload


async def call(session: ClientSession, args: dict[str, Any]) -> dict[str, Any]:
    return unpack(await session.call_tool(
        "intelligence_collect", args, read_timeout_seconds=timedelta(seconds=35)
    ))


async def live(report: Path) -> int:
    output = []
    with tempfile.TemporaryDirectory(prefix="trendpulse-combine-") as root:
        param = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_trendpulse.intelligence_mcp"],
            env={"TRENDPULSE_INTEL_CACHE_DIR": str(Path(root) / "cache")},
        )
        async with stdio_client(param) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                init = await session.initialize()
                if init.serverInfo.name != "trendpulse-free-market-intelligence":
                    raise AssertionError("Wrong opt-in MCP server")
                names = {x.name for x in (await session.list_tools()).tools}
                if "intelligence_collect" not in names:
                    raise AssertionError("Collector was not advertised")
                output = await probe_sources(session)
    return finish_live_report(output, report)


async def probe_sources(session: ClientSession) -> list[dict[str, Any]]:
    output = []
    for source, signal_class, arguments in CASES:
        now = time.perf_counter()
        first = await call(session, {**arguments, "execute": True})
        cold_ms = round((time.perf_counter() - now) * 1000)
        if first.get("source") != source:
            raise AssertionError("Source identity mismatch")
        if first.get("status") != "observed":
            # Preserve a bounded failure record and continue independent probes.
            # Never treat an unavailable source as positive evidence.
            status = first.get("status")
            if status not in ("unavailable", "invalid_source_shape"):
                raise AssertionError("Unexpected provider status")
            reason = first.get("reason")
            # Only known diagnostic codes are safe; never copy provider error text.
            known_reasons = (
                "HTTPError", "URLError", "TimeoutError", "OSError", "UnicodeError",
                "UnicodeDecodeError", "JSONDecodeError", "ParseError", "Error",
                "provider_cooldown",
            )
            failure_reason = (
                status if status == "invalid_source_shape"
                else reason if reason in known_reasons else "unclassified"
            )
            failure = {
                "source": source, "source_class": signal_class,
                "record_count": 0, "status": status, "failure_reason": failure_reason,
                "topic_seen_in_sample": False, "cache_replayed": False,
                "source_url": None, "retrieved_at": None,
                "cold_ms": cold_ms, "cached_ms": None,
            }
            diagnostic = {"source": source, "status": status, "failure_reason": failure_reason}
            http_status = first.get("http_status")
            if type(http_status) is int and 100 <= http_status <= 599:
                failure["http_status"] = http_status
                diagnostic["http_status"] = http_status
            if (source == "cordis" and status == "unavailable" and reason == "HTTPError"
                    and type(http_status) is int
                    and http_status in (301, 302, 303, 307, 308)
                    and first.get("access_gate") == "authentication_required"):
                failure["access_gate"] = diagnostic["access_gate"] = "authentication_required"
            output.append(failure)
            print(json.dumps(diagnostic), flush=True)
            continue
        if first.get("evidence_level") != "public_source_snapshot_not_purchasing_validation":
            raise AssertionError("Source was incorrectly promoted to purchasing proof")
        expected_url, expected_docs = SOURCE_PROVENANCE[source]
        if (first.get("source_url") != expected_url
                or first.get("source_documentation") != expected_docs):
            raise AssertionError("Unexpected provider provenance")
        retrieved_at = first.get("retrieved_at")
        try:
            if not isinstance(retrieved_at, str):
                raise ValueError("Expected a timestamp string")
            parsed_time = datetime.fromisoformat(retrieved_at)
            if parsed_time.utcoffset() is None:
                raise ValueError("Expected a timezone-aware timestamp")
        except (ValueError, OverflowError):
            raise AssertionError("Invalid retrieval time") from None
        if first.get("cache_hit") is not False:
            raise AssertionError("Expected a cold cache miss on the first request")
        projections = first.get("observations")
        if not isinstance(projections, dict):
            raise AssertionError(f"{source}: no usable evidence rows")
        samples = projections.get("sample")
        count = projections.get("record_count")
        if (type(count) is not int or count < 1 or not isinstance(samples, list)
                or not samples or len(samples) > count
                or any(not isinstance(row, dict) or not row for row in samples)):
            raise AssertionError(f"{source}: no usable evidence rows")
        now = time.perf_counter()
        second = await call(session, {**arguments, "execute": True})
        warm_ms = round((time.perf_counter() - now) * 1000)
        if second.get("cache_hit") is not True:
            raise AssertionError("Repeated source query did not use cache")
        if second.get("retrieved_at") != first.get("retrieved_at"):
            raise AssertionError("Replay unexpectedly changed retrieval time")
        # A cache-hit flag alone cannot establish that the same evidence was replayed.
        for field in ("source", "status", "source_url", "source_documentation",
                      "evidence_level", "observations"):
            if json.dumps(second.get(field), sort_keys=True) != json.dumps(first.get(field), sort_keys=True):
                raise AssertionError(f"Replay unexpectedly changed {field}")
        sample_text = json.dumps(samples, ensure_ascii=False).lower()
        row = {
            "source": source, "source_class": signal_class,
            "record_count": count, "status": first["status"],
            "topic_seen_in_sample": TOPIC in sample_text,
            "cache_replayed": True,
            "source_url": first.get("source_url"),
            "retrieved_at": first["retrieved_at"],
            "cold_ms": cold_ms, "cached_ms": warm_ms,
        }
        output.append(row)
        print(json.dumps({
            "source": source, "status": "observed",
            "record_count": count,
            "topic_seen_in_sample": row["topic_seen_in_sample"],
            "cache_hit": True, "cold_ms": cold_ms, "cached_ms": warm_ms,
        }), flush=True)
    return output


def finish_live_report(output: list[dict[str, Any]], report: Path) -> int:
    result = assess(output)
    failures = [row["source"] for row in output if row["status"] != "observed"]
    expected_sources = {source for source, _, _ in CASES}
    passed = (
        not failures
        and {row["source"] for row in output} == expected_sources
        and result["technical_cross_source_compatible"]
        and result["semantic_topic_overlap_observed"]
        and not result["customer_purchasing_intent_validated"]
        and not result["opportunity_rankable"]
    )
    result["status"] = "passed" if passed else "failed"
    result["failed_sources"] = failures
    result["unavailable_sources"] = [row["source"] for row in output if row["status"] == "unavailable"]
    result["checked_at"] = datetime.now(timezone.utc).isoformat()
    result["mode"] = "live_mcp_cross_source"
    result["cache_replay_all"] = all(x["cache_replayed"] for x in output)
    result["cold_request_ms"] = {x["source"]: x["cold_ms"] for x in output}
    result["cached_request_ms"] = {x["source"]: x["cached_ms"] for x in output}
    report.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "mode": "live_mcp_cross_source", "status": result["status"],
        "sources": result["sources_observed"],
        "independent_classes": result["distinct_evidence_classes"],
        "topic_overlap_classes": result["classes_with_topic_in_sample"],
        "commercial_validation": False,
    }), flush=True)
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--report", default="intelligence-cross-source.json")
    args = parser.parse_args()
    try:
        return offline_safety_tests() if args.mode == "offline" else asyncio.run(live(Path(args.report)))
    except Exception as exc:
        # Never expose external payloads or network credentials in CI errors.
        print(json.dumps({"mode": args.mode, "status": "failed",
                          "error_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
