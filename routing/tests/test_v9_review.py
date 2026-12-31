import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus import api, server as server_mod, simulator
from promenthus.binding import load_isolated_core


def _post_json(port, path, body, extra_headers=None):
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=json.dumps(body), headers=headers)
    res = conn.getresponse()
    raw = res.read()
    status = res.status
    conn.close()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {}
    return status, data


def _get(port, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers=headers or {})
    res = conn.getresponse()
    data = json.loads(res.read() or b"{}")
    status = res.status
    conn.close()
    return status, data


class OriginAndHealthzTests(unittest.TestCase):
    def test_host_header_same_origin_and_allowed_origins(self):
        srv = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:", allowed_origins=["https://ops.example.com"])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        try:
            # Explicit allowed_origins match (mismatched Host)
            st, _ = _post_json(port, "/api/samples", {"name": "origin.ok1", "value": 1}, {"Origin": "https://ops.example.com", "Host": f"127.0.0.1:{port}"})
            self.assertEqual(st, 200)

            # Host-header same-origin over HTTPS (reverse proxy preserving Host)
            st, _ = _post_json(port, "/api/samples", {"name": "origin.ok2", "value": 2}, {"Origin": "https://monitor.example.com", "Host": "monitor.example.com"})
            self.assertEqual(st, 200)

            # Host-header same-origin with LAN IP (Docker/LAN access)
            st, _ = _post_json(port, "/api/samples", {"name": "origin.ok3", "value": 3}, {"Origin": f"http://192.168.1.50:{port}", "Host": f"192.168.1.50:{port}"})
            self.assertEqual(st, 200)

            # Mismatched Host + non-allowed Origin is rejected
            st, _ = _post_json(port, "/api/samples", {"name": "origin.bad", "value": 4}, {"Origin": "https://monitor.example.com", "Host": f"127.0.0.1:{port}"})
            self.assertEqual(st, 403)

            # Cross-port loopback CSRF still rejected
            st, _ = _post_json(port, "/api/samples", {"name": "origin.bad2", "value": 5}, {"Origin": f"http://127.0.0.1:{port + 1}", "Host": f"127.0.0.1:{port}"})
            self.assertEqual(st, 403)

            # Non-http scheme Origin rejected
            st, _ = _post_json(port, "/api/samples", {"name": "origin.bad3", "value": 6}, {"Origin": f"file://127.0.0.1:{port}", "Host": f"127.0.0.1:{port}"})
            self.assertEqual(st, 403)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_allowed_origins_from_env(self):
        old = os.environ.get("PROMENTHUS_ALLOWED_ORIGINS")
        os.environ["PROMENTHUS_ALLOWED_ORIGINS"] = "https://env-proxy.example.net, https://second.example/"
        try:
            srv = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:")
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                st, _ = _post_json(srv.server_address[1], "/api/samples", {"name": "env.origin", "value": 1}, {"Origin": "https://env-proxy.example.net"})
                self.assertEqual(st, 200)
                self.assertIn("https://second.example", srv.app.allowed_origins)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            if old is None:
                os.environ.pop("PROMENTHUS_ALLOWED_ORIGINS", None)
            else:
                os.environ["PROMENTHUS_ALLOWED_ORIGINS"] = old

    def test_healthz_public_without_token_api_health_still_protected(self):
        srv = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:", token="topsecret")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        try:
            st, body = _get(port, "/healthz")
            self.assertEqual(st, 200)
            self.assertEqual(set(body.keys()), {"status"})
            self.assertEqual(body["status"], "ok")

            st, _ = _get(port, "/api/health")
            self.assertEqual(st, 401)
            st, body = _get(port, "/api/health", headers={"X-Promenthus-Token": "topsecret"})
            self.assertEqual(st, 200)
            self.assertIn("collector_enabled", body)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_module_split_and_reexports(self):
        self.assertIs(api.Handler, server_mod.Handler)
        self.assertIs(api.AppState, server_mod.AppState)
        self.assertTrue(callable(simulator.spawn_cpu_burner))
        self.assertTrue(callable(api._prom_name))


class IsolatedServerCoreTests(unittest.TestCase):
    def test_two_servers_have_independent_series_namespaces(self):
        s1 = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:")
        s2 = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:")
        threading.Thread(target=s1.serve_forever, daemon=True).start()
        threading.Thread(target=s2.serve_forever, daemon=True).start()
        try:
            self.assertIsNot(s1.app.core._ctx, s2.app.core._ctx)
            _post_json(s1.server_address[1], "/api/samples", {"name": "isolated.srv.one", "value": 11})
            _post_json(s2.server_address[1], "/api/samples", {"name": "isolated.srv.two", "value": 22})

            _, b1 = _get(s1.server_address[1], "/api/series?q=isolated.srv.")
            _, b2 = _get(s2.server_address[1], "/api/series?q=isolated.srv.")
            names1 = [s["name"] for s in b1["series"]]
            names2 = [s["name"] for s in b2["series"]]
            self.assertIn("isolated.srv.one", names1)
            self.assertNotIn("isolated.srv.two", names1)
            self.assertIn("isolated.srv.two", names2)
            self.assertNotIn("isolated.srv.one", names2)
        finally:
            s1.shutdown()
            s1.server_close()
            s2.shutdown()
            s2.server_close()


class NetworkAndMountTelemetryTests(unittest.TestCase):
    def test_host_stats_network_and_mount_fields(self):
        core = load_isolated_core()
        try:
            h1 = core.host_stats()
            self.assertIn("net_rx_bps", h1)
            self.assertIn("net_tx_bps", h1)
            self.assertGreaterEqual(h1["net_rx_bps"], 0)
            self.assertGreaterEqual(h1["net_tx_bps"], 0)
            time.sleep(0.15)
            h2 = core.host_stats()
            self.assertGreaterEqual(h2["net_rx_bps"], 0)
        finally:
            core.close()

    def test_collector_ingests_network_series_and_disk_path_label(self):
        from promenthus.binding import load_core
        from promenthus.collector import Monitoring
        from promenthus.router import Router

        core = load_isolated_core()
        m = Monitoring(core, Router(), interval=0.5)
        try:
            m._warmup = 0
            m.tick()
            self.assertIsNotNone(core.query_last("host.net.rx.bps"))
            self.assertIsNotNone(core.query_last("host.net.tx.bps"))
            snap = m.host_snapshot()
            self.assertIn("disk_path", snap)
            self.assertIsInstance(snap["disk_path"], str)
            self.assertTrue(snap["disk_path"])
        finally:
            m.stop()
            core.close()

    def test_promethus_disk_path_env_honored_in_fresh_process(self):
        env = dict(os.environ, PROMENTHUS_DISK_PATH=tempfile.gettempdir())
        script = (
            "from promenthus.binding import load_core;"
            "c=load_core();h=c.host_stats();"
            "print(h['disk_total_bytes'], h['disk_percent'])"
        )
        res = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        total_str, _pct_str = res.stdout.strip().split()[:2]
        self.assertGreater(int(total_str), 0)


if __name__ == "__main__":
    unittest.main()
