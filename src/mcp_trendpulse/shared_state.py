"""Opt-in, same-host Google Trends request coordination and private numeric cache.

This uses the Python standard library and the existing pandas and filelock
dependencies. It does not coordinate machines without a shared filesystem and
is not an authorization mechanism or a way around Google quotas.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import pandas
from filelock import FileLock, Timeout as FileLockTimeout


logger = logging.getLogger(__name__)
MAX_ROWS = 5_000
MAX_PAYLOAD_BYTES = 512 * 1024
MAX_CACHE_ENTRIES = 256
MAX_QUEUE_SECONDS = 12.0
EMPTY_RESULT_TTL_SECONDS = 3.0
_STATE_MARKER = b"trendpulse-shared-state-v1\n"
_OPERATION_MARKER = b"trendpulse-operation-guard-v1\n"
UNCERTAIN_RECOVERY_COOLDOWN_SECONDS = 86_400
_OPERATION_SCHEMA = (
    "CREATE TABLE operation_guard (id INTEGER PRIMARY KEY CHECK(id=1), "
    "owner TEXT NOT NULL, started_at REAL NOT NULL)"
)
_STATE_SCHEMA = {
    "pacing": (
        "CREATE TABLE pacing ("
        "id INTEGER PRIMARY KEY CHECK(id=1), next_at REAL NOT NULL, cooldown_until REAL NOT NULL)"
    ),
    "series": (
        "CREATE TABLE series ("
        "key TEXT PRIMARY KEY, expires_at REAL NOT NULL, touched_at REAL NOT NULL, payload TEXT NOT NULL)"
    ),
    "inflight": (
        "CREATE TABLE inflight ("
        "key TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL)"
    ),
}


class SharedStateUnavailableError(RuntimeError):
    """Configured coordination cannot safely authorize another provider request."""

    def __init__(self) -> None:
        super().__init__("Configured Google Trends shared coordination is unavailable")


def _regular_file(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SharedStateUnavailableError()
    return info


def _read_fixed(path: Path, size: int) -> bytes:
    if _regular_file(path) is None:
        raise SharedStateUnavailableError()
    with path.open("rb") as handle:
        payload = handle.read(size + 1)
    if len(payload) != size:
        raise SharedStateUnavailableError()
    return payload


def _create_private_file(path: Path, payload: bytes) -> None:
    # A failed or interrupted initialization deliberately leaves its marker.
    # Never remove a prior key, database or marker to recover availability.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        stream = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        if stream.write(payload) != len(payload):
            raise OSError("Incomplete shared-state initialization")
        stream.flush()
        os.fsync(stream.fileno())


def _checked_time(value: float) -> float:
    if type(value) not in (int, float) or value < 0:
        raise SharedStateUnavailableError()
    try:
        converted = float(value)
    except OverflowError:
        raise SharedStateUnavailableError() from None
    if not math.isfinite(converted):
        raise SharedStateUnavailableError()
    return converted


class SharedCooldownError(RuntimeError):
    """Another worker has registered a Google Trends quota cooldown."""


class SharedQueueFullError(RuntimeError):
    """The bounded shared request queue is already saturated."""


class SharedTrendsState:
    """SQLite-backed pacing slots and bounded series cache on one trusted host."""

    def __init__(
        self,
        directory: str | Path,
        *,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        root = Path(directory).expanduser()
        if not root.is_absolute() or root.is_symlink():
            raise ValueError("Shared state directory must be absolute and not a symlink")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db_path = root / "state.sqlite3"
        self._key_path = root / "key.bin"
        self._marker_path = root / ".state-created-v1"
        self._operation_marker_path = root / ".operation-guard-v1"
        self._clock = clock
        self._sleep = sleeper
        lock_path = root / ".state-init.lock"
        _regular_file(lock_path)
        # Multiple processes can initialize a genuinely new directory, but
        # only one may create the key/database pair. Existing state is never
        # repaired by recreating a missing table, pacing row or key.
        with FileLock(str(lock_path), timeout=3):
            database = _regular_file(self._db_path)
            key = _regular_file(self._key_path)
            marker = _regular_file(self._marker_path)
            operation_marker = _regular_file(self._operation_marker_path)
            if operation_marker is not None and (
                marker is None or _read_fixed(
                    self._operation_marker_path, len(_OPERATION_MARKER)
                ) != _OPERATION_MARKER
            ):
                raise SharedStateUnavailableError()
            sidecars = [
                _regular_file(Path(str(self._db_path) + suffix))
                for suffix in ("-wal", "-shm", "-journal")
            ]
            if marker is not None and _read_fixed(self._marker_path, len(_STATE_MARKER)) != _STATE_MARKER:
                raise SharedStateUnavailableError()
            fresh = (database is None and key is None and marker is None
                     and operation_marker is None and not any(sidecars))
            if fresh:
                _create_private_file(self._marker_path, _STATE_MARKER)
                _create_private_file(self._operation_marker_path, _OPERATION_MARKER)
                _create_private_file(self._key_path, secrets.token_bytes(32))
                _create_private_file(self._db_path, b"")
                database = _regular_file(self._db_path)
            elif database is None or key is None:
                raise SharedStateUnavailableError()
            self._secret = _read_fixed(self._key_path, 32)
            self._db_identity = (database.st_dev, database.st_ino)
            with closing(self._open_existing()) as connection:
                if fresh:
                    connection.execute("PRAGMA journal_mode=WAL")
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        for statement in _STATE_SCHEMA.values():
                            connection.execute(statement)
                        connection.execute(_OPERATION_SCHEMA)
                        connection.execute("INSERT INTO pacing VALUES (1, 0, 0)")
                elif operation_marker is None:
                    # Only migrate an exact pre-guard schema. Marker first:
                    # interrupted migration must never recreate a lost guard.
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        self._read_pacing(connection, legacy=True)
                        if marker is None:
                            _create_private_file(self._marker_path, _STATE_MARKER)
                        _create_private_file(self._operation_marker_path, _OPERATION_MARKER)
                        connection.execute(_OPERATION_SCHEMA)
                self._read_pacing(connection)
                self._read_operation(connection)
            if os.name != "nt":
                self._db_path.chmod(0o600)
                self._key_path.chmod(0o600)

    def _open_existing(self) -> sqlite3.Connection:
        # mode=rw is essential: sqlite3.connect(path) silently recreates
        # a deleted database even on a previously initialized object.
        connection = sqlite3.connect(
            self._db_path.as_uri() + "?mode=rw", uri=True, timeout=3, isolation_level=None
        )
        try:
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA busy_timeout=3000")
            connection.execute("PRAGMA synchronous=FULL")
        except BaseException:
            connection.close()
            raise
        return connection

    def _connect(self) -> sqlite3.Connection:
        database = _regular_file(self._db_path)
        if (database is None or (database.st_dev, database.st_ino) != self._db_identity
                or _read_fixed(self._marker_path, len(_STATE_MARKER)) != _STATE_MARKER
                or _read_fixed(self._operation_marker_path, len(_OPERATION_MARKER)) != _OPERATION_MARKER
                or not hmac.compare_digest(_read_fixed(self._key_path, 32), self._secret)):
            raise SharedStateUnavailableError()
        for suffix in ("-wal", "-shm", "-journal"):
            _regular_file(Path(str(self._db_path) + suffix))
        return self._open_existing()

    @staticmethod
    def _read_pacing(connection: sqlite3.Connection, *, legacy: bool = False) -> tuple[float, float]:
        # A partial/corrupt database is not an empty, brand-new state.
        def canonical(sql):
            return " ".join(sql.lower().split()).replace(" if not exists ", " ")

        objects = connection.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
        expected = {("table", name, canonical(sql)) for name, sql in _STATE_SCHEMA.items()}
        if not legacy:
            expected.add(("table", "operation_guard", canonical(_OPERATION_SCHEMA)))
        if (connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal"
                or any(not isinstance(sql, str) for _, _, sql in objects)
                or {(kind, name, canonical(sql)) for kind, name, sql in objects} != expected):
            raise SharedStateUnavailableError()
        rows = connection.execute("SELECT id, next_at, cooldown_until FROM pacing LIMIT 2").fetchall()
        if len(rows) != 1 or rows[0][0] != 1:
            raise SharedStateUnavailableError()
        return _checked_time(rows[0][1]), _checked_time(rows[0][2])

    @staticmethod
    def _read_operation(connection: sqlite3.Connection) -> tuple[str, float] | None:
        rows = connection.execute(
            "SELECT id, owner, started_at FROM operation_guard LIMIT 2"
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1 or rows[0][0] != 1:
            raise SharedStateUnavailableError()
        _, owner, started_at = rows[0]
        if (type(owner) is not str or len(owner) != 32
                or any(ch not in "0123456789abcdef" for ch in owner)):
            raise SharedStateUnavailableError()
        return owner, _checked_time(started_at)

    @classmethod
    def _require_owner(cls, connection: sqlite3.Connection, owner: str | None) -> None:
        active = cls._read_operation(connection)
        if (active[0] if active else None) != owner:
            # Busy and abandoned operations look alike without authenticated
            # process liveness. Neither permits automatic takeover or retry.
            raise SharedStateUnavailableError()

    def check_available(self, *, owner: str | None = None) -> None:
        """Read the durable gate without reserving any provider operation."""
        with self._connection() as connection:
            connection.execute("BEGIN")
            _, cooldown_until = self._read_pacing(connection)
            if cooldown_until > _checked_time(self._clock()):
                raise SharedCooldownError("Google Trends shared rate limit cooldown")
            self._require_owner(connection, owner)

    def begin_operation(self) -> str:
        """Commit a non-expiring uncertainty marker before any provider work."""
        owner = secrets.token_hex(16)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            _, cooldown_until = self._read_pacing(connection)
            now = _checked_time(self._clock())
            if cooldown_until > now:
                raise SharedCooldownError("Google Trends shared rate limit cooldown")
            self._require_owner(connection, None)
            connection.execute("INSERT INTO operation_guard VALUES (1, ?, ?)", (owner, now))
            connection.commit()
        return owner

    def finish_operation(self, owner: str, *, cooldown_seconds: float = 0) -> None:
        """Atomically publish a known outcome's cooldown and retire its own marker."""
        duration = min(_checked_time(cooldown_seconds), float(UNCERTAIN_RECOVERY_COOLDOWN_SECONDS))
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._read_pacing(connection)
            active = self._read_operation(connection)
            if active is None or active[0] != owner:
                raise SharedStateUnavailableError()
            if duration:
                until = _checked_time(_checked_time(self._clock()) + duration)
                connection.execute(
                    "UPDATE pacing SET cooldown_until=MAX(cooldown_until, ?) WHERE id=1", (until,)
                )
            connection.execute("DELETE FROM operation_guard WHERE id=1 AND owner=?", (owner,))
            connection.commit()

    def pending_operation(self) -> dict[str, str | float] | None:
        """Operator-only local inspection; no provider call or mutation."""
        with self._connection() as connection:
            connection.execute("BEGIN")
            self._read_pacing(connection)
            active = self._read_operation(connection)
            return {"owner": active[0], "started_at": active[1]} if active else None

    def reconcile_abandoned_operation(
        self, owner: str, *, confirm_all_participants_stopped: bool = False
    ) -> None:
        """Explicit offline recovery with a full conservative cooldown.

        The operator must independently establish that all participating
        processes and in-flight requests have stopped. This method cannot
        verify that attestation. Never call it to release a live operation.
        """
        if confirm_all_participants_stopped is not True:
            raise ValueError("Offline reconciliation requires all participants stopped")
        self.finish_operation(owner, cooldown_seconds=UNCERTAIN_RECOVERY_COOLDOWN_SECONDS)

    @contextmanager
    def _connection(self):
        with closing(self._connect()) as connection:
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise

    def reserve(
        self, *, delay_seconds: float, max_wait_seconds: float = MAX_QUEUE_SECONDS,
        owner: str | None = None,
    ) -> None:
        """Atomically reserve a future slot before sending an upstream request."""
        delay = _checked_time(delay_seconds)
        max_wait_seconds = _checked_time(max_wait_seconds)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            next_at, cooldown_until = self._read_pacing(connection)
            now = _checked_time(self._clock())
            if cooldown_until > now:
                connection.rollback()
                raise SharedCooldownError("Google Trends shared rate limit cooldown")
            self._require_owner(connection, owner)
            scheduled = max(now, next_at)
            wait = scheduled - now
            if wait > max_wait_seconds:
                connection.rollback()
                raise SharedQueueFullError("Google Trends shared rate limit queue full")
            connection.execute(
                "UPDATE pacing SET next_at=? WHERE id=1",
                (_checked_time(scheduled + delay),),
            )
            connection.commit()

        if wait > 0:
            self._sleep(wait)
        # A sibling process may have received a 429 after our slot was reserved.
        self.check_available(owner=owner)

    def extend_cooldown(self, seconds: float) -> None:
        """Extend, never shorten, the shared cooldown after an upstream quota signal."""
        until = _checked_time(_checked_time(self._clock()) + min(_checked_time(seconds), 86_400.0))
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._read_pacing(connection)
            connection.execute(
                "UPDATE pacing SET cooldown_until=MAX(cooldown_until, ?) WHERE id=1",
                (until,),
            )
            connection.commit()

    def _digest(self, key: tuple[Any, ...]) -> str:
        encoded = json.dumps(key, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hmac.new(self._secret, encoded, hashlib.sha256).hexdigest()

    @staticmethod
    def _lifetime(key: tuple[Any, ...]) -> int:
        """Use conservative freshness windows by Trends data granularity."""
        options = dict(key[1])
        window = str(options.get("timeframe", "")).lower()
        if window.startswith("now ") or window.startswith("today 1-d"):
            return 120
        if window in {"all", "today 5-y"}:
            return 7200
        if window == "today 12-m":
            return 5400
        return 1800

    @staticmethod
    def _serialize(frame: pandas.DataFrame, terms: tuple[str, ...]) -> str | None:
        if isinstance(frame, pandas.DataFrame) and frame.empty and len(frame) <= MAX_ROWS:
            # A short-lived, keyword-free marker coalesces sibling process misses.
            return '{"v":1,"empty":true}'
        if (
            not isinstance(frame, pandas.DataFrame)
            or len(frame) > MAX_ROWS
            or not isinstance(frame.index, pandas.DatetimeIndex)
            or frame.index.name not in {None, "time [UTC]"}
            or set(frame.columns) - set(terms) - {"isPartial"}
            or not all(term in frame.columns for term in terms)
        ):
            return None
        try:
            values: list[list[float | None]] = []
            for row in frame[list(terms)].itertuples(index=False, name=None):
                numbers: list[float | None] = []
                for cell in row:
                    if pandas.api.types.is_bool(cell):
                        numbers.append(None)
                        continue
                    value = float(cell)
                    numbers.append(value if math.isfinite(value) else None)
                values.append(numbers)
            partial = None
            if "isPartial" in frame:
                # A provider's string "false" must not become a partial row in the shared cache.
                partial = [
                    value.strip().casefold() not in {"", "false", "0", "no", "off"}
                    if isinstance(value, str)
                    else bool(value)
                    for value in frame["isPartial"].fillna(False)
                ]
            record = {
                "v": 1,
                "dates": [date.isoformat() for date in frame.index],
                "values": values,
                "index_utc_name": frame.index.name == "time [UTC]",
                "timezone": str(frame.index.tz) if frame.index.tz is not None else None,
                "freq": frame.index.freqstr,
                "partial": partial,
            }
            encoded = json.dumps(record, separators=(",", ":"), allow_nan=False)
            return encoded if len(encoded.encode("utf-8")) <= MAX_PAYLOAD_BYTES else None
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _deserialize(payload: str, terms: tuple[str, ...]) -> pandas.DataFrame | None:
        try:
            item = json.loads(payload)
            if item["v"] != 1:
                return None
            if item.get("empty") is True:
                return pandas.DataFrame(columns=list(terms), dtype="float64")
            dates, values = item["dates"], item["values"]
            if not isinstance(dates, list) or not isinstance(values, list) or len(dates) != len(values):
                return None
            if not 1 <= len(dates) <= MAX_ROWS or any(len(row) != len(terms) for row in values):
                return None
            timezone_name = item.get("timezone")
            if timezone_name is not None:
                # Parse mixed DST offsets as UTC instants before restoring the zone.
                index = pandas.DatetimeIndex(pandas.to_datetime(dates, utc=True)).tz_convert(timezone_name)
            else:
                # Existing cached records omit timezone; preserve their format.
                index = pandas.DatetimeIndex(pandas.to_datetime(dates))
            if item.get("freq"):
                index = pandas.DatetimeIndex(index, freq=item["freq"])
            index.name = "time [UTC]" if item["index_utc_name"] else None
            frame = pandas.DataFrame(values, columns=list(terms), index=index, dtype="float64")
            partial = item["partial"]
            if partial is not None:
                if len(partial) != len(frame):
                    return None
                frame["isPartial"] = [bool(value) for value in partial]
            return frame
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def get_series(self, key: tuple[Any, ...]) -> pandas.DataFrame | None:
        digest = self._digest(key)
        with self._connection() as connection:
            result = connection.execute(
                "SELECT payload, expires_at FROM series WHERE key=?",
                (digest,),
            ).fetchone()
        if result is None or result[1] <= self._clock():
            return None
        return self._deserialize(result[0], tuple(key[0]))

    def claim_series_fill(self, key: tuple[Any, ...]) -> str | None:
        """Claim a bounded per-query lease; allow recovery after a crashed worker."""
        digest = self._digest(key)
        token = secrets.token_hex(16)
        now = self._clock()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM inflight WHERE expires_at <= ?", (now,))
            inserted = connection.execute(
                "INSERT OR IGNORE INTO inflight (key, owner, expires_at) VALUES (?, ?, ?)",
                (digest, token, now + 90),
            ).rowcount
            connection.commit()
        return token if inserted else None

    def release_series_fill(self, key: tuple[Any, ...], owner: str) -> None:
        """Release only our own lease, never a replacement created after expiry."""
        with self._connection() as connection:
            connection.execute(
                "DELETE FROM inflight WHERE key=? AND owner=?",
                (self._digest(key), owner),
            )

    def put_series(self, key: tuple[Any, ...], frame: pandas.DataFrame, *, owner: str | None = None) -> bool:
        encoded = self._serialize(frame, tuple(key[0]))
        if encoded is None:
            return False
        lifetime = EMPTY_RESULT_TTL_SECONDS if frame.empty else self._lifetime(key)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self._clock()
            digest = self._digest(key)
            if owner is not None and connection.execute(
                "SELECT 1 FROM inflight WHERE key=? AND owner=? AND expires_at>?",
                (digest, owner, now),
            ).fetchone() is None:
                connection.rollback()
                return False
            connection.execute(
                "INSERT OR REPLACE INTO series (key, expires_at, touched_at, payload) VALUES (?, ?, ?, ?)",
                (digest, now + lifetime, now, encoded),
            )
            connection.execute("DELETE FROM series WHERE expires_at <= ?", (now,))
            connection.execute(
                "DELETE FROM series WHERE key NOT IN "
                "(SELECT key FROM series ORDER BY touched_at DESC LIMIT ?)",
                (MAX_CACHE_ENTRIES,),
            )
            connection.commit()
        return True


@lru_cache(maxsize=4)
def _initialize_state(raw_directory: str) -> SharedTrendsState:
    # Failed constructors must not poison the cache after transient disk/SQLite errors.
    return SharedTrendsState(raw_directory)


def _configured_state(raw_directory: str) -> SharedTrendsState:
    try:
        return _initialize_state(raw_directory)
    except (SharedStateUnavailableError, OSError, ValueError, sqlite3.DatabaseError, FileLockTimeout):
        logger.warning("Configured shared Trends coordination unavailable; refusing new provider work")
        raise SharedStateUnavailableError() from None


def shared_coordination_required() -> bool:
    return bool(os.environ.get("TRENDPULSE_SHARED_STATE_DIR", "").strip())


def get_shared_state() -> SharedTrendsState | None:
    """None means explicitly disabled; configured failures raise, never fall back."""
    directory = os.environ.get("TRENDPULSE_SHARED_STATE_DIR", "").strip()
    return _configured_state(directory) if directory else None
