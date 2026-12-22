"""Chain-aware delay cascade simulation with linear decay and real wall-clock latency.

Replaces the legacy non-decaying `max(carry, ...)` bug with true linear decay
over follower gaps (`0 < gap <= 90` min). All mitigation parameters are
explicitly tagged as `data_origin = "HEURISTIC_FALLBACK"`.
"""

from __future__ import annotations

import math
import time
from typing import Any

from config.corridor_rules import DataOrigin

# Heuristic cascade parameters (HEURISTIC_FALLBACK — calibrate with live RTIS logs later).
MAX_CASCADE_GAP_MIN: float = 90.0
BASE_MITIGATION_FRACTION: float = 0.25
PRIORITY_MITIGATION_GAIN: float = 0.35


def _gap_decay_factor(gap_min: float) -> float:
    """Linear decay factor across follower gaps in `[0, MAX_CASCADE_GAP_MIN]`."""
    if not math.isfinite(gap_min) or gap_min < 0:
        raise ValueError(f"Follower gap must be finite and non-negative, got {gap_min}.")
    if gap_min == 0:
        return 1.0
    if gap_min <= MAX_CASCADE_GAP_MIN:
        return max(0.0, 1.0 - (gap_min / MAX_CASCADE_GAP_MIN))
    return 0.0


def simulate_delay_cascade(
    initial_delay_min: float,
    follower_gaps_min: list[float],
    priority_scores: list[float],
) -> dict[str, Any]:
    """Simulate chain-aware delay propagation with and without Path-Setu priority attenuation."""
    t0 = time.perf_counter()

    init_delay = float(initial_delay_min)
    if not math.isfinite(init_delay) or init_delay < 0:
        raise ValueError(
            f"initial_delay_min must be finite and non-negative, got {initial_delay_min}."
        )
    if len(follower_gaps_min) != len(priority_scores):
        raise ValueError(
            "follower_gaps_min and priority_scores must have identical lengths "
            f"(got {len(follower_gaps_min)} and {len(priority_scores)})."
        )

    without_delays: list[float] = []
    with_delays: list[float] = []

    carry_without = init_delay
    carry_with = init_delay

    for gap_raw, prio_raw in zip(follower_gaps_min, priority_scores):
        decay = _gap_decay_factor(float(gap_raw))
        prio_val = float(prio_raw)
        if not math.isfinite(prio_val):
            raise ValueError(f"priority_score must be finite, got {prio_raw}.")

        # Unmitigated chain-aware linear decay (strictly non-increasing, >= 0)
        carry_without = max(0.0, carry_without * decay)
        without_delays.append(round(carry_without, 4))

        # Co-pilot priority attenuation (HEURISTIC_FALLBACK)
        prio_norm = min(max(prio_val, 0.0), 100.0) / 100.0
        mitigation = BASE_MITIGATION_FRACTION + (PRIORITY_MITIGATION_GAIN * prio_norm)
        carry_with = max(0.0, carry_with * decay * (1.0 - mitigation))
        with_delays.append(round(carry_with, 4))

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 4)

    return {
        "initial_delay_min": round(float(initial_delay_min), 4),
        "follower_gaps_min": [float(g) for g in follower_gaps_min],
        "without_system_delays": without_delays,
        "with_system_delays": with_delays,
        "total_minutes_without": round(sum(without_delays), 4),
        "total_minutes_with": round(sum(with_delays), 4),
        "compute_ms": compute_ms,
        "data_origin": DataOrigin.HEURISTIC_FALLBACK.value,
    }
