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

core = None
router = None
monitoring = None
store = None
api_token = None
start_time = time.time()
_stats = {"samples_ingested": 0, "alerts_routed": 0}
_stats_lock = threading.Lock()
_rules_lock = threading.Lock()
_sim_lock = threading.Lock()
_sim_active = {"cpu": False, "io": False}
_series_cache = {"count": -1, "names": []}
_series_cache_lock = threading.Lock()
_metrics_cache = {"at": 0.0, "body": b""}
_metrics_cache_lock = threading.Lock()


def _all_series_names():
    count = core.series_count()
    with _series_cache_lock:
        if _series_cache["count"] != count:
            _series_cache["names"] = core.series()
            _series_cache["count"] = count
        return _series_cache["names"]


def _prom_name(name):
    clean = re.sub(r"[^a-zA-Z0-9_:]", "_", name)
    if not clean or not re.match(r"[a-zA-Z_:]", clean[0]):
        clean = "m_" + clean
    if clean != name:
        clean = f"{clean}_{zlib.crc32(name.encode('utf-8')) & 0xFFFFFFFF:08x}"
    return clean


def _bump(key, amount):
    with _stats_lock:
        _stats[key] += amount


def _read_counters():
    with _stats_lock:
        return dict(_stats)


def _error(message, status=400):
    return {"error": message}, status


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 128
    daemon_threads = True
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
        if self.monitoring is not None and not self.monitoring.enabled:
            self.monitoring.maintenance()

    def server_close(self):
        if self.monitoring is not None:
            self.monitoring.stop()
        if self.store is not None:
            try:
                self.store.save_meta("stats", _read_counters())
            except Exception:
                pass
            self.store.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT
    server_version = "promenthus"
    sys_version = ""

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
        if not api_token:
            return True
        supplied = self.headers.get("X-Promenthus-Token", "")
        return hmac.compare_digest(supplied, api_token)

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
        if (path == "/metrics" or path.startswith("/api/")) and not self._authorized():
            self._send_json({"error": "unauthorized"}, 401)
            return

        if path == "/api/health":
            self._get_health()
        elif path == "/api/version":
            self._send_json({"core": core.version(), "api": f"promenthus {__version__}"})
        elif path == "/api/stats":
            self._get_stats()
        elif path == "/api/host":
            if monitoring is not None:
                self._send_json(monitoring.host_snapshot())
            else:
                self._send_json({"interval_seconds": None, "collector_running": False, "stats": None})
        elif path == "/api/alerts/active":
            if monitoring is not None:
                self._send_json(monitoring.alert_state())
            else:
                self._send_json({"rules": [], "events": [], "deliveries": [], "anomalies": [], "silences": []})
        elif path == "/api/receivers":
            self._send_json(
                {"receivers": [{"name": r.name, "matchers": r.matchers, "webhook": r.webhook} for r in router.receivers]}
            )
        elif path == "/api/processes":
            self._get_processes(query)
        elif path == "/api/suggest":
            self._get_suggest(query)
        elif path == "/api/silences":
            self._send_json({"silences": monitoring.silence_list() if monitoring else []})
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
        if monitoring is not None:
            h = monitoring.health()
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
        with _stats_lock:
            counters = dict(_stats)
        self._send_json(
            {
                "series_count": core.series_count(),
                "samples_ingested": counters["samples_ingested"],
                "counts_host_samples": True,
                "alerts_routed": counters["alerts_routed"],
                "uptime_seconds": time.time() - start_time,
                "core_version": core.version(),
                "api_version": __version__,
            }
        )

    def _get_processes(self, query):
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
        procs = core.top_processes(limit, sort_by_memory=(sort == "memory"))
        if procs is None:
            self._send_json(*_error("process telemetry unavailable", 503))
            return
        self._send_json({"processes": procs, "sort": sort})

    def _get_suggest(self, query):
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
        points = core.query_range(series, MAX_QUERY_LIMIT)
        if points is None:
            self._send_json(*_error(f"series '{series}' not found", 404))
            return
        value = percentile(points, pct)
        if value is None:
            self._send_json(*_error(f"series '{series}' has no points", 404))
            return
        self._send_json({"series": series, "percentile": pct, "value": value})

    def _get_series(self, query):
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
        names = _all_series_names()
        if q:
            names = [n for n in names if q in n.lower()]
        page = names[offset : offset + limit]
        series = [{"name": n, **(core.query_last(n) or {})} for n in page]
        self._send_json({"series": series, "total": len(names), "offset": offset, "limit": limit})

    def _get_last(self, query):
        name = query.get("name", [None])[0]
        if not name:
            self._send_json(*_error("missing name parameter"))
            return
        last = core.query_last(name)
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
        points = core.query_range(name, min(limit, MAX_QUERY_LIMIT))
        if points is None:
            self._send_json(*_error(f"series '{name}' not found", 404))
        else:
            self._send_json({"name": name, "points": points})

    def _get_query_range(self, name, query):
        now = time.time()
        if store is None:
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
        points, source = store.range_query(name, since_ts, until_ts, max_points)
        if not points and core.query_last(name) is None:
            self._send_json(*_error(f"series '{name}' not found", 404))
            return
        self._send_json(
            {"name": name, "points": points, "source": source, "count": len(points)}
        )

    def _get_metrics(self):
        now = time.time()
        with _metrics_cache_lock:
            if now - _metrics_cache["at"] > 1.0:
                _metrics_cache["body"] = _render_metrics()
                _metrics_cache["at"] = now
            body = _metrics_cache["body"]
        self.send_response(200)
        self._send_common_headers()
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        if parsed.path.startswith("/api/rules/"):
            self._delete_rule(urllib.parse.unquote(parsed.path[len("/api/rules/"):]))
        elif parsed.path.startswith("/api/silences/"):
            self._delete_silence(urllib.parse.unquote(parsed.path[len("/api/silences/"):]))
        else:
            self._send_json(*_error("not found", 404))

    def _post_alerts(self):
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        alerts = payload if isinstance(payload, list) else [payload]
        if not alerts or not all(isinstance(a, dict) for a in alerts):
            self._send_json(*_error("body must be an alert object or a non-empty list of alert objects"))
            return
        try:
            results = [router.route(a) for a in alerts]
        except ValueError as exc:
            self._send_json(*_error(str(exc)))
            return
        _bump("alerts_routed", sum(1 for r in results if r["routed"]))
        self._send_json({"results": results})

    def _post_samples(self):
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
        try:
            ingested = monitoring.ingest(samples)
        except ArchivedBucketError as exc:
            self._send_json(*_error(str(exc), 409))
            return
        except PersistenceError as exc:
            self._send_json(*_error(str(exc), 503))
            return
        except CoreError as exc:
            self._send_json(*_error(str(exc), 507))
            return
        if monitoring is not None:
            try:
                monitoring.evaluate_now()
            except Exception:
                logger.exception("rule evaluation after ingest failed")
        self._send_json({"ingested": ingested})

    # ---------- rules CRUD ----------

    def _post_rules(self):
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        try:
            rule = build_rule(payload)
        except ValueError as exc:
            self._send_json(*_error(str(exc)))
            return
        with _rules_lock:
            rules = monitoring.engine.rules
            if any(r.name == rule.name for r in rules):
                self._send_json(*_error(f"rule '{rule.name}' already exists", 409))
                return
            new_rules = list(rules) + [rule]
            dump_rules(new_rules)
            monitoring.update_rules(new_rules)
        self._send_json({"rule": rule_to_dict(rule)}, 201)

    def _put_rule(self, name):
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
        with _rules_lock:
            rules = monitoring.engine.rules
            idx = next((i for i, r in enumerate(rules) if r.name == name), None)
            if idx is None:
                self._send_json(*_error(f"rule '{name}' not found", 404))
                return
            new_rules = list(rules)
            new_rules[idx] = rule
            dump_rules(new_rules)
            monitoring.update_rules(new_rules)
        self._send_json({"rule": rule_to_dict(rule)})

    def _delete_rule(self, name):
        with _rules_lock:
            rules = monitoring.engine.rules
            new_rules = [r for r in rules if r.name != name]
            if len(new_rules) == len(rules):
                self._send_json(*_error(f"rule '{name}' not found", 404))
                return
            dump_rules(new_rules)
            monitoring.update_rules(new_rules)
        self._send_json({"deleted": name})

    # ---------- silences ----------

    def _post_silences(self):
        payload, err, code = self._read_json()
        if err:
            self._send_json(*_error(err, code))
            return
        if not isinstance(payload, dict):
            self._send_json(*_error("body must be an object with rule and minutes"))
            return
        rule = payload.get("rule")
        minutes = payload.get("minutes", 15)
        if not isinstance(rule, str) or not any(r.name == rule for r in monitoring.engine.rules):
            self._send_json(*_error(f"rule '{rule}' not found", 404))
            return
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not (1 <= float(minutes) <= 1440):
            self._send_json(*_error("minutes must be between 1 and 1440"))
            return
        until = time.time() + float(minutes) * 60
        monitoring.set_silence(rule, until)
        self._send_json({"rule": rule, "until": until}, 201)

    def _delete_silence(self, name):
        monitoring.clear_silence(name)
        self._send_json({"cleared": name})

    # ---------- load simulator ----------

    def _post_simulate(self):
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
        with _sim_lock:
            if _sim_active[kind]:
                self._send_json(*_error(f"a {kind} simulation is already running", 409))
                return
            _sim_active[kind] = True
        try:
            if kind == "cpu":
                cores = os.cpu_count() or 2
                workers = max(1, min(int(round(cores * intensity)), 8))
                procs = [_spawn_cpu_burner(seconds) for _ in range(workers)]
                threading.Thread(target=_reap, args=("cpu", procs), daemon=True).start()
                self._send_json({"started": "cpu", "seconds": seconds, "workers": workers})
            else:
                threading.Thread(target=_io_burner, args=(seconds, intensity), daemon=True).start()
                self._send_json({"started": "io", "seconds": seconds})
        except Exception as exc:
            with _sim_lock:
                _sim_active[kind] = False
            self._send_json(*_error(f"failed to start simulation: {exc}", 500))

    def log_message(self, fmt, *args):
        print(f"[api] {self.address_string()} {fmt % args}")


