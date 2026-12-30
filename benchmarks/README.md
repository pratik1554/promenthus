# Promenthus Benchmarks

Reproducible, measured benchmarks for the C storage engine (64-shard lock-striped), the Python `ctypes`
boundary, SQLite persistence, and the HTTP API — plus sanitizer verification and stability tooling.

**No target number below is reported as a measured result.** Suggested targets are compared against values
**actually measured on the machine below**; anything not run in full is explicitly marked as not claimed.

## Hardware & build (this run — v0.8.0)

| Item | Value |
| --- | --- |
| CPU | Intel(R) Core(TM) i5-9300H @ 2.40GHz (8 logical cores) |
| RAM | 15.9 GB |
| OS | Windows 11 (10.0.26300), AMD64 |
| Compiler | `clang version 23.1.7`, Release `-O3` (`CMAKE_BUILD_TYPE=Release`, C99) |
| Python | 3.15.2 |
| Run (UTC) | `2026-12-30T07:09:33Z` (`hardware.timestamp_utc` in `results/latest.json`) |

Full raw numbers: [`results/latest.json`](results/latest.json). Sanitizer log:
[`results/asan_ubsan_report.txt`](results/asan_ubsan_report.txt).

## Results vs. targets (v0.8.0)

| Benchmark | Suggested target | **Measured** | Outcome |
| --- | ---: | ---: | --- |
| Native C — single-sample ingest | ≥ 1M samples/s | **5,000,181 ops/s** (5.00M) | 5.0× target |
| Native C — batch ingest (10k/batch across shards) | ≥ 1M samples/s | **6,260,751 samples/s** (6.26M) | 6.3× target |
| Native C — `query_last` p99 latency | < 100 µs | **0.301 µs** (mean 0.201 µs) | >300× faster than target |
| Native C — 100-pt `query_range` mean | — | **0.462 µs** | — |
| HTTP `/api/health` p99 @ 100 clients | < 50 ms | **27.94 ms** (0 errors) | Pass |
| HTTP `/api/query` p99 @ 100 clients | < 50 ms | **28.43 ms** (0 errors) | Pass |
| Concurrent clients (loopback) | ≥ 100 | **100 tested at 0 errors** (4,449 req/s health, 3,892 req/s query) | Pass |
| Active time series | 100,000 | **100,000 active** (`query_last` p99 **9.6 µs** random keys; RSS **160.4 MB**) | Pass |
| Idle CPU usage (avg) | < 1% | **0.21%** over 15 s idle window | Pass (short window) |
| Idle memory usage (RSS) | < 50 MB | **38.1 MB** RSS, **0.00 MB** growth over 15 s | Pass (short window) |
| 24-hour stability run | 24 h | Weekly **5.5 h** soak in `soak.yml` (hosted 6 h limit) + self-hosted 24 h option | **24 h not claimed** |

### Cross-layer throughput

![Ingest throughput across layers](results/throughput_log.svg)

| Layer / mode | Measured throughput (v0.8.0) |
| --- | ---: |
| Native C — `ingest_sample` single calls | 5.00M samples/s |
| Native C — `ingest_batch` (10,000 samples/call across shards) | 6.26M samples/s |
| Python ctypes — `ingest_sample` single calls | 807,942 samples/s |
| Python ctypes — `ingest_batch` (2,000/call) | 841,623 samples/s |
| SQLite (`write_samples` atomic tx + rollups) — 1 sample/tx | 15,325 samples/s |
| SQLite — 100 samples/tx | 294,757 samples/s |
| SQLite — 1,000 samples/tx | **441,302 samples/s** (28.8× batching gain over row-tx) |
| Full HTTP `POST /api/samples` (batch 50, 10 clients, persisted + evaluated) | **59,017 samples/s** |

SQLite storage footprint: **28.2 bytes/sample** (5,640,192 B for 200k samples in WAL SQLite with `WITHOUT ROWID`).

### Latency

![Native C query_last latency](results/native_latency.svg)

`query_last` (200,000 lookups, prebuilt keys): mean **0.201 µs**, p50 **0.200 µs**, p95 **0.300 µs**, p99 **0.301 µs**.

![HTTP API latency](results/http_latency.svg)

HTTP persistent keep-alive connections (`bench_http.py`, server in a separate process):

| Concurrency | `/api/health` RPS | `/api/health` p99 (ms) | `/api/query` RPS | `/api/query` p99 (ms) | Errors |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3,005 | 0.56 | 2,925 | 0.42 | 0 |
| 10 | 4,937 | 3.83 | 4,279 | 4.69 | 0 |
| 50 | 4,563 | 14.44 | 4,086 | 14.24 | 0 |
| 100 | 4,449 | **27.94** | 3,892 | **28.43** | **0** |

