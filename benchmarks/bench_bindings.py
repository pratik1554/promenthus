"""Benchmark Python ctypes binding throughput vs native C."""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "routing"))

from promenthus.binding import load_core


def main():
    core = load_core()
    t0 = time.perf_counter()
    n_single = 200_000
    for i in range(n_single):
        core.ingest_sample(f"py.single.{i % 500}", float(i % 100), 1000 + i)
    t1 = time.perf_counter()
    single_sps = n_single / (t1 - t0)

    batch_list = [("py.batch.test", 1.5, 1000) for _ in range(2000)]
    # Use distinct timestamps within a batch so same-ts overwrite doesn't dominate? Both measured honestly:
    batch_list = [("py.batch.test", 1.5, 1000 + i) for i in range(2000)]
    iters = 1500  # 3M samples
    t0 = time.perf_counter()
    for _ in range(iters):
        core.ingest_batch(batch_list)
    t1 = time.perf_counter()
    batch_sps = (len(batch_list) * iters) / (t1 - t0)

    qn = 50_000
    t0 = time.perf_counter()
    for i in range(qn):
        core.query_last(f"py.single.{i % 500}")
    t1 = time.perf_counter()
    q_avg_us = (t1 - t0) / qn * 1e6

    print(json.dumps({
        "python_single_ingest_ops_per_sec": round(single_sps),
        "python_batch_ingest_samples_per_sec": round(batch_sps),
        "python_query_last_avg_us": round(q_avg_us, 3),
    }))


if __name__ == "__main__":
    main()
