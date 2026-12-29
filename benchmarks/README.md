# Promenthus Benchmarks

Reproducible, measured benchmarks for the C storage engine, the Python `ctypes` boundary,
SQLite persistence, and the HTTP API — plus sanitizer verification and stability tooling.

**No target number below is reported as a measured result.** The table compares the review's
suggested *targets* with values **actually measured on the machine below**; anything not run
in full is explicitly marked as not claimed.

## Hardware & build (this run)

| Item | Value |
| --- | --- |
| CPU | Intel(R) Core(TM) i5-9300H @ 2.40GHz (8 logical cores) |
| RAM | 15.9 GB |
| OS | Windows 11 (10.0.26300), AMD64 |
| Compiler | `clang version 23.1.7`, Release `-O3` (`CMAKE_BUILD_TYPE=Release`, C99) |
| Python | 3.15.2 |
| Run (UTC) | `2026-12-29T17:46:45Z` (`hardware.timestamp_utc` in `results/latest.json`) |

Full raw numbers: [`results/latest.json`](results/latest.json). Sanitizer log:
[`results/asan_ubsan_report.txt`](results/asan_ubsan_report.txt).

## Results vs. targets

| Benchmark | Suggested target | **Measured** | Outcome |
| --- | ---: | ---: | --- |
| Native C — single-sample ingest | ≥ 1M samples/s | **5,059,278 ops/s** (5.06M) | 5.06× target |
| Native C — batch ingest (10k/batch) | ≥ 1M samples/s | **10,624,804 samples/s** (10.6M) | 10.6× target |
| Native C — `query_last` p99 latency | < 100 µs | **0.101 µs** (mean 0.073 µs) | ~990× faster than target |
| Native C — 100-pt `query_range` mean | — | **0.298 µs** | — |
| HTTP `/api/health` p99 @ 100 clients | < 50 ms | **32.51 ms** (0 errors) | Pass |
| HTTP `/api/query` p99 @ 100 clients | < 50 ms | **40.09 ms** (0 errors) | Pass |
| Concurrent clients (loopback) | ≥ 100 | **100 tested at 0 errors** (3,755 req/s health, 3,279 req/s query) | Pass |
| Active time series | 100,000 | **100,000 active** (`query_last` p99 **1.30 µs**; RSS **158.4 MB**) | Pass |
| Idle CPU usage (avg) | < 1% | **0.00%** over 15 s idle window | Pass (short window) |
| Idle memory usage (RSS) | < 50 MB | **34.5 MB** RSS, **0.00 MB** growth over 15 s | Pass (short window) |
| 24-hour stability run | 24 h | **Not claimed** — script supports `--duration 86400` | Tooling provided |

### Cross-layer throughput

![Ingest throughput across layers](results/throughput_log.svg)

| Layer / mode | Measured throughput |
| --- | ---: |
| Native C — `ingest_sample` single calls | 5.06M samples/s |
| Native C — `ingest_batch` (10,000 samples/call, monotonic ts) | 10.62M samples/s |
| Python ctypes — `ingest_sample` single calls | 723,051 samples/s (~7× FFI overhead vs native) |
| Python ctypes — `ingest_batch` (2,000/call) | 784,597 samples/s |
| SQLite (`write_samples` atomic tx + rollups) — 1 sample/tx | 13,710 samples/s |
| SQLite — 100 samples/tx | 258,397 samples/s |
| SQLite — 1,000 samples/tx | **377,225 samples/s** (27.5× batching gain) |
| Full HTTP `POST /api/samples` (batch 50, 10 clients, persisted + evaluated) | **50,733 samples/s** |

SQLite storage footprint: **28.2 bytes/sample** (5,640,192 B for 200k samples in WAL SQLite with
indices and `WITHOUT ROWID` tables).

### Latency

![Native C query_last latency](results/native_latency.svg)

`query_last` (200,000 lookups, prebuilt key strings):
mean **0.073 µs**, p50 **0.100 µs**, p95 **0.101 µs**, p99 **0.101 µs**. Windows `QueryPerformanceCounter`
resolution (~0.1 µs granularity here) quantizes sub-100-ns measurements — treat sub-µs values as `< 0.2 µs`.

![HTTP API latency](results/http_latency.svg)

HTTP persistent keep-alive connections (`bench_http.py`, server in a separate process):

| Concurrency | `/api/health` RPS | `/api/health` p99 (ms) | `/api/query` RPS | `/api/query` p99 (ms) | Errors |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3,167 | 0.93 | 2,804 | 0.90 | 0 |
| 10 | 4,132 | 4.80 | 3,667 | 5.83 | 0 |
| 50 | 3,854 | 17.66 | 3,366 | 18.89 | 0 |
| 100 | 3,755 | **32.51** | 3,279 | **40.09** | **0** |

SQLite range queries at 200k stored points (decimated to 240 points):
1-hour raw window mean **4.48 ms** (p95 **6.96 ms**); 50-hour rollup window mean **5.05 ms** (p95 **7.15 ms**).

## What the benchmarks revealed (engineering findings)

1. **Benchmark-driven concurrency fix (64 → 256 thread cap)** — on the first run, 100 persistent
   HTTP/1.1 clients caused **1,637 / 1,715 errors** on `/api/health` and `/api/query` and throughput
   *dropped* (2,736 req/s). Root cause: `MAX_THREADS = 64` was returning `503` to 36 of 100 keep-alive
   connections. Raising the bounded cap to **256** (keeping the 15 s socket timeout and non-blocking
   semaphore acquire for Slowloris protection) eliminated all errors and brought p99 under 50 ms.
