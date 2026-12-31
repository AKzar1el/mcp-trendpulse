"""Crash-durable, fail-closed logical-operation guard on temporary local state."""

import os
import sqlite3
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, local
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mcp_trendpulse import news, shared_state
from mcp_trendpulse.errors import ProviderCoordinationUnavailableError, ProviderRateLimitError
from mcp_trendpulse.shared_state import (
    SharedCooldownError, SharedStateUnavailableError, SharedTrendsState,
)
from mcp_trendpulse.trends_rate_control import (
    InterestResultCache, TrendsRequestPacer, install_trends_session_pacing,
)

ROOT = Path(__file__).resolve().parents[1]
COOLDOWN = shared_state.UNCERTAIN_RECOVERY_COOLDOWN_SECONDS


def pacer(state, now):
    return TrendsRequestPacer(
        delay_provider=lambda: 0, clock=lambda: now[0],
        sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds),
        jitter=lambda: 0, shared_provider=lambda: state,
    )


def child(code, path, *, expected=73):
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), str(path)],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == expected, result.stderr.decode(errors="replace")[-2000:]


def test_guard_is_committed_before_transport_and_excludes_peer_operations(tmp_path):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    peer = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first, second = pacer(state, now), pacer(peer, now)
    denied = Mock()

    def transport(**_):
        active = peer.pending_operation()
        assert active is not None and active["started_at"] == now[0]
        with pytest.raises(SharedStateUnavailableError):
            second.send(denied)
        with pytest.raises(SharedStateUnavailableError):
            peer.reserve(delay_seconds=0)
        return SimpleNamespace(status_code=200)

    assert first.send(transport).status_code == 200
    denied.assert_not_called()
    assert peer.pending_operation() is None
    assert second.send(lambda **_: SimpleNamespace(status_code=200)).status_code == 200


def test_only_one_concurrent_owner_and_no_expiration(tmp_path):
    now = [1000.0]
    a = SharedTrendsState(tmp_path, clock=lambda: now[0])
    b = SharedTrendsState(tmp_path, clock=lambda: now[0])
    barrier = Barrier(2, timeout=5)

    def attempt(state):
        barrier.wait()
        try:
            return state.begin_operation()
        except SharedStateUnavailableError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        owners = list(executor.map(attempt, (a, b)))
    assert sum(owner is not None for owner in owners) == 1
    owner = next(owner for owner in owners if owner is not None)
    now[0] += 10 * COOLDOWN
    with pytest.raises(SharedStateUnavailableError):
        b.begin_operation()
    assert a.pending_operation()["owner"] == owner
    with pytest.raises(SharedStateUnavailableError):
        b.finish_operation("0" * 32)
    assert a.pending_operation()["owner"] == owner
    a.finish_operation(owner)


@pytest.mark.parametrize("crash_point", ["before_transport", "after_429", "during_decode"])
def test_crash_before_known_outcome_blocks_all_restarted_peers(tmp_path, crash_point):
    (tmp_path / "scenario").write_text(crash_point)
    child("""
        import os
        import sqlite3
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        from mcp_trendpulse.shared_state import SharedTrendsState
        from mcp_trendpulse.trends_rate_control import TrendsRequestPacer

        root = Path(sys.argv[1])
        mode = (root / "scenario").read_text()
        state = SharedTrendsState(root, clock=lambda: 1000.0)
        pacer = TrendsRequestPacer(
            delay_provider=lambda: 0, clock=lambda: 1000.0,
            jitter=lambda: 0, shared_provider=lambda: state,
        )

        def transport(**_):
            if mode == "before_transport":
                os._exit(73)
            if mode == "after_429":
                # Fail durable finalization after the provider's 429.
                def fail(*args, **kwargs):
                    raise sqlite3.OperationalError("simulated storage outage")
                state.finish_operation = fail
                return SimpleNamespace(status_code=429, headers={"Retry-After": "75"})
            return SimpleNamespace(status_code=200)

        if mode == "during_decode":
            with pacer.operation():
                pacer.send(transport)
                os._exit(73)
        else:
            pacer.send(transport)
            os._exit(73)
    """, tmp_path)
    now = [1000.0 + 2 * COOLDOWN]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    marker = state.pending_operation()
    assert marker and marker["started_at"] == 1000.0
    send = Mock()
    with pytest.raises(SharedStateUnavailableError):
        pacer(state, now).send(send)
    send.assert_not_called()
    with pytest.raises(ValueError, match="all participants stopped"):
        state.reconcile_abandoned_operation(marker["owner"])
    with pytest.raises(SharedStateUnavailableError):
        state.reconcile_abandoned_operation("0" * 32, confirm_all_participants_stopped=True)
    state.reconcile_abandoned_operation(marker["owner"], confirm_all_participants_stopped=True)
    assert state.pending_operation() is None
    with pytest.raises(SharedCooldownError):
        state.check_available()
    now[0] += COOLDOWN - 1
    with pytest.raises(SharedCooldownError):
        state.check_available()
    now[0] += 1
    state.check_available()


