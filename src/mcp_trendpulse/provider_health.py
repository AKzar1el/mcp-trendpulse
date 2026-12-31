"""Fixed-cardinality, process-local source observation recency.

No probes, logging, persisted queries, response payloads, URLs, credentials,
or cross-tenant exposure. This is operator-side evidence about past collection
activity, not an uptime monitor, data freshness guarantee or readiness check.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Final

CATALOG_SOURCES: Final[frozenset[str]] = frozenset({
    "ashby", "cellar", "cfpb", "changedetection_local", "companies_house",
    "copernicus", "cordis", "crossref", "ecb", "entsoe", "epo", "eurostat", "federal_register", "gdelt_latest",
    "github_issues", "github_repositories", "gleif", "greenhouse", "greenhouse_job", "hf_dataset_details", "lever", "openalex",
    "rsshub_local", "sec_companyconcept", "sec_companyfacts", "smartrecruiters",
    "ted", "usaspending", "worldbank",
})
LOCAL_OUTCOMES: Final[frozenset[str]] = frozenset({
    "cache_hit", "budget_blocked", "cooldown_blocked", "local_contention",
})
CATALOG_OUTCOMES: Final[frozenset[str]] = frozenset({
    "observed", "http_error", "rate_limited", "transport_or_decode_error",
    "invalid_source_shape", "collection_rejected",
})
LEGACY_OUTCOMES: Final[dict[str, frozenset[str]]] = {
    "google_trends_http": frozenset({
        "http_success", "http_error", "rate_limited", "transport_failed", "unknown_http_status",
    }),
    "google_news_gnews": frozenset({"operation_returned", "operation_failed", "rate_limited"}),
}
SOURCES: Final[frozenset[str]] = CATALOG_SOURCES | frozenset(LEGACY_OUTCOMES)
MAX_COUNTER = (1 << 53) - 1
DEFAULT_MAX_AGE_SECONDS = 3600


def _basis(source: str) -> str:
    if source == "google_trends_http":
        return "http_2xx_only_not_payload_validated"
    if source == "google_news_gnews":
        return "library_operation_returned_not_http_or_payload_validated"
    return "catalog_projection_accepted_not_independently_verified"


def _positive(source: str) -> str:
    if source == "google_trends_http":
        return "http_success"
    if source == "google_news_gnews":
        return "operation_returned"
    return "observed"


class SourceHealth:
    """Track only source families and fixed outcome categories.

    Local events never refresh provider observation recency, even if a cached
    result was once successful. A completed library operation is not proof
    that the upstream returned valid data. Time is process-local monotonic
    time, not the source's data timestamp or an authenticated wall clock.
    """

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._counts: dict[str, Counter[str]] = {}
        self._last_completion: dict[str, tuple[str, float]] = {}
        self._last_positive: dict[str, float] = {}

    def record(self, source: str, outcome: str) -> bool:
        # A caller-supplied Plan source must not introduce dynamic labels.
        # Unknown source IDs are ignored, never logged or retained.
        if type(source) is not str or source not in SOURCES:
            return False
        allowed = (CATALOG_OUTCOMES | LOCAL_OUTCOMES if source in CATALOG_SOURCES
                   else LEGACY_OUTCOMES[source])
        if type(outcome) is not str or outcome not in allowed:
            raise ValueError("Unknown source-health outcome")
        with self._lock:
            counts = self._counts.setdefault(source, Counter())
            counts[outcome] = min(MAX_COUNTER, counts[outcome] + 1)
            if outcome not in LOCAL_OUTCOMES:
                now = self._clock()
                self._last_completion[source] = (outcome, now)
                if outcome == _positive(source):
                    self._last_positive[source] = now
        return True

    def record_catalog(self, source: str, outcome: str) -> bool:
        # Keep caller-created Plan IDs from colliding with legacy labels.
        if type(source) is not str or source not in CATALOG_SOURCES:
            return False
        return self.record(source, outcome)

    @staticmethod
    def _age(now: float, then: float | None) -> float | None:
        if then is None:
            return None
        elapsed = now - then
        return elapsed if isfinite(elapsed) and elapsed >= 0 else None

    def snapshot(self, *, max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> dict:
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 86400:
            raise ValueError("Observation recency threshold must be 1..86400 seconds")
        with self._lock:
            now = self._clock()
            rows = []
            for source in sorted(SOURCES):
                last = self._last_completion.get(source)
                age = self._age(now, last[1] if last else None)
                positive_age = self._age(now, self._last_positive.get(source))
                if last is None:
                    status = "no_completion_observed"
                elif age is None:
                    status = "completion_age_unknown"
                elif age >= max_age_seconds:
                    status = "stale_last_completion"
                elif last[0] == _positive(source):
                    status = "recent_positive_completion"
                else:
                    status = "recent_nonpositive_completion"
                rows.append({
                    "source_id": source, "status": status,
                    "positive_completion_basis": _basis(source),
                    "last_completion_outcome": last[0] if last else None,
                    "last_completion_age_seconds": min(MAX_COUNTER, int(age)) if age is not None else None,
                    "last_positive_completion_age_seconds": (
                        min(MAX_COUNTER, int(positive_age)) if positive_age is not None else None
                    ),
                    "outcome_counts": dict(sorted(self._counts.get(source, {}).items())),
                })
        return {
            "schema_version": 1,
            "method": "process_local_source_completion_recency_v1",
            "recency_threshold_seconds": max_age_seconds,
            "sources": rows,
            "active_probe_performed": False,
            "provider_health_verified": False,
            "source_data_freshness_verified": False,
            "historical_coverage_complete": False,
            "persistence_enabled": False,
            "limitations": [
                "Counts are since process start and may saturate; restart discards observations.",
                "Recency is local completion age, not provider data age or uptime.",
                "Cache, budget, cooldown and lock events do not refresh completion age.",
                "Catalog projections, HTTP statuses and library returns have different evidence scopes.",
                "Only the named adapter paths are instrumented; other research adapters and processes are not covered.",
                "A collection can finish after its original caller abandoned it; this does not establish delivery.",
            ],
        }


source_health = SourceHealth()
