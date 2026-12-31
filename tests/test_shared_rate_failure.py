"""V8.04h: deterministic same-host coordination failure tests, entirely offline."""

import os
import sqlite3
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pandas
import pytest

from mcp_trendpulse import news, shared_state
from mcp_trendpulse.errors import ProviderCoordinationUnavailableError, ProviderRateLimitError
from mcp_trendpulse.shared_state import (
    SharedCooldownError, SharedStateUnavailableError, SharedTrendsState, get_shared_state,
)
from mcp_trendpulse.trends_rate_control import InterestResultCache, TrendsCooldownError, TrendsRequestPacer

SENTINEL = "PRIVATE_COORDINATION_FIXTURE"


def pacing(root):
    with closing(sqlite3.connect(root / "state.sqlite3")) as connection:
        return connection.execute("SELECT * FROM pacing").fetchall()


def make_pacer(shared, now):
    return TrendsRequestPacer(
        delay_provider=lambda: 0, clock=lambda: now[0],
        sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds),
        jitter=lambda: 0, shared_provider=lambda: shared,
    )


def test_legacy_state_adoption_preserves_exact_pacing_and_existing_key(tmp_path):
    # Build exactly the previously supported schema without the new marker.
    key = b"x" * 32
    (tmp_path / "key.bin").write_bytes(key)
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        for sql in shared_state._STATE_SCHEMA.values():
            db.execute(sql.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS"))
        db.execute("INSERT INTO pacing VALUES (1, 1200, 1600)")
    state = SharedTrendsState(tmp_path, clock=lambda: 1000)
    assert pacing(tmp_path) == [(1, 1200.0, 1600.0)]
    assert (tmp_path / "key.bin").read_bytes() == key
    assert (tmp_path / ".state-created-v1").is_file()
    assert (tmp_path / ".operation-guard-v1").is_file()
    assert state.pending_operation() is None
    with pytest.raises(SharedCooldownError):
        state.reserve(delay_seconds=0)


def test_concurrent_initialization_uses_same_state_and_key(tmp_path):
    def initialize(_):
        return SharedTrendsState(tmp_path)

    with ThreadPoolExecutor(max_workers=4) as executor:
        states = list(executor.map(initialize, range(4)))
    assert len({state._secret for state in states}) == 1
    assert pacing(tmp_path) == [(1, 0.0, 0.0)]
    states[0].extend_cooldown(60)
    with pytest.raises(SharedCooldownError):
        states[3].check_available()


@pytest.mark.parametrize("removed", ["state.sqlite3", "key.bin", ".state-created-v1"])
def test_open_instance_refuses_missing_state_without_recreating(tmp_path, removed):
    state = SharedTrendsState(tmp_path, clock=lambda: 1000)
    state.extend_cooldown(500)
    (tmp_path / removed).unlink()
    fake_send = Mock(side_effect=AssertionError("must not contact provider"))
    pacer = make_pacer(state, [1000.0])
    with pytest.raises(SharedStateUnavailableError):
        pacer.send(fake_send)
    fake_send.assert_not_called()
    assert not (tmp_path / removed).exists()


@pytest.mark.parametrize("removed", [("state.sqlite3",), ("key.bin",), ("state.sqlite3", "key.bin")])
def test_restart_refuses_partial_or_lost_initialized_state(tmp_path, removed):
    SharedTrendsState(tmp_path)
    for name in removed:
        (tmp_path / name).unlink()
    with pytest.raises(SharedStateUnavailableError):
        SharedTrendsState(tmp_path)
    assert all(not (tmp_path / name).exists() for name in removed)


@pytest.mark.parametrize("damage", ["missing_row", "negative", "infinite", "text", "trigger", "missing_table"])
def test_corrupt_pacing_fails_closed_before_transport_and_on_restart(tmp_path, damage):
    state = SharedTrendsState(tmp_path, clock=lambda: 1000)
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as db, db:
        if damage == "missing_row":
            db.execute("DELETE FROM pacing")
        elif damage == "negative":
            db.execute("UPDATE pacing SET cooldown_until=-1")
        elif damage == "infinite":
            db.execute("UPDATE pacing SET cooldown_until=?", (float("inf"),))
        elif damage == "text":
            db.execute("UPDATE pacing SET cooldown_until='corrupted'")
        elif damage == "trigger":
            db.execute("CREATE TRIGGER unsafe AFTER UPDATE ON pacing BEGIN DELETE FROM pacing; END")
        else:
            db.execute("DROP TABLE inflight")
    transport = Mock()
    pacer = make_pacer(state, [1000.0])
    with pytest.raises(SharedStateUnavailableError):
        pacer.send(transport)
    transport.assert_not_called()
    before = pacing(tmp_path)
    with pytest.raises(SharedStateUnavailableError):
        SharedTrendsState(tmp_path)
    assert pacing(tmp_path) == before


def test_replaced_database_identity_is_not_silently_adopted(tmp_path):
    state = SharedTrendsState(tmp_path / "original")
    replacement = SharedTrendsState(tmp_path / "replacement")
    # Keep the original file allocated so the replacement cannot reuse its inode.
    root = tmp_path / "original"
    (root / "state.sqlite3").rename(root / "previous.sqlite3")
    os.replace(replacement._db_path, root / "state.sqlite3")
    with pytest.raises(SharedStateUnavailableError):
        state.check_available()


def test_invalid_key_contents_are_not_rotated(tmp_path):
    state = SharedTrendsState(tmp_path)
    (tmp_path / "key.bin").write_bytes(b"b" * 32)
    with pytest.raises(SharedStateUnavailableError):
        state.reserve(delay_seconds=0)
    assert (tmp_path / "key.bin").read_bytes() == b"b" * 32


@pytest.mark.parametrize("failure_point", ["initialize", "read", "claim", "after_claim"])
def test_cache_failure_never_invokes_loader_and_releases_acquired_lease(tmp_path, monkeypatch, failure_point):
    state = SharedTrendsState(tmp_path)
    args = (["alpha"],)
    kwargs = {"geo": "US"}
    key = InterestResultCache._key("interest_over_time", args, kwargs)
    original_get = state.get_series
    original_claim = state.claim_series_fill
    acquired = []
    calls = []

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError(SENTINEL)

    def get(candidate):
        calls.append(candidate)
        if failure_point == "read" or (failure_point == "after_claim" and len(calls) == 2):
            return fail()
        return original_get(candidate)

    def claim(candidate):
        if failure_point == "claim":
            return fail()
        owner = original_claim(candidate)
        acquired.append(owner)
        return owner

    monkeypatch.setattr(state, "get_series", get)
    monkeypatch.setattr(state, "claim_series_fill", claim)
    cache = InterestResultCache(shared_provider=fail if failure_point == "initialize" else lambda: state)
    loader = Mock()
    with pytest.raises(ProviderCoordinationUnavailableError) as caught:
        cache.get_or_load("interest_over_time", args, kwargs, loader)
    loader.assert_not_called()
    assert SENTINEL not in caught.value.public_message
    assert cache._inflight == {}
    if failure_point == "after_claim":
        assert acquired and acquired[0]
        assert original_claim(key) is not None


def test_valid_process_cache_is_reusable_during_shared_failure(tmp_path):
    state = SharedTrendsState(tmp_path)
    cache = InterestResultCache(shared_provider=lambda: state)
    data = pandas.DataFrame({"alpha": [10.0]}, index=pandas.date_range("2026-01-01", periods=1))
    loader = Mock(return_value=data)
    args, kwargs = (["alpha"],), {"geo": "US"}
    cache.get_or_load("interest_over_time", args, kwargs, loader)
    (tmp_path / "key.bin").unlink()
    restored = cache.get_or_load("interest_over_time", args, kwargs, loader)
    pandas.testing.assert_frame_equal(data, restored)
    assert loader.call_count == 1


def test_post_result_cache_write_failure_keeps_completed_result(tmp_path, monkeypatch):
    state = SharedTrendsState(tmp_path)
    cache = InterestResultCache(shared_provider=lambda: state)
    data = pandas.DataFrame({"alpha": [10.0]}, index=pandas.date_range("2026-01-01", periods=1))
    monkeypatch.setattr(state, "put_series", Mock(side_effect=sqlite3.OperationalError(SENTINEL)))
    loader = Mock(return_value=data)
    result = cache.get_or_load("interest_over_time", (["alpha"],), {}, loader)
    pandas.testing.assert_frame_equal(result, data)
    assert loader.call_count == 1
    assert state.claim_series_fill((("alpha",), (("cat", 0),))) is not None


def test_failed_cooldown_commit_is_reconciled_before_local_admission(tmp_path, monkeypatch):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    pacer = make_pacer(state, now)
    original = state.finish_operation
    monkeypatch.setattr(state, "finish_operation", Mock(side_effect=sqlite3.OperationalError(SENTINEL)))
    transport = Mock(return_value=SimpleNamespace(status_code=429, headers={"Retry-After": "75"}))
    assert pacer.send(transport).status_code == 429
    assert pacer._pending_completion.cooldown == 75
    assert state.pending_operation() is not None
    now[0] += 76
    with pytest.raises(SharedStateUnavailableError):
        pacer.send(transport)
    assert transport.call_count == 1
    monkeypatch.setattr(state, "finish_operation", original)
    with pytest.raises(TrendsCooldownError):
        pacer.send(transport)
    assert pacer._pending_completion is None
    assert state.pending_operation() is None
    assert pacing(tmp_path)[0][2] == now[0] + 75
    peer = SharedTrendsState(tmp_path, clock=lambda: now[0])
    with pytest.raises(SharedCooldownError):
        peer.check_available()
    now[0] += 75
    transport.return_value = SimpleNamespace(status_code=200)
    assert pacer.send(transport).status_code == 200
    assert transport.call_count == 2


def test_unpersisted_cooldown_cannot_be_bypassed_by_none_provider(tmp_path, monkeypatch):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    monkeypatch.setattr(state, "finish_operation", Mock(side_effect=OSError(SENTINEL)))
    selected = [state]
    pacer = TrendsRequestPacer(
        delay_provider=lambda: 0, clock=lambda: now[0], jitter=lambda: 0,
        shared_provider=lambda: selected[0],
    )
    send = Mock(return_value=SimpleNamespace(status_code=429, headers={}))
    pacer.send(send)
    selected[0] = None
    now[0] += 31
    with pytest.raises(SharedStateUnavailableError):
        pacer.send(send)
    assert send.call_count == 1


def test_configured_state_failure_is_not_an_opt_out_and_is_sanitized(tmp_path, monkeypatch, caplog):
    directory = tmp_path / SENTINEL
    directory.mkdir()
    (directory / "key.bin").write_bytes(b"incomplete")
    monkeypatch.setenv("TRENDPULSE_SHARED_STATE_DIR", str(directory))
    with pytest.raises(SharedStateUnavailableError) as caught:
        get_shared_state()
    assert SENTINEL not in str(caught.value) and SENTINEL not in caplog.text
    assert not (directory / "state.sqlite3").exists()
    monkeypatch.delenv("TRENDPULSE_SHARED_STATE_DIR")
    assert get_shared_state() is None


def test_shared_cooldown_blocks_before_logical_operation(tmp_path):
    now = [1000.0]
    first = SharedTrendsState(tmp_path, clock=lambda: now[0])
    second = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first.extend_cooldown(60)
    with pytest.raises(ProviderRateLimitError):
        make_pacer(second, now).ensure_available("categories")


def test_configured_unpaced_library_client_cannot_invoke_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("TRENDPULSE_SHARED_STATE_DIR", str(tmp_path))
    provider = Mock()
    monkeypatch.setattr(news, "_get_trends_client", lambda: SimpleNamespace(related_queries=provider))
    with pytest.raises(ProviderCoordinationUnavailableError):
        news._ThreadLocalTrendsProxy().related_queries(keyword="private")
    provider.assert_not_called()


def test_coordination_rejection_is_not_automatically_retried(monkeypatch):
    provider = Mock(side_effect=ProviderCoordinationUnavailableError("google_trends", "related_queries"))
    monkeypatch.setattr(news, "tr", SimpleNamespace(related_queries=provider))
    with pytest.raises(ProviderCoordinationUnavailableError):
        news._call_related_queries_with_unavailable_retry(keyword="private")
    assert provider.call_count == 1



ROOT = Path(__file__).resolve().parents[1]


def run_child(code, root, *, expected=0):
    # Test-owned subprocess and state directory; no provider credentials
    # or live requests. Match the existing isolated recovery harness.
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), str(root)],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == expected, result.stderr.decode(errors="replace")[-2000:]


