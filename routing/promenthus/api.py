"""Promenthus HTTP API: JSON endpoints backed by the C core, plus static UI serving."""

import argparse
import hmac
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger("promenthus.api")

from . import __version__
from .analysis import percentile
from .binding import CoreError, REPO_ROOT, load_core
from .collector import Monitoring, PersistenceError
from .rules import RULES_PATH, build_rule, dump_rules, rule_to_dict
from .router import Router
from .store import ArchivedBucketError, DEFAULT_DB_PATH, Store

UI_DIST = (REPO_ROOT / "ui" / "dist").resolve()
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_QUERY_LIMIT = 4096
MAX_SAMPLES_PER_REQUEST = 50_000
MAX_SERIES_PAGE = 5000
DEFAULT_SERIES_LIMIT = 500
MAX_THREADS = 256
REQUEST_TIMEOUT = 15

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

_BUSY = b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"

SERIES_NAME_RE = re.compile(r"^[A-Za-z_:][A-Za-z0-9_.:-]{0,127}$")

SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
    ),
)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class AppState:
    """Per-server state container — supports independent server instances without shared globals."""

    def __init__(self, enable_simulate=True):
        self.core = None
        self.router = None
        self.monitoring = None
        self.store = None
        self.token = None
        self.stats = {"samples_ingested": 0, "alerts_routed": 0}
        self.stats_lock = threading.Lock()
        self.rules_lock = threading.Lock()
        self.sim_lock = threading.Lock()
        self.sim_active = {"cpu": False, "io": False}
        self.series_cache = {"count": -1, "names": []}
        self.series_cache_lock = threading.Lock()
        self.metrics_cache = {"at": 0.0, "body": b""}
        self.metrics_cache_lock = threading.Lock()
        self.start_time = time.time()
        self.enable_simulate = enable_simulate

    def bump_stats(self, key, amount):
        with self.stats_lock:
            self.stats[key] += amount

    def read_counters(self):
        with self.stats_lock:
            return dict(self.stats)

    def all_series_names(self):
        count = self.core.series_count()
        with self.series_cache_lock:
            if self.series_cache["count"] != count:
                self.series_cache["names"] = self.core.series()
                self.series_cache["count"] = count
            return self.series_cache["names"]


def _error(message, status=400):
    return {"error": message}, status


