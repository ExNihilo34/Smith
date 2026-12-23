"""The detector Smith inherited from AnomalyFlagger 1.0.0, plus a calmer version.

``flag_anomalies`` is the original: a reading is unusual when it sits far from
the median of the readings just before it. ``robust_flag`` is the same idea
with two fixes learned from the fleet's real history: a minimum yardstick (so
a column of identical numbers does not make every tiny wobble look infinite)
and an optional direction (only too high, or only too low).
"""

from __future__ import annotations

import math


def _median(sorted_values: list[float]) -> float:
    n = len(sorted_values)
    mid = n // 2
    if n % 2:
        return sorted_values[mid]
    return (sorted_values[mid - 1] + sorted_values[mid]) / 2.0


def median(values) -> float:
    return _median(sorted(values))


def mad(values, center: float | None = None) -> float:
    """Median absolute deviation: the typical distance from the median."""
    values = list(values)
    if center is None:
        center = median(values)
    return _median(sorted(abs(x - center) for x in values))


def flag_anomalies(values: list[float], window: int = 5, threshold: float = 3.0) -> list[int]:
    """Indexes of readings far from the median of the previous ``window`` readings.

    Unchanged from AnomalyFlagger 1.0.0: flagged when ``|value - median|`` is
    greater than ``threshold * MAD``; if MAD is zero any different value is
    flagged; the first ``window`` readings are never flagged.
    """
    if isinstance(window, bool) or not isinstance(window, int):
        raise ValueError(f"window must be an integer >= 2, got {window!r}")
    if window < 2:
        raise ValueError(f"window must be >= 2, got {window}")
    try:
        threshold_ok = math.isfinite(float(threshold)) and float(threshold) > 0
    except (TypeError, ValueError):
        threshold_ok = False
    if not threshold_ok:
        raise ValueError(f"threshold must be a finite number > 0, got {threshold!r}")
    threshold = float(threshold)
    flagged: list[int] = []
    for i in range(window, len(values)):
        win = sorted(values[i - window:i])
        med = _median(win)
        spread = _median(sorted(abs(x - med) for x in win))
        deviation = abs(values[i] - med)
        if spread == 0:
            if deviation > 0:
                flagged.append(i)
        elif deviation > threshold * spread:
            flagged.append(i)
    return flagged


def robust_flag(
    history: list[float],
    value: float,
    *,
    window: int = 20,
    min_points: int = 10,
    k: float = 5.0,
    floor_abs: float = 0.0,
    floor_rel: float = 0.0,
    side: str = "both",
) -> dict | None:
    """Is ``value`` unusual compared with the last ``window`` readings in ``history``?

    Returns None when it is ordinary or there is too little history, otherwise
    a dict with the median, the yardstick used and how many yardsticks away it is.
    The yardstick is the largest of 1.4826 x MAD, ``floor_abs`` and
    ``floor_rel`` x |median|, so it can never collapse to zero.
    ``side`` is "high", "low" or "both".
    """
    if side not in ("high", "low", "both"):
        raise ValueError("side must be 'high', 'low' or 'both'")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    recent = [float(x) for x in history[-window:] if isinstance(x, (int, float)) and math.isfinite(x)]
    if not math.isfinite(value) or len(recent) < max(2, min_points):
        return None
    med = median(recent)
    scale = max(1.4826 * mad(recent, med), float(floor_abs), float(floor_rel) * abs(med))
    if scale <= 0:
        return None
    diff = value - med
    if side == "high" and diff <= 0:
        return None
    if side == "low" and diff >= 0:
        return None
    score = abs(diff) / scale
    if score <= k:
        return None
    return {"median": med, "scale": scale, "score": score, "value": value}
