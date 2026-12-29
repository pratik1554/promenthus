# Changelog

All notable changes to Promenthus are documented here. The format is loosely based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses semantic versioning.

## [0.7.0] — 2026-12-29

### Added

- **Reproducible benchmark suite (`benchmarks/`)**: native C benchmark (`benchmarks/bench_core.c` emitting
  JSON), plus stdlib benchmarks for ctypes bindings, SQLite persistence, HTTP API at 1/10/50/100 clients
  (keep-alive, latency percentiles, RPS) and an idle CPU/RSS stability script. `benchmarks/run_all.py`
  records hardware specs, writes `benchmarks/results/latest.json` and generates SVG charts into
  `benchmarks/results/` and `docs/benchmarks/`.
- **CMake sanitizer option** `PROMENTHUS_SANITIZE` (`address,undefined` or `thread`).
- **C concurrency stress test** (`core/tests/test_stress.c`) wired into CTest.
- **Fault-injection & reliability tests** (`tests/test_reliability.py`): hard process kill mid-SQLite-write
  (`integrity_check` + exact sample/rollup consistency), webhook 5xx/4xx/offline retry & dead-letter tests,
  bounded pool ceiling under burst, concurrent mass series creation, clock regression, rollup spike
  min/max preservation.
- CI jobs: `sanitizers-asan-ubsan`, `thread-sanitizer`, `coverage` (`coverage.py` dev-only, `--fail-under=65`,
  HTML report artifact), and native benchmark smoke on Ubuntu uploading JSON results.
- `docs/PERFORMANCE.md` write-up and `benchmarks/README.md`.

### Changed / Fixed

- **HTTP thread cap raised 64 → 256**: benchmarks caught 1,637 keep-alive errors at 100 clients; after fix:
  **0 errors** and p99 **32.5 ms** health / **40.1 ms** query at 100 clients.
- **Rollup extrema (`min`/`max`) returned by `range_query`** (weighted averages preserved; decimation takes
  min of mins / max of maxes) and rendered as a **min–max band** in the chart modal.
- **Bounded webhook `ThreadPoolExecutor`** (no more thread per delivery) with exponential backoff + jitter
  and persisted `dead_letter` entries on failed delivery.
- Version bumped to 0.7.0 (93 Python tests + C unit and stress suites).

## [0.6.0] — 2026-12-29

### Added

- **SQLite persistence** (`routing/promenthus/store.py`, stdlib `sqlite3`, WAL mode) for time-series
  samples, silences, alert events (last 500 stored / 50 loaded), webhook deliveries (last 200 stored /
  20 loaded), and cumulative `samples_ingested` / `alerts_routed` counters.
- **Tiered retention**: 24 hours of raw samples plus 30 days of 1-minute rollups (min/max/avg via exact
  sum and count merging), with hourly pruning from the collector.
- Startup restore: persisted series are loaded back into the C ring before the collector starts.
- **`GET /api/query?name=...&hours=...&max_points=...`** (or `since=<ts>`): long-horizon persisted
  range queries up to 30 days (raw samples ≤ 24 h, 1-minute rollups beyond) with bucket-mean decimation.
- **Chart modal time-range selector**: Last 5 min / 30 min (default) / 1 hour / 4 hours / 24 hours / 7 days,
  querying persisted history so charts work right after a restart; compare overlay uses the same window.
- `--db-path` CLI flag / `PROMENTHUS_DB_PATH` env var for the database file (default
  `routing/data/promenthus.db`, git-ignored).

### Changed

- In-memory C ring buffer capacity increased **256 → 4,096 points** (~2.3 h at a 2 s tick), still lazy
  16 → 4,096 growth (`PROMENTHUS_POINTS_PER_SERIES`).
- Version bumped to 0.6.0; 12 new persistence/retention tests added (85 Python tests total).

## [0.5.1] — 2026-12-29

### Added

- Native **Linux (Ubuntu 24.04) samplers** in `core/src/collector_linux.c`: CPU (`/proc/stat`),
  memory (`/proc/meminfo`), disk I/O (`/proc/diskstats` over `/sys/block` whole disks), root disk
  space (`statvfs`), and top processes (`/proc/<pid>`). Library builds as `libpromenthus-core.so`.
