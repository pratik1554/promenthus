#!/usr/bin/env python3
"""Run the full Promenthus benchmark suite and emit JSON results + SVG charts."""

import argparse
import ctypes
import datetime as dt
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
RESULTS = BENCH / "results"
DOCS_BENCH = ROOT / "docs" / "benchmarks"

sys.path.insert(0, str(BENCH))
from svg_plot import fmt_compact, grouped_bar_chart, horizontal_bar_chart  # noqa: E402


def hardware_info():
    if os.name == "nt":
        cpu = os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or "unknown"
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except Exception:
            pass
        class MemStat(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        ms = MemStat()
        ms.dwLength = ctypes.sizeof(MemStat)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        ram_gb = round(ms.ullTotalPhys / (1024 ** 3), 1)
    else:
        cpu = platform.processor() or "unknown"
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        cpu = line.split(":", 1)[1].strip()
                        break
        except OSError:
            pass
        ram_gb = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3), 1)

    compiler = "unknown"
    candidates = ["clang", "gcc", "cc"]
    if os.path.isfile(r"C:\Program Files\LLVM\bin\clang.exe"):
        candidates.insert(0, r"C:\Program Files\LLVM\bin\clang.exe")
    for cc in candidates:
        try:
            r = subprocess.run([cc, "--version"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout:
                compiler = r.stdout.splitlines()[0].strip()
                break
        except Exception:
            continue

    return {
        "cpu_model": cpu.strip(),
        "logical_cores": os.cpu_count(),
        "ram_gb": ram_gb,
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "compiler": compiler,
        "build_mode": "Release (-O3, C99)",
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def run_cmd(cmd, label):
    print(f"[bench] running {label} ...", flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"{label} failed ({r.returncode}):\n{r.stderr}\n{r.stdout}")
    return json.loads(r.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stability-seconds", type=float, default=15.0)
    args = ap.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)
    DOCS_BENCH.mkdir(parents=True, exist_ok=True)

    hw = hardware_info()
    bench_name = "promenthus-bench.exe" if os.name == "nt" else "promenthus-bench"
    bench_exe = ROOT / "build" / bench_name
    if not bench_exe.is_file():
        raise SystemExit(f"{bench_exe} not found — build the project first (build.cmd / scripts/build.sh)")

    native = run_cmd([str(bench_exe)], "native C benchmark (promenthus-bench)")
    bindings = run_cmd([sys.executable, str(BENCH / "bench_bindings.py")], "ctypes binding benchmark")
    store = run_cmd([sys.executable, str(BENCH / "bench_store.py")], "SQLite store benchmark")
    http = run_cmd([sys.executable, str(BENCH / "bench_http.py")], "HTTP concurrency benchmark")
    stability = run_cmd(
        [sys.executable, str(BENCH / "bench_stability.py"), "--duration", str(args.stability_seconds)],
        f"stability soak ({args.stability_seconds}s)",
    )

    out = {
        "hardware": hw,
        "native_c": native,
        "python_binding": bindings,
        "sqlite_store": store,
        "http_api": http,
        "stability_idle": stability,
        "targets_reference": {
            "native_ingest_samples_per_sec": 1_000_000,
            "native_query_latency_us": 100,
            "http_p99_ms": 50,
            "concurrent_clients": 100,
            "active_series": 100_000,
            "idle_cpu_percent": 1.0,
            "idle_memory_mb": 50,
        },
    }
    (RESULTS / "latest.json").write_text(json.dumps(out, indent=2), encoding="utf-8")

    # Charts
    tp_labels = [
        "Native C — single call",
        "Native C — batch 10k",
        "Python FFI — single",
        "Python FFI — batch 2k",
        "SQLite — batch 1k (disk)",
        "SQLite — batch 100 (disk)",
        "HTTP POST — batch 50 (disk)",
    ]
    tp_vals = [
        native["ingest_single_ops_per_sec"],
        native["ingest_batch_samples_per_sec"],
        bindings["python_single_ingest_ops_per_sec"],
        bindings["python_batch_ingest_samples_per_sec"],
        store["sqlite_batch_1000_samples_per_sec"],
        store["sqlite_batch_100_samples_per_sec"],
        http["post_samples"]["samples_per_sec"],
    ]
    horizontal_bar_chart(
        "Ingest throughput across layers (samples/sec)",
        f"Log scale · measured on {hw['cpu_model'][:44]} ({hw['logical_cores']} logical cores)",
        tp_labels,
        tp_vals,
        [f"{fmt_compact(v)} samples/s" for v in tp_vals],
        RESULTS / "throughput_log.svg",
        log_scale=True,
        accent_note="Native in-memory ≠ disk-persisted ≠ full HTTP stack. See benchmarks/README.md for methodology.",
    )

    ql = native["query_last_us"]
    ql_labels = ["mean", "p50", "p95", "p99"]
    ql_vals = [ql["mean"], ql["p50"], ql["p95"], ql["p99"]]
    horizontal_bar_chart(
        "Native C — query_last latency (µs)",
        f"200,000 lookups across {200} live series · target < 100 µs",
        ql_labels,
        ql_vals,
        [f"{v:.3f} µs" for v in ql_vals],
        RESULTS / "native_latency.svg",
        accent_note=f"100-point query_range mean: {native['query_range_100_mean_us']:.3f} µs",
    )

    gh = http["get_health"]
    grouped_bar_chart(
        "HTTP API — GET /api/health latency by concurrency (ms)",
        "Persistent HTTP/1.1 connections, loopback · includes Python HTTP server + client overhead",
        [f"{g['concurrency']} clients" for g in gh],
        ["p50", "p95", "p99"],
        [[g["p50_ms"], g["p95_ms"], g["p99_ms"]] for g in gh],
        RESULTS / "http_latency.svg",
        unit="milliseconds",
    )

    ts = native["thread_scaling"]
    ts_labels = [f"{t['threads']} writer thread{'s' if t['threads'] > 1 else ''}" for t in ts]
    ts_vals = [t["samples_per_sec"] for t in ts]
    horizontal_bar_chart(
        "Native C — parallel writer scaling (samples/s)",
        "Disjoint series per thread · measures global writer-lock serialization honestly",
        ts_labels,
        ts_vals,
        [f"{fmt_compact(v)} samples/s" for v in ts_vals],
        RESULTS / "thread_scaling.svg",
        accent_note="Flat scaling reflects the single process-wide writer lock (see benchmarks/README.md).",
    )

    card = native["cardinality"]
    horizontal_bar_chart(
        "Active series count vs. memory footprint (RSS MB)",
        f"Process RSS after populating each cardinality target · start RSS {native['rss_start_mb']:.0f} MB",
        [f"{c['target_series']:,} series" for c in card],
        [c["rss_mb"] for c in card],
        [f"{c['rss_mb']:.0f} MB · p99 {c['query_last_p99_us']:.2f} µs" for c in card],
        RESULTS / "cardinality.svg",
        accent_note=f"query_last p99 latency at each cardinality; process RSS at end: {native['rss_end_mb']:.0f} MB",
    )

    for name in ("throughput_log.svg", "native_latency.svg", "http_latency.svg", "thread_scaling.svg", "cardinality.svg"):
        shutil.copy2(RESULTS / name, DOCS_BENCH / name)

    print(f"[bench] results written to {RESULTS / 'latest.json'} and SVG charts in {RESULTS} and {DOCS_BENCH}")


if __name__ == "__main__":
    main()