def test_real_process_cooldown_commit_survives_abrupt_exit(tmp_path):
    run_child("""
        import os
        import sys
        from types import SimpleNamespace
        from mcp_trendpulse.shared_state import SharedTrendsState
        from mcp_trendpulse.trends_rate_control import TrendsRequestPacer

        shared = SharedTrendsState(sys.argv[1], clock=lambda: 1000.0)
        pacer = TrendsRequestPacer(
            delay_provider=lambda: 0, clock=lambda: 1000.0,
            jitter=lambda: 0, shared_provider=lambda: shared,
        )
        result = pacer.send(lambda **_: SimpleNamespace(
            status_code=429, headers={"Retry-After": "75"}))
        assert result.status_code == 429
        os._exit(73)
    """, tmp_path, expected=73)
    state = SharedTrendsState(tmp_path, clock=lambda: 1001.0)
    assert pacing(tmp_path)[0][2] == 1075.0
    transport = Mock()
    with pytest.raises(TrendsCooldownError):
        make_pacer(state, [1001.0]).send(transport)
    transport.assert_not_called()


def test_interrupted_initialization_marker_blocks_restart(tmp_path):
    run_child("""
        import os
        import sys
        from mcp_trendpulse import shared_state

        original = shared_state._create_private_file
        def crash_after_marker(path, payload):
            original(path, payload)
            if path.name == ".state-created-v1":
                os._exit(73)
        shared_state._create_private_file = crash_after_marker
        shared_state.SharedTrendsState(sys.argv[1])
    """, tmp_path, expected=73)
    assert (tmp_path / ".state-created-v1").is_file()
    assert not (tmp_path / "key.bin").exists()
    assert not (tmp_path / "state.sqlite3").exists()
    with pytest.raises(SharedStateUnavailableError):
        SharedTrendsState(tmp_path)
    assert not (tmp_path / "state.sqlite3").exists()