SQLite range queries at 200k stored points (decimated to 240 points):
1-hour raw window mean **3.66 ms** (p95 **4.00 ms**); >24-hour rollup window mean **4.38 ms** (p95 **4.57 ms**).

## Lock striping before/after (measured on the same machine)

v0.7 used a single process-wide writer lock; v0.8 uses **64 lock-striped shards** (per-shard hash table, list
and RW lock, counting-sorted per-shard batch append on cached `series_t*` pointers):

| Writer threads (disjoint series) | v0.7 (1 global lock) | **v0.8 (64 shards)** | Change at thread count |
| ---: | ---: | ---: | --- |
| 1 | 17,910,000 (17.9M) | **13,645,653 (13.6M)** | single-thread overhead from shard grouping (~24% slower) |
| 2 | 10,720,000 (10.7M) | **19,120,981 (19.1M)** | 1.8× faster |
| 4 | 9,320,000 (9.3M) | **28,835,157 (28.8M)** | **3.1× faster** |
| 8 | 9,120,000 (9.1M) | **27,609,429 (27.6M)** | **3.0× faster** |

![Thread scaling](results/thread_scaling.svg)

Trade-off recorded honestly: **multi-shard batches take one lock per shard per batch**, adding per-batch
grouping cost compared with v0.7's single-lock batches (native multi-shard batch went 10.6M → 6.26M/s, still
6.3× the 1M/s target), while **parallel writers across threads now scale upward** instead of collapsing.

Cardinality scaling at 1k / 10k / 100k series:
- RSS: **115.1 MB** → **119.1 MB** → **160.4 MB** (lazy rings + hash nodes).
- `query_last` p99 (30k random lookups): **0.40 µs** → **1.30 µs** → **9.6 µs** (cache misses on random 100k-series keys).
- **Idle server RSS** (separate idle measurement): **38.1 MB**, well below 50 MB.

## Memory safety & sanitizer verification

C tests — unit/context-handle suite (`promenthus_create` / `promenthus_destroy` isolation and cleanup) and
`stress-tests` (4 writers, 4 readers, 2 process/host samplers for 2.5 s) — pass under **ASan + UBSan**:

- **5 consecutive ASan+UBSan stress runs** exited 0 cleanly; CTest 2/2 passed.
- **5 consecutive Release stress runs** also exited 0 cleanly.
- CI runs **blocking ASan+UBSan** and **blocking TSan** (`continue-on-error` removed) on `ubuntu-24.04`.
- Python `coverage.py` gate is **≥80%** in CI; measured **86%** locally.

### Race caught by the stress harness

Stress testing on the first striped build caught a count/index race: `series_count()` read an atomic
`series_total` incremented before `all_list` append under `all_lock`, allowing a concurrent caller to read
count > `all_list` length. Fixed by reading `all_count` under `all_lock` in `series_count()` — verified clean
across repeated sanitizer and release runs above.

## Security & fault-injection tests (v0.8)

- **Webhook SSRF** (`tests/test_security_webhooks.py`): `file://`/`ftp://`/gopher rejected; credentials in URL
  rejected; cloud metadata `169.254.169.254` and IPv4-mapped/link-local IPs blocked at delivery (no network hit);
  `PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS=1` blocks loopback/RFC1918; **HTTP 302 redirects not followed** (target
  server never contacted); **HMAC-SHA256 signature header** verified against receiver secret.
- **Fault injection** (`tests/test_reliability.py`): hard `kill()` mid-SQLite-write → `integrity_check == ok` +
  exact sample/rollup agreement; 5xx retry→success; 400 non-retry dead-letter; offline receiver retries;
  bounded pool concurrency ≤ workers under burst; 6,000 concurrent series; clock regression sorted queries.
- **Multi-instance `AppState`**: two servers with different tokens in one process each accept only their token
  (401 cross-token), independent stats dicts, `DELETE` cross-origin rejected, simulator disabled on non-loopback.

## Reproduce everything

1. Build (C core + C tests via ctest + UI): Windows `.\build.cmd` · Ubuntu 24.04 `bash scripts/build.sh`
2. Run the benchmark suite and regenerate `results/latest.json` + SVG charts:
   ```bash
   python benchmarks/run_all.py --stability-seconds 15     # python3 on Ubuntu
   ```
3. UI unit tests: `node --test ui/tests/format.test.mjs` (run after building UI so `ui/dist/format.js` exists).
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
