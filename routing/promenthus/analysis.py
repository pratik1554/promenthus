"""Forecasting and anomaly analysis over series points."""

import math

MIN_FORECAST_POINTS = 5
DEFAULT_HORIZON_SECONDS = 6 * 3600
ANOMALY_MIN_POINTS = 20
ANOMALY_Z_THRESHOLD = 3.0


def linear_forecast(points, target, max_horizon=DEFAULT_HORIZON_SECONDS):
    """Estimate seconds until value reaches target, or None if not trending there.

    Works for both rising trends approaching an upper threshold and falling
    trends approaching a lower threshold. points oldest first.
    """
    if len(points) < MIN_FORECAST_POINTS or not math.isfinite(target):
        return None
    t0 = points[0]["ts"]
    xs = [p["ts"] - t0 for p in points]
    ys = [p["value"] for p in points]
    n = len(points)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx == 0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = sxy / sxx
    if not math.isfinite(slope) or slope == 0:
        return None
    current = ys[-1]
    eta = (target - current) / slope
    if not math.isfinite(eta) or eta <= 0 or eta > max_horizon:
        return None
    return eta


def zscore_anomalies(series_points, threshold=ANOMALY_Z_THRESHOLD):
    """Flag series whose last value deviates strongly from recent history.

    series_points: dict series -> list of {"value", "ts"} oldest first.
    Returns list of {"series", "value", "mean", "stddev", "zscore"}.
    """
    anomalies = []
    for series, points in series_points.items():
        if len(points) < ANOMALY_MIN_POINTS:
            continue
        history = [p["value"] for p in points[:-1]]
        last = points[-1]["value"]
        mean = sum(history) / len(history)
        var = sum((v - mean) ** 2 for v in history) / len(history)
        std = math.sqrt(var)
        if std <= 0:
            continue
        z = abs(last - mean) / std
        if z >= threshold:
            anomalies.append(
                {
                    "series": series,
                    "value": last,
                    "mean": mean,
                    "stddev": std,
                    "zscore": z,
                }
            )
    anomalies.sort(key=lambda a: a["zscore"], reverse=True)
    return anomalies


def percentile(points, pct):
    """Nearest-rank percentile of point values. Returns None for empty input."""
    values = sorted(p["value"] for p in points)
    if not values:
        return None
    if pct <= 0:
        return values[0]
    if pct >= 100:
        return values[-1]
    rank = math.ceil(pct / 100.0 * len(values))
    return values[max(0, min(len(values) - 1, rank - 1))]
