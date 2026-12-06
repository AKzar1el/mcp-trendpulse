"""Best-effort process-local pressure control for unofficial Google Trends traffic.

This is not a Google quota and does not coordinate multiple server processes or
replicas. It intentionally leaves the inbound MCP middleware unchanged.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from random import random
import sqlite3
from threading import Lock
from time import monotonic, sleep
from typing import Any

from mcp_trendpulse.config import get_google_trends_delay
from mcp_trendpulse.errors import (
    ProviderCoordinationUnavailableError, ProviderRateLimitError, ProviderTimeoutError,
)
from mcp_trendpulse.provider_metrics import provider_metrics
from mcp_trendpulse.provider_health import source_health
from mcp_trendpulse.shared_state import (
    SharedCooldownError,
    SharedQueueFullError,
    SharedStateUnavailableError,
    SharedTrendsState,
    get_shared_state,
)


class TrendsCooldownError(RuntimeError):
    """Signal local upstream cooldown without sending another Google request."""


class TrendsRequestPacer:
    """Share spacing and 429 cooldown between all TrendSpy sessions in a process."""

    def __init__(
        self,
        *,
        delay_provider: Callable[[], float] = get_google_trends_delay,
        clock: Callable[[], float] = monotonic,
        sleeper: Callable[[float], None] = sleep,
        jitter: Callable[[], float] = random,
        shared_provider: Callable[[], SharedTrendsState | None] = get_shared_state,
    ):
        self._delay_provider = delay_provider
        self._clock = clock
        self._sleep = sleeper
        self._jitter = jitter
        self._shared_provider = shared_provider
        self._lock = Lock()
        self._next_request_at = 0.0
        self._cooldown_until = 0.0
        self._consecutive_limits = 0
        self._pending_shared_cooldown = 0.0

    def _state_for_admission_locked(self) -> SharedTrendsState | None:
        state = self._shared_provider()
        if self._pending_shared_cooldown:
            if state is None:
                # A failed durable write is not cured by disabling coordination.
                raise SharedStateUnavailableError()
            # Conservatively reapply the full unpersisted cooldown, even if
            # local time elapsed. This is a local DB repair attempt, not a
            # provider retry. Do not clear the pending flag until commit.
            duration = self._pending_shared_cooldown
            state.extend_cooldown(duration)
            self._cooldown_until = max(self._cooldown_until, self._clock() + duration)
            self._pending_shared_cooldown = 0.0
            provider_metrics.count("trends_shared_cooldown_reconciled")
        return state

    def _minimum_delay(self) -> float:
        delay = float(self._delay_provider())
        return max(0.0, delay) if isfinite(delay) else 2.0

    @staticmethod
    def _retry_after_seconds(headers: Mapping[str, Any] | None) -> float | None:
        if not headers:
            return None
        # HTTP field names are case-insensitive, including when a proxy provides
        # an ordinary dict instead of requests' CaseInsensitiveDict.
        raw_value = next(
            (value for key, value in headers.items() if isinstance(key, str) and key.casefold() == "retry-after"),
            None,
        )
        if raw_value is None:
            return None
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            try:
                target = parsedate_to_datetime(str(raw_value))
            except (TypeError, ValueError, IndexError):
                return None
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            value = (target - datetime.now(timezone.utc)).total_seconds()
        return min(86400.0, max(0.0, value)) if isfinite(value) else None

    def _record_limit_locked(self, headers: Mapping[str, Any] | None = None) -> None:
        self._consecutive_limits = min(6, self._consecutive_limits + 1)
        exponential = min(300.0, 30.0 * (2 ** (self._consecutive_limits - 1)))
        hinted = self._retry_after_seconds(headers) or 0.0
        cooldown = max(exponential + self._jitter(), hinted)
        self._cooldown_until = max(self._cooldown_until, self._clock() + cooldown)
        provider_metrics.count("trends_cooldown_open")
        try:
            state = self._shared_provider()
            if state is not None:
                state.extend_cooldown(cooldown)
        except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
            self._pending_shared_cooldown = max(self._pending_shared_cooldown, cooldown)
            provider_metrics.count("trends_shared_cooldown_persist_failed")

    def ensure_available(self, operation: str) -> None:
        with self._lock:
            if self._clock() < self._cooldown_until:
                provider_metrics.count("trends_cooldown_block")
                raise ProviderRateLimitError("google_trends", operation)
            try:
                state = self._state_for_admission_locked()
                if state is not None:
                    state.check_available()
            except SharedCooldownError:
                provider_metrics.count("trends_cooldown_block")
                raise ProviderRateLimitError("google_trends", operation) from None
            except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                provider_metrics.count("trends_shared_state_reject")
                raise ProviderCoordinationUnavailableError("google_trends", operation) from None

    def note_rate_limit(self, exc: BaseException) -> None:
        """Handle a 200 response with an embedded quota error, or an unwrapped 429."""
        response = getattr(exc, "response", None)
        with self._lock:
            if self._clock() < self._cooldown_until:
                return  # Already registered by the HTTP wrapper; do not double-count.
            self._record_limit_locked(getattr(response, "headers", None))

    def note_success(self) -> None:
        """Reset 429 strikes only after a successfully decoded provider operation."""
        with self._lock:
            if self._clock() >= self._cooldown_until:
                self._consecutive_limits = 0

    def send(self, send_request: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Pace all TrendSpy session HTTP requests, including its batch POST path."""
        with self._lock:
            if self._clock() < self._cooldown_until:
                provider_metrics.count("trends_cooldown_block")
                raise TrendsCooldownError("Google Trends rate limit cooldown is active")
            wait = self._next_request_at - self._clock()
            if wait > 0:
                self._sleep(wait)
            try:
                state = self._state_for_admission_locked()
                if state is not None:
                    state.reserve(delay_seconds=self._minimum_delay())
            except (SharedCooldownError, SharedQueueFullError) as exc:
                provider_metrics.count("trends_shared_queue_reject")
                raise TrendsCooldownError("Google Trends shared rate limit queue unavailable") from exc
            except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                provider_metrics.count("trends_shared_state_reject")
                raise SharedStateUnavailableError() from None
            # A stalled unofficial endpoint must not indefinitely monopolize the gate.
            # Explicit timeout=None is also unbounded in requests; normalize it.
            if kwargs.get("timeout") is None:
                kwargs["timeout"] = 20.0
            started = self._clock()
            provider_metrics.count("trends_http_request")
            try:
                response = send_request(*args, **kwargs)
            except Exception:
                source_health.record("google_trends_http", "transport_failed")
                provider_metrics.count("trends_http_error")
                raise
            finally:
                provider_metrics.observe_ms("trends_http", max(0.0, self._clock() - started) * 1000)
                self._next_request_at = self._clock() + self._minimum_delay()

            status = getattr(response, "status_code", None)
            if type(status) is not int or not 100 <= status <= 599:
                outcome = "unknown_http_status"
            elif status == 429:
                outcome = "rate_limited"
            elif 200 <= status < 300:
                outcome = "http_success"
            else:
                outcome = "http_error"
            source_health.record("google_trends_http", outcome)
            if status == 429:
                provider_metrics.count("trends_http_429")
                self._record_limit_locked(getattr(response, "headers", None))
            return response


