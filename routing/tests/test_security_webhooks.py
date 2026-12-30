import hashlib
import hmac
import http.client
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus import api
from promenthus.collector import Monitoring
from promenthus.router import Receiver, Router
from promenthus.webhooks import sign_body, validate_webhook_url


def _event(name="SSRFTest"):
    return {
        "rule": name,
        "series": "ssrf.test",
        "severity": "critical",
        "summary": "security test",
        "runbook": "",
        "value": 1.0,
        "op": ">=",
        "threshold": 0.0,
        "ts": 1.0,
    }


class WebhookSSRFTest(unittest.TestCase):
    def _monitoring(self):
        from promenthus.binding import load_core

        m = Monitoring(load_core(), Router(), retry_base_delay=0.01)
        return m

    def test_rejects_non_http_schemes(self):
        for url in (
            "file:///etc/passwd",
            "ftp://example.com/hook",
            "gopher://127.0.0.1:6379/_PING",
            "not-a-url",
            "http:///no-host",
            "http://user:pass@example.com/hook",
        ):
            with self.assertRaises(ValueError, msg=url):
                validate_webhook_url(url, resolve_dns=False)
        # Router config load also rejects non-http webhook URLs
        import tempfile

        tmp = Path(tempfile.mkdtemp()) / "receivers.json"
        try:
            tmp.write_text(json.dumps([{"name": "bad", "webhook": "file:///etc/passwd"}]), encoding="utf-8")
            with self.assertRaises(ValueError):
                Router.from_config(tmp)
        finally:
            tmp.unlink(missing_ok=True)
            tmp.parent.rmdir()

    def test_blocks_cloud_metadata_and_link_local_ips(self):
        for url in (
            "http://169.254.169.254/latest/meta-data",
            "http://169.254.170.2/v2/metadata",
            "http://[fe80::1]/hook",
            "http://[::ffff:169.254.169.254]/latest",
            "http://0.0.0.0/",
        ):
            with self.assertRaises(ValueError, msg=url):
                validate_webhook_url(url, resolve_dns=False)

        m = self._monitoring()
        try:
            m._deliver_webhook("http://169.254.169.254/latest", _event(), "")
            entry = m._deliveries[0]
            self.assertTrue(entry["dead_letter"])
            self.assertIn("blocked webhook URL", entry["error"])
            self.assertLessEqual(entry["attempts"], 1)
        finally:
            m.stop()

    def test_strict_private_mode_blocks_loopback_and_rfc1918(self):
        old = os.environ.get("PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS")
        os.environ["PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS"] = "1"
        try:
            for url in ("http://127.0.0.1:8080/h", "http://10.1.2.3/h", "http://192.168.1.5/h", "http://172.16.0.9/h"):
                with self.assertRaises(ValueError):
                    validate_webhook_url(url, resolve_dns=True)
        finally:
            if old is None:
                os.environ.pop("PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS", None)
            else:
                os.environ["PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS"] = old

    def test_redirects_are_not_followed(self):
        landed = []

        class Target(BaseHTTPRequestHandler):
            def do_POST(self):
                landed.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        target_srv = ThreadingHTTPServer(("127.0.0.1", 0), Target)
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_srv.server_address[1]}/landed")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=redir_srv.serve_forever, daemon=True).start()
        m = self._monitoring()
        try:
            url = f"http://127.0.0.1:{redir_srv.server_address[1]}/start"
            m._deliver_webhook(url, _event(), "")
            entry = m._deliveries[0]
            self.assertTrue(entry["dead_letter"])
            self.assertIn("redirect blocked", entry["error"])
            self.assertEqual(landed, [])  # target was never contacted
        finally:
            m.stop()
            redir_srv.shutdown()
            redir_srv.server_close()
            target_srv.shutdown()
            target_srv.server_close()

    def test_hmac_signature_header(self):
        received = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                received.append((body, self.headers.get("X-Promenthus-Signature")))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        m = self._monitoring()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/signed"
            m._deliver_webhook(url, _event(), "s3cr3t")
            self.assertFalse(m._deliveries[0]["dead_letter"])
            self.assertEqual(len(received), 1)
            body, sig = received[0]
            expected = "sha256=" + hmac.new(b"s3cr3t", body, hashlib.sha256).hexdigest()
            self.assertEqual(sig, expected)
            self.assertEqual(sig, sign_body(body, "s3cr3t"))
        finally:
            m.stop()
            srv.shutdown()
            srv.server_close()


class ApiStateAndSimulateTest(unittest.TestCase):
    def _post(self, port, path, body, headers=None):
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST", headers=h
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_simulate_disabled_when_flag_off_and_non_loopback_default(self):
        srv = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:", enable_simulate=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertEqual(self._post(srv.server_address[1], "/api/simulate", {"kind": "cpu", "seconds": 1}), 403)
        finally:
            srv.shutdown()
            srv.server_close()

        # Non-loopback binding defaults simulator off
        srv2 = api.create_server("0.0.0.0", 0, collector=False, db_path=":memory:")
        try:
            self.assertFalse(srv2.app.enable_simulate)
        finally:
            srv2.server_close()

    def test_appstate_isolation_between_servers(self):
        s1 = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:", token="token-alpha")
        s2 = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:", token="token-beta")
        threading.Thread(target=s1.serve_forever, daemon=True).start()
        threading.Thread(target=s2.serve_forever, daemon=True).start()
        try:
            self.assertIsNot(s1.app, s2.app)
            self.assertIsNot(s1.app.stats, s2.app.stats)

            def stats_status(port, token):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/stats", headers={"X-Promenthus-Token": token} if token else {})
                r = conn.getresponse()
                r.read()
                conn.close()
                return r.status

            p1, p2 = s1.server_address[1], s2.server_address[1]
            self.assertEqual(stats_status(p1, "token-alpha"), 200)
            self.assertEqual(stats_status(p1, "token-beta"), 401)
            self.assertEqual(stats_status(p2, "token-beta"), 200)
            self.assertEqual(stats_status(p2, "token-alpha"), 401)
        finally:
            s1.shutdown()
            s1.server_close()
            s2.shutdown()
            s2.server_close()

    def test_delete_rejects_cross_origin(self):
        srv = api.create_server("127.0.0.1", 0, collector=False, db_path=":memory:")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request(
                "DELETE",
                "/api/silences/None",
                headers={"Origin": "https://evil.example"},
            )
            r = conn.getresponse()
            r.read()
            conn.close()
            self.assertEqual(r.status, 403)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_isolated_c_context_via_python(self):
        from promenthus.binding import load_core, load_isolated_core

        iso = load_isolated_core()
        shared = load_core()
        try:
            self.assertEqual(iso.series_count(), 0)
            iso.ingest_batch([("iso.py.only", 42.5, 1000)])
            self.assertEqual(iso.series_count(), 1)
            self.assertEqual(iso.query_last("iso.py.only")["value"], 42.5)
            self.assertIsNone(shared.query_last("iso.py.only"))  # shared global untouched
        finally:
            iso.close()
        iso2 = load_isolated_core()
        self.assertEqual(iso2.series_count(), 0)
        iso2.close()


import urllib.error
import urllib.request

if __name__ == "__main__":
    unittest.main()
