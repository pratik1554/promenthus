"""Background host collector: samples local system stats, ingests them, evaluates rules."""

import json
import logging
import os
import random
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .analysis import linear_forecast, zscore_anomalies
from .binding import CoreError
from .store import ArchivedBucketError
from .router import RECEIVERS_PATH, Router
from .rules import RULES_PATH, RuleEngine, load_rules
from .webhooks import open_webhook, sign_body, validate_webhook_url

logger = logging.getLogger("promenthus.collector")

SERIES_CPU = "host.cpu.usage"
SERIES_MEM = "host.mem.usage"
SERIES_DISK_USAGE = "host.disk.usage"
SERIES_READ_BPS = "host.disk.read.bps"
SERIES_WRITE_BPS = "host.disk.write.bps"
SERIES_READ_IOPS = "host.disk.read.iops"
SERIES_WRITE_IOPS = "host.disk.write.iops"
SERIES_NET_RX = "host.net.rx.bps"
SERIES_NET_TX = "host.net.tx.bps"

MAX_EVENTS = 50
MAX_DELIVERIES = 20
FORECAST_HORIZON = 6 * 3600
MAINTENANCE_INTERVAL = 3600
META_SAVE_INTERVAL = 60


def default_disk_path():
    p = os.environ.get("PROMENTHUS_DISK_PATH")
    if p:
        return p
    return "C:" if os.name == "nt" else "/"


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


class PersistenceError(RuntimeError):
    pass