def install_trends_session_pacing(client: Any, pacer: TrendsRequestPacer) -> bool:
    """Wrap only this TrendSpy client's requests.Session; preserve cookies/proxies."""
    session = getattr(client, "session", None)
    if session is None or not callable(getattr(session, "request", None)):
        return False
    if getattr(session, "_trendpulse_paced", False):
        return True

    original_request = session.request

    def paced_request(method: str, url: str, **kwargs: Any) -> Any:
        return pacer.send(original_request, method, url, **kwargs)

    session.request = paced_request
    session._trendpulse_paced = True
    return True


class InterestResultCache:
    """Small, per-process TTL cache with single-flight for identical time-series."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 90.0,
        max_entries: int = 128,
        clock: Callable[[], float] = monotonic,
        shared_provider: Callable[[], SharedTrendsState | None] = get_shared_state,
    ):
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._shared_provider = shared_provider
        self._lock = Lock()
        self._entries: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()
        # Only callers already in this flight share empty results or failures.
        self._inflight: dict[tuple[Any, ...], Future[Any]] = {}

    @staticmethod
    def _key(name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[Any, ...] | None:
        if name != "interest_over_time" or len(args) != 1:
            return None
        keywords = args[0]
        if isinstance(keywords, str):
            terms = (keywords,)
        elif isinstance(keywords, (list, tuple)) and all(isinstance(word, str) for word in keywords):
            terms = tuple(keywords)
        else:
            return None

        # Only scalar provider inputs are safe to key without lossy coercion.
        if not terms or any(not term for term in terms):
            return None
        # TrendSpy defaults cat to zero; normalize the omitted default so
        # get_trends and get_growth can reuse one identical provider series.
        normalized = {"cat": 0, **kwargs}
        if any(not isinstance(value, (str, int, float, bool, type(None))) for value in normalized.values()):
            return None
        return (terms, tuple(sorted(normalized.items())))

    def get_or_load(
        self,
        name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        loader: Callable[[], Any],
    ) -> Any:
        key = self._key(name, args, kwargs)
        if key is None:
            return loader()

        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] > self._clock():
                self._entries.move_to_end(key)
                provider_metrics.count("trends_cache_hit")
                return deepcopy(entry[1])
            if entry is not None:
                del self._entries[key]
            flight = self._inflight.get(key)
            leader = flight is None
            if leader:
                provider_metrics.count("trends_cache_miss")
                flight = Future()
                self._inflight[key] = flight
            else:
                provider_metrics.count("trends_cache_wait")

        if not leader:
            try:
                result = flight.result(timeout=45)
            except FutureTimeoutError:
                if not flight.done():
                    raise ProviderTimeoutError("google_trends", name) from None
                raise
            try:
                return deepcopy(result)
            except (TypeError, ValueError):
                return result

        else:
            try:
                shared = None
                lease_owner = None
                try:
                    shared = self._shared_provider()
                    restored = shared.get_series(key) if shared is not None else None
                    if shared is not None and restored is None:
                        lease_owner = shared.claim_series_fill(key)
                        if lease_owner is None:
                            provider_metrics.count("trends_shared_cache_wait")
                            deadline = monotonic() + 10
                            while monotonic() < deadline:
                                sleep(0.25)
                                restored = shared.get_series(key)
                                if restored is not None:
                                    break
                                lease_owner = shared.claim_series_fill(key)
                                if lease_owner is not None:
                                    break
                        if lease_owner is None and restored is None:
                            # Never bypass a live fill lease when a slow peer
                            # exceeds our bounded wait: that would duplicate
                            # the very provider traffic this cache protects.
                            restored = shared.get_series(key)
                            if restored is None:
                                lease_owner = shared.claim_series_fill(key)
                                if lease_owner is None:
                                    raise ProviderTimeoutError("google_trends", name)
                        # The previous owner may have filled the cache just
                        # before releasing its lease. Do not fetch it twice.
                        if lease_owner is not None and restored is None:
                            restored = shared.get_series(key)
                except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                    # Cache lookup/lease errors must not bypass shared admission.
                    # Retain shared/lease_owner so the finalizer can release any
                    # lease acquired before the failure.
                    provider_metrics.count("trends_shared_state_reject")
                    raise ProviderCoordinationUnavailableError("google_trends", name) from None
                if shared is not None:
                    provider_metrics.count(
                        "trends_shared_cache_hit" if restored is not None else "trends_shared_cache_miss"
                    )
                result = restored if restored is not None else loader()
                if getattr(result, "empty", False):
                    if restored is None and shared is not None and lease_owner is not None:
                        try:
                            if shared.put_series(key, result, owner=lease_owner):
                                provider_metrics.count("trends_shared_cache_write")
                        except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                            provider_metrics.count("trends_shared_state_fallback")
                    flight.set_result(result)
                    return result  # Only the shared three-second marker persists.
                try:
                    cached_copy = deepcopy(result)
                except (TypeError, ValueError):
                    flight.set_result(result)
                    return result
                with self._lock:
                    self._entries[key] = (self._clock() + self._ttl, cached_copy)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self._max_entries:
                        self._entries.popitem(last=False)
                        provider_metrics.count("trends_cache_eviction")
                if restored is None and shared is not None and lease_owner is not None:
                    try:
                        if shared.put_series(key, result, owner=lease_owner):
                            provider_metrics.count("trends_shared_cache_write")
                    except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                        provider_metrics.count("trends_shared_state_fallback")
                flight.set_result(result)
                return result
            except BaseException as exc:
                flight.set_exception(exc)
                raise
            finally:
                if shared is not None and lease_owner is not None:
                    try:
                        shared.release_series_fill(key, lease_owner)
                    except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError):
                        provider_metrics.count("trends_shared_state_fallback")
                with self._lock:
                    self._inflight.pop(key, None)


trends_request_pacer = TrendsRequestPacer()
trends_interest_cache = InterestResultCache()
