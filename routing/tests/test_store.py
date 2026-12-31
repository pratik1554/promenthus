import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus import api
from promenthus.rules import load_rules
from promenthus.store import (
    ArchivedBucketError,
    ROLLUP_RESOLUTION,
    ROLLUP_RETENTION_SECONDS,
    Store,
)


class StoreUnitTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_write_and_upsert_samples(self):
        self.store.write_samples([("s.a", 1.0, 1000), ("s.a", 2.0, 1010)])
        self.store.write_samples([("s.a", 5.0, 1010)])
        pts, source = self.store.range_query("s.a", 900, 1100)
        self.assertEqual(source, "samples")
        self.assertEqual([p["ts"] for p in pts], [1000, 1010])
        self.assertEqual(pts[1]["value"], 5.0)

    def test_replacements_recompute_extrema_and_count(self):
        self.store.write_samples([("x", 1, 60), ("x", 10, 60), ("x", 50, 61)])
        for _ in range(2):
            self.store.write_samples([("x", 30, 60), ("x", 20, 61)])
        row = self.store._conn.execute("SELECT v_min,v_max,v_sum,n FROM rollups").fetchone()
        self.assertEqual(row, (20, 30, 50, 2))

    def test_archive_correction_rejects_whole_batch(self):
        self.store.write_samples([("x", 2, 60), ("x", 4, 119)])
        self.store.prune(86400 + 90)
        self.store.write_samples([("x", 6, 119)])
        self.store.prune(86400 + 120)
        with self.assertRaises(ArchivedBucketError):
            self.store.write_samples([("y", 5, 130), ("x", 1, 60)])
        self.assertEqual(self.store.range_query("y", 0, 200)[0], [])
        self.assertEqual(self.store.range_query("x", 0, 90000)[0][0]["value"], 4)

    def test_native_rejection_rolls_back_both_tables(self):
        with self.assertRaises(RuntimeError):
            self.store.write_samples([("x", 1, 60)], before_commit=Mock(side_effect=RuntimeError))
        for end in (200, 90000):
            self.assertEqual(self.store.range_query("x", 0, end)[0], [])

    def test_restore_in_bounded_batches(self):
        rows = [(name, i, i) for name in ("a", "b") for i in range(5)]
        self.store.write_samples(rows)
        core = Mock()
        core.query_last.return_value = None
        self.assertEqual(self.store.restore_series(core, chunk_size=3), (2, 10))
        batches = [call.args[0] for call in core.ingest_batch.call_args_list]
        self.assertEqual([len(b) for b in batches], [3, 3, 3, 1])
        self.assertEqual([r for batch in batches for r in batch], rows)

    def test_one_minute_rollups_merge_exactly(self):
        base = 1000000 - (1000000 % ROLLUP_RESOLUTION)
        self.store.write_samples(
            [
                ("s.r", 10.0, base + 1),
                ("s.r", 20.0, base + 20),
            ]
        )
        self.store.write_samples([("s.r", 40.0, base + 30)])
        rows = self.store._conn.execute(
            "SELECT v_min, v_max, v_sum, n FROM rollups WHERE series='s.r'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        vmin, vmax, vsum, n = rows[0]
        self.assertEqual(vmin, 10.0)
        self.assertEqual(vmax, 40.0)
        self.assertAlmostEqual(vsum, 70.0)
        self.assertEqual(n, 3)
        # range query over >24h uses rollups and averages values
        pts, source = self.store.range_query("s.r", base - 86400 * 26, base + 86400 * 2)
        self.assertEqual(source, "rollups")
        self.assertEqual(len(pts), 1)
        self.assertAlmostEqual(pts[0]["value"], 70.0 / 3.0, places=5)

    def test_retention_prune_keeps_rollups_beyond_raw_window(self):
        now = time.time()
        old_ts = int(now - 25 * 3600)
        recent_ts = int(now - 60)
        self.store.write_samples([("s.p", 7.0, old_ts), ("s.p", 8.0, recent_ts)])
        self.store.prune(now)
        raw_pts, raw_source = self.store.range_query("s.p", now - 23 * 3600, now)
        self.assertEqual(raw_source, "samples")
        self.assertEqual([p["ts"] for p in raw_pts], [recent_ts])
        long_pts, source = self.store.range_query("s.p", now - 26 * 3600, now)
        self.assertEqual(source, "rollups")
        self.assertGreaterEqual(len(long_pts), 2)

    def test_decimation_reduces_to_max_points(self):
        now = int(time.time())
        self.store.write_samples([("s.d", float(i), now - 500 + i) for i in range(100)])
        pts, _ = self.store.range_query("s.d", now - 600, now + 10, max_points=10)
        self.assertEqual(len(pts), 10)

    def test_events_deliveries_and_meta_roundtrip(self):
        events = [{"type": "firing", "rule": f"R{i}", "ts": 100 + i} for i in range(505)]
        self.store.record_events(events)
        loaded = self.store.load_events(50)
        self.assertEqual(len(loaded), 50)
        self.assertEqual(loaded[0]["rule"], "R504")  # newest first
        count = self.store._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertEqual(count, 500)  # pruned to 500 stored

        self.store.record_delivery({"rule": "R0", "url": "http://x", "status": 200, "ts": 1.0})
        d = self.store.load_deliveries(20)
        self.assertEqual(d[0]["status"], 200)

        self.store.save_meta("silences", {"HostCpuWarning": 123456.0})
        self.assertEqual(self.store.load_meta("silences"), {"HostCpuWarning": 123456.0})


class PersistenceRestartTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="promenthus-persist-test-")
        self.db_file = str(Path(self.tmpdir) / "persist.db")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _start(self):
        server = api.create_server("127.0.0.1", 0, collector=False, db_path=self.db_file)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    def _stop(self, server, thread):
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def _call(self, port, path, method="GET", body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def test_host_and_api_samples_count_once_across_restart(self):
        server, thread = self._start()
        try:
            port = server.server_address[1]

            def total():
                return self._call(port, "/api/stats")[1]["samples_ingested"]

            start = total()
            monitor = server.monitoring
            stats = dict.fromkeys(("cpu_percent", "mem_percent", "disk_percent",
                                   "disk_read_bps", "disk_write_bps",
                                   "disk_read_iops", "disk_write_iops",
                                   "net_rx_bps", "net_tx_bps"), 1.0)
            with patch.object(monitor.core, "host_stats", return_value=stats):
                monitor.tick()  # warm-up
                self.assertEqual(total(), start)
                monitor.tick()
                self.assertEqual(total(), start + 9)
                with patch.object(server.store, "write_samples", side_effect=OSError("full")):
                    with self.assertLogs("promenthus.collector", level="ERROR"):
                        with self.assertRaises(api.PersistenceError):
                            monitor.tick()
                self.assertEqual(total(), start + 9)
            batch = [{"name": "test.counter.a", "value": 1}, {"name": "test.counter.b", "value": 2}]
            self.assertEqual(self._call(port, "/api/samples", "POST", batch)[0], 200)
            self.assertEqual(total(), start + 11)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as res:
                self.assertIn(f"promenthus_samples_ingested_total {start + 11}", res.read().decode())
        finally:
            self._stop(server, thread)
        server, thread = self._start()
        try:
            port = server.server_address[1]
            self.assertEqual(total(), start + 11)
        finally:
            self._stop(server, thread)

    def test_failed_write_and_recovery_without_collector(self):
        server, thread = self._start()
        try:
            port = server.server_address[1]
            sample = {"name": "storage.recovery", "value": 42, "ts": int(time.time()) - 25 * 3600}
            with patch.object(server.store, "write_samples", side_effect=OSError("disk full")):
                with self.assertLogs("promenthus.collector", level="ERROR"):
                    self.assertEqual(self._call(port, "/api/samples", "POST", sample)[0], 503)
            self.assertEqual(self._call(port, "/api/health")[1]["status"], "degraded")
            self.assertEqual(self._call(port, "/api/samples", "POST", sample)[0], 200)
            health = self._call(port, "/api/health")[1]
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["persistence_failures"], 1)
            server.monitoring._last_prune = 0
            server.service_actions()
            self.assertEqual(self._call(port, "/api/samples", "POST", sample)[0], 409)
        finally:
            self._stop(server, thread)

    def test_data_silences_events_deliveries_survive_restart(self):
        from promenthus.rules import Rule, RuleEngine

        now = int(time.time())
        hook_hits = []

        class Hook(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                hook_hits.append(json.loads(self.rfile.read(n)))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        hook = HTTPServer(("127.0.0.1", 0), Hook)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        hook_url = f"http://127.0.0.1:{hook.server_address[1]}/notify"

        s1, t1 = self._start()
        orig_router = s1.monitoring.router
        try:
            p1 = s1.server_address[1]
            # ~58 minutes ago samples + a fresh one
            batch = [
                {"name": "persist.series", "value": float(i), "ts": now - 3500 + i * 10}
                for i in range(50)
            ] + [{"name": "persist.series", "value": 99.0, "ts": now}]
            # ~25 hours old (beyond raw 24h retention, kept in 1-minute rollups)
            batch.append({"name": "persist.series", "value": 7.0, "ts": now - 25 * 3600})
            status, _ = self._call(p1, "/api/samples", "POST", batch)
            self.assertEqual(status, 200)

            # silence
            status, _ = self._call(
                p1, "/api/silences", "POST", {"rule": "HostCpuWarning", "minutes": 10}
            )
            self.assertEqual(status, 201)

            # fire a rule event (and real webhook delivery) for persistence
            from promenthus.router import Receiver, Router

            s1.monitoring.router = Router([Receiver("hook", {}, webhook=hook_url)])
            s1.monitoring.engine = RuleEngine(
                [Rule("PersistRule", "persist.series", ">=", 10, 0, "critical", "persist test")]
            )
            self._call(p1, "/api/samples", "POST", {"name": "persist.series", "value": 50, "ts": int(time.time())})

            # wait for async webhook POST and delivery log persistence before restart
            deadline = time.time() + 4
            delivered = False
            while time.time() < deadline and not delivered:
                st = s1.monitoring.alert_state()
                delivered = any(
                    d.get("url") == hook_url and d.get("status") == 200 for d in st["deliveries"]
                )
                if not delivered:
                    time.sleep(0.05)
            self.assertTrue(delivered)
            self.assertEqual(len(hook_hits), 1)
            self.assertEqual(hook_hits[0]["rule"], "PersistRule")

            _, s1_stats = self._call(p1, "/api/stats")
        finally:
            s1.monitoring.router = orig_router
            try:
                s1.monitoring.update_rules(load_rules())
            except Exception:
                pass
            self._stop(s1, t1)

        # --- restart: brand new server on the same DB file ---
        s2, t2 = self._start()
        try:
            p2 = s2.server_address[1]
            _, silences = self._call(p2, "/api/silences")
            self.assertIn("HostCpuWarning", [s["rule"] for s in silences["silences"]])

            _, active = self._call(p2, "/api/alerts/active")
            self.assertTrue(any(e["rule"] == "PersistRule" for e in active["events"]))
            self.assertTrue(
                any(d.get("url") == hook_url and d.get("status") == 200 for d in active["deliveries"])
            )

            # last value available immediately after restart
            status, last = self._call(p2, "/api/last?name=persist.series")
            self.assertEqual(status, 200)
            self.assertEqual(last["value"], 50.0)

            # "what happened an hour ago" via persisted raw samples
            status, rng = self._call(p2, "/api/query?name=persist.series&hours=1")
            self.assertEqual(status, 200)
            self.assertEqual(rng["source"], "samples")
            self.assertGreaterEqual(rng["count"], 50)
            self.assertLessEqual(rng["points"][0]["ts"], int(time.time()) - 3400)
            timestamps = [p["ts"] for p in rng["points"]]
            self.assertEqual(timestamps, sorted(timestamps))

            # decimation honoured
            _, dec = self._call(p2, "/api/query?name=persist.series&hours=1&max_points=10")
            self.assertLessEqual(dec["count"], 10)

            # >24h window served from rollups (includes the 25h-old point)
            status, long_rng = self._call(p2, "/api/query?name=persist.series&hours=26")
            self.assertEqual(status, 200)
            self.assertEqual(long_rng["source"], "rollups")
            self.assertGreaterEqual(long_rng["count"], 1)

            # cumulative counters persisted on close
            _, s2_stats = self._call(p2, "/api/stats")
            self.assertGreaterEqual(s2_stats["samples_ingested"], s1_stats["samples_ingested"])

            # invalid range params -> 400
            for suffix in ("hours=-1", "hours=9999", "hours=nan", "since=-5", "hours=1&max_points=1"):
                status, _ = self._call(p2, f"/api/query?name=persist.series&{suffix}")
                self.assertEqual(status, 400, suffix)

            # unknown series -> 404
            status, _ = self._call(p2, "/api/query?name=does.not.exist&hours=1")
            self.assertEqual(status, 404)
        finally:
            self._stop(s2, t2)
            hook.shutdown()
            hook.server_close()
