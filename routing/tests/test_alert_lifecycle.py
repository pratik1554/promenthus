"""Exercise alert routing across real SQLite and native core restarts."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from promenthus.binding import load_isolated_core
from promenthus.collector import Monitoring
from promenthus.router import Receiver, Router
from promenthus.rules import Rule
from promenthus.store import Store


class AlertLifecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "alerts.db"
        self.now = 1000
        clock = patch("promenthus.collector.time.time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.rule = Rule("High", "cpu", ">=", 80)
        self.router = Router([Receiver("ops", webhook="https://ops.example/hook")])
        self.submit = Mock()
        self.mon = None
        self.addCleanup(self.close)
        self.restart()

    def close(self):
        if self.mon:
            self.mon.stop()
            self.core.close()
            self.store.close()
            self.mon = None

    def restart(self):
        self.close()
        self.store = Store(self.path)
        self.core = load_isolated_core()
        self.store.restore_series(self.core)
        with patch("promenthus.collector.load_rules", return_value=[self.rule]):
            self.mon = Monitoring(self.core, self.router, store=self.store)
        self.mon._webhook_pool.submit = self.submit

    def sample(self, ts, value=90):
        self.now = ts
        self.mon.ingest([("cpu", value, ts)])
        return self.mon.evaluate_now()

    def test_expiry_routes_once_with_current_value_after_restart(self):
        self.mon.set_silence("High", 1005)
        self.assertTrue(self.sample(1000)[0]["silenced"])
        self.restart()
        self.assertEqual(self.sample(1003), [])
        self.submit.assert_not_called()
        self.now = 1005
        self.assertEqual(self.mon.silence_list(), [])  # UI has already pruned it
        [event] = self.sample(1005, 94)
        self.assertEqual(event["receivers"], ["ops"])
        self.assertEqual(event["value"], 94)
        self.assertEqual(self.mon.engine.snapshot()[0]["since"], 1000)
        self.restart()
        self.assertEqual(self.sample(1006), [])
        self.submit.assert_called_once()

    def test_expired_while_offline_concurrent_evaluations_route_once(self):
        self.mon.set_silence("High", 1005)
        self.sample(1000)
        self.now = 1006
        self.restart()
        with ThreadPoolExecutor(max_workers=4) as pool:
            checks = [pool.submit(self.mon.evaluate_now) for _ in range(8)]
            self.assertEqual(sum(len(check.result()) for check in checks), 1)
        self.submit.assert_called_once()

    def test_clear_silence_and_remute_already_routed_incident(self):
        self.mon.set_silence("High", 1060)
        self.sample(1000)
        self.mon.clear_silence("High")
        self.assertEqual(self.sample(1001)[0]["receivers"], ["ops"])
        self.mon.set_silence("High", 1003)
        self.sample(1002)
        self.assertEqual(self.sample(1003), [])
        self.submit.assert_called_once()

    def test_recovery_and_stale_data_cancel_deferred_routing(self):
        self.mon.set_silence("High", 1005)
        self.sample(1000)
        self.assertEqual(self.sample(1002, 42)[0]["type"], "resolved")
        self.assertEqual(self.sample(1005, 42), [])
        self.mon.set_silence("High", 1018)
        self.sample(1006)
        self.now = 1018
        self.assertEqual(self.mon.evaluate_now()[0]["type"], "resolved")
        self.submit.assert_not_called()

    def test_restart_does_not_repeat_firing_but_allows_new_incident(self):
        self.sample(1000)
        self.restart()
        self.assertEqual(self.sample(1002), [])
        self.assertEqual(len(self.store.load_events()), 1)
        self.submit.assert_called_once()
        self.assertEqual(self.sample(1003, 10)[0]["type"], "resolved")
        self.restart()
        self.assertEqual(self.sample(1004)[0]["receivers"], ["ops"])
        self.assertEqual(self.submit.call_count, 2)

    def test_pending_timer_survives_restart(self):
        self.rule = Rule("High", "cpu", ">=", 80, for_seconds=5)
        self.mon.update_rules([self.rule])
        self.assertEqual(self.sample(1000), [])
        self.restart()
        self.assertEqual(self.sample(1004), [])
        self.assertEqual(self.sample(1005)[0]["type"], "firing")
        self.restart()
        self.assertEqual(self.sample(1010), [])
        self.submit.assert_called_once()

    def test_changed_deleted_and_stale_rules_do_not_suppress_new_alerts(self):
        self.sample(1000)
        self.rule = Rule("High", "cpu", ">=", 85)
        self.restart()
        self.assertEqual(self.sample(1001)[0]["type"], "firing")
        self.mon.update_rules([])
        self.restart()
        self.assertEqual(self.sample(1002)[0]["type"], "firing")
        self.now = 1020
        self.restart()
        self.assertEqual(self.sample(1020)[0]["type"], "firing")
        self.assertEqual(self.submit.call_count, 4)
