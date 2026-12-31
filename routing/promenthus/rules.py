"""Threshold alert rules evaluated against the latest series values."""

import json
import math
import operator
import os
import re
from dataclasses import dataclass
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parents[1] / "rules.json"

_OPS = {
    ">=": operator.ge,
    ">": operator.gt,
    "<=": operator.le,
    "<": operator.lt,
    "==": operator.eq,
}

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_SERIES_RE = re.compile(r"^[A-Za-z_:][A-Za-z0-9_.:-]{0,127}$")
_SEVERITIES = {"info", "warning", "critical"}


@dataclass
class Rule:
    name: str
    series: str
    op: str
    threshold: float
    for_seconds: float = 0
    severity: str = "warning"
    summary: str = ""
    runbook: str = ""


DEFAULT_RULES = [
    Rule("HostCpuWarning", "host.cpu.usage", ">=", 80, 5, "warning", "CPU utilization is high"),
    Rule("HostCpuCritical", "host.cpu.usage", ">=", 95, 5, "critical", "CPU utilization is critical"),
    Rule("HostMemoryWarning", "host.mem.usage", ">=", 80, 5, "warning", "Memory utilization is high"),
    Rule("HostMemoryCritical", "host.mem.usage", ">=", 95, 5, "critical", "Memory utilization is critical"),
    Rule("HostDiskWarning", "host.disk.usage", ">=", 85, 5, "warning", "Disk space is running low"),
    Rule("HostDiskCritical", "host.disk.usage", ">=", 95, 5, "critical", "Disk space is critically low"),
]


