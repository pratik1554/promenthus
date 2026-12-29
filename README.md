# Promenthus

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-0.5.0-blue)
![Platform](https://img.shields.io/badge/platform-Windows-lightgrey)
![Tests](https://img.shields.io/badge/tests-60%20passing-brightgreen)

**A real-time host monitoring platform in three layers** — a native C metrics engine,
a Python routing/alerting layer, and a TypeScript dashboard. It samples this machine
every 2 seconds (CPU, memory, disk space, disk I/O, top processes), stores the samples
as time series, forecasts when limits will be reached, and fires alerts that route to
receivers and webhooks.

![Host dashboard — live CPU, memory and disk gauges with threshold markers, disk I/O sparklines, top processes and load simulator](docs/screenshots/host.png)

---

## Table of Contents

1. [Overview](#overview)
2. [Screenshots](#screenshots)
3. [Architecture](#architecture)
4. [Key Statistics](#key-statistics)
5. [Features](#features)
6. [Quick Start](#quick-start)
7. [Configuration & Alerting](#configuration--alerting)
8. [API Reference](#api-reference)
9. [Security](#security)
10. [Scaling & Limits](#scaling--limits)
11. [Testing](#testing)
12. [Project Layout](#project-layout)
13. [Documentation](#documentation)
14. [Roadmap](#roadmap)
15. [References, Credits & Referrals](#references-credits--referrals)
16. [License](#license)

---

## Overview

```
[TypeScript UI] --HTTP/JSON--> [Python routing/API] --ctypes/C ABI--> [C core DLL]
```

- **core/** — C99 metrics engine (`promenthus-core.dll`): hash-table series index with dynamic growth (100k series cap, lazy ring buffers 16→256 points, 4096 B max per series), reader/writer locking, batch-ingest ABI, native host collector (CPU, memory, PDH disk I/O, disk space), top-processes sampler.
- **routing/** — Python (stdlib-only, zero runtime dependencies): ctypes binding, label-matcher alert routing (`routing/receivers.json`, optional webhook URLs), threshold alert rules (`routing/rules.json`), background host collector, forecasting/anomaly analysis, and a hardened threaded HTTP/1.1 JSON API that also serves the UI.
- **ui/** — TypeScript dashboard (tsc-only, no framework): dark enterprise theme — Host, Overview, Metrics, Alerts views, chart explorer modal.

Design principles: **zero runtime dependencies** beyond the OS, Python stdlib and the
C runtime; the hot path (storage, lookups, sampling) lives in C; one FFI call per
HTTP request or collector tick (batch ingest); everything is bounded and validated.

## Screenshots

| Host | Overview |
| :---: | :---: |
| ![Host view](docs/screenshots/host.png) | ![Overview view](docs/screenshots/overview.png) |
| Live gauges with threshold markers, disk I/O sparklines, top processes, simulate load | KPI counters, system status, recent series |

| Metrics | Alerts |
| :---: | :---: |
| ![Metrics view](docs/screenshots/metrics.png) | ![Alerts view](docs/screenshots/alerts.png) |
| Searchable series table with sparklines and ingest; click a sparkline for the chart explorer | Resource limits, rules CRUD with runbooks and mute, alert events, webhook deliveries |

## Architecture

![Promenthus system architecture: TypeScript UI, Python routing/API, C core DLL and Win32 APIs](docs/diagrams/architecture.svg)

| Layer | Boundary | Responsibility |
| --- | --- | --- |
| TypeScript UI (`ui/`) | HTTP/1.1 JSON, polling every 2 s (configurable) | Host / Overview / Metrics / Alerts views, chart modal |
| Python routing & API (`routing/`) | ctypes FFI, one batched call per tick/request | HTTP API, collector thread, rule engine, router, webhooks, forecasting |
| C core (`core/`) | Win32 APIs | Series storage (FNV-1a hash table, ring buffers), host + process sampling |

Every 2-second tick: **sample → ingest → evaluate rules → route → notify → record**.
See the [alert-flow diagram](docs/diagrams/alert-flow.svg) in the docs.

## Key Statistics

| Metric | Value |
| --- | --- |
| Total source lines | **6,009** lines across 31 files |
| — C core (`core/`, 3 files) | 527 lines |
| — Python routing + tests (`routing/`, 11 files) | 1,948 lines |
| — TypeScript UI + CSS (`ui/`, 14 files) | 3,091 lines |
| — PowerShell build scripts (`scripts/`, 2 files) | 44 lines |
| — Documentation site (`docs/`, 1 file) | 399 lines |
| Automated tests | **60 passing** (`test_api.py`, `test_rules.py`, `test_analysis.py`) |
| HTTP endpoints | **18** (`/api/*` + Prometheus `/metrics`) |
| UI views | 4 (Host, Overview, Metrics, Alerts) + chart explorer modal |
| Screenshots / diagrams | 4 screenshots, 2 architecture diagrams |
| Host series sampled | 7 series every 2 s (CPU, memory, disk usage, read/write B/s and IOPS) |
| Default alert rules | 6 (CPU / memory / disk × warning / critical) |
| Series capacity | 100,000 series, 256 points each (lazy 16→256, ≤ 4096 B per series) |
| Ingest limits | 50,000 samples/request, body ≤ 16 MB |
| HTTP server | Threaded HTTP/1.1 keep-alive, 64-thread cap, 15 s timeout |
| Runtime dependencies | **None** — C links only OS DLLs (`pdh`, `psapi`); Python stdlib-only; UI has no framework |

## Features

- **Live host telemetry** — CPU % (`GetSystemTimes` deltas), memory %, C: disk-space %,
  disk throughput and IOPS (PDH `PhysicalDisk`), top processes by CPU/memory.
- **Threshold alerting** — `ok → pending → firing → resolved` state machine with
  `for_seconds` hold-down, severity, summary and runbook text per rule.
- **Forecasting** — least-squares trend fit gives an `eta_seconds` to each threshold;
  Forecast banners appear when breach is under 1 hour away.
- **Anomaly detection** — series deviating ≥ 3σ from their recent mean are flagged.
- **Silences** — mute a rule for N minutes; state keeps tracking, nothing routes/toasts.
- **Webhooks** — firing alerts POST a JSON payload to receiver webhook URLs (3 s timeout, delivery log).
- **Rules CRUD** — add / edit / delete rules via the Alerts UI or API; persisted to
  `rules.json` and hot-reloaded.
- **Threshold suggestions** — `GET /api/suggest` returns a percentile of a series' ring.
- **Load simulator** — bounded CPU / disk-I/O bursts (`POST /api/simulate`) to watch
  thresholds fire live.
- **Prometheus exporter** — `GET /metrics` exposes all series and counters.

## Quick Start

### Requirements (Windows)

- LLVM/clang (`winget install LLVM.LLVM`)
- CMake (`winget install Kitware.CMake`)
- Ninja (`winget install Ninja-build.Ninja`)
- Python 3.11+
- Node.js (use `npm.cmd` if PowerShell execution policy blocks `npm.ps1`)

### Build & run

```powershell
.\scripts\dev.ps1        # builds core + UI, starts the API on http://127.0.0.1:8300
```

Or build only: `.\scripts\build.ps1`.

Server options (from `routing/`):

```powershell
python -m promenthus.api --host 127.0.0.1 --port 8300 --interval 2 --no-collector --token <secret>
```

(`--token` or env `PROMENTHUS_TOKEN`; header `X-Promenthus-Token`.)

### Live host telemetry

A background collector (default every 2 s) samples the machine through the C core and ingests:

| Series | Meaning |
| --- | --- |
| `host.cpu.usage` | CPU utilization % (GetSystemTimes deltas) |
| `host.mem.usage` | Physical memory used % |
| `host.disk.usage` | C: drive space used % |
| `host.disk.read.bps` / `host.disk.write.bps` | Disk read / write throughput bytes/s (PDH PhysicalDisk) |
| `host.disk.read.iops` / `host.disk.write.iops` | Disk read / write operations per second |

`GET /api/processes?limit=10&sort=cpu|memory` returns top processes (CPU from
GetProcessTimes deltas, memory from PSAPI working set).

## Configuration & Alerting

### Alert rules — `routing/rules.json`

Thresholds evaluated on every collector tick. States:
`ok → pending` (condition holds) `→ firing` (held for `for_seconds`) `→ resolved` when recovered.
Rules carry `summary` and `runbook` text shown with alerts. Manage them via the Alerts
UI (add / edit / delete / mute) or the API; changes persist to `rules.json` and hot-reload.

- **Forecast**: rising trends get an `eta_seconds` to each threshold (least-squares fit
  over the ring); shown on gauges and as Forecast banners when under 1 h.
- **Anomalies**: series deviating ≥ 3σ from their recent mean are flagged in `/api/alerts/active`.
- **Silences**: mute a rule for N minutes (`/api/silences`) — state is tracked but nothing routes/toasts while muted.
- **Load simulator**: `POST /api/simulate {"kind": "cpu"|"io", "seconds": 1-60}` — bounded demo bursts (Host page buttons) to watch thresholds fire live.

### Receivers & webhooks — `routing/receivers.json`

Receivers match alerts by labels (e.g. `{"severity": "critical"}` → `critical-pages`).
A receiver may define `"webhook": "http://..."`; firing alerts then POST a JSON payload
(3 s timeout, logged in `deliveries`).

## API Reference

| Endpoint | Description |
| --- | --- |
| `GET /api/health` | API health check |
| `GET /api/version` | Version strings from the Python API and the C core |
| `GET /api/stats` | Series count, samples ingested, alerts routed, uptime, versions |
| `GET /api/host` | Latest host snapshot (CPU, memory, disk I/O, disk space) + collector state |
| `GET /api/alerts/active` | Rules with live value/state, `eta_seconds`, silences; events; deliveries; anomalies |
| `GET /api/processes?limit=&sort=` | Top processes by CPU or memory |
| `GET /api/suggest?series=&percentile=` | Percentile of a series' ring (threshold suggestion) |
| `GET/POST /api/silences`, `DELETE /api/silences/<rule>` | List / create / clear rule silences |
| `POST /api/rules`, `PUT/DELETE /api/rules/<name>` | Rule CRUD (persisted, hot-reloaded) |
| `POST /api/simulate` | Bounded CPU / disk-I/O load bursts for demos |
| `GET /api/series?offset=&limit=&q=` | Paginated series list with last value + timestamp |
| `GET /api/last?name=<series>` | Most recent sample (value + ts) of a series |
| `GET /api/query?name=<series>&limit=<n>` | Up to `n` recent points (max 256), oldest first |
| `POST /api/samples` | Ingest one sample object or a list (max 50,000 per request, body ≤ 16 MB) |
| `POST /api/alerts` | Route alert(s) to receivers by label matchers |
| `GET /api/receivers` | List configured receivers |
| `GET /metrics` | Prometheus text exposition of all series + counters |

```powershell
# ingest a batch of samples
curl -X POST http://127.0.0.1:8300/api/samples -H "Content-Type: application/json" `
  -d '[{"name":"app.latency","value":42.5,"ts":1798540000}]'

# run a 30 s CPU burst (demo)
curl -X POST http://127.0.0.1:8300/api/simulate -H "Content-Type: application/json" `
  -d '{"kind":"cpu","seconds":30}'
```

## Security

- POST/PUT require `Content-Type: application/json`; cross-origin `Origin` headers are rejected (localhost CSRF protection).
- Sample validation: finite numbers only, `ts` in `[0, now + 1 day]`, series name pattern `[A-Za-z_:][A-Za-z0-9_.:-]{0,127}`; NaN/Infinity and oversized numbers rejected.
- HTTP/1.1 integrity: duplicate/invalid Content-Length rejected, connections closed on pre-body rejections (no keep-alive desync), 15 s socket timeout, max 64 concurrent request threads (503 beyond).
- Response headers: CSP (`default-src 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, generic `Server` header.
- Capacity: 100k series cap (ingest returns error beyond), lazy ring growth.
- Optional token auth (`--token` / `PROMENTHUS_TOKEN`, header `X-Promenthus-Token`); warning when binding non-loopback without a token.

## Scaling & Limits

- Series lookup is O(1) (FNV-1a hash table, rehashes at 2× load factor); series count is capped at 100k.
- Memory scales with actual data: ring buffers start at 16 points and grow to 256 on demand.
- Queries run under shared (reader) locks; ingest takes an exclusive lock. Batch ingest amortises the Python↔C boundary to one FFI call per request.
- HTTP server: threaded with HTTP/1.1 keep-alive, 128-deep accept queue, 64-thread cap.

## Testing

```powershell
cd routing
python -m unittest discover -s tests -t . -v
```

**60 tests** cover storage/ring behaviour, API endpoints, validation & security
hardening, rules CRUD and state machine, silences, webhooks, forecasting/anomalies,
and collector behaviour.

## Project Layout

```
promenthus/
├── core/
│   ├── include/promenthus.h        # C ABI (ingest, query, host stats, top processes)
│   └── src/core.c, collector.c     # engine + Win32 samplers
├── routing/
│   ├── promenthus/                 # api.py, collector.py, rules.py, analysis.py, router.py, binding.py
│   ├── rules.json                  # alert rules (+ runbooks)
│   ├── receivers.json              # receivers (+ optional webhooks)
│   └── tests/                      # 60 unittest tests
├── ui/src/                         # main.ts, api.ts, views/, styles.css
├── scripts/build.ps1, dev.ps1      # build core + UI, run server
├── docs/                           # documentation site, diagrams, screenshots
└── CMakeLists.txt
```

## Documentation

Full documentation site (architecture, alerting pipeline, screenshots, telemetry,
rules, API reference, security, build & tests, roadmap):

- **In-repo:** open [`docs/index.html`](docs/index.html) in any browser (no server required).
- **Diagrams:** [`docs/diagrams/architecture.svg`](docs/diagrams/architecture.svg) ·
  [`docs/diagrams/alert-flow.svg`](docs/diagrams/alert-flow.svg)
- **Screenshots:** [`docs/screenshots/`](docs/screenshots/)

## Roadmap

Tiered retention & downsampling, persistence/WAL, external `/metrics` scraping,
SLO/error budgets, realtime push via Server-Sent Events.

**Status:** Milestone 4 — forecasting, top-process attribution, Prometheus exporter,
chart explorer modal, anomaly detection + threshold suggestions, rules CRUD with
runbooks/silences/webhooks, load simulator, security hardening pass (version 0.5.0).

## References, Credits & Referrals

**Author & maintainer**

- pratik1554 — <https://github.com/pratik1554>

**Upstream technologies & official references**

- [Prometheus exposition format](https://prometheus.io/docs/instrumenting/exposition_formats/) — the `/metrics` output format
- [Python 3 documentation](https://docs.python.org/3/) — stdlib HTTP server & ctypes FFI
- [TypeScript documentation](https://www.typescriptlang.org/docs/) — UI compiled with `tsc` only
- [CMake documentation](https://cmake.org/documentation/) — C core build
- [LLVM / Clang](https://clang.llvm.org/docs/) — C99 compiler toolchain
- [Ninja build system](https://ninja-build.org/) — fast incremental builds
- [Microsoft Win32 documentation](https://learn.microsoft.com/en-us/windows/win32/) — `GetSystemTimes`, PDH, PSAPI, Toolhelp32 samplers
- [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) — full license text

No third-party runtime code is bundled: the C core links only Windows system
libraries, the routing layer uses only the Python standard library, and the UI is
hand-written TypeScript with no framework dependencies.

## License

Licensed under the **Apache License, Version 2.0** — see the [LICENSE](LICENSE) file
for the full text.

```
Copyright 2026 pratik1554

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
```
