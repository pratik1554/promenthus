import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus import api
from promenthus.analysis import linear_forecast, percentile
from promenthus.rules import build_rule


class CliAndConfigTests(unittest.TestCase):
    def test_main_parses_flags_and_closes_server(self):
        fake_server = mock.MagicMock()
        fake_server.app.core.version.return_value = "promenthus-core test"
        fake_server.server_address = ("127.0.0.1", 12345)

        with mock.patch.object(api, "create_server", return_value=fake_server) as cs:
            api.main(
                [
                    "--host", "0.0.0.0",
                    "--port", "18444",
                    "--interval", "3",
                    "--token", "cli-secret",
                    "--db-path", ":memory:",
                    "--enable-simulate",
                ]
            )
            cs.assert_called_once_with(
                "0.0.0.0",
                18444,
                interval=3.0,
                collector=True,
                token="cli-secret",
                db_path=":memory:",
                enable_simulate=True,
                allowed_origins=None,
            )
            fake_server.serve_forever.assert_called_once()
            fake_server.server_close.assert_called_once()

    def test_build_rule_rejects_invalid_fields(self):
        base = {"name": "Good", "series": "s", "op": ">=", "threshold": 1}
        bad_cases = [
            "not-a-dict",
            dict(base, name=""),
            dict(base, series="has space"),
            dict(base, op="~="),
            dict(base, threshold=True),
            dict(base, threshold=float("nan")),
            dict(base, for_seconds=True),
            dict(base, for_seconds=-1),
            dict(base, for_seconds=999999),
            dict(base, severity="fatal"),
            dict(base, summary=123),
            dict(base, summary="x" * 301),
            dict(base, runbook="x" * 2001),
        ]
        for case in bad_cases:
            with self.assertRaises(ValueError, msg=str(case)):
                build_rule(case)

    def test_linear_forecast_edge_cases(self):
        pts = [{"value": float(i), "ts": i} for i in range(10)]
        # All identical timestamps -> sxx == 0
        flat_t = [{"value": float(i), "ts": 5} for i in range(10)]
        self.assertIsNone(linear_forecast(flat_t, 20))
        # Target already reached on rising line -> eta <= 0 -> None
        self.assertIsNone(linear_forecast(pts, 0))
        # Percentile bounds
        self.assertIsNone(percentile([], 50))
        self.assertEqual(percentile(pts, 0), 0.0)
        self.assertEqual(percentile(pts, 100), 9.0)


if __name__ == "__main__":
    unittest.main()
