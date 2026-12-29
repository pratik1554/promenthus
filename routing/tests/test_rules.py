import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus.rules import Rule, RuleEngine


def make_engine(**overrides):
    params = dict(
        name="R",
        series="s",
        op=">=",
        threshold=80,
        for_seconds=5,
        severity="warning",
        summary="test rule",
    )
    params.update(overrides)
    return RuleEngine([Rule(**params)])


class RuleEngineTest(unittest.TestCase):
    def test_below_threshold_stays_ok(self):
        engine = make_engine()
        self.assertEqual(engine.evaluate(100, {"s": 50}), [])
        self.assertEqual(engine.snapshot()[0]["state"], "ok")

    def test_pending_then_firing_after_for_seconds(self):
        engine = make_engine()
        self.assertEqual(engine.evaluate(100, {"s": 90}), [])
        self.assertEqual(engine.snapshot()[0]["state"], "pending")
        self.assertEqual(engine.evaluate(102, {"s": 91}), [])
        events = engine.evaluate(105, {"s": 92})
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "firing")
        self.assertEqual(events[0]["rule"], "R")
        self.assertEqual(events[0]["value"], 92)
        self.assertEqual(engine.snapshot()[0]["state"], "firing")

    def test_no_duplicate_firing_events(self):
        engine = make_engine(for_seconds=0)
        self.assertEqual(len(engine.evaluate(1, {"s": 90})), 1)
        self.assertEqual(engine.evaluate(2, {"s": 91}), [])
        self.assertEqual(engine.evaluate(3, {"s": 95}), [])

    def test_pending_resets_when_condition_clears(self):
        engine = make_engine()
        engine.evaluate(100, {"s": 90})
        self.assertEqual(engine.evaluate(102, {"s": 10}), [])
        self.assertEqual(engine.snapshot()[0]["state"], "ok")
        engine.evaluate(103, {"s": 90})
        self.assertEqual(engine.evaluate(105, {"s": 90}), [])
        self.assertEqual(engine.snapshot()[0]["state"], "pending")

    def test_resolve_event_on_recovery(self):
        engine = make_engine(for_seconds=0)
        engine.evaluate(1, {"s": 90})
        events = engine.evaluate(2, {"s": 10})
        self.assertEqual([ev["type"] for ev in events], ["resolved"])
        self.assertEqual(engine.snapshot()[0]["state"], "ok")

    def test_strict_and_reverse_ops(self):
        engine = make_engine(op=">", threshold=80, for_seconds=0)
        self.assertEqual(engine.evaluate(1, {"s": 80}), [])
        self.assertEqual(len(engine.evaluate(2, {"s": 80.1})), 1)

        engine = make_engine(op="<=", threshold=10, for_seconds=0)
        self.assertEqual(len(engine.evaluate(1, {"s": 10})), 1)

        engine = make_engine(op="<", threshold=10, for_seconds=0)
        self.assertEqual(engine.evaluate(1, {"s": 10}), [])
        self.assertEqual(len(engine.evaluate(2, {"s": 9.5})), 1)

    def test_missing_value_keeps_ok(self):
        engine = make_engine(for_seconds=0)
        self.assertEqual(engine.evaluate(1, {"s": None}), [])
        self.assertEqual(engine.evaluate(2, {}), [])
        self.assertEqual(engine.snapshot()[0]["state"], "ok")

    def test_snapshot_exposes_rule_metadata(self):
        engine = make_engine()
        engine.evaluate(100, {"s": 95})
        snap = engine.snapshot()[0]
        for key in ("name", "series", "op", "threshold", "severity", "state", "value", "since", "pending_since"):
            self.assertIn(key, snap)
        self.assertEqual(snap["value"], 95)


if __name__ == "__main__":
    unittest.main()
