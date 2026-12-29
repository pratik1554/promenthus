"""Benchmark the HTTP API with 1 / 10 / 50 / 100 concurrent persistent clients."""

import http.client
import json
import math
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROUTING = Path(__file__).resolve().parents[1] / "routing"


def pct(vals, p):
    if not vals:
        return 0.0
    idx = min(len(vals) - 1, int(len(vals) * p))
    return vals[idx]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(port, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", "/api/health")
            r = conn.getresponse()
            r.read()
            conn.close()
            if r.status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def run_get_load(port, path, concurrency, duration):
    results = [[] for _ in range(concurrency)]
    errors = [0] * concurrency
    barrier = threading.Barrier(concurrency + 1)

    def worker(idx):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        barrier.wait()
        end = time.perf_counter() + duration
        local = results[idx]
        while time.perf_counter() < end:
            t0 = time.perf_counter_ns()
            try:
                conn.request("GET", path)
                resp = conn.getresponse()
                resp.read()
                dt = (time.perf_counter_ns() - t0) / 1e6
                if resp.status == 200:
                    local.append(dt)
                else:
                    errors[idx] += 1
            except Exception:
                errors[idx] += 1
                try:
                    conn.close()
                except Exception:
                    pass
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.close()

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futs = [pool.submit(worker, i) for i in range(concurrency)]
        barrier.wait()
        for f in futs:
            f.result()

    lats = sorted(v for sub in results for v in sub)
    total_n = len(lats)
    return {
        "concurrency": concurrency,
        "requests_per_sec": round(total_n / duration),
        "p50_ms": round(pct(lats, 0.50), 3),
        "p95_ms": round(pct(lats, 0.95), 3),
        "p99_ms": round(pct(lats, 0.99), 3),
        "max_ms": round(lats[-1], 3) if lats else 0.0,
        "errors": sum(errors),
    }


def run_post_ingest(port, concurrency=10, duration=3.0):
    total_samples = [0] * concurrency
    lats = []
    errors = [0] * concurrency
    barrier = threading.Barrier(concurrency + 1)

    def worker(idx):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        body_base = [{"name": f"http.load.{(idx * 7 + k) % 200}", "value": 1.0} for k in range(50)]
        barrier.wait()
        end = time.perf_counter() + duration
        while time.perf_counter() < end:
            now = int(time.time())
            for k, item in enumerate(body_base):
                item["ts"] = now - 50 + k
            payload = json.dumps(body_base)
            t0 = time.perf_counter_ns()
            try:
                conn.request("POST", "/api/samples", body=payload, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                dt = (time.perf_counter_ns() - t0) / 1e6
                if resp.status == 200:
                    total_samples[idx] += 50
                    lats.append(dt)
                else:
                    errors[idx] += 1
            except Exception:
                errors[idx] += 1
                try:
                    conn.close()
                except Exception:
                    pass
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        conn.close()

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futs = [pool.submit(worker, i) for i in range(concurrency)]
        barrier.wait()
        for f in futs:
            f.result()

    lats.sort()
    samples = sum(total_samples)
    return {
        "concurrency": concurrency,
        "samples_per_sec": round(samples / duration),
        "requests_per_sec": round(len(lats) / duration),
        "p95_ms": round(pct(lats, 0.95), 3),
        "errors": sum(errors),
    }


def main():
    tmpdir = tempfile.mkdtemp(prefix="promenthus-bench-http-")
    port = free_port()
    db = str(Path(tmpdir) / "http.db")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, "-m", "promenthus.api", "--host", "127.0.0.1", "--port", str(port),
         "--interval", "2", "--db-path", db],
        cwd=str(ROUTING),
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        if not wait_ready(port):
            raise RuntimeError("benchmark HTTP server failed to start")
        # warmup (warm-up tick so host series appear; heat JIT/OS caches)
        run_get_load(port, "/api/health", 4, 1.0)
        out = {"get_health": [], "get_query": []}
        for c in (1, 10, 50, 100):
            out["get_health"].append(run_get_load(port, "/api/health", c, 2.5))
            out["get_query"].append(run_get_load(port, "/api/query?name=host.cpu.usage&limit=64", c, 2.5))
        out["post_samples"] = run_post_ingest(port, concurrency=10, duration=3.0)
        print(json.dumps(out))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
