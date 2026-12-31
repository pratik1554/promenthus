"""SQLite persistence for samples, rollups, alert events, deliveries, silences and counters."""

import json
import sqlite3
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "routing" / "data" / "promenthus.db"

RAW_RETENTION_SECONDS = 24 * 3600
ROLLUP_RETENTION_SECONDS = 30 * 24 * 3600
ROLLUP_RESOLUTION = 60  # 1-minute buckets

MAX_STORED_EVENTS = 500
MAX_STORED_DELIVERIES = 200
LOAD_EVENTS = 50
LOAD_DELIVERIES = 20
MEMORY_RING_POINTS = 4096

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    series TEXT NOT NULL,
    ts INTEGER NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (series, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollups (
    series TEXT NOT NULL,
    bucket_ts INTEGER NOT NULL,
    resolution INTEGER NOT NULL,
    v_min REAL NOT NULL,
    v_max REAL NOT NULL,
    v_sum REAL NOT NULL,
    n INTEGER NOT NULL,
    PRIMARY KEY (series, bucket_ts, resolution)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_UPSERT_SAMPLE = (
    "INSERT INTO samples (series, ts, value) VALUES (?, ?, ?) "
    "ON CONFLICT(series, ts) DO UPDATE SET value=excluded.value"
)

_REBUILD_ROLLUP = """
INSERT OR REPLACE INTO rollups
    (series, bucket_ts, resolution, v_min, v_max, v_sum, n)
SELECT ?1, ?2, ?3, MIN(value), MAX(value), SUM(value), COUNT(*)
FROM samples WHERE series=?1 AND ts>=?2 AND ts<?2+?3
"""

_ARCHIVED = """
SELECT 1 FROM rollups WHERE series=?1 AND bucket_ts=?2 AND resolution=?3
AND NOT EXISTS (SELECT 1 FROM samples WHERE series=?1 AND ts>=?2 AND ts<?2+?3)
"""


class ArchivedBucketError(ValueError):
    """The raw points needed to correct this aggregate have expired."""


class Store:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
        self._conn.execute("PRAGMA busy_timeout=5000")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()

    # ---------- samples & rollups ----------

    def write_samples(self, samples, *, before_commit=None):
        """Rebuild only touched minutes, using the final value at each second."""
        rows = [(name, int(ts), float(value)) for name, value, ts in samples]
        if not rows:
            return 0
        buckets = {(name, ts - ts % ROLLUP_RESOLUTION, ROLLUP_RESOLUTION)
                   for name, ts, _ in rows}
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for bucket in buckets:
                if self._conn.execute(_ARCHIVED, bucket).fetchone():
                    raise ArchivedBucketError("cannot modify a minute after its raw samples expired")
            self._conn.executemany(_UPSERT_SAMPLE, rows)
            self._conn.executemany(_REBUILD_ROLLUP, buckets)
            # Serialize native writes with SQLite and roll back on core rejection.
            if before_commit is not None:
                before_commit()
        return len(rows)

    def range_query(self, series, since_ts, until_ts=None, max_points=240):
        """Return (points oldest-first, source_label). Points carry value (mean), min, max, ts."""
        if self._closed:
            return [], "closed"
        until_ts = time.time() if until_ts is None else float(until_ts)
        span = until_ts - since_ts
        max_points = max(1, int(max_points))
        items = []  # (ts, value, min, max, sum, n)
        if span <= RAW_RETENTION_SECONDS:
            source = "samples"
            with self._lock:
                rows = self._conn.execute(
                    "SELECT ts, value FROM samples WHERE series=? AND ts>=? AND ts<=? ORDER BY ts ASC",
                    (series, int(since_ts), int(until_ts)),
                ).fetchall()
            items = [(int(t), float(v), float(v), float(v), float(v), 1) for t, v in rows]
        else:
            source = "rollups"
            bucket_min = int(since_ts // ROLLUP_RESOLUTION) * ROLLUP_RESOLUTION
            with self._lock:
                rows = self._conn.execute(
                    "SELECT bucket_ts, v_sum, n, v_min, v_max FROM rollups "
                    "WHERE series=? AND bucket_ts>=? AND bucket_ts<=? AND resolution=? "
                    "ORDER BY bucket_ts ASC",
                    (series, bucket_min, int(until_ts), ROLLUP_RESOLUTION),
                ).fetchall()
            items = [
                (int(bts), (v_sum / n), float(vmin), float(vmax), float(v_sum), int(n))
                for bts, v_sum, n, vmin, vmax in rows
                if n
            ]
        return self._decimate(items, max_points), source

    @staticmethod
    def _decimate(items, max_points):
        """Reduce (ts, value, min, max, sum, n) rows to max_points, preserving extrema."""
        if max_points <= 0 or len(items) <= max_points:
            return [{"value": v, "min": mn, "max": mx, "ts": ts} for ts, v, mn, mx, _, _ in items]
        out = []
        n = len(items)
        for i in range(max_points):
            chunk = items[(i * n) // max_points : ((i + 1) * n) // max_points]
            if not chunk:
                continue
            total_sum = sum(c[4] for c in chunk)
            total_n = sum(c[5] for c in chunk)
            mean_v = total_sum / total_n if total_n else 0.0
            mean_t = int(chunk[len(chunk) // 2][0])
            mn = min(c[2] for c in chunk)
            mx = max(c[3] for c in chunk)
            out.append({"value": mean_v, "min": mn, "max": mx, "ts": mean_t})
        return out

    def prune(self, now=None):
        now = time.time() if now is None else now
        # Keep the entire boundary minute available for aggregate corrections.
        cutoff = int(now - RAW_RETENTION_SECONDS)
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff - cutoff % ROLLUP_RESOLUTION,))
            self._conn.execute(
                "DELETE FROM rollups WHERE bucket_ts < ?", (int(now - ROLLUP_RETENTION_SECONDS),)
            )
            self._conn.commit()

    def restore_series(self, core, per_series=MEMORY_RING_POINTS, chunk_size=20000):
        """Load persisted series into an empty/fresh C core ring. Returns (series, points) loaded."""
        with self._lock:
            names = self._conn.execute("SELECT DISTINCT series FROM samples ORDER BY series")
            pending = []
            series_count = loaded = 0
            for (name,) in names:
                rows = self._conn.execute(
                    "SELECT ts, value FROM samples WHERE series=? ORDER BY ts DESC LIMIT ?",
                    (name, per_series),
                ).fetchall()
                if not rows:
                    continue
                existing = core.query_last(name)
                if existing is not None and existing["ts"] >= rows[0][0]:
                    continue
                series_count += 1
                for ts, value in reversed(rows):
                    pending.append((name, float(value), int(ts)))
                    if len(pending) >= chunk_size:
                        core.ingest_batch(pending)
                        loaded += len(pending)
                        pending = []
            if pending:
                core.ingest_batch(pending)
                loaded += len(pending)
        return series_count, loaded

    # ---------- events & deliveries ----------

    def record_events(self, events, *, active_rules=None):
        """Commit the event log and corresponding rule checkpoint together."""
        if (not events and active_rules is None) or self._closed:
            return
        rows = [(float(e.get("ts", time.time())), json.dumps(e)) for e in events]
        with self._lock, self._conn:
            if rows:
                self._conn.executemany("INSERT INTO events (ts, payload) VALUES (?, ?)", rows)
                self._conn.execute(
                    "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT ?)",
                    (MAX_STORED_EVENTS,),
                )
            if active_rules is not None:
                self._write_meta("active_rules", active_rules)

    def record_delivery(self, entry):
        if self._closed:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO deliveries (ts, payload) VALUES (?, ?)",
                (float(entry.get("ts", time.time())), json.dumps(entry)),
            )
            self._conn.execute(
                "DELETE FROM deliveries WHERE id NOT IN (SELECT id FROM deliveries ORDER BY id DESC LIMIT ?)",
                (MAX_STORED_DELIVERIES,),
            )
            self._conn.commit()

    def _load_payloads(self, table, limit):
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                f"SELECT payload FROM {table} ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for (payload,) in rows:
            try:
                out.append(json.loads(payload))
            except ValueError:
                continue
        return out

    def load_events(self, limit=LOAD_EVENTS):
        return self._load_payloads("events", limit)

    def load_deliveries(self, limit=LOAD_DELIVERIES):
        return self._load_payloads("deliveries", limit)

    # ---------- meta (silences, counters) ----------

    def _write_meta(self, key, value):
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def save_meta(self, key, value):
        with self._lock:
            if not self._closed:
                with self._conn:
                    self._write_meta(key, value)

    def load_meta(self, key, default=None):
        with self._lock:
            if self._closed:
                return default
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default