def test_logical_proxy_holds_marker_across_http_and_embedded_limit(tmp_path, monkeypatch):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    peer = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first = pacer(state, now)
    calls = []

    class Session:
        def request(self, method, url, **kwargs):
            calls.append(method)
            assert peer.pending_operation() is not None
            return SimpleNamespace(status_code=200)

    class Client:
        def __init__(self):
            self.session = Session()

        def related_queries(self, **kwargs):
            self.session.request("GET", "https://example.invalid")
            self.session.request("POST", "https://example.invalid")
            # A 200 response may only reveal the quota failure during decode.
            with pytest.raises(SharedStateUnavailableError):
                peer.begin_operation()
            raise RuntimeError("embedded quota exceeded")

    client = Client()
    install_trends_session_pacing(client, first)
    monkeypatch.setattr(news, "_get_trends_client", lambda: client)
    monkeypatch.setattr(news, "trends_request_pacer", first)
    monkeypatch.setattr(news, "trends_interest_cache", InterestResultCache(shared_provider=lambda: state))
    with pytest.raises(ProviderRateLimitError):
        news._ThreadLocalTrendsProxy().related_queries(keyword="private")
    assert calls == ["GET", "POST"]
    assert peer.pending_operation() is None
    with pytest.raises(SharedCooldownError):
        peer.check_available()


def test_known_logical_success_releases_marker_only_after_decode(tmp_path):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first = pacer(state, now)
    with first.operation():
        first.send(lambda **_: SimpleNamespace(status_code=200))
        assert state.pending_operation() is not None
        first.note_success()
        assert state.pending_operation() is not None
    assert state.pending_operation() is None


@pytest.mark.parametrize("outcome", ["transport_exception", "decode_exception", "unknown_http_status"])
def test_uncertain_started_operation_remains_durable(tmp_path, outcome):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first = pacer(state, now)

    def transport(**_):
        if outcome == "transport_exception":
            raise OSError("synthetic transport failure")
        return SimpleNamespace(status_code=None if outcome == "unknown_http_status" else 200)

    if outcome == "unknown_http_status":
        first.send(transport)
    else:
        with pytest.raises((OSError, RuntimeError)), first.operation():
            first.send(transport)
            raise RuntimeError("unknown decode outcome")
    reopened = SharedTrendsState(tmp_path, clock=lambda: now[0])
    assert reopened.pending_operation() is not None
    with pytest.raises(SharedStateUnavailableError):
        reopened.begin_operation()


def test_failure_before_first_transport_can_release_own_marker(tmp_path):
    state = SharedTrendsState(tmp_path)
    first = TrendsRequestPacer(shared_provider=lambda: state)
    with pytest.raises(ValueError), first.operation():
        raise ValueError("local invalid input")
    assert state.pending_operation() is None


def test_finalize_failure_of_known_success_only_retries_local_commit(tmp_path, monkeypatch):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    first = pacer(state, now)
    original = state.finish_operation
    monkeypatch.setattr(state, "finish_operation", Mock(side_effect=sqlite3.OperationalError("busy")))
    send = Mock(return_value=SimpleNamespace(status_code=200))
    first.send(send)
    assert state.pending_operation() is not None
    with pytest.raises(SharedStateUnavailableError):
        first.send(send)
    assert send.call_count == 1
    monkeypatch.setattr(state, "finish_operation", original)
    first.send(send)
    assert send.call_count == 2
    assert state.pending_operation() is None


def test_explicit_recovery_never_shortens_existing_cooldown(tmp_path):
    now = [1000.0]
    state = SharedTrendsState(tmp_path, clock=lambda: now[0])
    owner = state.begin_operation()
    with closing(sqlite3.connect(state._db_path)) as db, db:
        db.execute("UPDATE pacing SET cooldown_until=?", (now[0] + 2 * COOLDOWN,))
    state.reconcile_abandoned_operation(owner, confirm_all_participants_stopped=True)
    now[0] += COOLDOWN
    with pytest.raises(SharedCooldownError):
        state.check_available()


@pytest.mark.parametrize("damage", ["missing_marker", "missing_base_marker", "missing_table", "malformed_owner"])
def test_guard_damage_is_not_migrated_or_recreated(tmp_path, damage):
    state = SharedTrendsState(tmp_path)
    state.begin_operation()
    if damage == "missing_marker":
        (tmp_path / ".operation-guard-v1").unlink()
    elif damage == "missing_base_marker":
        (tmp_path / ".state-created-v1").unlink()
    else:
        with closing(sqlite3.connect(state._db_path)) as db, db:
            if damage == "missing_table":
                db.execute("DROP TABLE operation_guard")
            else:
                db.execute("UPDATE operation_guard SET owner='invalid'")
    with pytest.raises(SharedStateUnavailableError):
        state.check_available()
    with pytest.raises(SharedStateUnavailableError):
        SharedTrendsState(tmp_path)
    if damage == "missing_marker":
        assert not (tmp_path / ".operation-guard-v1").exists()


