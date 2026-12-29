# Promenthus

[![CI](https://github.com/pratik1554/promenthus/actions/workflows/ci.yml/badge.svg)](https://github.com/pratik1554/promenthus/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-0.7.0-blue)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Ubuntu%2024.04-lightgrey)
![Tests](https://img.shields.io/badge/tests-93%20Python%20%2B%20C%20%2B%20ASan-brightgreen)

**A real-time host monitoring platform in three layers** — a native C metrics engine,
a Python routing/alerting layer (stdlib only), and a TypeScript dashboard (tsc only).
It samples your machine every 2 seconds — CPU, memory, disk I/O, disk space, top
processes — stores it as time series, forecasts when limits will be reached, and fires
alerts that route to receivers and webhooks.

[Documentation](docs/index.html) · [Quick Start](#quick-start) · [API Reference](#api-reference) · [Screenshots](#screenshots) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

![Host dashboard — live CPU, memory and disk gauges with threshold markers, disk I/O sparklines, top processes and load simulator](docs/screenshots/host.png)

## Table of Contents

- [Overview](#overview)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Features](#features)
- [Quick Start](#quick-start)
- [Configuration & Alerting](#configuration--alerting)
- [Persistence & Retention](#persistence--retention)
- [API Reference](#api-reference)
- [Security](#security)
- [Scaling & Limits](#scaling--limits)
- [Testing & CI](#testing--ci)
- [Troubleshooting](#troubleshooting)
- [Project Layout](#project-layout)
- [Key Statistics](#key-statistics)
- [Documentation](#documentation)
- [Benchmarks & Reliability](#benchmarks--reliability)
- [Roadmap](#roadmap)
- [References, Credits & License](#references-credits--license)

## Overview

```
[TypeScript UI] --HTTP/1.1 JSON--> [Python routing/API] --ctypes/C ABI--> [C core library]
  (browser)                         (stdlib HTTP server)                  (hash table + rings)
```

- **`core/`** — C99 metrics engine (`promenthus-core.dll` / `libpromenthus-core.so`): hash-table
  series index (100k series cap, lazy ring buffers 16 → 4,096 points ≈ 2.3 h at 2 s ticks),
  reader/writer locks, batch-ingest ABI, native host + process samplers (Win32 on Windows,
  `/proc` + `statvfs` on Linux).
- **`routing/`** — Python stdlib-only package: ctypes binding, label-matcher alert routing,
  threshold rule engine with forecasting and anomalies, background collector, and a hardened
  threaded HTTP/1.1 JSON API that also serves the UI.
- **`ui/`** — TypeScript dashboard compiled with `tsc` (no framework, no bundler): dark
  enterprise theme with Host, Overview, Metrics, and Alerts views plus a chart explorer modal.

Design principles: **zero runtime dependencies** beyond the OS, Python stdlib, and the C
runtime; hot-path storage and sampling in C; one FFI call per HTTP request or collector tick
(batch ingest); everything bounded and validated.

## Screenshots

| Host | Overview |
| :---: | :---: |
| ![Host view](docs/screenshots/host.png) | ![Overview view](docs/screenshots/overview.png) |
| Live gauges with threshold markers, disk I/O sparklines, top processes, simulate load | KPI counters, system status, recent series |

| Metrics | Alerts |
| :---: | :---: |
| ![Metrics view](docs/screenshots/metrics.png) | ![Alerts view](docs/screenshots/alerts.png) |
| Searchable series table with sparklines and ingest; click a sparkline for the chart explorer | Resource limits, rules CRUD with runbooks and mute, alert events, webhook deliveries |

![Chart explorer modal](docs/screenshots/chart.png)
*Chart explorer — click any sparkline: threshold overlays, point count, compare-series selector.*

## Architecture

![Promenthus system architecture: TypeScript UI, Python routing/API, C core library and platform samplers](docs/diagrams/architecture.svg)

| Layer | Boundary | Responsibility |
| --- | --- | --- |
| TypeScript UI (`ui/`) | HTTP/1.1 JSON, polling every 2 s (configurable) | Host / Overview / Metrics / Alerts views, chart modal, token settings |
| Python routing & API (`routing/`) | ctypes FFI, batched calls | HTTP API, collector thread, rule engine, router, webhooks, forecasting |
| C core (`core/`) | Win32 APIs / Linux `/proc` | Series storage (FNV-1a hash table, ring buffers), host + process sampling |

Every 2-second tick: **sample → ingest → evaluate rules → route → notify → record**.
See the [alert-flow diagram](docs/diagrams/alert-flow.svg).

## Features

- **Live host telemetry** — CPU %, memory %, disk-space %, disk throughput (B/s) and IOPS, plus
  top processes sortable by CPU or memory.
- **Threshold alerting** — `ok → pending → firing → resolved` state machine with `for_seconds`
  hold-down, severity, summary and runbook text per rule. Evaluated on every tick **and on ingest**
  across **all rule series**; stale sources resolve automatically.
- **Forecasting** — least-squares trend fit gives an `eta_seconds` to each threshold (rising and
  falling trends); Forecast banners appear when breach is under 1 hour away.
- **Anomaly detection** — series deviating ≥ 3σ from their recent mean are flagged.
- **Silences** — mute a rule for N minutes; state keeps tracking, nothing routes/toasts.
- **Webhooks** — firing alerts POST a JSON payload to receiver webhook URLs (3 s timeout, delivery log).
- **Rules CRUD & hot reload** — add / edit / delete rules via the Alerts UI or API; persisted to
  `rules.json` and hot-reloaded (also watched on disk for hand edits).
- **Threshold suggestions** — `GET /api/suggest` returns a percentile of a series' ring.
- **Load simulator** — bounded CPU / disk-I/O bursts (`POST /api/simulate` or Host page buttons)
  to watch thresholds fire live.
- **Prometheus exporter** — `GET /metrics` exposes all series and counters.
- **Interactive charts** — click a gauge or sparkline for a full SVG chart with threshold lines,
  a time-range selector (5 min → 7 days) and a normalized compare overlay.
- **Persistence & retention** — everything survives restarts in SQLite: time-series samples,
  silences, alert events, webhook deliveries, and cumulative counters.

## Quick Start

### Ubuntu 24.04 LTS (and modern Linux)

```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake ninja-build python3 nodejs npm
bash scripts/dev.sh      # builds libpromenthus-core.so + UI, starts the API on :8300
# or build only:
bash scripts/build.sh
```

### Windows 10/11 and Windows Server 2019/2022/2025

- **Windows 10/11:** `winget install LLVM.LLVM Kitware.CMake Ninja-build.Ninja` (plus Python 3.11+ and Node.js)
- **Windows Server (no winget by default):** `choco install -y llvm cmake ninja python nodejs-lts git`
  or install LLVM, CMake, Ninja, Python 3.11+, and Node.js from their official installers so
  `clang`, `cmake`, `ninja`, `python`, and `npm.cmd` are on PATH. Server Core works headless.

```powershell
.\dev.cmd                # builds promenthus-core.dll + UI, starts http://127.0.0.1:8300
.\build.cmd              # build only
```

`build.cmd` / `dev.cmd` wrap PowerShell with `-ExecutionPolicy Bypass` so they work out of the box
even with Windows' default `Restricted` script policy.

### Server options & auth

```bash
# from routing/ (python on Windows, python3 on Linux)
python -m promenthus.api --host 127.0.0.1 --port 8300 --interval 2 --token <secret>
# flags: --no-collector disables host sampling; --token reads PROMENTHUS_TOKEN;
#        --db-path sets the SQLite file (default routing/data/promenthus.db, or PROMENTHUS_DB_PATH)
```

- When `--token` is set, send header `X-Promenthus-Token: <secret>`. In the dashboard click the
  **key icon** in the topbar to enter it (stored in `sessionStorage`).
- **Environment override:** `PROMENTHUS_CORE_PATH=/path/to/library` forces a specific shared library
  if you run the Python package outside the repo layout.

## Configuration & Alerting

### Alert rules — `routing/rules.json`

Thresholds are evaluated every collector tick **and whenever samples are ingested**. States:
`ok → pending` (condition holds) `→ firing` (held for `for_seconds`) `→ resolved` on recovery.
A series that produces no fresh sample within 5× the collector interval resolves its rules.

- **Rules CRUD**: managed in the Alerts UI or via `/api/rules`; changes persist to `rules.json` and
  hot-reload. Hand-edited `rules.json` / `receivers.json` files are also watched by mtime and reloaded
  on the next tick (invalid files are rejected with a log and previous config kept).
- **Runbooks**: each rule carries `summary` and `runbook` text shown with alerts.

| Default rule | Condition | Severity | Hold |
| --- | --- | --- | --- |
| HostCpuWarning / HostCpuCritical | `host.cpu.usage ≥ 80` / `95` | warning / critical | 5 s |
| HostMemoryWarning / HostMemoryCritical | `host.mem.usage ≥ 80` / `95` | warning / critical | 5 s |
| HostDiskWarning / HostDiskCritical | `host.disk.usage ≥ 85` / `95` | warning / critical | 5 s |

### Receivers & webhooks — `routing/receivers.json`

Receivers match alerts by labels (e.g. `{"severity": "critical"}` → `critical-pages`). A receiver
may define `"webhook": "http://..."`; firing alerts then POST a JSON payload (3 s timeout, last 20
deliveries shown in `/api/alerts/active` and the Alerts view). Mute a rule with `POST /api/silences`.

### Live host telemetry

A background collector (default every 2 s) samples the machine and ingests:

| Series | Meaning | Windows | Linux |
| --- | --- | --- | --- |
| `host.cpu.usage` | CPU utilization % | `GetSystemTimes` deltas | `/proc/stat` deltas |
| `host.mem.usage` | Memory used % | `GlobalMemoryStatusEx` | `/proc/meminfo` |
| `host.disk.usage` | Volume space used % | `C:\` (`GetDiskFreeSpaceEx`) | `/` (`statvfs`) |
| `host.disk.read.bps` / `write.bps` | Disk throughput bytes/s | PDH `PhysicalDisk` | `/proc/diskstats` sectors |
| `host.disk.read.iops` / `write.iops` | Disk IOPS | PDH `PhysicalDisk` | `/proc/diskstats` ops |
| *(process list)* | Top processes by CPU or RAM | `GetProcessTimes` + PSAPI | `/proc/<pid>/stat` + `statm` |

## Persistence & Retention

Everything important survives server restarts, stored in **SQLite** (`routing/data/promenthus.db` by default,
WAL mode, zero new dependencies):

| Data | Where persisted | Retention / horizon |
| --- | --- | --- |
| Raw samples | `samples` table (written synchronously on ingest + tick) | **24 hours** |
| 1-minute rollups (avg / min / max) | `rollups` table (merged in the same transaction) | **30 days** |
| In-memory hot ring (C core) | re-populated from SQLite on startup | **4,096 points** (~2.3 h at 2 s) |
| Silences | `meta` table | until they expire |
| Alert events | `events` table | last **500** stored (**50** loaded into memory) |
| Webhook deliveries | `deliveries` table | last **200** stored (**20** loaded) |
| Cumulative counters (`samples_ingested`, `alerts_routed`) | `meta` table | saved every 60 s and on shutdown |

- **Answering "what happened an hour ago?"** — `GET /api/query?name=...&hours=1` reads persisted
  data straight from SQLite (24 h raw, longer windows use 1-minute rollups), with `max_points`
  decimation for charts. It works immediately after a restart, even for samples from an hour ago.
- **Plain ring queries** — `GET /api/query?name=...&limit=...` still reads the in-memory C ring
  (up to 4,096 points) with the original response shape.
- **DB location** — change with `--db-path` or `PROMENTHUS_DB_PATH` (git-ignored `routing/data/`).
  Retention pruning runs hourly, including with `--no-collector`. Raw data is pruned in whole minutes.
- **Samples ingested** counts each accepted host or API sample once. A successful host tick
  adds seven samples. Warm-up, rejected writes and startup restoration add none. Previously
  collected host samples are not backfilled into the cumulative counter.
- **Late samples** — the newest timestamp determines the current reading. Writing the same series
  and second again replaces the value and recalculates that minute's aggregate. If only the
  archived aggregate remains, the API rejects the whole batch with HTTP 409.
- **Storage failures** — HTTP 503 means SQLite could not confirm the write. A failed commit
  may leave the sample in memory. Retry using the original timestamps. `/api/health` reports
  `persistence_failed` until a successful sample write and counts failures in `persistence_failures`
  for the lifetime of the server.

## API Reference

| Endpoint | Description |
| --- | --- |
| `GET /api/health` | Health check with collector liveness, last-tick age and last error (`ok` / `degraded`) |
| `GET /api/version` | Python API and C core version strings |
| `GET /api/stats` | Series count, samples ingested, alerts routed, uptime, versions |
| `GET /api/host` | Latest host snapshot (CPU, memory, disk I/O, disk space) + collector state |
| `GET /api/alerts/active` | Rules with live value/state, `eta_seconds`, silences; events; deliveries; anomalies |
| `GET /api/processes?limit=&sort=` | Top processes by `cpu` or `memory` |
| `GET /api/suggest?series=&percentile=` | Percentile of a series' ring (threshold suggestion) |
| `GET/POST /api/silences`, `DELETE /api/silences/<rule>` | List / create / clear rule silences |
| `POST /api/rules`, `PUT/DELETE /api/rules/<name>` | Rule CRUD (persisted, hot-reloaded) |
| `POST /api/simulate` | Bounded CPU / disk-I/O load bursts (`kind: "cpu"\|"io"`, `seconds: 1–60`) |
| `GET /api/series?offset=&limit=&q=` | Paginated series list with last value + timestamp |
| `GET /api/last?name=<series>` | Most recent sample (value + ts) of a series |
| `GET /api/query?name=<series>&limit=<n>` | Up to n recent points from memory (max 4,096), sorted by timestamp |
| `GET /api/query?name=<series>&hours=<h>&max_points=<m>` | Persisted history window (hours 0–720; raw ≤24 h, rollups beyond; decimated) |
| `POST /api/samples` | Ingest one sample or a list (max 50,000 / request, body ≤ 16 MB) |
| `POST /api/alerts` | Route alert(s) to receivers by label matchers |
| `GET /api/receivers` | List configured receivers |
| `GET /metrics` | Prometheus text exposition of all series + counters |

```powershell
# ingest a batch of samples
curl -X POST http://127.0.0.1:8300/api/samples -H "Content-Type: application/json" `
  -d '[{"name":"app.latency","value":42.5}]'

# run a 30 s CPU burst (demo) and watch thresholds fire
curl -X POST http://127.0.0.1:8300/api/simulate -H "Content-Type: application/json" `
  -d '{"kind":"cpu","seconds":30}'
```

## Security

- **Auth** — optional token (`--token` / `PROMENTHUS_TOKEN`, header `X-Promenthus-Token`), UI key
  modal; warning when binding a non-loopback address without a token.
- **Same-origin / CSRF** — POST/PUT require `Content-Type: application/json` (415) and a matching
  localhost `Origin` (403). Cross-origin preflights are not enabled.
- **Validation** — finite numbers only, `ts` within `[0, now + 1 day]`, series names matching
  `[A-Za-z_:][A-Za-z0-9_.:-]{0,127}`; rules validated field by field.
- **HTTP/1.1 integrity** — duplicate/invalid Content-Length rejected; pre-body rejections and
  DELETE close the connection (no keep-alive desync); 15 s socket timeout; 256-thread cap (503 beyond).
- **Headers & capacity** — CSP `default-src 'self'`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, generic `Server` header; 100k series cap; lazy ring growth.

## Scaling & Limits

- Series lookup is O(1) (FNV-1a hash table, rehash at 2× load factor); up to 100,000 series.
- Ring buffers grow lazily from 16 to 4,096 points on demand (max 64 KB per full series); SQLite
  holds the durable 24 h raw + 30-day rollup history; query results are timestamp-sorted and
  deduplicated by `ts`.
- Queries run under shared (reader) locks and in parallel; ingest takes an exclusive lock.
- Series list names are cached across requests; `/metrics` output is cached for 1 s.
- HTTP server is threaded with HTTP/1.1 keep-alive, 128-deep accept queue and 256-thread cap.

## Testing & CI

- **93 Python unittests** covering storage, API endpoints, security hardening (incl. desync & CSRF),
  rules CRUD and state machine, silences, webhooks, forecasting/anomalies, collector behaviour, and
  **SQLite persistence** (store units + a real server-restart integration test).
- **C test harness** (`core/tests/test_core.c`) run via `ctest` in both build scripts: ring growth/wrap
  to 4,096, atomic batch validation, same-timestamp overwrite, process sorting, host stats sanity.
- **CI** (`.github/workflows/ci.yml`) runs a matrix of `windows-latest` and `ubuntu-24.04` on every
  push and pull request.

```powershell
# Windows (from repo root, after build)
cd routing
python -m unittest discover -s tests -t . -v
```

```bash
# Ubuntu 24.04 (from repo root)
bash scripts/build.sh
cd routing && python3 -m unittest discover -s tests -t . -v
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `promenthus-core.dll` / `libpromenthus-core.so` not found | Build first (`.\build.cmd` / `bash scripts/build.sh`), or set `PROMENTHUS_CORE_PATH=/full/path/to/library` |
| Dashboard 404 / blank UI | `ui/dist` not built — run the build script, then restart the API (UI is served from `ui/dist` only) |
| PowerShell "running scripts is disabled" | Use `.\build.cmd` / `.\dev.cmd` (or `-ExecutionPolicy Bypass`) |
| Dashboard Offline / 401 toasts | Server token set but not in UI — click the topbar key icon and enter it (`sessionStorage`) |
| `GET /api/health` → `"degraded"` | Check `last_error` / `last_tick_age_seconds` in the payload and server logs; collector thread may have died |
| `Address already in use` | Another instance is running — stop it or pass `--port 8301` |
| Linux: `cmake`/`ninja` not found | `sudo apt-get install -y build-essential cmake ninja-build python3 nodejs npm` |
| Hand-edited `rules.json` ignored | Invalid JSON/schema keeps the previous config — fix the file (error is logged); valid edits reload on the next tick |

## Project Layout

```
promenthus/
├── core/
│   ├── include/promenthus.h            # C ABI (ingest, query, host stats, top processes)
│   ├── src/core.c                      # hash table + ring buffer engine
│   ├── src/collector.c                 # Win32 host & process samplers
│   ├── src/collector_linux.c           # Linux /proc & statvfs samplers
│   └── tests/test_core.c               # C test harness (ctest)
├── routing/
│   ├── promenthus/                     # api, collector, rules, analysis, router, binding
│   ├── rules.json, receivers.json      # alert rules and receivers (+ webhooks)
│   ├── data/                           # SQLite DB (runtime, git-ignored)
│   └── tests/                          # Python unittest suites (incl. store tests)
├── ui/src/                             # main.ts, api.ts, views/, styles.css, index.html
├── scripts/build.ps1, dev.ps1, build.sh, dev.sh
├── build.cmd, dev.cmd                  # PowerShell-policy-safe Windows entry points
├── docs/                               # static docs site, SVG diagrams, screenshots
├── .github/                            # CI workflow, issue & PR templates
├── CHANGELOG.md, CONTRIBUTING.md, SECURITY.md
└── CMakeLists.txt, LICENSE
```

## Key Statistics

| Metric | Value |
| --- | --- |
| Source lines (C + Python + UI + scripts) | **8,913 lines** |
| — C core + C tests (6 files) | 1,325 lines |
| — Python routing (excl. tests) | 2,214 lines |
| — Python tests | 1,599 lines (93 tests) |
| — TypeScript + CSS + HTML (14 files) | 3,692 lines |
| Automated tests | **93 Python tests + C harness (ctest)** |
| Platforms | **Windows (10/11, Server 2019+)** and **Ubuntu 24.04 LTS** |
| HTTP routes | 16 `/api` paths (incl. CRUD subpaths) + Prometheus `/metrics` |
| UI views | 4 (Host, Overview, Metrics, Alerts) + chart explorer modal |
| Screenshots / diagrams | 5 live screenshots, 2 architecture diagrams |
| Runtime dependencies | **None** — stdlib Python, OS-linked C, dependency-free UI |

## Documentation

- **Static docs site:** open [`docs/index.html`](docs/index.html) in any browser — works offline
  without a server (what's new, architecture, alerting pipeline, screenshots, API, security,
  build & tests, troubleshooting). Also published via GitHub Pages from `docs/`.
- **Diagrams:** [`docs/diagrams/architecture.svg`](docs/diagrams/architecture.svg) ·
  [`docs/diagrams/alert-flow.svg`](docs/diagrams/alert-flow.svg)
- **Screenshots:** [`docs/screenshots/`](docs/screenshots/) — Host, Overview, Metrics, Alerts, and the chart explorer
- **Project docs:** [CONTRIBUTING.md](CONTRIBUTING.md) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md)

## Benchmarks & Reliability (measured)

Measured on an **Intel Core i5-9300H** (8 logical cores, 15.9 GB RAM), **Windows 11**, **clang 23.1.7 `-O3`**
(full specs, caveats and JSON results in [`benchmarks/README.md`](benchmarks/README.md) and
[`benchmarks/results/latest.json`](benchmarks/results/latest.json); engineering write-up in
[`docs/PERFORMANCE.md`](docs/PERFORMANCE.md)). Targets shown are the review's suggested targets — **only
measured values are claimed**.

| Benchmark | Target | **Measured** |
| --- | ---: | ---: |
| Native C — single-sample ingest | ≥ 1M samples/s | **5.06M samples/s** |
| Native C — batch ingest (10k/batch) | ≥ 1M samples/s | **10.62M samples/s** |
| Native C — `query_last` p99 latency | < 100 µs | **0.101 µs** (mean 0.073 µs; ~0.1 µs QPC resolution) |
| HTTP `/api/health` p99 @ 100 clients | < 50 ms | **32.51 ms** (**0 errors**) |
| HTTP `/api/query` p99 @ 100 clients | < 50 ms | **40.09 ms** (**0 errors**) |
| Concurrent clients / active series | ≥ 100 / 100,000 | **100 clients (0 errors)** / **100k series** (p99 **1.30 µs**) |
| Idle CPU / idle RSS (15 s soak) | < 1% / < 50 MB | **0.0% CPU / 34.5 MB RSS** (0.00 MB growth) |
| 24-hour stability run | 24 h | Script provided (`bench_stability.py --duration 86400`); **not claimed** from a short run |

![Ingest throughput across layers](benchmarks/results/throughput_log.svg)

| Other layers measured | Result |
| --- | --- |
| SQLite — row per tx / batch 100 / batch 1,000 (persisted + rollups) | 13.7k / 258k / **377k samples/s** |
| Python ctypes — single / batch | 723k / 785k samples/s (`query_last` avg **2.03 µs**) |
| Full HTTP `POST /api/samples` (batch 50, 10 clients, persisted) | **50.7k samples/s** (0 errors) |
| SQLite raw size | **28.2 bytes/sample** |

**What benchmarking caught and fixed:** at 100 persistent clients, the original 64-thread cap returned
503s (**1,637 errors**). Raising the bounded cap to **256** dropped errors to **0** and p99 below 50 ms.
Benchmarking also showed parallel writers don't scale past one global write lock (17.9M → 9.1M/s for
1 → 8 writers) — lock striping is next on the roadmap.

**Sanitizers & fault injection**
- **ASan + UBSan verified locally on Windows** (clang 23.1.7, runtime symbols verified in the DLL): unit and
  10-thread stress C suites pass 2/2 with 0 sanitizer reports. CI also runs **ASan+UBSan on Ubuntu 24.04**, a
  **TSan** job, a **`coverage.py` gate** (HTML report artifact), and a native benchmark smoke job.
- **Fault-injection tests**: hard `kill()` mid-SQLite-write (then `PRAGMA integrity_check` + exact rollup
  verification); webhook receiver offline/500/400 scenarios with **bounded thread pool** retries,
  exponential backoff + jitter and dead-letter persistence; min/max extrema preserved in rollup queries
  and drawn as a **min–max band** in the chart modal.

Reproduce: build (`.\build.cmd` or `bash scripts/build.sh`), then run `python benchmarks/run_all.py`
(`python3` on Linux).

## Roadmap

Shard C ingest locks by hash bucket (measured parallel-writer bottleneck above), external `/metrics` scrape
targets & multi-host agents, automated incident diagnosis & incident timeline, SLO / error budgets,
realtime push via Server-Sent Events, Gorilla compression, and packaging (Docker / binaries).

## References, Credits & License

**Author & maintainer**

- pratik1554 — <https://github.com/pratik1554>

**Upstream technologies & official references**

- [Prometheus exposition format](https://prometheus.io/docs/instrumenting/exposition_formats/) — the `/metrics` output format
- [Python 3 documentation](https://docs.python.org/3/) — stdlib HTTP server & ctypes FFI
- [TypeScript documentation](https://www.typescriptlang.org/docs/) — UI compiled with `tsc` only
- [CMake documentation](https://cmake.org/documentation/) — C build system
- [LLVM / Clang](https://clang.llvm.org/docs/) — C99 compiler toolchain
- [Ninja build system](https://ninja-build.org/) — fast incremental builds
- [Microsoft Win32 documentation](https://learn.microsoft.com/en-us/windows/win32/) — `GetSystemTimes`, PDH, PSAPI, Toolhelp32 samplers
- [Linux procfs documentation](https://docs.kernel.org/filesystems/proc.html) — `/proc/stat`, `/proc/meminfo`, `/proc/diskstats`
- [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) — full license text

No third-party runtime code is bundled: the C core links only OS system libraries, the routing
layer uses only the Python standard library, and the UI is hand-written TypeScript with no
framework dependencies.

Licensed under the **Apache License, Version 2.0** — see [LICENSE](LICENSE) for the full text.

```
Copyright 2026 pratik1554

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
```