def _render_metrics():
    lines = [
        "# HELP promenthus_series_count Number of active time series",
        "# TYPE promenthus_series_count gauge",
        f"promenthus_series_count {core.series_count()}",
    ]
    with _stats_lock:
        counters = dict(_stats)
    lines += [
        "# TYPE promenthus_samples_ingested_total counter",
        f"promenthus_samples_ingested_total {counters['samples_ingested']}",
        "# TYPE promenthus_alerts_routed_total counter",
        f"promenthus_alerts_routed_total {counters['alerts_routed']}",
    ]
    for name in _all_series_names():
        last = core.query_last(name)
        if last is None:
            continue
        lines.append(f"{_prom_name(name)} {last['value']}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _spawn_cpu_burner(seconds):
    code = f"import time\nend = time.time() + {seconds}\nwhile time.time() < end:\n    pass"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [sys.executable, "-c", code],
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _reap(kind, procs):
    try:
        for p in procs:
            p.wait()
    finally:
        with _sim_lock:
            _sim_active[kind] = False


def _io_burner(seconds, intensity):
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
        with _sim_lock:
            _sim_active["io"] = False


def create_server(host="127.0.0.1", port=8300, interval=2.0, collector=True, token=None, db_path=None):
    global core, router, monitoring, api_token, store
    if core is None:
        core = load_core()
    if router is None:
        router = Router.from_config()
    api_token = token
    resolved_db = db_path or os.environ.get("PROMENTHUS_DB_PATH") or str(DEFAULT_DB_PATH)
    store = Store(resolved_db)
    try:
        store.restore_series(core)
    except Exception:
        logger.exception("restoring series from SQLite failed")
    saved_stats = store.load_meta("stats") or {}
    if isinstance(saved_stats, dict) and saved_stats:
        with _stats_lock:
            for key in ("samples_ingested", "alerts_routed"):
                if isinstance(saved_stats.get(key), (int, float)):
                    _stats[key] = int(saved_stats[key])
    server = Server((host, port), Handler)
    server.store = store
    monitoring = Monitoring(
        core,
        router,
        interval=interval,
        stats_bump=_bump,
        store=store,
        stats_provider=_read_counters,
    )
    server.monitoring = monitoring
    if collector:
        monitoring.start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="promenthus-api", description="Promenthus HTTP API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8300)
    parser.add_argument("--interval", type=float, default=2.0, help="host collector interval in seconds")
    parser.add_argument("--no-collector", action="store_true", help="disable the host collector")
    parser.add_argument("--token", default=os.environ.get("PROMENTHUS_TOKEN"), help="API token (or PROMENTHUS_TOKEN)")
    parser.add_argument("--db-path", default=os.environ.get("PROMENTHUS_DB_PATH"), help="SQLite database path")
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.token:
        print("WARNING: binding to a non-loopback address without --token exposes the API to the network")

    server = create_server(
        args.host,
        args.port,
        interval=args.interval,
        collector=not args.no_collector,
        token=args.token,
        db_path=args.db_path,
    )
    print(f"promenthus api listening on http://{args.host}:{server.server_address[1]}")
    print(f"core: {core.version()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
