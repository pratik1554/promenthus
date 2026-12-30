import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus import api
from promenthus.binding import REPO_ROOT


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = api.create_server("127.0.0.1", 0, db_path=":memory:")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, path, method="GET", body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def test_health(self):
        status, body = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")

    def test_version_flows_from_c_core(self):
        status, body = self.request("/api/version")
        self.assertEqual(status, 200)
        self.assertTrue(body["core"].startswith("promenthus-core"))
        self.assertIn(api.__version__, body["api"])

    def test_ingest_and_last_roundtrip(self):
        status, body = self.request(
            "/api/samples", "POST", {"name": "test.cpu", "value": 12.5, "ts": 1000}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["ingested"], 1)

        status, body = self.request("/api/last?name=test.cpu")
        self.assertEqual(status, 200)
        self.assertEqual(body["value"], 12.5)
        self.assertEqual(body["ts"], 1000)

    def test_batch_ingest(self):
        status, body = self.request(
            "/api/samples",
            "POST",
            [
                {"name": "test.batch", "value": 1, "ts": 10},
                {"name": "test.batch", "value": 2, "ts": 11},
            ],
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["ingested"], 2)

    def test_query_range_returns_history_oldest_first(self):
        for i in range(5):
            self.request("/api/samples", "POST", {"name": "test.hist", "value": i, "ts": 100 + i})
        status, body = self.request("/api/query?name=test.hist&limit=3")
        self.assertEqual(status, 200)
        self.assertEqual([p["value"] for p in body["points"]], [2.0, 3.0, 4.0])
        self.assertEqual([p["ts"] for p in body["points"]], [102, 103, 104])

    def test_ring_buffer_wraps(self):
        name = "test.wrap"
        batch = [{"name": name, "value": i, "ts": i} for i in range(300)]
        status, _ = self.request("/api/samples", "POST", batch)
        self.assertEqual(status, 200)
        status, body = self.request(f"/api/query?name={name}&limit=64")
        self.assertEqual(status, 200)
        points = body["points"]
        self.assertEqual(len(points), 64)
        self.assertEqual(points[0]["value"], 236.0)
        self.assertEqual(points[-1]["value"], 299.0)

    def test_query_limit_capped_at_ring_size(self):
        name = "test.ring.cap"
        batch = [{"name": name, "value": i, "ts": i} for i in range(4300)]
        self.request("/api/samples", "POST", batch)
        status, body = self.request(f"/api/query?name={name}&limit=10000")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["points"]), 4096)
        self.assertEqual(body["points"][0]["value"], 204.0)
        self.assertEqual(body["points"][-1]["value"], 4299.0)

    def test_dynamic_series_growth_beyond_initial_capacity(self):
        samples = [{"name": f"test.grow.{i}", "value": i, "ts": i} for i in range(600)]
        status, body = self.request("/api/samples", "POST", samples)
        self.assertEqual(status, 200)
        self.assertEqual(body["ingested"], 600)
        status, body = self.request("/api/series?q=test.grow.&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 600)
        status, body = self.request("/api/last?name=test.grow.599")
        self.assertEqual(status, 200)
        self.assertEqual(body["value"], 599.0)

    def test_series_pagination_and_search(self):
        for i in range(5):
            self.request("/api/samples", "POST", {"name": f"page.item.{i}", "value": i, "ts": i})
        status, body = self.request("/api/series?q=page.item&offset=1&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual(body["offset"], 1)
        self.assertEqual(body["limit"], 2)
        self.assertEqual([s["name"] for s in body["series"]], ["page.item.1", "page.item.2"])
        status, body = self.request("/api/series?q=PAGE.ITEM&offset=4&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["series"]), 1)
        self.assertEqual(body["series"][0]["name"], "page.item.4")

    def test_series_rejects_bad_pagination(self):
        for path in (
            "/api/series?limit=0",
            "/api/series?offset=-1",
            "/api/series?limit=abc",
            "/api/series?limit=999999",
        ):
            status, _ = self.request(path)
            self.assertEqual(status, 400, path)

    def test_stats_endpoint(self):
        self.request("/api/samples", "POST", {"name": "test.stats", "value": 1, "ts": 1})
        self.request("/api/alerts", "POST", {"labels": {"severity": "critical"}})
        status, body = self.request("/api/stats")
        self.assertEqual(status, 200)
        for key in (
            "series_count",
            "samples_ingested",
            "alerts_routed",
            "uptime_seconds",
            "core_version",
            "api_version",
        ):
            self.assertIn(key, body)
        self.assertGreaterEqual(body["series_count"], 1)
        self.assertIs(body["counts_host_samples"], True)
        self.assertGreaterEqual(body["samples_ingested"], 1)
        self.assertGreaterEqual(body["alerts_routed"], 1)
        self.assertTrue(body["core_version"].startswith("promenthus-core"))

    def _wait_for(self, predicate, attempts=60, delay=0.1):
        result = None
        for _ in range(attempts):
            result = predicate()
            if result:
                return result
            time.sleep(delay)
        return result

    def test_host_endpoint_returns_sane_stats(self):
        def got_stats():
            status, body = self.request("/api/host")
            return body["stats"] if status == 200 and body.get("stats") else None

        stats = self._wait_for(got_stats)
        self.assertIsNotNone(stats)
        self.assertGreaterEqual(stats["cpu_percent"], 0)
        self.assertLessEqual(stats["cpu_percent"], 100)
        self.assertGreater(stats["mem_total_bytes"], 0)
        self.assertLessEqual(stats["mem_used_bytes"], stats["mem_total_bytes"])
        self.assertGreaterEqual(stats["mem_percent"], 0)
        self.assertLessEqual(stats["mem_percent"], 100)
        self.assertGreater(stats["disk_total_bytes"], 0)
        self.assertLessEqual(stats["disk_used_bytes"], stats["disk_total_bytes"])
        self.assertGreaterEqual(stats["disk_percent"], 0)
        self.assertLessEqual(stats["disk_percent"], 100)

    def test_collector_ingests_host_series(self):
        def got_series():
            status, body = self.request("/api/series?q=host.&limit=100")
            return body if status == 200 and body["total"] >= 7 else None

        body = self._wait_for(got_series)
        self.assertIsNotNone(body)
        names = {s["name"] for s in body["series"]}
        for expected in (
            "host.cpu.usage",
            "host.mem.usage",
            "host.disk.usage",
            "host.disk.read.bps",
            "host.disk.write.bps",
            "host.disk.read.iops",
            "host.disk.write.iops",
        ):
            self.assertIn(expected, names)

    def test_alerts_active_lists_rules_with_states(self):
        status, body = self.request("/api/alerts/active")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(body["rules"]), 6)
        for rule in body["rules"]:
            self.assertIn(rule["state"], ("ok", "pending", "firing"))
            self.assertIn("threshold", rule)
            self.assertIn("value", rule)
        self.assertIn("events", body)
        names = {r["name"] for r in body["rules"]}
        self.assertIn("HostCpuWarning", names)
        self.assertIn("HostMemoryCritical", names)

    def test_binding_host_stats(self):
        from promenthus.binding import load_core

        core = load_core()
        first = core.host_stats()
        self.assertIsNotNone(first)
        time.sleep(0.3)
        second = core.host_stats()
        self.assertIsNotNone(second)
        self.assertGreaterEqual(second["cpu_percent"], 0)
        self.assertLessEqual(second["cpu_percent"], 100)
        self.assertGreater(second["mem_total_bytes"], 0)
        self.assertGreaterEqual(second["disk_read_iops"], 0)
        self.assertGreaterEqual(second["disk_write_iops"], 0)
        self.assertGreater(second["sampled_at"], 0)

    def test_batch_over_limit_rejected_with_413(self):
        batch = [{"name": "x", "value": 1}] * 50001
        status, body = self.request("/api/samples", "POST", batch)
        self.assertEqual(status, 413)
        self.assertIn("error", body)

    def test_unknown_series_404(self):
        for path in ("/api/last?name=nope", "/api/query?name=nope"):
            status, body = self.request(path)
            self.assertEqual(status, 404, path)
            self.assertIn("error", body)

    def test_missing_name_400(self):
        status, _ = self.request("/api/last")
        self.assertEqual(status, 400)

    def test_invalid_limit_400(self):
        for limit in ("0", "-3", "abc"):
            status, _ = self.request(f"/api/query?name=test.cpu&limit={limit}")
            self.assertEqual(status, 400, limit)

    def test_sample_default_timestamp(self):
        before = int(time.time())
        self.request("/api/samples", "POST", {"name": "test.ts", "value": 1})
        _, body = self.request("/api/last?name=test.ts")
        self.assertGreaterEqual(body["ts"], before)

    def test_series_listed_with_last_value(self):
        self.request("/api/samples", "POST", {"name": "test.listed", "value": 7, "ts": 1})
        status, body = self.request("/api/series?q=test.listed")
        self.assertEqual(status, 200)
        by_name = {s["name"]: s for s in body["series"]}
        self.assertIn("test.listed", by_name)
        self.assertEqual(by_name["test.listed"]["value"], 7.0)
        self.assertEqual(by_name["test.listed"]["ts"], 1)

    def test_malformed_sample_rejected_with_400(self):
        payloads = [
            {"name": "", "value": 1},
            {"name": "x", "value": "nan"},
            {"name": "x", "value": True},
            {"value": 1},
            {"name": "x", "value": 1, "ts": "now"},
            {"name": "x", "value": 1, "ts": True},
            [1],
            "str",
            [],
        ]
        for payload in payloads:
            status, body = self.request("/api/samples", "POST", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn("error", body)

    def test_malformed_alert_rejected_with_400(self):
        payloads = [[1], "x", {"labels": "not-a-dict"}, []]
        for payload in payloads:
            status, body = self.request("/api/alerts", "POST", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn("error", body)

    def test_invalid_json_rejected(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/samples",
            data=b"{not json",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 400)

    def test_alert_routed_to_matching_receivers(self):
        status, body = self.request(
            "/api/alerts", "POST", {"labels": {"severity": "critical"}}
        )
        self.assertEqual(status, 200)
        result = body["results"][0]
        self.assertIn("default", result["receivers"])
        self.assertIn("critical-pages", result["receivers"])
        self.assertTrue(result["routed"])

    def test_alert_without_severity_skips_critical(self):
        status, body = self.request("/api/alerts", "POST", {"labels": {"severity": "info"}})
        self.assertEqual(status, 200)
        self.assertEqual(body["results"][0]["receivers"], ["default"])

    def test_receivers_listed(self):
        status, body = self.request("/api/receivers")
        self.assertEqual(status, 200)
        self.assertTrue(any(r["name"] == "default" for r in body["receivers"]))

    def test_unknown_post_route_404(self):
        status, _ = self.request("/api/nope", "POST", {})
        self.assertEqual(status, 404)

    def test_static_file_served(self):
        if not (REPO_ROOT / "ui" / "dist" / "index.html").is_file():
            self.skipTest("ui/dist not built")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/")
        with urllib.request.urlopen(req) as res:
            self.assertEqual(res.status, 200)
            self.assertIn("text/html", res.headers["Content-Type"])

    def test_static_path_traversal_blocked(self):
        if not (REPO_ROOT / "ui" / "dist" / "index.html").is_file():
            self.skipTest("ui/dist not built")
        for path in ("/../package.json", "/../../README.md"):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as res:
                    body = res.read()
                    self.fail(f"{path} was served: {body[:60]!r}")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 404, path)

    # ---------- M4: security hardening ----------

    def _raw_post(self, path, data, content_type="application/json", origin=None):
        headers = {"Content-Type": content_type}
        if origin:
            headers["Origin"] = origin
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method="POST", headers=headers
        )
        return urllib.request.urlopen(req, timeout=5)

    def test_cross_origin_post_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._raw_post("/api/samples", b'{"name":"sec.csrf","value":1}', origin="https://evil.example")
        self.assertEqual(ctx.exception.code, 403)

    def test_non_json_content_type_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._raw_post("/api/samples", b'{"name":"sec.ct","value":1}', content_type="text/plain")
        self.assertEqual(ctx.exception.code, 415)

    def test_non_finite_oversized_and_bad_names_rejected(self):
        cases = [
            b'{"name":"sec.nan","value":NaN}',
            b'{"name":"sec.inf","value":1e400}',
            json.dumps({"name": "sec.big", "value": 10**1000}).encode(),
            json.dumps({"name": "sec.ts", "value": 1, "ts": 10**30}).encode(),
            json.dumps({"name": "has space", "value": 1}).encode(),
            json.dumps({"name": "a" * 129, "value": 1}).encode(),
            json.dumps({"name": "sec.control\nchar", "value": 1}).encode(),
        ]
        for raw in cases:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._raw_post("/api/samples", raw)
            self.assertEqual(ctx.exception.code, 400, raw[:60])

    def test_duplicate_content_length_rejected(self):
        import socket

        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        try:
            s.sendall(
                b"POST /api/samples HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}"
            )
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertTrue(data.startswith(b"HTTP/1.1 400"), data[:80])
        finally:
            s.close()

    def test_security_headers_present(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/health")
        with urllib.request.urlopen(req) as res:
            self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
            self.assertIn("frame-ancestors 'none'", res.headers.get("Content-Security-Policy", ""))
            self.assertNotIn("Python", res.headers.get("Server", ""))

    # ---------- M4: new endpoints ----------

    def test_metrics_exposition_endpoint(self):
        self._wait_for(lambda: self.request("/api/series?q=host.cpu&limit=5")[1]["total"] >= 1)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/metrics")
        with urllib.request.urlopen(req) as res:
            self.assertIn("text/plain", res.headers.get("Content-Type"))
            text = res.read().decode()
        self.assertIn("promenthus_series_count", text)
        self.assertIn("promenthus_samples_ingested_total", text)
        self.assertIn("host_cpu_usage", text)

    def test_processes_endpoint(self):
        status, body = self.request("/api/processes?limit=5")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(body["processes"]), 5)
        for p in body["processes"]:
            for key in ("name", "pid", "cpu_percent", "mem_bytes"):
                self.assertIn(key, p)
        status, _ = self.request("/api/processes?limit=5&sort=memory")
        self.assertEqual(status, 200)
        status, _ = self.request("/api/processes?sort=banana")
        self.assertEqual(status, 400)

    def test_suggest_endpoint(self):
        batch = [{"name": "test.suggest", "value": v, "ts": i} for i, v in enumerate([10, 20, 30, 40, 50])]
        self.request("/api/samples", "POST", batch)
        status, body = self.request("/api/suggest?series=test.suggest&percentile=95")
        self.assertEqual(status, 200)
        self.assertEqual(body["value"], 50.0)
        status, _ = self.request("/api/suggest?series=test.suggest&percentile=500")
        self.assertEqual(status, 400)
        status, _ = self.request("/api/suggest?series=nope.series")
        self.assertEqual(status, 404)

    def test_simulate_validation(self):
        payloads = [
            {"kind": "gpu", "seconds": 5},
            {"kind": "cpu", "seconds": 0},
            {"kind": "cpu", "seconds": 999},
            {"kind": "io", "seconds": 5, "intensity": 0},
            {"kind": "cpu", "seconds": "ten"},
        ]
        for payload in payloads:
            status, _ = self.request("/api/simulate", "POST", payload)
            self.assertEqual(status, 400, payload)

    def test_silences_lifecycle(self):
        status, _ = self.request("/api/silences", "POST", {"rule": "HostCpuWarning", "minutes": 5})
        self.assertEqual(status, 201)
        _, lst = self.request("/api/silences")
        self.assertTrue(any(s["rule"] == "HostCpuWarning" for s in lst["silences"]))
        status, _ = self.request("/api/silences/HostCpuWarning", "DELETE")
        self.assertEqual(status, 200)
        _, lst = self.request("/api/silences")
        self.assertFalse(any(s["rule"] == "HostCpuWarning" for s in lst["silences"]))
        status, _ = self.request("/api/silences", "POST", {"rule": "NoSuchRule", "minutes": 5})
        self.assertEqual(status, 404)

    def test_rules_crud_and_hot_reload(self):
        from promenthus.rules import load_rules

        original = api.RULES_PATH.read_text(encoding="utf-8")
        try:
            rule = {
                "name": "TestCrudRule",
                "series": "test.crud.series",
                "op": ">=",
                "threshold": 42,
                "for_seconds": 0,
                "severity": "warning",
                "summary": "crud test",
                "runbook": "do nothing",
            }
            status, body = self.request("/api/rules", "POST", rule)
            self.assertEqual(status, 201)
            self.assertEqual(body["rule"]["name"], "TestCrudRule")

            status, _ = self.request("/api/rules", "POST", rule)
            self.assertEqual(status, 409)

            status, _ = self.request("/api/rules", "POST", dict(rule, name="BadOpRule", op="~="))
            self.assertEqual(status, 400)

            _, active = self.request("/api/alerts/active")
            names = [r["name"] for r in active["rules"]]
            self.assertIn("TestCrudRule", names)

            status, body = self.request("/api/rules/TestCrudRule", "PUT", dict(rule, threshold=55))
            self.assertEqual(status, 200)
            self.assertEqual(body["rule"]["threshold"], 55)

            status, _ = self.request("/api/rules/TestCrudRule", "DELETE")
            self.assertEqual(status, 200)
            _, active = self.request("/api/alerts/active")
            self.assertNotIn("TestCrudRule", [r["name"] for r in active["rules"]])

            status, _ = self.request("/api/rules/TestCrudRule", "DELETE")
            self.assertEqual(status, 404)
        finally:
            api.RULES_PATH.write_text(original, encoding="utf-8")
            self.server.app.monitoring.update_rules(load_rules())

    def test_webhook_delivery_on_firing(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from promenthus.binding import load_core
        from promenthus.collector import Monitoring
        from promenthus.router import Receiver, Router
        from promenthus.rules import Rule, RuleEngine

        received = []

        class Hook(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                received.append(json.loads(self.rfile.read(n)))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        hook = HTTPServer(("127.0.0.1", 0), Hook)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        try:
            core = load_core()
            url = f"http://127.0.0.1:{hook.server_address[1]}/hook"
            router = Router([Receiver("hook", {}, webhook=url)])
            m = Monitoring(core, router, interval=0.1)
            m.engine = RuleEngine(
                [Rule("WebhookAlways", "host.cpu.usage", ">=", 0, 0, "critical", "always fires")]
            )
            m.tick()  # warm-up tick: CPU/PDH deltas initialise, nothing ingested
            m.tick()  # real sample ingested, rule fires, webhook dispatched
            deadline = time.time() + 3
            deliveries = []
            while time.time() < deadline:
                deliveries = m.alert_state()["deliveries"]
                if deliveries:
                    break
                time.sleep(0.05)
            self.assertTrue(deliveries)
            self.assertEqual(deliveries[0]["status"], 200)
            self.assertEqual(received[0]["rule"], "WebhookAlways")
            self.assertEqual(received[0]["severity"], "critical")
        finally:
            hook.shutdown()
            hook.server_close()

    # ---------- P0 fix regressions ----------

    def test_health_reports_collector_state(self):
        def got_tick():
            status, body = self.request("/api/health")
            return body if status == 200 and body.get("last_tick_age_seconds") is not None else None

        body = self._wait_for(got_tick)
        self.assertIsNotNone(body)
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["collector_running"])
        self.assertIsNone(body["last_error"])
        self.assertIsInstance(body["last_tick_age_seconds"], (int, float))

    def test_rule_on_custom_series_fires_on_ingest(self):
        from promenthus.rules import load_rules

        original = api.RULES_PATH.read_text(encoding="utf-8")
        try:
            rule = {
                "name": "TestCustomSeries",
                "series": "test.custom.series",
                "op": ">=",
                "threshold": 10,
                "for_seconds": 0,
                "severity": "warning",
                "summary": "custom series high",
                "runbook": "",
            }
            status, _ = self.request("/api/rules", "POST", rule)
            self.assertEqual(status, 201)
            status, _ = self.request("/api/samples", "POST", {"name": "test.custom.series", "value": 25})
            self.assertEqual(status, 200)
            _, active = self.request("/api/alerts/active")
            r = next(r for r in active["rules"] if r["name"] == "TestCustomSeries")
            self.assertEqual(r["state"], "firing")
            self.assertEqual(r["value"], 25.0)

            self.request("/api/samples", "POST", {"name": "test.custom.series", "value": 1})
            _, active = self.request("/api/alerts/active")
            self.assertEqual(
                next(r for r in active["rules"] if r["name"] == "TestCustomSeries")["state"], "ok"
            )
            events = [e for e in active["events"] if e["rule"] == "TestCustomSeries"]
            self.assertEqual([e["type"] for e in events[:2]], ["resolved", "firing"])
        finally:
            api.RULES_PATH.write_text(original, encoding="utf-8")
            self.server.app.monitoring.update_rules(load_rules())

    def test_rule_metadata_edit_preserves_firing_state(self):
        from promenthus.rules import load_rules

        original = api.RULES_PATH.read_text(encoding="utf-8")
        try:
            rule = {
                "name": "TestCarryState",
                "series": "test.carry.series",
                "op": ">=",
                "threshold": 5,
                "for_seconds": 0,
                "severity": "warning",
                "summary": "v1",
                "runbook": "",
            }
            self.request("/api/rules", "POST", rule)
            self.request("/api/samples", "POST", {"name": "test.carry.series", "value": 9})
            _, active = self.request("/api/alerts/active")
            self.assertEqual(len([e for e in active["events"] if e["rule"] == "TestCarryState"]), 1)

            status, _ = self.request(
                "/api/rules/TestCarryState",
                "PUT",
                dict(rule, severity="critical", summary="v2", runbook="docs only"),
            )
            self.assertEqual(status, 200)
            _, active = self.request("/api/alerts/active")
            r = next(r for r in active["rules"] if r["name"] == "TestCarryState")
            self.assertEqual(r["state"], "firing")
            self.assertEqual(r["severity"], "critical")

            # another above-threshold sample must NOT produce a duplicate firing event
            self.request("/api/samples", "POST", {"name": "test.carry.series", "value": 10})
            _, active = self.request("/api/alerts/active")
            self.assertEqual(len([e for e in active["events"] if e["rule"] == "TestCarryState"]), 1)
        finally:
            api.RULES_PATH.write_text(original, encoding="utf-8")
            self.server.app.monitoring.update_rules(load_rules())

    def test_out_of_order_and_duplicate_timestamps(self):
        batch = [
            {"name": "test.order", "value": 3, "ts": 300},
            {"name": "test.order", "value": 1, "ts": 100},
            {"name": "test.order", "value": 2, "ts": 200},
            {"name": "test.order", "value": 9, "ts": 200},
        ]
        status, _ = self.request("/api/samples", "POST", batch)
        self.assertEqual(status, 200)
        status, last = self.request("/api/last?name=test.order")
        self.assertEqual((status, last["ts"], last["value"]), (200, 300, 3))
        status, body = self.request("/api/query?name=test.order&limit=10")
        self.assertEqual(status, 200)
        points = body["points"]
        self.assertEqual([p["ts"] for p in points], [100, 200, 300])
        self.assertEqual([p["value"] for p in points], [1.0, 9.0, 3.0])

    def test_static_etag_and_304(self):
        if not (REPO_ROOT / "ui" / "dist" / "index.html").is_file():
            self.skipTest("ui/dist not built")
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as res:
            etag = res.headers.get("ETag")
            self.assertIsNotNone(etag)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/", headers={"If-None-Match": etag})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 304)

    def test_prometheus_names_do_not_collide(self):
        self.assertNotEqual(api._prom_name("a.b"), api._prom_name("a_b"))
        self.assertEqual(api._prom_name("plain_name"), "plain_name")
        self.assertTrue(api._prom_name("host.cpu.usage").startswith("host_cpu_usage_"))

    def test_rules_file_watch_reloads(self):
        import os
        from promenthus.rules import load_rules

        original = api.RULES_PATH.read_text(encoding="utf-8")
        try:
            data = json.loads(original)
            data.append(
                {
                    "name": "TestFileWatch",
                    "series": "test.watch.series",
                    "op": ">=",
                    "threshold": 1,
                    "for_seconds": 0,
                    "severity": "warning",
                    "summary": "",
                    "runbook": "",
                }
            )
            api.RULES_PATH.write_text(json.dumps(data), encoding="utf-8")
            st = api.RULES_PATH.stat()
            os.utime(api.RULES_PATH, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            self.server.app.monitoring._check_config_reload()
            _, active = self.request("/api/alerts/active")
            self.assertIn("TestFileWatch", [r["name"] for r in active["rules"]])
        finally:
            api.RULES_PATH.write_text(original, encoding="utf-8")
            st = api.RULES_PATH.stat()
            os.utime(api.RULES_PATH, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            self.server.app.monitoring._check_config_reload()
            self.server.app.monitoring.update_rules(load_rules())

    def test_duplicate_rule_names_rejected_on_load(self):
        from promenthus.rules import load_rules

        path = api.RULES_PATH.with_suffix(".dup-test.json")
        try:
            rule = {
                "name": "DupRule",
                "series": "test.dup.series",
                "op": ">=",
                "threshold": 1,
                "for_seconds": 0,
                "severity": "warning",
                "summary": "",
                "runbook": "",
            }
            path.write_text(json.dumps([rule, rule]), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_rules(path)
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    # ---------- review pass regressions ----------

    def test_processes_memory_sort_is_globally_descending(self):
        status, body = self.request("/api/processes?limit=10&sort=memory")
        self.assertEqual(status, 200)
        procs = body["processes"]
        self.assertLessEqual(len(procs), 10)
        for i in range(1, len(procs)):
            self.assertGreaterEqual(procs[i - 1]["mem_bytes"], procs[i]["mem_bytes"])

    def test_alerts_routed_counter_only_counts_matched_alerts(self):
        from promenthus.router import Receiver, Router

        saved_router = self.server.app.router
        try:
            self.server.app.router = Router([Receiver("only-critical", {"severity": "critical"})])
            with self.server.app.stats_lock:
                before = self.server.app.stats["alerts_routed"]
            status, body = self.request("/api/alerts", "POST", {"labels": {"severity": "info"}})
            self.assertEqual(status, 200)
            self.assertFalse(body["results"][0]["routed"])
            with self.server.app.stats_lock:
                after_unmatched = self.server.app.stats["alerts_routed"]
            self.assertEqual(after_unmatched, before)

            status, _ = self.request("/api/alerts", "POST", {"labels": {"severity": "critical"}})
            self.assertEqual(status, 200)
            with self.server.app.stats_lock:
                after_matched = self.server.app.stats["alerts_routed"]
            self.assertEqual(after_matched, before + 1)
        finally:
            self.server.app.router = saved_router

    def test_delete_closes_connection_without_desync(self):
        import socket

        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        try:
            s.sendall(
                b"DELETE /api/silences/NoSuchRule HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\n\r\n"
                b"garbage"
                b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
            )
            data = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertEqual(data.count(b"HTTP/1.1"), 1, data[:200])
        finally:
            s.close()

    def test_binding_env_core_path_override(self):
        import os
        from promenthus.binding import load_core

        dll = REPO_ROOT / "build" / "promenthus-core.dll"
        if not dll.is_file():
            self.skipTest("dll not in build/")
        saved = os.environ.get("PROMENTHUS_CORE_PATH")
        try:
            os.environ["PROMENTHUS_CORE_PATH"] = str(dll)
            c = load_core()
            self.assertTrue(c.version().startswith("promenthus-core"))
        finally:
            if saved is None:
                os.environ.pop("PROMENTHUS_CORE_PATH", None)
            else:
                os.environ["PROMENTHUS_CORE_PATH"] = saved


if __name__ == "__main__":
    unittest.main()
