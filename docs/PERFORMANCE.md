# Promenthus — Performance & Reliability Engineering

An engineering write-up on what makes Promenthus fast, what benchmarking and stress testing revealed, and
the concrete optimizations that followed. All numbers come from reproducible runs — see
[`benchmarks/README.md`](../benchmarks/README.md) for exact commands and methodology.

## 1. Architecture and data structures

### Lock-striped C core (`core/src/core.c`)

- **64 lock-striped shards**, each with its own FNV-1a hash table (chained, rehashed at 2× load factor),
  series list vector, and slim reader/writer lock (`SRWLOCK` on Windows, `pthread_rwlock_t` on Linux),
  selected by `hash(name) % 64`. Global series cap (100,000) enforced via atomic reservation counter with
  rollback.
- **Lock-hierarchy discipline**: lock order is always `shard lock → all_lock` (creation-order index lock).
  `all_lock` is never acquired on sample ingestion, so `series_name` never contends with writers; `series_count`
  reads `all_count` under `all_lock` for exact consistency with `all_list` indexing.
- **Batch ingest (`promenthus_ctx_ingest_batch`)**: validates all names first (zero side effects on invalid
  input), then pass 1 creates/reserves series shard-by-shard in ascending order (no nested locks) caching
  `series_t*` pointers, rolls back created series on cap/allocation failure (atomic batch), and pass 2 uses
  counting sort to group indices by shard and takes **one exclusive lock per shard per batch**.
- **Sorted ring buffers with lazy growth** (16 → … → 4,096 points): O(1) tail append for increasing timestamps,
  binary-search dedupe/sorted insertion for late arrivals, equal timestamps overwrite in place.
- **Isolated instances**: `promenthus_create()` / `promenthus_destroy()` and `promenthus_ctx_*` functions give
  callers independent C cores with clean teardown; the default global functions delegate to a shared default
  context, keeping backward compatibility.
- **Separate sampler locks**: `top_processes` and `host_stats` never hold series shard locks. Process CPU deltas
  use double-buffered prev/next PID tables pruned to active PIDs each tick.

### Durability & alert delivery (`store.py`, `collector.py`, `webhooks.py`)

- **Atomic SQLite + native ingest** in WAL mode: `Store.write_samples` runs `BEGIN IMMEDIATE`, rebuilds touched
  1-minute rollups from `MIN/MAX/SUM/COUNT` of committed `samples`, and calls `core.ingest_batch` via
  `before_commit` — native rejection rolls back the SQLite transaction. Archived (pruned-raw) minutes reject
  late modifications rather than corrupting historical averages.
- **Spike-preserving range queries**: `range_query` returns `min` and `max` alongside weighted average (`value`),
  and chart rendering draws a min–max band so brief 100% CPU spikes are never averaged away.
- **Bounded webhook delivery**: `ThreadPoolExecutor` (default 4 workers, clean shutdown) replaces per-webhook
  thread creation, with exponential backoff + jitter on 5xx/429/network errors and persisted `dead_letter` entries.
- **SSRF defenses**: http/https only, no embedded credentials, link-local/metadata IP blocking (always) and
  strict RFC1918/loopback mode (`PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS`), redirect blocking opener, and optional
  HMAC-SHA256 signatures via receiver `webhook_secret`.

## 2. Measured results (i5-9300H, 8 cores, 15.9 GB RAM, Windows 11, clang 23.1.7 `-O3`)

- **Parallel writers (1/2/4/8 threads)**: **13.65M / 19.12M / 28.84M / 27.61M samples/s** — versus v0.7's
  single global lock (**17.91M / 10.72M / 9.32M / 9.12M**). Multi-writer throughput improved **~3× at 4–8 threads**.
- **Trade-off documented**: multi-shard batch ingest across 10k-sample mixed batches is 6.26M/s (vs 10.62M/s
  under a single lock) due to per-shard grouping/lock passes — still 6.3× the 1M/s target; single-sample ingest
  is 5.00M/s.
- **`query_last` p99**: **0.301 µs** at warm working set; **9.6 µs** p99 on random keys across 100k live series.
- **SQLite**: **441k samples/s** at 1,000-sample transactions vs 15.3k/s per-row transactions (**28.8×**); raw
  size **28.2 bytes/sample**; range queries mean **3.66 ms** (1 h raw) and **4.38 ms** (>24 h rollups) at 200k rows.
- **HTTP API**: 100 concurrent persistent clients → **0 errors**, `/api/health` p99 **27.94 ms** (4,449 RPS),
  `/api/query` p99 **28.43 ms**.
- **Idle server**: **38.1 MB RSS** and **0.21% average CPU** over a 15 s idle window (0.00 MB growth).

## 3. What measurement & testing proved

1. **Benchmark-driven thread-cap fix (v0.7)**: persistent keep-alive connections at concurrency 100 produced
   **1,637 errors** under a 64-thread cap; raising the bounded semaphore to 256 removed all 503s.
2. **Lock striping solved writer collapse (v0.8)** — replacing the single global write lock with 64 shards
   turned declining throughput into monotonic 1→4 thread scaling.
3. **Stress harness caught a race that normal runs missed** — `series_count()` (atomic counter incremented
   early) could exceed `all_list` length during concurrent series creation, failing `series_name` checks under
   ASan. Reading `all_count` under `all_lock` fixed it (verified 5/5 clean ASan+UBSan runs and 5/5 Release runs).

## 4. Reliability & testing evidence

- **ASan + UBSan**: pass locally on Windows (unit + ctx create/destroy + stress) and in Ubuntu CI. **TSan** runs
  as a **blocking** CI job (`continue-on-error` removed, `vm.mmap_rnd_bits=28` set for hosted runners).
- **Coverage**: Python gate **≥80%** (measured **86%** locally across **105 Python tests**).
- **UI tests**: `node --test ui/tests/format.test.mjs` (Node built-in test runner, zero npm dependencies).
- **Fault injection**: hard process kill mid-SQLite writes → `integrity_check = ok` and exact sample/rollup
  agreement; webhook retry/DLQ/pool-ceiling scenarios; SSRF scheme/IP/redirect blocking and HMAC verification.

## 5. Reproduce & extend

See `benchmarks/README.md` for build, benchmark, sanitizer and soak commands, and `docs/DEPLOYMENT.md` for
Docker, systemd and Windows service deployment.
