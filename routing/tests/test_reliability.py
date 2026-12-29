import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus.binding import REPO_ROOT, load_core
from promenthus.collector import Monitoring
from promenthus.router import Router
from promenthus.store import Store


def ev(name="Test"):
    return {
        "rule": name,
        "series": "test.series",
        "severity": "critical",
        "summary": "test alert",
        "runbook": "",
        "value": 42.0,
        "op": ">=",
        "threshold": 10.0,
        "ts": time.time(),
    }


class WebhookReliabilityTest(unittest.TestCase):
    def _make_monitoring(self, **kw):
        core = load_core()
        kw.setdefault("retry_base_delay", 0.01)
        m = Monitoring(core, Router(), interval=2.0, **kw)
        return m

    def test_retries_succeed_after_transient_500(self):
        calls = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                calls.append(time.time())
                code = 500 if len(calls) < 3 else 200
                self.send_response(code)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok" if code == 200 else b"err")

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        m = self._make_monitoring()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/hook"
            m._deliver_webhook(url, ev())
            entry = m._deliveries[0]
            self.assertEqual(entry["status"], 200)
            self.assertEqual(entry["attempts"], 3)
            self.assertFalse(entry["dead_letter"])
            self.assertEqual(len(calls), 3)
        finally:
            m.stop()
            srv.shutdown()
            srv.server_close()

    def test_4xx_not_retried_and_marked_dead_letter(self):
        calls = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                calls.append(1)
                self.send_response(400)
                self.send_header("Content-Length", "3")
                self.end_headers()
                self.wfile.write(b"bad")

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        m = self._make_monitoring()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/hook"
            m._deliver_webhook(url, ev())
            entry = m._deliveries[0]
            self.assertEqual(entry["attempts"], 1)
            self.assertEqual(entry["status"], 400)
            self.assertTrue(entry["dead_letter"])
            self.assertEqual(len(calls), 1)
        finally:
            m.stop()
            srv.shutdown()
            srv.server_close()

    def test_offline_receiver_retries_and_dead_letters(self):
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        m = self._make_monitoring(retry_attempts=3)
        try:
            url = f"http://127.0.0.1:{port}/unreachable"
            m._deliver_webhook(url, ev())
            entry = m._deliveries[0]
            self.assertEqual(entry["attempts"], 3)
            self.assertIsNone(entry["status"])
            self.assertTrue(entry["dead_letter"])
            self.assertIsNotNone(entry["error"])
        finally:
            m.stop()

    def test_bounded_worker_pool_never_exceeds_workers(self):
        active = [0]
        peak = [0]
        lock = threading.Lock()

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.04)
                with lock:
                    active[0] -= 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        m = self._make_monitoring(webhook_workers=4, retry_attempts=1)
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/slow"
            futs = [m._webhook_pool.submit(m._deliver_webhook, url, ev(f"R{i}")) for i in range(40)]
            for f in futs:
                f.result(timeout=10)
            self.assertLessEqual(peak[0], 4)
            self.assertGreaterEqual(peak[0], 2)  # actually concurrent, not just serial
            workers = [t for t in threading.enumerate() if t.name.startswith("promenthus-webhook")]
            self.assertLessEqual(len(workers), 4)
        finally:
            m.stop()
            srv.shutdown()
            srv.server_close()


class FailureScenarioTest(unittest.TestCase):
    def test_crash_mid_ingestion_preserves_sqlite_and_rollup_integrity(self):
        tmpdir = tempfile.mkdtemp(prefix="promenthus-crash-test-")
        db = str(Path(tmpdir) / "crash.db")
        script = Path(tmpdir) / "writer.py"
        script.write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {str(REPO_ROOT / 'routing')!r})\n"
            "from promenthus.store import Store\n"
            "s = Store(sys.argv[1])\n"
            "now = int(time.time())\n"
            "i = 0\n"
            "while True:\n"
            "    rows = [(f'crash.s{j % 20}', float(i + j), now - (j % 40)) for j in range(200)]\n"
            "    s.write_samples(rows)\n"
            "    i += 200\n"
            "    if i % 2000 == 0:\n"
            "        print('committed', i, flush=True)\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(script), db], stdout=subprocess.PIPE, text=True)
        try:
            proc.stdout.readline()  # at least one commit happened
            time.sleep(0.2)
        finally:
            proc.kill()  # hard kill mid-ingestion
            proc.wait(timeout=5)

        store = Store(db)
        try:
            integrity = store._conn.execute("PRAGMA integrity_check").fetchone()[0]
            self.assertEqual(integrity, "ok")
            n_samples = store._conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
            self.assertGreater(n_samples, 0)
            # Every rollup row must exactly match its underlying committed samples (atomicity)
            rollups = store._conn.execute(
                "SELECT series, bucket_ts, resolution, v_min, v_max, v_sum, n FROM rollups LIMIT 50"
            ).fetchall()
            for series, bts, res, vmin, vmax, vsum, n in rollups:
                row = store._conn.execute(
                    "SELECT MIN(value), MAX(value), SUM(value), COUNT(*) FROM samples "
                    "WHERE series=? AND ts>=? AND ts<?",
                    (series, bts, bts + res),
                ).fetchone()
                self.assertIsNotNone(row[0])
                self.assertAlmostEqual(row[0], vmin)
                self.assertAlmostEqual(row[1], vmax)
                self.assertAlmostEqual(row[2], vsum, places=4)
                self.assertEqual(row[3], n)
        finally:
            store.close()
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_thousands_of_series_created_simultaneously(self):
        core = load_core()
        before = core.series_count()
        T, PER = 4, 1500
        errs = []

        def worker(t):
            try:
                for chunk in range(15):
                    rows = [
                        (f"burst.t{t}.u{chunk * 100 + k}", float(k), 1000 + k)
                        for k in range(100)
                    ]
                    core.ingest_batch(rows)
            except Exception as exc:
                errs.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(T)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errs, [])
        self.assertEqual(core.series_count(), before + T * PER)
        self.assertEqual(core.query_last("burst.t2.u1499")["value"], 99.0)

    def test_clock_regression_samples_sorted(self):
        core = load_core()
        now = int(time.time())
        # Arrival order scrambled; timestamps unique
        core.ingest_batch(
            [
                ("clock.regress.a", 30, now - 10),
                ("clock.regress.a", 10, now - 300),
                ("clock.regress.a", 20, now - 50),
            ]
        )
        pts = core.query_range("clock.regress.a", 10)
        ts = [p["ts"] for p in pts if p["ts"] in (now - 300, now - 50, now - 10)]
        self.assertEqual(ts, sorted(ts))

    def test_spikes_preserved_in_rollup_and_decimated_queries(self):
        store = Store(":memory:")
        try:
            base = 100000000 - (100000000 % 60)
            store.write_samples(
                [
                    ("spike.test", 10.0, base + 1),
                    ("spike.test", 99.0, base + 10),  # brief spike
                    ("spike.test", 10.0, base + 20),
                    ("spike.test", 12.0, base + 300),
                ]
            )
            pts, source = store.range_query("spike.test", base - 30 * 3600, base + 30 * 3600, max_points=1)
            self.assertEqual(source, "rollups")
            self.assertEqual(len(pts), 1)
            self.assertEqual(pts[0]["max"], 99.0)
            self.assertEqual(pts[0]["min"], 10.0)
            # Raw query returns min/max fields too
            raw, _ = store.range_query("spike.test", base - 10, base + 600, max_points=100)
            self.assertTrue(all("min" in p and "max" in p for p in raw))
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
