# Promenthus — Performance & Reliability Engineering

An engineering write-up on what makes Promenthus fast, what benchmarking and stress testing revealed, and
the concrete optimizations that followed. All numbers come from reproducible runs — see
[`benchmarks/README.md`](../benchmarks/README.md) for exact commands and methodology.

## 1. Architecture and data structures

### Lock-striped C core (`core/src/core.c`)

- **64 lock-striped shards**, each with its own FNV-1a hash table (chained, rehashed at 2× load factor),
  series list vector, and slim reader/writer lock (`SRWLOCK` on Windows, `pthread_rwlock_t` on Linux),
  selected by `hash(name) % 64`. Global series cap (100,000) enforced via atomic reservation counter with
  rollback; POSIX rwlocks destroyed via `pthread_rwlock_destroy` on `promenthus_destroy`.
- **Lock-hierarchy discipline**: lock order is always `shard lock → all_lock` (creation-order index lock).
  `all_lock` is never acquired on sample ingestion. `series_count()` reads `all_count` under `all_lock` so
  count and index lookups always agree (fixes the race our stress harness caught).
- **Pre-lock counting-sorted batch ingest** (`promenthus_ctx_ingest_batch`):
  - Validates all names first (zero side effects on invalid input).
  - Computes counting sort `shard_counts` / `offsets` / `grouped[]` **before acquiring any lock**.
  - Pass 1 locks each shard only to scan `grouped[offsets[si]..offsets[si]+shard_counts[si]]` (instead of
    scanning all 50,000 samples under each lock), caching `series_t*` pointers and rolling back created series
    on failure (atomic batch).
  - Pass 2 takes one exclusive lock per shard and appends to cached `series_t*` pointers (no second `find`).
- **Sorted ring buffers with lazy growth** (16 → … → 4,096 points): O(1) tail append for increasing timestamps,
  binary-search dedupe/sorted insertion for late arrivals, equal timestamps overwrite in place.
- **Isolated instances**: `promenthus_create()` / `promenthus_destroy()` and `promenthus_ctx_*` give each
  Python HTTP server its own private C core (`load_isolated_core()`), closed cleanly on `server_close()`.
- **Separate sampler locks**: `top_processes` and `host_stats` never hold series shard locks. Process CPU deltas
  use double-buffered active-PID tables. Network rates sum non-loopback interfaces (`GetIfTable2` / `/proc/net/dev`)
  via monotonic byte deltas.

### Durability & alert delivery (`store.py`, `collector.py`, `webhooks.py`)

- **Atomic SQLite + native ingest** in WAL mode (`before_commit` native ingest inside `BEGIN IMMEDIATE`);
  archived (pruned-raw) minutes reject late modifications (409) rather than corrupting rollups.
- **Spike-preserving range queries**: min–max band alongside weighted average.
- **Bounded webhook delivery**: `ThreadPoolExecutor` with backoff+jitter on 5xx/429/network failures and persisted
  dead-letter records; SSRF scheme/credential/IP/DNS checks, redirect blocking, optional HMAC-SHA256 signatures,
  and residual DNS TOCTOU explicitly documented in `SECURITY.md`.
- **Modular HTTP layer**: `api.py` (CLI/factory), `server.py` (`AppState`, `Server`, `Handler`) and `simulator.py`.

## 2. Measured results (i5-9300H, 8 cores, 15.9 GB RAM, Windows 11, clang 23.1.7 `-O3`)

- **Parallel writers (1/2/4/8 threads)**: **20.51M / 26.74M / 35.80M / 32.80M samples/s** — versus v0.7's single
  global lock (**17.91M / 10.72M / 9.32M / 9.12M**), a **~3.8× peak throughput gain** at 4 writers.
- **Batch ingest**: **7.95M samples/s** (up from 6.26M/s in v0.8 simply by moving counting sort outside the lock);
  single-sample ingest **4.88M/s**.
- **`query_last` p99**: **0.40 µs** (mean 0.215 µs) at warm working set; **9.1 µs** p99 on random keys across 100k live series.
- **SQLite**: **407k samples/s** at 1,000-sample transactions vs 15.35k/s per-row transactions (**26.5×**); raw size
  **28.2 bytes/sample**; range queries mean **3.83 ms** (1 h raw) and **4.46 ms** (>24 h rollups) at 200k rows.
- **HTTP API**: 100 concurrent persistent clients → **0 errors**, `/api/health` p99 **30.47 ms** (4,398 RPS),
  `/api/query` p99 **30.34 ms** (3,814 RPS).
- **Idle server**: **38.0 MB RSS** and **0.21% average CPU** over a 15 s idle window (0.00 MB growth).

## 3. What measurement & testing proved

1. **Lock hold time matters more than lock count** — v0.8 already had 64 shard locks, but Pass 1 still scanned the
   entire input batch inside each lock (`count * 64` iterations under lock). Grouping before locking cut lock-hold
   scans up to 64× and immediately lifted batch throughput +27% and parallel 4-writer throughput +24%.
2. **Persistent keep-alive concurrency needs a matching thread pool cap** — 64 threads caused 1,637 HTTP 503s;
   bounded 256 threads serves 100 keep-alive clients with 0 errors and p99 < 31 ms.
3. **Stress harness caught a real race normal runs missed** — atomic `series_total` incremented before `all_list`
   append allowed `series_count > all_list` length briefly; reading `all_count` under `all_lock` fixed it cleanly.

## 4. Reliability & testing evidence

- **ASan + UBSan**: pass locally on Windows (unit + ctx create/destroy + stress CTest 2/2) and Ubuntu CI. **TSan**
  is a **blocking** CI job (`continue-on-error` removed, `vm.mmap_rnd_bits=28`).
- **Coverage**: Python gate **≥80%** (measured **86%** locally across **113 Python tests**; `api.py` alone is 92%).
- **UI tests**: **18 Node tests** (`node --test ui/tests`, zero npm deps) across `format.ts`, `api.ts`, `sparkline.ts`.
- **Fault injection**: hard kill mid-SQLite writes, webhook retry/DLQ/pool ceilings, SSRF scheme/IP/redirect blocking,
  Origin policy / reverse-proxy / `/healthz` matrix, and per-server `IsolatedCore` namespace isolation.

## 5. Reproduce & extend

See `benchmarks/README.md` for build, benchmark, sanitizer and soak commands, and `docs/DEPLOYMENT.md` for
Docker, systemd and Windows service deployment.
