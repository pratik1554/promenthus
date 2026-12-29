# Promenthus — Performance & Reliability Engineering

A short engineering write-up on what makes Promenthus fast, where it is currently limited,
and what benchmarking and sanitizers revealed. All numbers come from reproducible runs —
see [`benchmarks/README.md`](../benchmarks/README.md) for exact commands and methodology.

## 1. Architecture and data structures

### Storage engine (`core/src/core.c`)

- **FNV-1a hash table with separate chaining**, rehashed at 2× load factor, capped at **100,000** series.
  Average lookup is O(1); measured `query_last` p99 stays near-microsecond from 1k to 100k series.
- **Sorted ring buffers with lazy growth** (16 → 32 → … → 4,096 points):
  - Increasing timestamps hit the O(1) tail path.
  - Late-arriving / out-of-order timestamps binary-search insertion position and shift within the ring,
    keeping the buffer chronologically ordered; equal timestamps overwrite in place.
  - Memory scales with actual points stored rather than preallocating worst-case for every series.
- **Concurrency**: process-wide slim reader-writer lock (SRWLOCK on Windows, `pthread_rwlock_t` on Linux).
  Queries hold shared locks and run concurrently; ingest holds an exclusive lock.
  `top_processes` and `host_stats` have their own separate locks so process enumeration never blocks
  series queries.

### Durability (`routing/promenthus/store.py` + `collector.py`)

- **SQLite in WAL mode** (`synchronous=NORMAL`, 5 s busy timeout) via Python's stdlib `sqlite3` — no ORM.
- **Atomic SQLite + native ingest**: `Store.write_samples` opens `BEGIN IMMEDIATE`, rebuilds 1-minute
  rollups for touched buckets from `MIN/MAX/SUM/COUNT` of committed `samples`, and runs the native C
  ingest inside the transaction (`before_commit`) — if native ingest rejects the batch, SQLite rolls back.
- **Late-update protection**: `_ARCHIVED` checks refuse to modify a minute whose raw samples already
  expired, preventing corrupted historical rollups.
- **Retention tiers**: 24 h raw samples, 30 days of 1-minute rollups with min/max preservation in queries.

## 2. Measured performance summary (i5-9300H, 8 cores, 16 GB RAM, Windows 11, clang 23.1.7, `-O3`)

- **Native C**: **10.62M samples/s** batch ingest (**5.06M/s** single calls); `query_last` p99 **0.101 µs**.
- **100k active series**: `query_last` p99 **1.30 µs**, process RSS **158.4 MB**.
- **SQLite (persisted + rollups)**: **377k samples/s** at 1,000-sample batches (13.7k/s at 1-sample transactions —
  **27× batching benefit**). Raw footprint **28.2 bytes/sample**.
- **HTTP API**: at 100 concurrent persistent clients, **0 errors**, `/api/health` p99 **32.5 ms** and
  `/api/query` p99 **40.1 ms**.
- **Idle server**: **34.5 MB RSS** and **0.0% average CPU** over a 15 s observation window (24 h soak script provided).

## 3. Three things benchmarking proved

1. **Measure concurrency under realistic connection lifetimes** — persistent keep-alive connections at
   concurrency 100 failed **1,637 times** under the original 64-thread cap because keep-alive holds worker
   slots. Raising the bounded semaphore to 256 (not unbounded) removed all 503s while retaining DoS limits.
2. **One big lock shows its ceiling immediately** — throughput *fell* from 17.9M/s (1 writer) to 9.1M/s
   (8 writers) because every writer queues on one exclusive lock. Lock striping by hash bucket is the next
   targeted change; benchmark harness (`promenthus-bench`) is ready to measure before/after.
3. **Batching pays where marshalling is cheap** — SQLite benefits ~27× from batching; the ctypes batch
   path gains much less because Python constructs `ctypes` structs per element before crossing into C.

## 4. Reliability evidence

- **Sanitizers**: ASan + UBSan runs pass on both Windows (LLVM 23.1.7 runtimes, verified `__asan_`/`__ubsan_`
  symbols in the DLL) and `ubuntu-24.04` CI on unit and 10-thread stress suites. TSan job runs in CI as well.
- **Fault injection**: hard `kill()` during live SQLite writes leaves `integrity_check = ok` and exact
  sample/rollup agreement; webhooks survive 5xx/connection failures with backoff+jitter inside a bounded
  worker pool and land in a persisted dead-letter record on permanent failure.

## 5. Reproduce & extend

See `benchmarks/README.md` for copy-paste build, benchmark, sanitizer and 24-hour stability commands.
Raw machine output and SVG charts live in `benchmarks/results/` (and `docs/benchmarks/` for GitHub Pages).
