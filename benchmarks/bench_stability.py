"""Measure idle CPU% and RSS memory of a running Promenthus server subprocess."""

import argparse
import ctypes
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROUTING = Path(__file__).resolve().parents[1] / "routing"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def proc_metrics(pid):
    """Return (rss_bytes, cpu_seconds_total) for a child process on Windows or Linux."""
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None, None

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        rss = 0
        if psapi.GetProcessMemoryInfo(ctypes.c_void_p(handle), ctypes.byref(pmc), pmc.cb):
            rss = int(pmc.WorkingSetSize)
        ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        cpu_s = 0.0
        if kernel32.GetProcessTimes(ctypes.c_void_p(handle), ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            k = (kt.dwHighDateTime << 32) | kt.dwLowDateTime
            u = (ut.dwHighDateTime << 32) | ut.dwLowDateTime
            cpu_s = (k + u) / 1e7
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return rss, cpu_s
    else:
        rss = None
        try:
            with open(f"/proc/{pid}/statm") as f:
                parts = f.read().split()
                rss = int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
            with open(f"/proc/{pid}/stat") as f:
                s = f.read()
            r = s.rfind(")")
            vals = s[r + 1:].split()
            hz = os.sysconf("SC_CLK_TCK")
            cpu_s = (int(vals[11]) + int(vals[12])) / hz
        except OSError:
            return None, None
        return rss, cpu_s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=float, default=15.0, help="idle observation window in seconds")
    args = ap.parse_args()

    tmpdir = tempfile.mkdtemp(prefix="promenthus-bench-stab-")
    port = free_port()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, "-m", "promenthus.api", "--host", "127.0.0.1", "--port", str(port),
         "--interval", "2", "--db-path", str(Path(tmpdir) / "stab.db")],
        cwd=str(ROUTING),
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(3.0)  # settle warm-up
        rss0, cpu0 = proc_metrics(proc.pid)
        t0 = time.perf_counter()
        rss_peak = rss0 or 0
        samples = 0
        while time.perf_counter() - t0 < args.duration:
            time.sleep(1.0)
            rss, _ = proc_metrics(proc.pid)
            if rss is not None:
                rss_peak = max(rss_peak, rss)
                samples += 1
        t1 = time.perf_counter()
        rss1, cpu1 = proc_metrics(proc.pid)
        cpu_pct = (max(0.0, cpu1 - cpu0) / (t1 - t0)) * 100.0 if (cpu0 is not None and cpu1 is not None) else None
        rss_start_mb = (rss0 or 0) / (1024 * 1024)
        rss_end_mb = (rss1 or 0) / (1024 * 1024)
        print(json.dumps({
            "duration_seconds": round(args.duration, 2),
            "idle_cpu_percent_avg": round(cpu_pct, 3) if cpu_pct is not None else None,
            "rss_start_mb": round(rss_start_mb, 1),
            "rss_end_mb": round(rss_end_mb, 1),
            "rss_peak_mb": round(rss_peak / (1024 * 1024), 1),
            "rss_growth_mb": round(rss_end_mb - rss_start_mb, 2),
            "samples_taken": samples,
        }))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
