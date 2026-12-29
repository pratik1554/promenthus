"""Benchmark SQLite persistence throughput, storage size, and range query latency."""

import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "routing"))

from promenthus.store import Store


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(len(sorted_vals) * p))
    return sorted_vals[idx]


def main():
    tmpdir = tempfile.mkdtemp(prefix="promenthus-bench-store-")
    try:
        out = {}
        base_ts = int(time.time()) - 48 * 3600

        # Row-at-a-time write_samples (each call is one transaction)
        db1 = str(Path(tmpdir) / "single.db")
        s1 = Store(db1)
        n = 50_000
        batch1 = [("sqlite.row", 1.0, base_ts + i) for i in range(n)]
        t0 = time.perf_counter()
        for row in batch1:
            s1.write_samples([row])
        t1 = time.perf_counter()
        s1.close()
        out["sqlite_row_tx_samples_per_sec"] = round(n / (t1 - t0))

        # Batch 100 and batch 1,000
        for bs in (100, 1000):
            db = str(Path(tmpdir) / f"b{bs}.db")
            st = Store(db)
            total = 200_000
            t0 = time.perf_counter()
            done = 0
            while done < total:
                cnt = min(bs, total - done)
                rows = [("sqlite.bench", (done + k) % 97, base_ts + done + k) for k in range(cnt)]
                st.write_samples(rows)
                done += cnt
            t1 = time.perf_counter()
            st._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            st.close()
            size_bytes = Path(db).stat().st_size
            out[f"sqlite_batch_{bs}_samples_per_sec"] = round(total / (t1 - t0))
            if bs == 1000:
                out["db_bytes_for_200k_samples"] = size_bytes
                out["bytes_per_sample_raw"] = round(size_bytes / total, 1)

        # Range query latency at 200k stored points (raw window <=24h and rollup window >24h)
        s_big = Store(str(Path(tmpdir) / "b1000.db"))
        # Query the populated 48h-old window explicitly for raw-span latency (<24h span triggers raw path)
        lats_raw = []
        for i in range(120):
            t0 = time.perf_counter()
            s_big.range_query("sqlite.bench", base_ts + 3600 * 12, base_ts + 3600 * 13, 240)
            lats_raw.append((time.perf_counter() - t0) * 1000)
        lats_raw.sort()

        lats_roll = []
        for i in range(120):
            t0 = time.perf_counter()
            s_big.range_query("sqlite.bench", base_ts - 3600, base_ts + 48 * 3600, 240)
            lats_roll.append((time.perf_counter() - t0) * 1000)
        lats_roll.sort()
        s_big.close()

        out["range_query_raw_1h_ms"] = {
            "mean": round(sum(lats_raw) / len(lats_raw), 3),
            "p95": round(pct(lats_raw, 0.95), 3),
        }
        out["range_query_rollups_50h_ms"] = {
            "mean": round(sum(lats_roll) / len(lats_roll), 3),
            "p95": round(pct(lats_roll, 0.95), 3),
        }
        print(json.dumps(out))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
