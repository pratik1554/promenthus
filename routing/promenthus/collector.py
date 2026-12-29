"""Background host collector: samples local system stats, ingests them, evaluates rules."""

import json
import logging
import threading
import time
import urllib.request

from .analysis import linear_forecast, zscore_anomalies
from .router import RECEIVERS_PATH, Router
from .rules import RULES_PATH, RuleEngine, load_rules

logger = logging.getLogger("promenthus.collector")

SERIES_CPU = "host.cpu.usage"
SERIES_MEM = "host.mem.usage"
SERIES_DISK_USAGE = "host.disk.usage"
SERIES_READ_BPS = "host.disk.read.bps"
SERIES_WRITE_BPS = "host.disk.write.bps"
SERIES_READ_IOPS = "host.disk.read.iops"
SERIES_WRITE_IOPS = "host.disk.write.iops"

MAX_EVENTS = 50
MAX_DELIVERIES = 20
FORECAST_HORIZON = 6 * 3600


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


class Monitoring:
    def __init__(self, core, router, interval=2.0, stats_bump=None):
        self.core = core
        self.router = router
        self.interval = interval
        self.engine = RuleEngine(load_rules())
        self._stats_bump = stats_bump or (lambda key: None)
        self._lock = threading.Lock()
        self._latest = None
        self._events = []
        self._deliveries = []
        self.silences = {}
        self._stop = threading.Event()
        self._thread = None
        self.enabled = False
        self.last_tick_at = None
        self.last_error = None
        self._warmup = 1
        self._rules_mtime = _mtime(RULES_PATH)
        self._receivers_mtime = _mtime(RECEIVERS_PATH)

    def start(self):
        if self._thread is not None:
            return
        self.enabled = True
        self._thread = threading.Thread(target=self._run, name="promenthus-collector", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
                self.last_error = None
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("collector tick failed")
            self._stop.wait(self.interval)

    def update_rules(self, new_rules):
        with self._lock:
            names = {r.name for r in new_rules}
            self.silences = {k: v for k, v in self.silences.items() if k in names}
            self.engine = self.engine.with_rules(new_rules)

    def set_silence(self, rule_name, until_ts):
        with self._lock:
            self.silences[rule_name] = until_ts

    def clear_silence(self, rule_name):
        with self._lock:
            self.silences.pop(rule_name, None)

    def silence_list(self):
        now = time.time()
        with self._lock:
            self.silences = {k: v for k, v in self.silences.items() if v > now}
            return [{"rule": k, "until": v} for k, v in self.silences.items()]

    # ---------- config hot reload from disk ----------

    def _check_config_reload(self):
        rules_mtime = _mtime(RULES_PATH)
        if rules_mtime is not None and rules_mtime != self._rules_mtime:
            self._rules_mtime = rules_mtime
            try:
                self.update_rules(load_rules())
                logger.info("reloaded rules from %s", RULES_PATH.name)
            except Exception:
                logger.exception("failed to reload rules.json — keeping previous rules")
        recv_mtime = _mtime(RECEIVERS_PATH)
        if recv_mtime is not None and recv_mtime != self._receivers_mtime:
            self._receivers_mtime = recv_mtime
            try:
                fresh = Router.from_config()
                self.router.receivers = fresh.receivers
                logger.info("reloaded receivers from %s", RECEIVERS_PATH.name)
            except Exception:
                logger.exception("failed to reload receivers.json — keeping previous receivers")

    # ---------- rule evaluation ----------

    def _rule_values(self, now):
        with self._lock:
            series = {r.series for r in self.engine.rules}
        stale_after = max(10.0, self.interval * 5)
        values = {}
        for name in series:
            last = self.core.query_last(name)
            if last is None or (now - last["ts"]) > stale_after:
                values[name] = None
            else:
                values[name] = last["value"]
        return values

    def evaluate_now(self):
        """Evaluate all rules against current series values; route and record transition events."""
        now = time.time()
        values = self._rule_values(now)
        routed = 0
        webhooks = []
        with self._lock:
            events = self.engine.evaluate(now, values)
            for ev in events:
                silenced = self.silences.get(ev["rule"], 0) > now
                ev["silenced"] = silenced
                ev["receivers"] = []
                if ev["type"] == "firing" and not silenced:
                    result = self.router.route(
                        {
                            "labels": {
                                "alertname": ev["rule"],
                                "severity": ev["severity"],
                                "series": ev["series"],
                            }
                        }
                    )
                    ev["receivers"] = result["receivers"]
                    if result["receivers"]:
                        routed += 1
                    webhooks.extend(
                        (r.webhook, ev)
                        for r in self.router.receivers
                        if r.name in result["receivers"] and r.webhook
                    )
                self._events.insert(0, ev)
            del self._events[MAX_EVENTS:]
        for _ in range(routed):
            self._stats_bump("alerts_routed")
        for url, ev in webhooks:
            threading.Thread(target=self._deliver_webhook, args=(url, ev), daemon=True).start()
        return events

    def tick(self):
        try:
            self._check_config_reload()
        except Exception:
            logger.exception("config reload check failed")
        stats = self.core.host_stats()
        if stats is None:
            self.last_error = "host_stats unavailable"
            return
        if self._warmup > 0:
            self._warmup -= 1
            with self._lock:
                self._latest = {**stats, "collected_at": time.time()}
            self.last_tick_at = time.time()
            return
        ts = int(time.time())
        samples = [
            (SERIES_CPU, stats["cpu_percent"], ts),
            (SERIES_MEM, stats["mem_percent"], ts),
            (SERIES_DISK_USAGE, stats["disk_percent"], ts),
            (SERIES_READ_BPS, stats["disk_read_bps"], ts),
            (SERIES_WRITE_BPS, stats["disk_write_bps"], ts),
            (SERIES_READ_IOPS, stats["disk_read_iops"], ts),
            (SERIES_WRITE_IOPS, stats["disk_write_iops"], ts),
        ]
        try:
            self.core.ingest_batch(samples)
        except Exception:
            logger.exception("collector ingest_batch failed")
        self.evaluate_now()
        with self._lock:
            self._latest = {**stats, "collected_at": time.time()}
        self.last_tick_at = time.time()

    def _deliver_webhook(self, url, ev):
        payload = {
            "rule": ev["rule"],
            "severity": ev["severity"],
            "summary": ev["summary"],
            "runbook": ev.get("runbook", ""),
            "series": ev["series"],
            "value": ev["value"],
            "op": ev["op"],
            "threshold": ev["threshold"],
            "ts": ev["ts"],
        }
        entry = {
            "ts": time.time(),
            "rule": ev["rule"],
            "url": url,
            "status": None,
            "error": None,
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "User-Agent": "promenthus/0.5"},
            )
            with urllib.request.urlopen(req, timeout=3) as res:
                entry["status"] = res.status
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"[:200]
        with self._lock:
            self._deliveries.insert(0, entry)
            del self._deliveries[MAX_DELIVERIES:]

    def host_snapshot(self):
        with self._lock:
            latest = dict(self._latest) if self._latest else None
        running = self._thread is not None and self._thread.is_alive()
        return {"interval_seconds": self.interval, "collector_running": running, "stats": latest}

    def health(self):
        running = self._thread is not None and self._thread.is_alive()
        age = (time.time() - self.last_tick_at) if self.last_tick_at else None
        stale = age is not None and age > max(10.0, self.interval * 4)
        degraded = (self.enabled and not running) or stale
        return {
            "collector_enabled": self.enabled,
            "collector_running": running,
            "last_tick_age_seconds": age,
            "last_error": self.last_error,
            "stale": stale,
            "degraded": degraded,
        }

    def alert_state(self):
        now = time.time()
        with self._lock:
            events = list(self._events)
            deliveries = list(self._deliveries)
            silences = {k: v for k, v in self.silences.items() if v > now}
            self.silences = silences
            rules = self.engine.snapshot()

        series_points = {}
        for rule in rules:
            if rule["series"] not in series_points:
                series_points[rule["series"]] = self.core.query_range(rule["series"], 60) or []
        for rule in rules:
            points = series_points[rule["series"]]
            eta = None
            if rule["state"] != "firing" and rule["value"] is not None:
                eta = linear_forecast(points, rule["threshold"], FORECAST_HORIZON)
            rule["eta_seconds"] = eta
            rule["silenced"] = silences.get(rule["name"], 0) > now
            rule["silenced_until"] = silences.get(rule["name"])

        anomalies = zscore_anomalies(series_points)
        return {
            "rules": rules,
            "events": events,
            "deliveries": deliveries,
            "anomalies": anomalies,
            "silences": [{"rule": k, "until": v} for k, v in silences.items()],
        }
