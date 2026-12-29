import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from promenthus.analysis import linear_forecast, percentile, zscore_anomalies


def pts(values, step=1):
    return [{"value": float(v), "ts": i * step} for i, v in enumerate(values)]


class AnalysisTest(unittest.TestCase):
    def test_forecast_rising_trend(self):
        eta = linear_forecast(pts(range(10)), 19)
        self.assertAlmostEqual(eta, 10.0, places=3)

    def test_forecast_flat_or_wrong_direction_returns_none(self):
        self.assertIsNone(linear_forecast(pts([5] * 10), 90))
        self.assertIsNone(linear_forecast(pts(range(10, 0, -1)), 20))

    def test_forecast_falling_trend_to_lower_threshold(self):
        # values 10..6 over 4 s -> slope -1/s, target 5 -> eta 1 s
        eta = linear_forecast(pts(range(10, 5, -1)), 5)
        self.assertAlmostEqual(eta, 1.0, places=3)

    def test_forecast_below_min_points(self):
        self.assertIsNone(linear_forecast(pts([1, 2]), 10))

    def test_forecast_already_above_returns_none(self):
        self.assertIsNone(linear_forecast(pts(range(10)), 5))

    def test_forecast_horizon_cap(self):
        self.assertIsNone(linear_forecast(pts(range(10)), 100000))

    def test_forecast_rejects_non_finite_target(self):
        self.assertIsNone(linear_forecast(pts(range(10)), float("inf")))

    def test_zscore_detects_spike(self):
        history = [50 + (i % 2) for i in range(25)]
        anomalies = zscore_anomalies({"cpu": pts(history + [90.0])})
        self.assertEqual(len(anomalies), 1)
        self.assertEqual(anomalies[0]["series"], "cpu")
        self.assertGreater(anomalies[0]["zscore"], 3)

    def test_zscore_ignores_normal_series(self):
        series = {"cpu": pts([50 + (i % 2) for i in range(25)] + [50.0])}
        self.assertEqual(zscore_anomalies(series), [])

    def test_zscore_flat_series_no_anomaly(self):
        self.assertEqual(zscore_anomalies({"cpu": pts([5.0] * 30)}), [])

    def test_percentile(self):
        p = pts([10, 20, 30, 40, 50])
        self.assertEqual(percentile(p, 95), 50.0)
        self.assertEqual(percentile(p, 50), 30.0)
        self.assertIsNone(percentile([], 95))


if __name__ == "__main__":
    unittest.main()
