"""Keep keyless shared-CI-IP source blocks visible but nonfatal.

An optional network check is inconclusive on 403/429; it is not an
observed source, and unit tests still validate GitHub parsing/quality.
"""
from __future__ import annotations

import json
import runpy
import sqlite3
from pathlib import Path

import pytest

from mcp_trendpulse import intelligence_core as core


def test_github_keyless_ci_check_is_explicit_optional_availability():
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_live_smoke.py"
    settings = runpy.run_path(str(script), run_name="intelligence_live_smoke_policy")
    mandatory = {source for source, _ in settings["CASES"]}
    optional = {source for source, _ in settings["OPTIONAL_CASES"]}
    assert "github_issues" not in mandatory
    assert "github_issues" in optional
    assert "lever" in optional
    assert "ecb" in optional
    assert "ecb" not in mandatory
    assert "cordis" in mandatory
    assert "usaspending" in mandatory
    assert "cfpb" in mandatory


def test_transient_live_reprobe_expires_failure_cache_and_preserves_budget(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_live_smoke.py"
    main = runpy.run_path(str(script), run_name="intelligence_live_smoke_policy")["main"]
    monkeypatch.setitem(main.__globals__, "CASES", (
        ("worldbank", {"country": "US", "identifier": "NY.GDP.MKTP.CD", "limit": 2}),
    ))
    monkeypatch.setitem(main.__globals__, "OPTIONAL_CASES", ())
    monkeypatch.setenv("TRENDPULSE_INTEL_CACHE_DIR", str(tmp_path / "cache"))
    report = tmp_path / "report.json"
    monkeypatch.setenv("TRENDPULSE_INTEL_SMOKE_REPORT", str(report))
    now = [1_800_000_000.0]
    monkeypatch.setattr(core.time, "time", lambda: now[0])
    monkeypatch.setattr(core.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    calls = []

    class Response:
        headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _size):
            return b'[{"page":1}, [{"value":19}]]'

    class Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise TimeoutError("synthetic transient failure")
            return Response()

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    assert main() == 0
    assert len(calls) == 2
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["passed"] == 1
    assert result["checks"][0]["diagnostic_reprobe"] == {
        "initial_reason": "TimeoutError", "status": "observed", "reason": None, "cache_hit": False,
    }
    with sqlite3.connect(tmp_path / "cache" / "intelligence.sqlite3") as conn:
        assert conn.execute("SELECT used FROM budget WHERE source='worldbank'").fetchone() == (2,)


def test_live_reprobe_is_bounded_and_does_not_retry_http_errors(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_live_smoke.py"
    main = runpy.run_path(str(script), run_name="intelligence_live_smoke_policy")["main"]
    monkeypatch.setitem(main.__globals__, "CASES", (
        ("cfpb", {"keyword": "credit card", "limit": 2}),
        ("cellar", {"keyword": "battery", "limit": 2}),
        ("worldbank", {"country": "US", "identifier": "NY.GDP.MKTP.CD", "limit": 2}),
    ))
    monkeypatch.setitem(main.__globals__, "OPTIONAL_CASES", ())
    monkeypatch.setenv("TRENDPULSE_INTEL_CACHE_DIR", str(tmp_path / "cache"))
    report = tmp_path / "report.json"
    monkeypatch.setenv("TRENDPULSE_INTEL_SMOKE_REPORT", str(report))
    calls = []
    sleeps = []

    def collect(plan, **_kwargs):
        calls.append(plan.source)
        if plan.source == "cfpb":
            return {"status": "unavailable", "reason": "HTTPError", "http_status": 403}
        return {"status": "unavailable", "reason": "TimeoutError", "cache_hit": False}

    monkeypatch.setitem(main.__globals__, "collect", collect)
    monkeypatch.setattr(core.time, "sleep", sleeps.append)
    assert main() == 1
    assert calls == ["cfpb", "cellar", "cellar", "worldbank"]
    assert sleeps == [core.TRANSIENT_FAILURE_CACHE_TTL + 1]
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["failed"] == 3
    assert result["passed"] == 0
    assert ["diagnostic_reprobe" in row for row in result["checks"]] == [False, True, False]


@pytest.mark.parametrize("source,http_status,gate,expected", [
    ("cordis", 302, "authentication_required", True),
    ("cordis", 302, None, False),
    ("cordis", 403, "authentication_required", False),
    ("cfpb", 302, "authentication_required", False),
    ("cfpb", 403, None, False),
])
def test_required_source_access_gate_is_bounded_and_still_fails(
    tmp_path, monkeypatch, capsys, source, http_status, gate, expected,
):
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_live_smoke.py"
    main = runpy.run_path(str(script), run_name="intelligence_live_smoke_policy")["main"]
    monkeypatch.setitem(main.__globals__, "CASES", ((source, {"keyword": "battery", "limit": 2}),))
    monkeypatch.setitem(main.__globals__, "OPTIONAL_CASES", ())
    monkeypatch.setenv("TRENDPULSE_INTEL_CACHE_DIR", str(tmp_path / "cache"))
    report = tmp_path / "report.json"
    monkeypatch.setenv("TRENDPULSE_INTEL_SMOKE_REPORT", str(report))
    calls = []

    def collect(plan, **_kwargs):
        calls.append(plan.source)
        return {"source": source, "status": "unavailable", "reason": "HTTPError",
                "http_status": http_status, "access_gate": gate,
                "redirect_location": "SYNTHETIC_PRIVATE_REDIRECT"}

    monkeypatch.setitem(main.__globals__, "collect", collect)
    assert main() == 1
    assert calls == [source]
    raw = report.read_text(encoding="utf-8")
    result = json.loads(raw)
    assert result["failed"] == 1 and result["passed"] == 0
    row = result["checks"][0]
    assert row["status"] == "unavailable"
    assert row["http_status"] == http_status
    assert (row.get("access_gate") == "authentication_required") is expected
    log = capsys.readouterr().out
    assert json.loads(log.splitlines()[0]) == row
    assert "SYNTHETIC_PRIVATE_REDIRECT" not in raw + log


def test_required_source_exception_does_not_disclose_raw_error(tmp_path, monkeypatch, capsys):
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_live_smoke.py"
    main = runpy.run_path(str(script), run_name="intelligence_live_smoke_policy")["main"]
    monkeypatch.setitem(main.__globals__, "CASES", (("cordis", {"keyword": "battery", "limit": 2}),))
    monkeypatch.setitem(main.__globals__, "OPTIONAL_CASES", ())
    monkeypatch.setenv("TRENDPULSE_INTEL_CACHE_DIR", str(tmp_path / "cache"))
    report = tmp_path / "report.json"
    monkeypatch.setenv("TRENDPULSE_INTEL_SMOKE_REPORT", str(report))

    def collect(*_args, **_kwargs):
        raise ValueError("SYNTHETIC_PRIVATE_ERROR")

    monkeypatch.setitem(main.__globals__, "collect", collect)
    assert main() == 1
    raw = report.read_text(encoding="utf-8")
    assert json.loads(raw)["checks"] == [
        {"source": "cordis", "status": "exception", "reason": "ValueError"},
    ]
    assert "SYNTHETIC_PRIVATE_ERROR" not in raw + capsys.readouterr().out