2. **Parallel writers do not scale with a single global write lock** — 1 / 2 / 4 / 8 writer threads on
   disjoint series measured **17.91M / 10.72M / 9.32M / 9.12M samples/s**. Parallel writers contend on
   the process-wide exclusive ingest lock and lock-convoy overhead makes throughput *drop*. Reads use
   shared locks and parallelize; **lock sharding (per-bucket stripes) is the clear next optimization**.
3. **FFI marshalling dominates Python batch calls** — native batch ingest hits 10.6M/s while the Python
   `ingest_batch` binding reaches ~0.78M/s because Python builds the `ctypes` struct array element-by-element
   on each call. Prebuilt/reused buffers or `struct.pack` serialization would close most of that gap.

![Thread scaling](results/thread_scaling.svg)

![Cardinality](results/cardinality.svg)

Cardinality scaling (`query_last` p99): **0.20 µs** (~5k warm series), **0.50 µs** (~10k), **1.30 µs** (100,000
active series) — hash lookups stay near-constant. RSS at 100k active series was **158.4 MB** (~1.2 KB per
partially-populated lazy ring + hash nodes), whereas the **idle server RSS is 34.5 MB** (idle memory target is
measured on an idle server, not a 100k-series benchmark process).

## Memory safety & sanitizer verification

C tests (`core-tests` unit suite and `stress-tests` — 4 writers, 4 readers, and 2 process/host
samplers running concurrently for 2.5 s, including small-buffer truncation checks) were built with
**AddressSanitizer + UndefinedBehaviorSanitizer** and passed **2/2 with zero sanitizer reports**:

```
cmake -S . -B build-asan -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DCMAKE_C_COMPILER=clang -DPROMENTHUS_SANITIZE=address,undefined
cmake --build build-asan
# On Windows, copy clang_rt.asan_dynamic-x86_64.dll next to the test executables:
cp "$(llvm-config --libdir)/clang/23/lib/windows/clang_rt.asan_dynamic-x86_64.dll" build-asan/  # adjust version path
ctest --test-dir build-asan --output-on-failure
```

On Linux CI (`sanitizers-asan-ubsan` job in `.github/workflows/ci.yml`) this runs on `ubuntu-24.04`
with no manual DLL step; a separate `thread-sanitizer` job runs TSan on the concurrency tests. Python
coverage runs in CI (`coverage` dev-only package, gate `--fail-under=65`, HTML report artifact).

## Fault-injection scenarios (Python suite, `tests/test_reliability.py`)

Verified by automated tests:
- **Hard process kill mid-ingestion** (`proc.kill()` on a live SQLite writer) → reopen DB →
  `PRAGMA integrity_check == "ok"`, and every rollup row matches `MIN/MAX/SUM/COUNT` of committed raw samples.
- **Webhook receiver returns 500 twice then 200** → retried with exponential backoff + jitter, succeeds on
  attempt 3, `dead_letter=False`.
- **Non-retryable 400** → no retries (`attempts=1`), marked `dead_letter=True`.
- **Unreachable receiver (closed port)** → retries 3 times, recorded in dead-letter log with error string.
- **40 simultaneous slow deliveries** → bounded `ThreadPoolExecutor` never exceeds `webhook_workers` (≤ 4
  concurrent in-flight HTTP requests observed at server).
- **6,000 series created concurrently** from 4 threads → exact `series_count` delta and correct values.
- **Clock regression** (backdated samples arriving after newer ones) → range queries remain sorted.

## Reproduce everything

1. Build (produces `build/promenthus-bench` and runs C tests):
   - Windows: `.\build.cmd`
   - Ubuntu 24.04: `bash scripts/build.sh`
2. Run the full suite (native C, ctypes, SQLite, HTTP 1/10/50/100 clients, 15 s idle soak) and regenerate
   JSON + SVG charts:
   ```bash
   python benchmarks/run_all.py --stability-seconds 15
   ```
   (Use `python3` on Ubuntu.) Outputs:
   - `benchmarks/results/latest.json` and `benchmarks/results/*.svg`
   - `docs/benchmarks/*.svg` (copied for the static docs site)
3. Run a full 24-hour stability soak (on a quiet machine):
   ```bash
   python3 benchmarks/bench_stability.py --duration 86400
   ```
   Reports average process CPU % and RSS start/end/peak/growth over the full window.

## Methodology & caveats

- **Native microbenchmarks** run inside C in a single process with preallocated arrays, warmed caches and
  monotonically increasing timestamps (O(1) tail append in the sorted ring). Cardinality stages measure
  ingestion of newly created series after pre-formatting key buffers outside the timed region.
- **Binding benchmarks** include Python loop and `ctypes` array construction overhead per call/batch.
- **SQLite benchmarks** use file-backed SQLite in WAL mode (`synchronous=NORMAL`) in a fresh temp directory;
  `write_samples` also merges 1-minute rollups inside the same atomic transaction (and native ingest via
  the `before_commit` hook when driven through the API). `PRAGMA wal_checkpoint(TRUNCATE)` runs before file
  size measurement.
- **HTTP benchmarks** run the API server in a separate process (`python -m promenthus.api`) and the load
  generator in another process using persistent `http.client.HTTPConnection` keep-alive sockets on loopback.
  Latency is measured client-side (socket + server). `POST /api/samples` throughput includes rule evaluation
  and synchronous SQLite writes.
- **Idle CPU/RSS** is measured on a server subprocess with the 2 s host collector running and **no HTTP
  traffic**; RSS/CPU read from OS process counters (`GetProcessTimes`/`GetProcessMemoryInfo` or `/proc/<pid>`).
  A 15 s window is reported honestly — not extrapolated to 24 hours.
