"""V8.04f: bounded, isolated, no-provider operational recovery exercises.

All files and subprocesses are test-owned. No actual operator backup is
created, no live quota is reset, no provider endpoints are contacted.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from mcp_trendpulse import intelligence_core as core
from mcp_trendpulse import intelligence_cache_maintenance as maintenance
from mcp_trendpulse.provider_health import SourceHealth

ROOT = Path(__file__).resolve().parents[1]
CRASH_EXIT = 73


def crash_child(code, *args):
    # Explicit checkout import; this helper never accepts user commands.
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), *map(str, args)],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == CRASH_EXIT, result.stderr.decode(errors="replace")[-2000:]


def rows(path):
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return {name: db.execute(f"SELECT * FROM {name} ORDER BY 1,2").fetchall()
                for name in ("cache", "budget", "cooldown")}


@pytest.mark.parametrize("publication", ["link", "replace"])
@pytest.mark.parametrize("after_publish", [False, True])
def test_abrupt_exit_before_and_after_atomic_publication(tmp_path, publication, after_publish):
    target = tmp_path / "evidence.json"
    previous = b"previous evidence"
    current = b'{"synthetic":"complete"}\n'
    if publication == "replace":
        target.write_bytes(previous)
    crash_child("""
        import os
        import sys
        from mcp_trendpulse import _safe_export as export

        mode, after, target = sys.argv[1:]
        original = getattr(export.os, mode)
        def interrupt(*args):
            if after == "True":
                original(*args)
            os._exit(73)
        setattr(export.os, mode, interrupt)
        export.write_text_export(
            target, '{"synthetic":"complete"}\\n', replace_existing=mode == "replace"
        )
    """, publication, after_publish, target)
    if after_publish:
        assert target.read_bytes() == current
    elif publication == "replace":
        assert target.read_bytes() == previous
    else:
        assert not target.exists()
    stages = list(tmp_path.glob(".trendpulse-export-*.tmp"))
    if publication == "replace" and after_publish:
        assert stages == []
    else:
        assert len(stages) == 1
        assert stages[0].read_bytes() == current
        # Only test-owned staging data: no general automatic cleanup.
        stages[0].unlink()
    if after_publish:
        assert target.read_bytes() == current


def seed_cache(root):
    store = core.BudgetCache(root)
    store.reserve("fixture", 1)
    store.stop_after_rate_limit("fixture")
    store.save("live", {"text": "synthetic live record"}, 86400)
    for i in range(32):
        store.save(f"expired-{i}", {"text": "x" * 8192}, -1)
    return store


def test_abrupt_sqlite_writer_exit_recovers_committed_quota_and_cache(tmp_path):
    store = seed_cache(tmp_path / "source")
    before = rows(store.db)
    crash_child("""
        import os
        import sqlite3
        import sys
        db = sqlite3.connect(sys.argv[1], isolation_level=None)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA cache_size=1")
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM cache")
        db.execute("UPDATE budget SET used=0")
        db.execute("UPDATE cooldown SET until=0")
        # Do not commit or close. Force the operating system to reclaim the
        # process and let SQLite recover its uncommitted transaction.
        os._exit(73)
    """, store.db)
    # Maintenance will not itself open a possibly hot rollback journal.
    # Recovery uses the existing SQLite-backed store, not manual sidecar deletion.
    reopened = core.BudgetCache(store.db.parent)
    assert rows(reopened.db) == before
    assert reopened.cached("live") == {"text": "synthetic live record"}
    assert reopened.cached("expired-0") is None
    assert reopened.blocked("fixture")
    with pytest.raises(core.SourceCoolingDown):
        reopened.reserve("fixture", 1, guard_cooldown=True)


def test_quiescent_synthetic_backup_restored_only_to_new_directory(tmp_path):
    store = seed_cache(tmp_path / "source")
    before = rows(store.db)
    backup = tmp_path / "synthetic-backup.sqlite3"
    # This is a fixture exercise of SQLite backup, not a public restore API.
    # Copy the quiescent synthetic snapshot into a fresh file only.
    with closing(sqlite3.connect(store.db.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(backup)) as target:
            source.backup(target)
    assert rows(backup) == before
    restored_root = tmp_path / "restored"
    restored_root.mkdir()
    restored_path = restored_root / "intelligence.sqlite3"
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(restored_path)) as target:
            source.backup(target)
    restored = core.BudgetCache(restored_root)
    assert rows(restored.db) == before
    assert restored.blocked("fixture")
    with pytest.raises(core.SourceCoolingDown):
        restored.reserve("fixture", 1, guard_cooldown=True)
    result = maintenance.prune_expired_request_cache(restored.db, apply=True, limit=32)
    assert result["expired_rows_deleted"] == 32
    after = rows(restored.db)
    assert after["budget"] == before["budget"]
    assert after["cooldown"] == before["cooldown"]
    assert len(after["cache"]) == 1
    assert rows(store.db) == rows(backup) == before


def test_cooldown_inserted_between_check_and_reservation_denies_collection(monkeypatch, tmp_path):
    health = SourceHealth()
    monkeypatch.setattr(core, "source_health", health)
    opener = Mock(side_effect=AssertionError("collection must not start"))
    monkeypatch.setattr(core, "build_opener", opener)
    store = core.BudgetCache(tmp_path)
    original = store.reserve

    def raced(source, cap, **kwargs):
        # A different request records 429 after the optimistic read.
        core.BudgetCache(tmp_path).stop_after_rate_limit(source)
        return original(source, cap, **kwargs)

    monkeypatch.setattr(store, "reserve", raced)
    result = core.collect(core.plan_source("gleif", keyword="synthetic race"), cache=store, fetch=True)
    assert result["reason"] == "provider_cooldown"
    assert result["retry_automatically"] is False
    opener.assert_not_called()
    assert rows(store.db)["budget"] == []
    report = next(x for x in health.snapshot()["sources"] if x["source_id"] == "gleif")
    assert report["outcome_counts"] == {"cooldown_blocked": 1}


class Response:
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, *_):
        return b'{"data":[{"id":"synthetic"}]}'


def test_bounded_repeated_local_load_coalesces_128_requests(monkeypatch, tmp_path):
    from threading import Lock

    calls = []
    lock = Lock()
    health = SourceHealth()
    monkeypatch.setattr(core, "source_health", health)

    class Opener:
        def open(self, request, *, timeout):
            with lock:
                calls.append(1)
            return Response()

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    store = core.BudgetCache(tmp_path)
    plan = replace(core.plan_source("gleif", keyword="synthetic burst"), budget_per_day=1)

    def request(_):
        return core.collect(plan, cache=store, fetch=True)

    # Fixed local workload, no load-rate or production capacity claim.
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(request, range(128)))
    assert all(x["status"] == "observed" for x in results)
    assert sum(x["cache_hit"] for x in results) == 127
    assert len(calls) == 1
    assert rows(store.db)["budget"][0][2] == 1


def test_distinct_local_queries_cannot_exceed_durable_budget(monkeypatch, tmp_path):
    from threading import Lock

    calls = []
    lock = Lock()

    class Opener:
        def open(self, request, *, timeout):
            with lock:
                calls.append(1)
            return Response()

    monkeypatch.setattr(core, "build_opener", lambda *_: Opener())
    store = core.BudgetCache(tmp_path)

    def request(i):
        plan = replace(core.plan_source("gleif", keyword=f"synthetic request {i}"), budget_per_day=8)
        try:
            return core.collect(plan, cache=store, fetch=True)["status"]
        except core.DailyBudgetExceeded:
            return "budget_blocked"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(request, range(64)))
    assert results.count("observed") == 8
    assert results.count("budget_blocked") == 56
    assert len(calls) == 8
    reopened = core.BudgetCache(tmp_path)
    with pytest.raises(core.DailyBudgetExceeded):
        reopened.reserve("gleif", 8)
    assert rows(reopened.db)["budget"][0][2] == 8


def test_real_stdio_session_reconnect_preserves_cached_result_and_cooldown(tmp_path):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    launcher = tmp_path / "offline_mcp.py"
    transport_calls = tmp_path / "transport-calls.txt"
    launches = tmp_path / "launches.txt"
    cache_dir = tmp_path / "cache"
    launcher.write_text(textwrap.dedent("""
        import sys
        from pathlib import Path
        from urllib.error import HTTPError
        from mcp_trendpulse import intelligence_core as core
        from mcp_trendpulse.intelligence_mcp import intel_mcp

        calls = Path(sys.argv[1])
        with Path(sys.argv[2]).open("a", encoding="utf-8") as handle:
            handle.write("start\\n")

        class Response:
            headers = {"Content-Type": "application/json"}
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self, *_):
                return b'{"data":[{"id":"synthetic"}]}'

        class OfflineOpener:
            def open(self, request, *, timeout):
                first = not calls.exists()
                with calls.open("a", encoding="utf-8") as handle:
                    handle.write("mock request\\n")
                if first:
                    return Response()
                raise HTTPError(request.full_url, 429, "synthetic rate limit",
                                {"Retry-After": "300"}, None)

        # The real collector uses only this fake transport.
        core.build_opener = lambda *_: OfflineOpener()
        intel_mcp.run(transport="stdio")
    """), encoding="utf-8")

    async def session(first):
        transport = StdioTransport(
            command=sys.executable, args=[str(launcher), str(transport_calls), str(launches)],
            cwd=str(ROOT), env={"PYTHONPATH": str(ROOT / "src"),
                               "TRENDPULSE_INTEL_CACHE_DIR": str(cache_dir),
                               "TRENDPULSE_SHARED_STATE_DIR": "",
                               "PYTHONDONTWRITEBYTECODE": "1",
                               "FASTMCP_CHECK_FOR_UPDATES": "off"},
            keep_alive=False, log_file=tmp_path / ("first.stderr" if first else "second.stderr"),
        )
        async with Client(transport, timeout=120, init_timeout=150) as client:
            tools = await client.list_tools()
            assert len(tools) == 19
            assert "intelligence_collect" in {tool.name for tool in tools}

            async def collect(keyword, execute=True):
                result = await client.call_tool(
                    "intelligence_collect", {"source": "gleif", "keyword": keyword, "execute": execute},
                    raise_on_error=False,
                )
                assert not result.is_error
                return result.data

            assert (await collect("plan only", False))["status"] == "planned"
            observed = await collect("synthetic observed")
            assert observed["status"] == "observed" and observed["cache_hit"] is not first
            failure = await collect("synthetic rate limited")
            assert failure["http_status"] == 429 and failure["cache_hit"] is not first
            blocked = await collect("synthetic distinct request")
            assert blocked["reason"] == "provider_cooldown"
            # Repeated calls on one initialized session still work.
            assert (await collect("synthetic observed"))["cache_hit"] is True

    async def scenario():
        await session(True)
        before = rows(cache_dir / "intelligence.sqlite3")
        await session(False)
        assert rows(cache_dir / "intelligence.sqlite3") == before

    asyncio.run(scenario())
    assert launches.read_text().splitlines() == ["start", "start"]
    assert transport_calls.read_text().splitlines() == ["mock request", "mock request"]