def build_rule(data):
    """Validate an untrusted dict into a Rule. Raises ValueError on bad input."""
    if not isinstance(data, dict):
        raise ValueError("rule must be an object")
    name = data.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError("rule name must match [A-Za-z][A-Za-z0-9_]{0,63}")
    series = data.get("series")
    if not isinstance(series, str) or not _SERIES_RE.match(series):
        raise ValueError("rule series must be a valid series name")
    op = data.get("op", ">=")
    if op not in _OPS:
        raise ValueError(f"unsupported op '{op}' (allowed: {', '.join(_OPS)})")
    threshold = data.get("threshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError("threshold must be a number")
    threshold = float(threshold)
    if not math.isfinite(threshold):
        raise ValueError("threshold must be finite")
    for_seconds = data.get("for_seconds", 0)
    if isinstance(for_seconds, bool) or not isinstance(for_seconds, (int, float)):
        raise ValueError("for_seconds must be a number")
    for_seconds = float(for_seconds)
    if not math.isfinite(for_seconds) or for_seconds < 0 or for_seconds > 86400:
        raise ValueError("for_seconds must be between 0 and 86400")
    severity = data.get("severity", "warning")
    if severity not in _SEVERITIES:
        raise ValueError(f"severity must be one of: {', '.join(sorted(_SEVERITIES))}")
    summary = data.get("summary", "")
    if not isinstance(summary, str) or len(summary) > 300:
        raise ValueError("summary must be a string of at most 300 characters")
    runbook = data.get("runbook", "")
    if not isinstance(runbook, str) or len(runbook) > 2000:
        raise ValueError("runbook must be a string of at most 2000 characters")
    return Rule(name, series, op, threshold, for_seconds, severity, summary, runbook)


def rule_to_dict(rule):
    return {
        "name": rule.name,
        "series": rule.series,
        "op": rule.op,
        "threshold": rule.threshold,
        "for_seconds": rule.for_seconds,
        "severity": rule.severity,
        "summary": rule.summary,
        "runbook": rule.runbook,
    }


def load_rules(path=RULES_PATH):
    path = Path(path)
    if not path.is_file():
        return list(DEFAULT_RULES)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("rules config must be a JSON list")
    rules = [build_rule(item) for item in data]
    seen = set()
    for rule in rules:
        if rule.name in seen:
            raise ValueError(f"duplicate rule name '{rule.name}' in rules config")
        seen.add(rule.name)
    return rules


def dump_rules(rules, path=RULES_PATH):
    path = Path(path)
    payload = json.dumps([rule_to_dict(r) for r in rules], indent=2)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


class RuleEngine:
    def __init__(self, rules):
        self.rules = list(rules)
        self._states = {
            r.name: {"state": "ok", "pending_since": None, "since": None, "value": None, "deferred": False}
            for r in self.rules
        }

    @staticmethod
    def _condition(rule):
        return [rule.series, rule.op, rule.threshold, rule.for_seconds]

    def with_rules(self, new_rules):
        """Build a new engine, carrying over states of rules whose definitions are unchanged."""
        engine = RuleEngine(new_rules)
        old_by_name = {r.name: r for r in self.rules}
        for rule in new_rules:
            old = old_by_name.get(rule.name)
            if old is not None and self._condition(old) == self._condition(rule):
                engine._states[rule.name] = dict(self._states[rule.name])
        return engine

    def checkpoint(self):
        """Persist transitions only. Sample values are already stored separately."""
        active = {}
        for rule in self.rules:
            st = self._states[rule.name]
            if st["state"] != "ok":
                active[rule.name] = {
                    "condition": self._condition(rule),
                    "pending_since": st["pending_since"],
                    "since": st["since"],
                    "deferred": st["deferred"],
                }
        return active

    def restore(self, saved, values, now):
        """Resume unchanged rules only when fresh data still supports the incident."""
        if not isinstance(saved, dict):
            return
        for rule in self.rules:
            row = saved.get(rule.name)
            if not isinstance(row, dict) or row.get("condition") != self._condition(rule):
                continue
            value = values.get(rule.series)
            if value is None or not _OPS[rule.op](value, rule.threshold):
                continue
            since, pending = row.get("since"), row.get("pending_since")
            if since is None and pending is None:
                continue
            if any(type(t) not in (int, float) or not 0 <= t <= now
                   for t in (since, pending) if t is not None):
                continue
            self._states[rule.name].update(
                state="pending" if since is None else "firing",
                value=value, since=since, pending_since=pending,
                deferred=since is not None and row.get("deferred") is True,
            )

    def evaluate(self, now, values, silences=None):
        """Return transitions and any still-active firing deferred by a silence."""
        silences = silences or {}
        events = []
        for rule in self.rules:
            st = self._states[rule.name]
            value = values.get(rule.series)
            st["value"] = value
            cond = value is not None and _OPS[rule.op](value, rule.threshold)

            if not cond:
                if st["state"] == "firing":
                    events.append(self._event("resolved", rule, value, now))
                if st["state"] != "ok":
                    st.update(state="ok", since=None, pending_since=None, deferred=False)
                continue

            muted = silences.get(rule.name, 0) > now
            if st["state"] == "firing":
                if st["deferred"] and not muted:
                    st["deferred"] = False
                    events.append(self._event("firing", rule, value, now))
                continue

            if rule.for_seconds > 0:
                if st["state"] == "ok":
                    st.update(state="pending", pending_since=now)
                if now - st["pending_since"] < rule.for_seconds:
                    continue
            st.update(state="firing", since=now, deferred=muted)
            events.append(self._event("firing", rule, value, now))
        return events

    def _event(self, kind, rule, value, now):
        return {
            "type": kind,
            "rule": rule.name,
            "series": rule.series,
            "severity": rule.severity,
            "summary": rule.summary,
            "runbook": rule.runbook,
            "value": value,
            "threshold": rule.threshold,
            "op": rule.op,
            "ts": now,
        }

    def snapshot(self):
        out = []
        for rule in self.rules:
            st = self._states[rule.name]
            out.append(
                {
                    "name": rule.name,
                    "series": rule.series,
                    "op": rule.op,
                    "threshold": rule.threshold,
                    "for_seconds": rule.for_seconds,
                    "severity": rule.severity,
                    "summary": rule.summary,
                    "runbook": rule.runbook,
                    "state": st["state"],
                    "value": st["value"],
                    "since": st["since"],
                    "pending_since": st["pending_since"],
                }
            )
        return out