def test_actual_sqlite_writer_contention_blocks_transport_and_recovers(tmp_path, monkeypatch):
    state = SharedTrendsState(tmp_path, clock=lambda: 1000.0)
    pacer = make_pacer(state, [1000.0])
    original = state._open_existing

    def short_timeout():
        connection = original()
        connection.execute("PRAGMA busy_timeout=1")
        return connection

    monkeypatch.setattr(state, "_open_existing", short_timeout)
    transport = Mock(return_value=SimpleNamespace(status_code=200))
    before = pacing(tmp_path)
    with closing(sqlite3.connect(state._db_path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(SharedStateUnavailableError):
                pacer.send(transport)
        finally:
            writer.rollback()
    transport.assert_not_called()
    assert pacing(tmp_path) == before
    assert pacer.send(transport).status_code == 200
    assert transport.call_count == 1


def test_corrupt_database_bytes_are_not_replaced_or_repaired(tmp_path, monkeypatch):
    state = SharedTrendsState(tmp_path)
    content = b"synthetic unreadable database"
    state._db_path.write_bytes(content)
    monkeypatch.setenv("TRENDPULSE_SHARED_STATE_DIR", str(tmp_path))
    transport = Mock()
    pacer = make_pacer(state, [1000.0])
    with pytest.raises(SharedStateUnavailableError):
        pacer.send(transport)
    with pytest.raises(SharedStateUnavailableError):
        get_shared_state()
    transport.assert_not_called()
    assert state._db_path.read_bytes() == content


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), -1, 10 ** 400])
def test_invalid_pacing_input_does_not_change_database(tmp_path, value):
    state = SharedTrendsState(tmp_path, clock=lambda: 1000.0)
    before = pacing(tmp_path)
    with pytest.raises(SharedStateUnavailableError):
        state.reserve(delay_seconds=value)
    with pytest.raises(SharedStateUnavailableError):
        state.extend_cooldown(value)
    assert pacing(tmp_path) == before