- Linux build scripts `scripts/build.sh` and `scripts/dev.sh`; CI matrix job `build-test-ubuntu`
  (`ubuntu-24.04`) alongside `build-test-windows` (`windows-latest`).
- C test harness `core/tests/test_core.c` wired into CMake/CTest and both build scripts.
- Dashboard **token settings modal** (topbar key icon) storing the token in `sessionStorage`
  and sending `X-Promenthus-Token` on every request.
- Rule evaluation on **ingest** and across **all rule series** (not only collector series), plus
  stale-series auto-resolution (5× collector interval without fresh samples).
- `rules.json` and `receivers.json` mtime file watching for hand-edited config hot reload.
- HTTP `ETag` / `304` caching and `HEAD` support for static files; `PROMENTHUS_CORE_PATH` override.

### Changed

- `/api/health` reports collector liveness, last tick age and last error (`ok` / `degraded`).
- Ring queries return timestamp-sorted, timestamp-deduplicated points; duplicate `ts` overwrites.
- Rule metadata-only edits preserve state (covered by regression tests).
- Falling-trend forecasts support lower-bound (`<` / `<=`) thresholds.

### Fixed

- Silent rule failures on custom series or with `--no-collector`.
- Data race in `promenthus_top_processes` (now locked) and wrong `sort=memory` results (sorted
  across all processes in C before slicing).
- Fake 0 CPU / PDH warm-up samples poisoning ring history.
- Bare `except: pass` in collector loop (replaced with logging + `last_error`).
- `alerts_routed` counting unmatched `/api/alerts` payloads (and missing host alerts without webhooks).
- HTTP/1.1 keep-alive desync on `DELETE` requests with bodies.
- PowerShell `Restricted` execution policy blocking `.ps1` scripts → root `build.cmd` / `dev.cmd`.
- Prometheus name sanitization collisions (`a.b` vs `a_b`), stale rule silences after rule deletion,
  overlapping UI refresh ticks, `rules.json` duplicate names accepted on load.

## [0.5.0] — 2026-12-29

- Predictive limit forecasting (`eta_seconds` on gauges + Forecast banners).
- Top-processes table with CPU / memory toggle (Win32 Toolhelp32 + PSAPI).
- Prometheus `/metrics` text exposition endpoint.
- Chart explorer modal with threshold overlays and normalized compare.
- Anomaly detection (3σ z-score) and `p95` threshold suggestions.
- Rules CRUD API + UI editor, runbooks, silences, and webhook delivery with delivery log.
- Bounded load simulator (`POST /api/simulate`) for demos.
- Security hardening: Origin/Content-Type checks, strict sample validation, HTTP/1.1 desync guards,
  socket timeouts, 64-thread cap, CSP/security headers, 100k series cap and lazy rings.

## [0.4.0] — 2026-12-29

- Live host telemetry (Win32 CPU/memory/PDH disk I/O/disk space) via native collector.
- Threshold rule engine with `ok → pending → firing → resolved` states (`rules.json`).
- Host dashboard page with gauges and threshold markers; Resource limits table on Alerts page.
- Firing notifications (sidebar badge + toasts).

## [0.3.0] — 2026-12-29

- Scalable core: FNV-1a hash-table series index, dynamic per-series ring buffers, RW locks, batch-ingest ABI.
- HTTP/1.1 keep-alive, paginated `/api/series` and `/api/stats`.
- Enterprise UI redesign: dark design system, sidebar shell, Overview / Metrics / Alerts views.

## [0.2.0] — 2026-12-29

- Ring-buffer history and timestamps in C, ingest/query/series API endpoints, receiver config.

## [0.1.0] — 2026-12-29

- Initial three-layer skeleton (C core DLL, Python ctypes routing + HTTP API, TypeScript dashboard).

[0.7.0]: https://github.com/pratik1554/promenthus
[0.6.0]: https://github.com/pratik1554/promenthus
[0.5.1]: https://github.com/pratik1554/promenthus
[0.5.0]: https://github.com/pratik1554/promenthus