def _prom_name(name):
    clean = re.sub(r"[^a-zA-Z0-9_:]", "_", name)
    if not clean or not re.match(r"[a-zA-Z_:]", clean[0]):
        clean = "m_" + clean
    if clean != name:
        clean = f"{clean}_{zlib.crc32(name.encode('utf-8')) & 0xFFFFFFFF:08x}"
    return clean


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 128
    daemon_threads = True
    app = None
    monitoring = None
    store = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sem = threading.BoundedSemaphore(MAX_THREADS)

    def process_request(self, request, client_address):
        if not self._sem.acquire(blocking=False):
            try:
                request.sendall(_BUSY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()

    def service_actions(self):
        super().service_actions()
        mon = self.app.monitoring if self.app is not None else self.monitoring
        if mon is not None and not mon.enabled:
            mon.maintenance()

    def server_close(self):
        app = self.app
        mon = app.monitoring if app is not None else self.monitoring
        store = app.store if app is not None else self.store
        if mon is not None:
            mon.stop()
        if store is not None:
            try:
                if app is not None:
                    store.save_meta("stats", app.read_counters())
            except Exception:
                pass
            store.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT
    server_version = "promenthus"
    sys_version = ""

    @property
    def app(self):
        return self.server.app

    def version_string(self):
        return self.server_version

    def _send_common_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)

    def _send_json(self, obj, status=200):
        try:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
        except ValueError:
            body = b'{"error": "internal serialization error"}'
            status = 500
        self.send_response(status)
        self._send_common_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, rel_path, head_only=False):
        if rel_path in ("", "/"):
            rel_path = "/index.html"
        target = (UI_DIST / rel_path.lstrip("/")).resolve()
        if not target.is_relative_to(UI_DIST) or not target.is_file():
            self._send_json({"error": "not found"}, 404)
            return
        stat = target.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self._send_common_headers()
            self.send_header("ETag", etag)
            self.end_headers()
            return
        body = target.read_bytes()
        self.send_response(200)
        self._send_common_headers()
        self.send_header("ETag", etag)
        self.send_header("Content-Type", CONTENT_TYPES.get(target.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _authorized(self):
        token = self.app.token
        if not token:
            return True
        supplied = self.headers.get("X-Promenthus-Token", "")
        return hmac.compare_digest(supplied, token)

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parts = urllib.parse.urlsplit(origin)
        port = self.server.server_address[1]
        return parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost") and parts.port == port

    def _read_json(self):
        """Returns (payload, error, status). Any rejection before the body is consumed
        closes the connection to avoid HTTP/1.1 keep-alive desync."""
        if not self._origin_ok():
            self.close_connection = True
            return None, "cross-origin requests are not allowed", 403
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            return None, "Content-Type must be application/json", 415
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return None, "chunked bodies are not supported", 400
        lengths = self.headers.get_all("Content-Length")
        if not lengths:
            length = 0
        elif len(lengths) > 1:
            self.close_connection = True
            return None, "duplicate Content-Length", 400
        else:
            try:
                length = int(lengths[0])
            except ValueError:
                self.close_connection = True
                return None, "invalid Content-Length", 400
        if length < 0:
            self.close_connection = True
            return None, "invalid Content-Length", 400
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            return None, f"body exceeds {MAX_BODY_BYTES} bytes", 413
        raw = self.rfile.read(length) if length > 0 else b""
        if len(raw) < length:
            self.close_connection = True
            return None, "incomplete body", 400
        try:
            return json.loads(raw), None, 200
        except json.JSONDecodeError as exc:
            return None, f"invalid JSON: {exc.msg}", 400

    # ---------- GET ----------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        app = self.app
        if (path == "/metrics" or path.startswith("/api/")) and not self._authorized():
            self._send_json({"error": "unauthorized"}, 401)
            return

        if path == "/api/health":
            self._get_health()
        elif path == "/api/version":
            self._send_json({"core": app.core.version(), "api": f"promenthus {__version__}"})
        elif path == "/api/stats":
            self._get_stats()
        elif path == "/api/host":
            if app.monitoring is not None:
                self._send_json(app.monitoring.host_snapshot())
            else:
                self._send_json({"interval_seconds": None, "collector_running": False, "stats": None})
        elif path == "/api/alerts/active":
            if app.monitoring is not None:
                self._send_json(app.monitoring.alert_state())
            else:
                self._send_json({"rules": [], "events": [], "deliveries": [], "anomalies": [], "silences": []})
        elif path == "/api/receivers":
            self._send_json(
                {
                    "receivers": [
                        {"name": r.name, "matchers": r.matchers, "webhook": r.webhook}
                        for r in app.router.receivers
                    ]
                }
            )
        elif path == "/api/processes":
            self._get_processes(query)
        elif path == "/api/suggest":
            self._get_suggest(query)
        elif path == "/api/silences":
            self._send_json({"silences": app.monitoring.silence_list() if app.monitoring else []})
        elif path == "/api/series":
            self._get_series(query)
        elif path == "/api/last":
            self._get_last(query)
        elif path == "/api/query":
            self._get_query(query)
        elif path == "/metrics":
            self._get_metrics()
        else:
            self._serve_static(path)

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/") or path == "/metrics":
            self.send_response(405)
            self._send_common_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._serve_static(path, head_only=True)

    def _get_health(self):
        body = {"status": "ok", "time": time.time()}
        mon = self.app.monitoring
        if mon is not None:
            h = mon.health()
            body.update(
                {
                    "collector_enabled": h["collector_enabled"],
                    "collector_running": h["collector_running"],
                    "last_tick_age_seconds": h["last_tick_age_seconds"],
                    "last_error": h["last_error"],
                    "persistence_failed": h["persistence_failed"],
                    "persistence_failures": h["persistence_failures"],
                }
            )
            if h["degraded"]:
                body["status"] = "degraded"
        self._send_json(body)

    def _get_stats(self):
        app = self.app
        self._send_json(
            {
                "series_count": app.core.series_count(),
                "samples_ingested": app.read_counters()["samples_ingested"],
                "counts_host_samples": True,
                "alerts_routed": app.read_counters()["alerts_routed"],
                "uptime_seconds": time.time() - app.start_time,
                "core_version": app.core.version(),
                "api_version": __version__,
            }
        )

    def _get_processes(self, query):
        app = self.app
        try:
            limit = int(query.get("limit", ["10"])[0])
        except ValueError:
            self._send_json(*_error("limit must be an integer"))
            return
        if limit <= 0 or limit > 50:
            self._send_json(*_error("limit must be between 1 and 50"))
            return
        sort = query.get("sort", ["cpu"])[0]
        if sort not in ("cpu", "memory"):
            self._send_json(*_error("sort must be 'cpu' or 'memory'"))
            return
        procs = app.core.top_processes(limit, sort_by_memory=(sort == "memory"))
        if procs is None:
            self._send_json(*_error("process telemetry unavailable", 503))
            return
        self._send_json({"processes": procs, "sort": sort})

    def _get_suggest(self, query):
        app = self.app
        series = query.get("series", [None])[0]
        if not series:
            self._send_json(*_error("missing series parameter"))
            return
        try:
            pct = float(query.get("percentile", ["95"])[0])
        except ValueError:
            self._send_json(*_error("percentile must be a number"))
            return
        if not math.isfinite(pct) or pct < 1 or pct > 99.9:
            self._send_json(*_error("percentile must be between 1 and 99.9"))
            return
        points = app.core.query_range(series, MAX_QUERY_LIMIT)
        if points is None:
            self._send_json(*_error(f"series '{series}' not found", 404))
            return
        value = percentile(points, pct)
        if value is None:
            self._send_json(*_error(f"series '{series}' has no points", 404))
            return
        self._send_json({"series": series, "percentile": pct, "value": value})

    def _get_series(self, query):
        app = self.app
        try:
            offset = int(query.get("offset", ["0"])[0])
            limit = int(query.get("limit", [str(DEFAULT_SERIES_LIMIT)])[0])
        except ValueError:
            self._send_json(*_error("offset and limit must be integers"))
            return
        if offset < 0 or limit <= 0 or limit > MAX_SERIES_PAGE:
            self._send_json(
                *_error(f"offset must be >= 0 and limit must be between 1 and {MAX_SERIES_PAGE}")
            )
            return
        q = query.get("q", [""])[0].lower()
        names = app.all_series_names()
        if q:
            names = [n for n in names if q in n.lower()]
        page = names[offset : offset + limit]
        series = [{"name": n, **(app.core.query_last(n) or {})} for n in page]
        self._send_json({"series": series, "total": len(names), "offset": offset, "limit": limit})

    def _get_last(self, query):
        name = query.get("name", [None])[0]
        if not name:
            self._send_json(*_error("missing name parameter"))
            return
        last = self.app.core.query_last(name)
        if last is None:
            self._send_json(*_error(f"series '{name}' not found", 404))
        else:
            self._send_json({"name": name, **last})

    def _get_query(self, query):
        name = query.get("name", [None])[0]
        if not name:
            self._send_json(*_error("missing name parameter"))
            return
        if "hours" in query or "since" in query:
            self._get_query_range(name, query)
            return
        try:
            limit = int(query.get("limit", [str(MAX_QUERY_LIMIT)])[0])
            if limit <= 0:
                raise ValueError
        except ValueError:
            self._send_json(*_error("limit must be a positive integer"))
            return
        points = self.app.core.query_range(name, min(limit, MAX_QUERY_LIMIT))
        if points is None:
            self._send_json(*_error(f"series '{name}' not found", 404))
        else:
            self._send_json({"name": name, "points": points})

    def _get_query_range(self, name, query):
        app = self.app
        now = time.time()
        if app.store is None:
            self._send_json(*_error("persistence store not available", 503))
            return
        try:
            max_points = int(query.get("max_points", ["240"])[0])
            if max_points < 10 or max_points > 2000:
                raise ValueError
        except ValueError:
            self._send_json(*_error("max_points must be an integer between 10 and 2000"))
            return
        try:
            if "hours" in query:
                hours = float(query["hours"][0])
                if not math.isfinite(hours) or hours <= 0 or hours > 720:
                    raise ValueError
                until_ts = now
                since_ts = now - hours * 3600
            else:
                since_ts = float(query["since"][0])
                if not math.isfinite(since_ts) or since_ts < 0 or since_ts >= now:
                    raise ValueError
                until_ts = now
        except (ValueError, KeyError):
            self._send_json(*_error("hours must be in (0, 720] or since a unix timestamp in (0, now)"))
            return
        points, source = app.store.range_query(name, since_ts, until_ts, max_points)
        if not points and app.core.query_last(name) is None:
            self._send_json(*_error(f"series '{name}' not found", 404))
            return
        self._send_json({"name": name, "points": points, "source": source, "count": len(points)})

    def _get_metrics(self):
        app = self.app
        now = time.time()
        with app.metrics_cache_lock:
            if now - app.metrics_cache["at"] > 1.0:
                app.metrics_cache["body"] = self._render_metrics()
                app.metrics_cache["at"] = now
            body = app.metrics_cache["body"]
        self.send_response(200)
        self._send_common_headers()
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _render_metrics(self):
        app = self.app
        lines = [
            "# HELP promenthus_series_count Number of active time series",
            "# TYPE promenthus_series_count gauge",
            f"promenthus_series_count {app.core.series_count()}",
        ]
        counters = app.read_counters()
        lines += [
            "# TYPE promenthus_samples_ingested_total counter",
            f"promenthus_samples_ingested_total {counters['samples_ingested']}",
            "# TYPE promenthus_alerts_routed_total counter",
            f"promenthus_alerts_routed_total {counters['alerts_routed']}",
        ]
        for name in app.all_series_names():
            last = app.core.query_last(name)
            if last is None:
                continue
            lines.append(f"{_prom_name(name)} {last['value']}")
        return ("\n".join(lines) + "\n").encode("utf-8")

    # ---------- POST ----------

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._authorized():
            self.close_connection = True
            self._send_json({"error": "unauthorized"}, 401)
            return
        if path == "/api/alerts":
            self._post_alerts()
        elif path == "/api/samples":
            self._post_samples()
        elif path == "/api/rules":
            self._post_rules()
        elif path == "/api/silences":
            self._post_silences()
        elif path == "/api/simulate":
            self._post_simulate()
        else:
            self.close_connection = True
            self._send_json(*_error("not found", 404))

    def do_PUT(self):
        parsed = urlparse(self.path)
        if not self._authorized():
            self.close_connection = True
            self._send_json({"error": "unauthorized"}, 401)
            return
        if parsed.path.startswith("/api/rules/"):
            self._put_rule(urllib.parse.unquote(parsed.path[len("/api/rules/"):]))
        else:
            self.close_connection = True
            self._send_json(*_error("not found", 404))

    def do_DELETE(self):
        self.close_connection = True
        parsed = urlparse(self.path)
        if not self._authorized():
            self._send_json({"error": "unauthorized"}, 401)
            return
        if not self._origin_ok():
            self._send_json(*_error("cross-origin requests are not allowed", 403))
            return
        if parsed.path.startswith("/api/rules/"):
            self._delete_rule(urllib.parse.unquote(parsed.path[len("/api/rules/"):]))
        elif parsed.path.startswith("/api/silences/"):
            self._delete_silence(urllib.parse.unquote(parsed.path[len("/api/silences/"):]))
        else:
            self._send_json(*_error("not found", 404))

    def _post_alerts(self):
        app = self.app
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        alerts = payload if isinstance(payload, list) else [payload]
        if not alerts or not all(isinstance(a, dict) for a in alerts):
            self._send_json(*_error("body must be an alert object or a non-empty list of alert objects"))
            return
        try:
            results = [app.router.route(a) for a in alerts]
        except ValueError as exc:
            self._send_json(*_error(str(exc)))
            return
        app.bump_stats("alerts_routed", sum(1 for r in results if r["routed"]))
        self._send_json({"results": results})

    def _post_samples(self):
        app = self.app
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        items = payload if isinstance(payload, list) else [payload]
        if not items:
            self._send_json(*_error("body must be a sample object or a non-empty list of sample objects"))
            return
        if len(items) > MAX_SAMPLES_PER_REQUEST:
            self._send_json(
                *_error(f"batch exceeds {MAX_SAMPLES_PER_REQUEST} samples per request", 413)
            )
            return
        samples = []
        now = int(time.time())
        for item in items:
            if not isinstance(item, dict):
                self._send_json(*_error("each sample must be an object with name and value"))
                return
            name = item.get("name")
            value = item.get("value")
            ts = item.get("ts", now)
            if not isinstance(name, str) or not SERIES_NAME_RE.match(name):
                self._send_json(
                    *_error("sample.name must match [A-Za-z_:][A-Za-z0-9_.:-]{0,127}")
                )
                return
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                self._send_json(*_error("sample.value must be a number"))
                return
            try:
                fvalue = float(value)
            except OverflowError:
                self._send_json(*_error("sample.value is out of range"))
                return
            if not math.isfinite(fvalue):
                self._send_json(*_error("sample.value must be finite"))
                return
            if isinstance(ts, bool) or not isinstance(ts, int):
                self._send_json(*_error("sample.ts must be an integer (unix seconds)"))
                return
            if ts < 0 or ts > now + 86400:
                self._send_json(*_error("sample.ts must be between 0 and one day in the future"))
                return
            samples.append((name, fvalue, ts))
        mon = app.monitoring
        if mon is None:
            self._send_json(*_error("ingest pipeline not available", 503))
            return
        try:
            ingested = mon.ingest(samples)
        except ArchivedBucketError as exc:
            self._send_json(*_error(str(exc), 409))
            return
        except PersistenceError as exc:
            self._send_json(*_error(str(exc), 503))
            return
        except CoreError as exc:
            self._send_json(*_error(str(exc), 507))
            return
        try:
            mon.evaluate_now()
        except Exception:
            logger.exception("rule evaluation after ingest failed")
        self._send_json({"ingested": ingested})

    # ---------- rules CRUD ----------

    def _post_rules(self):
        app = self.app
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        try:
            rule = build_rule(payload)
        except ValueError as exc:
            self._send_json(*_error(str(exc)))
            return
        with app.rules_lock:
            rules = app.monitoring.engine.rules
            if any(r.name == rule.name for r in rules):
                self._send_json(*_error(f"rule '{rule.name}' already exists", 409))
                return
            new_rules = list(rules) + [rule]
            dump_rules(new_rules)
            app.monitoring.update_rules(new_rules)
        self._send_json({"rule": rule_to_dict(rule)}, 201)

    def _put_rule(self, name):
        app = self.app
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        if not isinstance(payload, dict):
            self._send_json(*_error("rule must be an object"))
            return
        data = dict(payload)
        data["name"] = name
        try:
            rule = build_rule(data)
        except ValueError as exc:
            self._send_json(*_error(str(exc)))
            return
        with app.rules_lock:
            rules = app.monitoring.engine.rules
            idx = next((i for i, r in enumerate(rules) if r.name == name), None)
            if idx is None:
                self._send_json(*_error(f"rule '{name}' not found", 404))
                return
            new_rules = list(rules)
            new_rules[idx] = rule
            dump_rules(new_rules)
            app.monitoring.update_rules(new_rules)
        self._send_json({"rule": rule_to_dict(rule)})

    def _delete_rule(self, name):
        app = self.app
        with app.rules_lock:
            rules = app.monitoring.engine.rules
            new_rules = [r for r in rules if r.name != name]
            if len(new_rules) == len(rules):
                self._send_json(*_error(f"rule '{name}' not found", 404))
                return
            dump_rules(new_rules)
            app.monitoring.update_rules(new_rules)
        self._send_json({"deleted": name})

    # ---------- silences ----------

    def _post_silences(self):
        app = self.app
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        if not isinstance(payload, dict):
            self._send_json(*_error("body must be an object with rule and minutes"))
            return
        rule = payload.get("rule")
        minutes = payload.get("minutes", 15)
        if not isinstance(rule, str) or not any(r.name == rule for r in app.monitoring.engine.rules):
            self._send_json(*_error(f"rule '{rule}' not found", 404))
            return
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not (1 <= float(minutes) <= 1440):
            self._send_json(*_error("minutes must be between 1 and 1440"))
            return
        until = time.time() + float(minutes) * 60
        app.monitoring.set_silence(rule, until)
        self._send_json({"rule": rule, "until": until}, 201)

    def _delete_silence(self, name):
        self.app.monitoring.clear_silence(name)
        self._send_json({"cleared": name})

    # ---------- load simulator ----------

    def _post_simulate(self):
        app = self.app
        if not app.enable_simulate:
            self.close_connection = True
            self._send_json(*_error("load simulator is disabled (pass --enable-simulate to enable)", 403))
            return
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        if not isinstance(payload, dict):
            self._send_json(*_error("body must be an object"))
            return
        kind = payload.get("kind")
        if kind not in ("cpu", "io"):
            self._send_json(*_error("kind must be 'cpu' or 'io'"))
            return
        seconds = payload.get("seconds", 10)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not (1 <= float(seconds) <= 60):
            self._send_json(*_error("seconds must be between 1 and 60"))
            return
        seconds = float(seconds)
        intensity = payload.get("intensity", 1)
        if isinstance(intensity, bool) or not isinstance(intensity, (int, float)) or not (0 < float(intensity) <= 1):
            self._send_json(*_error("intensity must be in (0, 1]"))
            return
        intensity = float(intensity)
        with app.sim_lock:
            if app.sim_active[kind]:
                self._send_json(*_error(f"a {kind} simulation is already running", 409))
                return
            app.sim_active[kind] = True
        try:
            if kind == "cpu":
                cores = os.cpu_count() or 2
                workers = max(1, min(int(round(cores * intensity)), 8))
                procs = [_spawn_cpu_burner(seconds) for _ in range(workers)]
                threading.Thread(target=_reap, args=(app, "cpu", procs), daemon=True).start()
                self._send_json({"started": "cpu", "seconds": seconds, "workers": workers})
            else:
                threading.Thread(target=_io_burner, args=(app, seconds, intensity), daemon=True).start()
                self._send_json({"started": "io", "seconds": seconds})
        except Exception as exc:
            with app.sim_lock:
                app.sim_active[kind] = False
            self._send_json(*_error(f"failed to start simulation: {exc}", 500))

    def log_message(self, fmt, *args):
        print(f"[api] {self.address_string()} {fmt % args}")


def _spawn_cpu_burner(seconds):
    code = f"import time\nend = time.time() + {seconds}\nwhile time.time() < end:\n    pass"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [sys.executable, "-c", code],
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _reap(app, kind, procs):
    try:
        for p in procs:
            p.wait()
    finally:
        with app.sim_lock:
            app.sim_active[kind] = False


def _io_burner(app, seconds, intensity):
    path = os.path.join(tempfile.gettempdir(), f"promenthus-sim-{os.getpid()}.bin")
    chunk = os.urandom(int(1024 * 1024 * max(0.1, intensity)))
    end = time.time() + seconds
    try:
        while time.time() < end:
            with open(path, "wb") as f:
                f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            with open(path, "rb") as f:
                f.read()
    except OSError:
        pass
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
        with app.sim_lock:
            app.sim_active["io"] = False


def create_server(
    host="127.0.0.1",
    port=8300,
    interval=2.0,
    collector=True,
    token=None,
    db_path=None,
    enable_simulate=None,
):
    if enable_simulate is None:
        enable_simulate = host in LOOPBACK_HOSTS
    state = AppState(enable_simulate=enable_simulate)
    state.core = load_core()
    state.router = Router.from_config()
    state.token = token
    resolved_db = db_path or os.environ.get("PROMENTHUS_DB_PATH") or str(DEFAULT_DB_PATH)
    state.store = Store(resolved_db)
    try:
        state.store.restore_series(state.core)
    except Exception:
        logger.exception("restoring series from SQLite failed")
    saved_stats = state.store.load_meta("stats") or {}
    if isinstance(saved_stats, dict) and saved_stats:
        with state.stats_lock:
            for key in ("samples_ingested", "alerts_routed"):
                if isinstance(saved_stats.get(key), (int, float)):
                    state.stats[key] = int(saved_stats[key])
    state.monitoring = Monitoring(
        state.core,
        state.router,
        interval=interval,
        stats_bump=state.bump_stats,
        store=state.store,
        stats_provider=state.read_counters,
    )
    server = Server((host, port), Handler)
    server.app = state
    server.monitoring = state.monitoring
    server.store = state.store
    if collector:
        state.monitoring.start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="promenthus-api", description="Promenthus HTTP API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8300)
    parser.add_argument("--interval", type=float, default=2.0, help="host collector interval in seconds")
    parser.add_argument("--no-collector", action="store_true", help="disable the host collector")
    parser.add_argument("--token", default=os.environ.get("PROMENTHUS_TOKEN"), help="API token (or PROMENTHUS_TOKEN)")
    parser.add_argument("--db-path", default=os.environ.get("PROMENTHUS_DB_PATH"), help="SQLite database path")
    parser.add_argument(
        "--enable-simulate",
        action="store_true",
        default=os.environ.get("PROMENTHUS_ENABLE_SIMULATE", "").lower() in ("1", "true", "yes"),
        help="enable the load simulator (required on non-loopback binds)",
    )
    args = parser.parse_args(argv)

    if args.host not in LOOPBACK_HOSTS and not args.token:
        print("WARNING: binding to a non-loopback address without --token exposes the API to the network")

    server = create_server(
        args.host,
        args.port,
        interval=args.interval,
        collector=not args.no_collector,
        token=args.token,
        db_path=args.db_path,
        enable_simulate=True if args.enable_simulate else None,
    )
    print(f"promenthus api listening on http://{args.host}:{server.server_address[1]}")
    print(f"core: {server.app.core.version()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