def test_local_coordination_refusal_is_not_reported_as_new_provider_limit(tmp_path, monkeypatch):
    state = SharedTrendsState(tmp_path)
    state.begin_operation()
    first = TrendsRequestPacer(shared_provider=lambda: state)
    method = Mock()
    client = SimpleNamespace(session=SimpleNamespace(_trendpulse_paced=True), related_queries=method)
    monkeypatch.setattr(news, "_get_trends_client", lambda: client)
    monkeypatch.setattr(news, "_trends_local", local())
    monkeypatch.setattr(news, "trends_request_pacer", first)
    monkeypatch.setattr(news, "trends_interest_cache", InterestResultCache(shared_provider=lambda: state))
    with pytest.raises(ProviderCoordinationUnavailableError):
        news._ThreadLocalTrendsProxy().related_queries(keyword="private")
    method.assert_not_called()
    assert first._consecutive_limits == 0


def test_interrupted_legacy_migration_is_not_resumed_automatically(tmp_path):
    (tmp_path / "key.bin").write_bytes(b"x" * 32)
    (tmp_path / ".state-created-v1").write_bytes(shared_state._STATE_MARKER)
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        for sql in shared_state._STATE_SCHEMA.values():
            db.execute(sql)
        db.execute("INSERT INTO pacing VALUES (1, 12, 34)")
    child("""
        import os
        import sys
        from mcp_trendpulse import shared_state
        original = shared_state._create_private_file
        def crash(path, payload):
            original(path, payload)
            if path.name == ".operation-guard-v1":
                os._exit(73)
        shared_state._create_private_file = crash
        shared_state.SharedTrendsState(sys.argv[1])
    """, tmp_path)
    assert (tmp_path / ".operation-guard-v1").exists()
    with pytest.raises(SharedStateUnavailableError):
        SharedTrendsState(tmp_path)
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as db:
        assert db.execute("SELECT * FROM pacing").fetchall() == [(1, 12.0, 34.0)]
        assert db.execute("SELECT name FROM sqlite_master WHERE name='operation_guard'").fetchall() == []



@pytest.mark.parametrize("outcome", ["exception", "unknown_status"])
def test_swallowed_ambiguous_transport_cannot_clear_guard_or_start_another_request(tmp_path, outcome):
    state = SharedTrendsState(tmp_path)
    first = TrendsRequestPacer(delay_provider=lambda: 0, shared_provider=lambda: state)
    second = Mock()
    def transport(**_):
        if outcome == "exception":
            raise OSError("ambiguous response")
        return SimpleNamespace(status_code=None)

    with first.operation():
        try:
            first.send(transport)
        except OSError:
            pass  # Simulate a library converting the error to an empty result.
        with pytest.raises(SharedStateUnavailableError):
            first.send(second)
    second.assert_not_called()
    assert state.pending_operation() is not None


def test_crash_inside_uncommitted_cooldown_finalization_retains_guard(tmp_path):
    child("""
        import os
        import sys
        from types import SimpleNamespace
        from mcp_trendpulse.shared_state import SharedTrendsState
        from mcp_trendpulse.trends_rate_control import TrendsRequestPacer

        state = SharedTrendsState(sys.argv[1], clock=lambda: 1000.0)
        pacer = TrendsRequestPacer(
            delay_provider=lambda: 0, clock=lambda: 1000.0,
            jitter=lambda: 0, shared_provider=lambda: state,
        )
        original = state._connect

        class CrashBeforeCommit:
            def __init__(self):
                self.connection = original()
            def __getattr__(self, name):
                return getattr(self.connection, name)
            def commit(self):
                # Both the cooldown UPDATE and owner DELETE have executed,
                # but SQLite has not committed the atomic transaction.
                assert self.connection.execute(
                    "SELECT cooldown_until FROM pacing"
                ).fetchone()[0] == 1075.0
                assert self.connection.execute(
                    "SELECT COUNT(*) FROM operation_guard"
                ).fetchone()[0] == 0
                os._exit(73)

        def transport(**_):
            state._connect = CrashBeforeCommit
            return SimpleNamespace(status_code=429, headers={"Retry-After": "75"})

        pacer.send(transport)
    """, tmp_path)
    state = SharedTrendsState(tmp_path, clock=lambda: 1001.0)
    assert state.pending_operation() is not None
    with closing(sqlite3.connect(state._db_path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT cooldown_until FROM pacing").fetchone()[0] == 0
    with pytest.raises(SharedStateUnavailableError):
        state.begin_operation()
