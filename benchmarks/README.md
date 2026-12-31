# Promenthus Benchmarks

Reproducible, measured benchmarks for the C storage engine (64-shard lock-striped with pre-lock batch
grouping), the Python `ctypes` boundary, SQLite persistence, and the HTTP API — plus sanitizer verification
and stability tooling.

**No target number below is reported as a measured result.** Suggested targets are compared against values
**actually measured on the machine below**; anything not run in full is explicitly marked as not claimed.

## Hardware & build (this run — v0.9.0)

| Item | Value |
| --- | --- |
| CPU | Intel(R) Core(TM) i5-9300H @ 2.40GHz (8 logical cores) |
| RAM | 15.9 GB |
| OS | Windows 11 (10.0.26300), AMD64 |
| Compiler | `clang version 23.1.7`, Release `-O3` (`CMAKE_BUILD_TYPE=Release`, C99) |
| Python | 3.15.2 |
| Run (UTC) | `2026-12-31T16:27:35Z` (`hardware.timestamp_utc` in `results/latest.json`) |

Full raw numbers: [`results/latest.json`](results/latest.json). Sanitizer log:
[`results/asan_ubsan_report.txt`](results/asan_ubsan_report.txt).

## Results vs. targets (v0.9.0)

| Benchmark | Suggested target | **Measured** | Outcome |
| --- | ---: | ---: | --- |
| Native C — single-sample ingest | ≥ 1M samples/s | **4,876,457 ops/s** (4.88M) | 4.9× target |
| Native C — batch ingest (10k/batch across shards) | ≥ 1M samples/s | **7,949,802 samples/s** (7.95M) | 8.0× target |
| Native C — `query_last` p99 latency | < 100 µs | **0.40 µs** (mean 0.215 µs) | ~250× faster than target |
| Native C — 100-pt `query_range` mean | — | **0.405 µs** | — |
| HTTP `/api/health` p99 @ 100 clients | < 50 ms | **30.47 ms** (0 errors) | Pass |
| HTTP `/api/query` p99 @ 100 clients | < 50 ms | **30.34 ms** (0 errors) | Pass |
| Concurrent clients (loopback) | ≥ 100 | **100 tested at 0 errors** (4,398 req/s health, 3,814 req/s query) | Pass |
| Active time series | 100,000 | **100,000 active** (`query_last` p99 **9.1 µs** random keys; RSS **160.3 MB**) | Pass |
| Idle CPU usage (avg) | < 1% | **0.21%** over 15 s idle window | Pass (short window) |
| Idle memory usage (RSS) | < 50 MB | **38.0 MB** RSS, **0.00 MB** growth over 15 s | Pass (short window) |
| 24-hour stability run | 24 h | Weekly **5.5 h** soak in `soak.yml` (hosted 6 h limit) + self-hosted 24 h option | **24 h not claimed** |

### Cross-layer throughput

![Ingest throughput across layers](results/throughput_log.svg)

| Layer / mode | Measured throughput (v0.9.0) |
| --- | ---: |
| Native C — `ingest_sample` single calls | 4.88M samples/s |
| Native C — `ingest_batch` (10,000 samples/call across shards) | 7.95M samples/s |
| Python ctypes — `ingest_sample` single calls | 751,894 samples/s |
| Python ctypes — `ingest_batch` (2,000/call) | 828,429 samples/s |
| SQLite (`write_samples` atomic tx + rollups) — 1 sample/tx | 15,350 samples/s |
| SQLite — 100 samples/tx | 282,161 samples/s |
| SQLite — 1,000 samples/tx | **407,195 samples/s** (26.5× batching gain over row-tx) |
| Full HTTP `POST /api/samples` (batch 50, 10 clients, persisted + evaluated) | **58,100 samples/s** |

SQLite storage footprint: **28.2 bytes/sample** (5,640,192 B for 200k samples in WAL SQLite with `WITHOUT ROWID`).

### Latency

![Native C query_last latency](results/native_latency.svg)

`query_last` (200,000 lookups, prebuilt keys): mean **0.215 µs**, p99 **0.40 µs**.

![HTTP API latency](results/http_latency.svg)

HTTP persistent keep-alive connections (`bench_http.py`, server in a separate process):

| Concurrency | `/api/health` RPS | `/api/health` p99 (ms) | `/api/query` RPS | `/api/query` p99 (ms) | Errors |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2,926 | 0.57 | 2,988 | 0.45 | 0 |
| 10 | 4,744 | 4.01 | 4,188 | 4.78 | 0 |
| 50 | 4,501 | 12.94 | 4,025 | 14.41 | 0 |
| 100 | 4,398 | **30.47** | 3,814 | **30.34** | **0** |

SQLite range queries at 200k stored points (decimated to 240 points):
1-hour raw window mean **3.83 ms** (p95 **4.11 ms**); >24-hour rollup window mean **4.46 ms** (p95 **4.81 ms**).

## Parallel-writer scaling (measured on the same machine)