class Monitoring:
    def __init__(
        self,
        core,
        router,
        interval=2.0,
        stats_bump=None,
        store=None,
        stats_provider=None,
        webhook_workers=4,
        retry_attempts=3,
        retry_base_delay=0.5,
    ):
        self.core = core
        self.router = router
        self.interval = interval
        self.engine = RuleEngine(load_rules())
        self._stats_bump = stats_bump or (lambda key, amount: None)
        self._store = store
        self._stats_provider = stats_provider
        self.retry_attempts = max(1, int(retry_attempts))
        self.retry_base_delay = max(0.0, float(retry_base_delay))
        self._webhook_pool = ThreadPoolExecutor(
            max_workers=max(1, int(webhook_workers)),
            thread_name_prefix="promenthus-webhook",
        )
        self._lock = threading.Lock()
        self.persistence_failed = False
        self.persistence_failures = 0
        self._latest = None
        self._events = []
        self._deliveries = []
        self.silences = {}
        self._saved_rules = {}
        if self._store is not None:
            try:
                self._events = self._store.load_events(MAX_EVENTS)
                self._deliveries = self._store.load_deliveries(MAX_DELIVERIES)
                saved = self._store.load_meta("silences", {}) or {}
                now0 = time.time()
                if isinstance(saved, dict):
                    self.silences = {
                        k: float(v)
                        for k, v in saved.items()
                        if isinstance(v, (int, float)) and float(v) > now0
                    }
                self._saved_rules = self._store.load_meta("active_rules", {})
                if self._saved_rules:
                    self.engine.restore(self._saved_rules, self._rule_values(now0), now0)
                    self._persist_rules()
            except Exception:
                logger.exception("restoring persisted alert state from SQLite failed")
        self._stop = threading.Event()
        self._thread = None
        self.enabled = False
        self.last_tick_at = None
        self.last_error = None
        self._warmup = 1
        self._rules_mtime = _mtime(RULES_PATH)
        self._receivers_mtime = _mtime(RECEIVERS_PATH)
        self._last_prune = time.time()
        self._last_meta_save = time.time()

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
        self._webhook_pool.shutdown(wait=True)

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
                self.last_error = None
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("collector tick failed")
            self._stop.wait(self.interval)

    def _save_silences(self):
        if self._store is None:
            return
        with self._lock:
            snap = dict(self.silences)
        try:
            self._store.save_meta("silences", snap)
        except Exception:
            logger.exception("failed to persist silences")

    def update_rules(self, new_rules):
        with self._lock:
            names = {r.name for r in new_rules}
            before = len(self.silences)
            self.silences = {k: v for k, v in self.silences.items() if k in names}
            pruned = len(self.silences) != before
            self.engine = self.engine.with_rules(new_rules)
            self._persist_rules()
        if pruned:
            self._save_silences()

    def set_silence(self, rule_name, until_ts):
        with self._lock:
            self.silences[rule_name] = until_ts
        self._save_silences()

    def clear_silence(self, rule_name):
        with self._lock:
            self.silences.pop(rule_name, None)
        self._save_silences()

    def silence_list(self):
        now = time.time()
        with self._lock:
            before = len(self.silences)
            self.silences = {k: v for k, v in self.silences.items() if v > now}
            out = [{"rule": k, "until": v} for k, v in self.silences.items()]
            changed = len(self.silences) != before
        if changed:
            self._save_silences()
        return out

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

    # ---------- persistence of samples & maintenance ----------

    def ingest(self, samples):
        """Count accepted host and API samples once, after a successful write."""
        count = self._write_samples(samples)
        self._stats_bump("samples_ingested", count)
        return count

    def _write_samples(self, samples):
        if self._store is None:
            return self.core.ingest_batch(samples)
        try:
            count = self._store.write_samples(
                samples, before_commit=lambda: self.core.ingest_batch(samples)
            )
        except (CoreError, ArchivedBucketError):
            raise
        except Exception as exc:
            with self._lock:
                self.persistence_failed = True
                self.persistence_failures += 1
            logger.exception("failed to persist samples to SQLite")
            raise PersistenceError("sample persistence failed") from exc
        with self._lock:
            self.persistence_failed = False
        return count

    def maintenance(self):
        if self._store is None:
            return
        now = time.time()
        if now - self._last_meta_save >= META_SAVE_INTERVAL:
            self._last_meta_save = now
            if self._stats_provider is not None:
                try:
                    self._store.save_meta("stats", self._stats_provider())
                except Exception:
                    logger.exception("failed to persist stats counters")
        if now - self._last_prune >= MAINTENANCE_INTERVAL:
            self._last_prune = now
            try:
                self._store.prune(now)
            except Exception:
                logger.exception("retention prune failed")

    # ---------- rule evaluation ----------

    def _rule_values(self, now):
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

    def _persist_rules(self, events=()):
        """Called under the monitoring lock (or during startup) to preserve transition order."""
        if self._store is None:
            return
        active = self.engine.checkpoint()
        if not events and active == self._saved_rules:
            return
        try:
            self._store.record_events(events, active_rules=active)
            self._saved_rules = active
        except Exception:
            logger.exception("failed to persist alert state and events")

    def evaluate_now(self):
        """Evaluate all rules against current series values; route and record transition events."""
        routed = 0
        webhooks = []
        with self._lock:
            now = time.time()
            events = self.engine.evaluate(now, self._rule_values(now), self.silences)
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
                        (r.webhook, ev, getattr(r, "webhook_secret", ""))
                        for r in self.router.receivers
                        if r.name in result["receivers"] and r.webhook
                    )
                self._events.insert(0, ev)
            del self._events[MAX_EVENTS:]
            self._persist_rules(events)
        if routed:
            self._stats_bump("alerts_routed", routed)
        for url, ev, secret in webhooks:
            try:
                self._webhook_pool.submit(self._deliver_webhook, url, ev, secret)
            except RuntimeError:
                logger.warning("webhook executor closed — dropping delivery to %s", url)
        return events

    def tick(self):
        try:
            self._check_config_reload()
        except Exception:
            logger.exception("config reload check failed")
        self.maintenance()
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
            (SERIES_NET_RX, stats.get("net_rx_bps", 0.0), ts),
            (SERIES_NET_TX, stats.get("net_tx_bps", 0.0), ts),
        ]
        self.ingest(samples)
        self.evaluate_now()
        with self._lock:
            self._latest = {**stats, "collected_at": time.time()}
        self.last_tick_at = time.time()

    def _record_delivery_entry(self, entry):
        with self._lock:
            self._deliveries.insert(0, entry)
            del self._deliveries[MAX_DELIVERIES:]
        if self._store is not None:
            try:
                self._store.record_delivery(entry)
            except Exception:
                logger.exception("failed to persist webhook delivery")

    def _deliver_webhook(self, url, ev, secret=""):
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
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "promenthus/0.8"}
        if secret:
            headers["X-Promenthus-Signature"] = sign_body(body, secret)
        entry = {
            "ts": time.time(),
            "rule": ev["rule"],
            "url": url,
            "status": None,
            "error": None,
            "attempts": 0,
        }
        for attempt in range(1, self.retry_attempts + 1):
            if self._stop.is_set() and attempt > 1:
                break
            entry["attempts"] = attempt
            try:
                validate_webhook_url(url, resolve_dns=True)
            except ValueError as exc:
                entry["status"] = None
                entry["error"] = f"blocked webhook URL: {exc}"[:200]
                break  # non-retryable SSRF block
            retryable = True
            try:
                req = urllib.request.Request(url, data=body, method="POST", headers=headers)
                with open_webhook(req, timeout=3) as res:
                    entry["status"] = res.status
                if 200 <= entry["status"] < 300:
                    entry["error"] = None
                    break
                entry["error"] = f"HTTP {entry['status']}"
            except urllib.error.HTTPError as exc:
                entry["status"] = exc.code
                entry["error"] = f"HTTP {exc.code}" + (" (redirect blocked)" if 300 <= exc.code < 400 else "")
                try:
                    exc.read()
                except Exception:
                    pass
                retryable = exc.code >= 500 or exc.code == 429
            except Exception as exc:
                entry["status"] = None
                entry["error"] = f"{type(exc).__name__}: {exc}"[:200]
            if not retryable or attempt >= self.retry_attempts or self._stop.is_set():
                break
            delay = self.retry_base_delay * (2 ** (attempt - 1)) + random.uniform(
                0, self.retry_base_delay * 0.5
            )
            self._stop.wait(delay)
        ok = entry["status"] is not None and 200 <= entry["status"] < 300
        entry["dead_letter"] = not ok
        self._record_delivery_entry(entry)

    def host_snapshot(self):
        with self._lock:
            latest = dict(self._latest) if self._latest else None
        running = self._thread is not None and self._thread.is_alive()
        return {"interval_seconds": self.interval, "collector_running": running, "stats": latest, "disk_path": default_disk_path()}

    def health(self):
        running = self._thread is not None and self._thread.is_alive()
        age = (time.time() - self.last_tick_at) if self.last_tick_at else None
        stale = age is not None and age > max(10.0, self.interval * 4)
        with self._lock:
            failed = self.persistence_failed
            failures = self.persistence_failures
        degraded = (self.enabled and not running) or stale or failed
        return {
            "persistence_failed": failed,
            "persistence_failures": failures,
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
            before = len(self.silences)
            silences = {k: v for k, v in self.silences.items() if v > now}
            self.silences = silences
            rules = self.engine.snapshot()
        if len(silences) != before:
            self._save_silences()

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