v0.7 used a single process-wide writer lock; v0.8 added 64 lock-striped shards; v0.9 moved the batch counting
sort **before** Pass 1 so each shard's lock only scans its own pre-grouped slice (`grouped[offsets[si]...]`).

| Writer threads (disjoint series) | v0.7 (1 global lock) | v0.8 (striped, scan under lock) | **v0.9 (striped, pre-lock sort)** |
| ---: | ---: | ---: | ---: |
| 1 | 17.91M | 13.65M | **20.51M** |
| 2 | 10.72M | 19.12M | **26.74M** |
| 4 | 9.32M | 28.84M | **35.80M** |
| 8 | 9.12M | 27.61M | **32.80M** |

![Thread scaling](results/thread_scaling.svg)

Native multi-shard batch throughput improved from **6.26M/s (v0.8)** → **7.95M/s (v0.9)** (+27%) and parallel
4-writer throughput rose from **28.84M/s → 35.80M/s** simply by moving the O(n) counting sort outside the lock.
Single-sample ingest is 4.88M/s.

Cardinality scaling at 1k / 10k / 100k series:
- RSS: **115.1 MB** → **119.2 MB** → **160.3 MB** (lazy rings + hash nodes).
- `query_last` p99 (30k random lookups): **0.40 µs** → **1.10 µs** → **9.1 µs** (cache misses on random 100k-series keys).
- **Idle server RSS** (separate idle measurement): **38.0 MB**, well below 50 MB.

## Memory safety & sanitizer verification

C tests — unit/context-handle suite (`promenthus_create` / `promenthus_destroy` with POSIX rwlock destruction)
and `stress-tests` — pass under **ASan + UBSan** locally (CTest **2/2** on v0.9.0) and in Ubuntu CI.

- CI runs **blocking ASan+UBSan** and **blocking TSan** on `ubuntu-24.04`.
- Python `coverage.py` gate is **≥80%** in CI; measured **86%** locally across **113 Python tests**.
- UI tests: **18 zero-dependency Node tests** (`node --test ui/tests`) across `format.test.mjs`, `api.test.mjs`
  and `sparkline.test.mjs`.

## Security & fault-injection tests (v0.9)

- **Origin & reverse-proxy** (`tests/test_v9_review.py`): same-origin via `Host` header (LAN, Docker, HTTPS proxy
  preserving `Host`) allowed; explicit `--allowed-origins` and `PROMENTHUS_ALLOWED_ORIGINS` allowed; mismatched
  Host, cross-port loopback, non-http Origin still 403. `/healthz` public without token (only `status` field),
  `/api/health` stays token-protected.
- **Per-server C isolation**: two servers in one process use distinct `promenthus_ctx_t` handles (`_ctx` pointers
  differ) and only see their own series via `/api/series`.
- **Network & mount telemetry**: `net_rx_bps` / `net_tx_bps` sampled and ingested as `host.net.rx.bps`/`host.net.tx.bps`,
  `disk_path` label present, `PROMENTHUS_DISK_PATH` honored in fresh process.
- **Fault injection & SSRF suites** (`test_reliability.py`, `test_security_webhooks.py`) unchanged and passing.

## Reproduce everything

1. Build (C core + C tests via ctest + UI): Windows `.\build.cmd` · Ubuntu 24.04 `bash scripts/build.sh`
2. Run the benchmark suite and regenerate `results/latest.json` + SVG charts (quiet machine):
   ```bash
   python benchmarks/run_all.py --stability-seconds 15     # python3 on Ubuntu
   ```
3. UI unit tests: `node --test ui/tests` (after building UI so `ui/dist` exists).
4. Soak tests:
   - Short local soak: `python3 benchmarks/bench_stability.py --duration 60`
   - 24 h soak (quiet machine or self-hosted): `python3 benchmarks/bench_stability.py --duration 86400`
5. ASan+UBSan locally on Linux: `cmake -S . -B build-asan -G Ninja -DCMAKE_C_COMPILER=clang -DPROMENTHUS_SANITIZE=address,undefined && cmake --build build-asan && ctest --test-dir build-asan --output-on-failure`

## Methodology & caveats

- **Native microbenchmarks** use preallocated buffers, warm caches and increasing timestamps (O(1) tail append
  in the sorted ring). Cardinality `create_samples_per_sec` measures inserting new series in batches.
- **Binding benchmarks** include Python loop and `ctypes` array construction overhead per call/batch.
- **SQLite benchmarks** use file-backed WAL (`synchronous=NORMAL`), atomic transactions + minute rollups,
  and run `PRAGMA wal_checkpoint(TRUNCATE)` before file-size measurement.
- **HTTP benchmarks** run server and load generator in separate processes with persistent keep-alive sockets
  on loopback; latency is client-measured. `POST /api/samples` includes rule evaluation and synchronous SQLite writes.
- **Idle CPU/RSS** is measured with the 2 s collector running and no HTTP traffic, over 15 s — not extrapolated to 24 h.
