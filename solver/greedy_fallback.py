"""Verified strict-headway greedy fallback scheduler for Path-Setu.

Boundary rule (single source of truth from `config.corridor_rules`):
- A train departure `dep` conflicts with a maintenance block `[start_min, end_min]`
  iff `(start_min - buffer_min) < dep < (end_min + buffer_min)`.
- Exact boundary touch (`dep == start_min - buffer_min` or `dep == end_min + buffer_min`)
  is NOT a conflict.
"""

from __future__ import annotations

import bisect
import math
import time
from collections import defaultdict
from typing import Any

from config.corridor_rules import DataOrigin, HEADWAY_BUFFER_MIN, LineDirection

DEFAULT_DURATION_MIN = 120


def _resolve_direction(raw: Any) -> str:
    if isinstance(raw, LineDirection):
        return raw.value
    normalized = str(raw or "").strip().upper()
    return LineDirection(normalized).value


def _resolve_priority(block: dict[str, Any]) -> float:
    for key in ("priority", "urgency", "score", "stage_a_score"):
        if key in block and block[key] is not None:
            val = float(block[key])
            if not math.isfinite(val):
                raise ValueError(f"Shadow block {key} must be finite, got {val}.")
            return val
    return 50.0


def _resolve_duration(block: dict[str, Any]) -> int:
    duration = int(block.get("duration_min", DEFAULT_DURATION_MIN))
    if duration <= 0:
        raise ValueError(f"Shadow block duration_min must be positive, got {duration}.")
    return duration


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent half-open `[start, end)` intervals in `O(n log n)`."""
    non_empty = [(s, e) for s, e in intervals if e > s]
    if not non_empty:
        return []
    non_empty.sort()
    merged: list[tuple[int, int]] = [non_empty[0]]
    for start, end in non_empty[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def build_forbidden_intervals(
    train_deps_min: list[int],
    buffer_min: int,
    horizon_start: int = 0,
    horizon_end: int = 1440,
) -> list[tuple[int, int]]:
    """Build merged half-open forbidden train intervals `[dep - B, dep + B)`.

    For `buffer_min > 0`, intersecting `[start, end)` with `[dep - B, dep + B)`
    is mathematically identical to the strict `<` rule:
      `(start - B) < dep < (end + B)`.
    """
    if buffer_min <= 0 or not train_deps_min:
        return []
    raw: list[tuple[int, int]] = []
    for dep in train_deps_min:
        f_start = max(horizon_start, dep - buffer_min)
        f_end = min(horizon_end, dep + buffer_min)
        if f_end > f_start:
            raw.append((f_start, f_end))
    return merge_intervals(raw)


def extract_train_departures(train_schedule: list[dict[str, Any]]) -> dict[str, list[int]]:
    """Extract sorted departure minutes strictly partitioned by `line_direction`."""
    deps_by_dir: dict[str, list[int]] = defaultdict(list)
    for stop in train_schedule:
        direction = _resolve_direction(stop.get("line_direction"))
        dep = int(stop["dep_min"])
        deps_by_dir[direction].append(dep)
    for direction in deps_by_dir:
        deps_by_dir[direction].sort()
    return deps_by_dir


def _has_conflict_sorted(
    start_min: int,
    end_min: int,
    sorted_deps: list[int],
    buffer_min: int,
) -> bool:
    """`O(log T)` strict `<` headway check against a sorted departure list."""
    if not sorted_deps:
        return False
    lower = start_min - buffer_min
    upper = end_min + buffer_min
    idx = bisect.bisect_right(sorted_deps, lower)
    return idx < len(sorted_deps) and sorted_deps[idx] < upper


def has_headway_conflict(
    start_min: int,
    end_min: int,
    train_deps_min: list[int],
    buffer_min: int = HEADWAY_BUFFER_MIN,
) -> bool:
    """Return True iff any departure violates the strict `< buffer_min` headway rule."""
    if end_min < start_min:
        raise ValueError(f"end_min ({end_min}) must be >= start_min ({start_min}).")
    if buffer_min < 0:
        raise ValueError(f"buffer_min must be non-negative, got {buffer_min}.")

    lower = start_min - buffer_min
    upper = end_min + buffer_min
    return any(lower < dep < upper for dep in train_deps_min)


def verify_plans(
    plans: list[dict[str, Any]],
    train_schedule: list[dict[str, Any]],
    buffer_min: int = HEADWAY_BUFFER_MIN,
) -> int:
    """Independently count headway and same-line block-overlap conflicts."""
    deps_by_dir = extract_train_departures(train_schedule)
    by_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)
    conflicts = 0

    for plan in plans:
        direction = _resolve_direction(plan.get("line_direction"))
        start = int(plan["start_min"])
        end = int(plan["end_min"])
        if end < start:
            conflicts += 1
        elif _has_conflict_sorted(start, end, deps_by_dir.get(direction, []), buffer_min):
            conflicts += 1
        by_dir[direction].append(plan)

    for direction_plans in by_dir.values():
        ordered = sorted(direction_plans, key=lambda p: (int(p["start_min"]), int(p["end_min"])))
        for idx in range(len(ordered) - 1):
            if int(ordered[idx]["end_min"]) > int(ordered[idx + 1]["start_min"]):
                conflicts += 1

    return conflicts


def _find_earliest_slot(
    duration: int,
    merged_blocked: list[tuple[int, int]],
    train_deps_min: list[int],
    horizon_start: int,
    horizon_end: int,
    buffer_min: int,
) -> int | None:
    """Find the earliest conflict-free start minute in a single `O(M)` pass."""
    limit = horizon_end - duration
    if limit < horizon_start:
        return None

    candidate = horizon_start
    if buffer_min == 0:
        # With zero buffer, only trains strictly INSIDE (start, end) conflict.
        dep_idx = 0
        blk_idx = 0
        while candidate <= limit:
            while blk_idx < len(merged_blocked) and merged_blocked[blk_idx][1] <= candidate:
                blk_idx += 1
            if blk_idx < len(merged_blocked) and candidate + duration > merged_blocked[blk_idx][0]:
                candidate = merged_blocked[blk_idx][1]
                continue
            while dep_idx < len(train_deps_min) and train_deps_min[dep_idx] <= candidate:
                dep_idx += 1
            if dep_idx < len(train_deps_min) and train_deps_min[dep_idx] < candidate + duration:
                candidate = train_deps_min[dep_idx]
                continue
            return candidate
        return None

    for b_start, b_end in merged_blocked:
        if b_end <= candidate:
            continue
        if candidate + duration <= b_start:
            return candidate
        candidate = max(candidate, b_end)
        if candidate > limit:
            return None

    return candidate if candidate <= limit else None


def schedule_greedy(
    shadow_blocks: list[dict[str, Any]],
    train_schedule: list[dict[str, Any]],
    horizon_start: int = 0,
    horizon_end: int = 1440,
    buffer_min: int = HEADWAY_BUFFER_MIN,
    occupied_intervals: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, Any]:
    """Schedule Shadow Blocks greedily by priority with verified strict headway safety."""
    t0 = time.perf_counter()

    if horizon_end < horizon_start:
        raise ValueError(
            f"horizon_end ({horizon_end}) must be >= horizon_start ({horizon_start})."
        )
    if buffer_min < 0:
        raise ValueError(f"buffer_min must be non-negative, got {buffer_min}.")

    deps_by_dir = extract_train_departures(train_schedule)
    # Pre-compute merged forbidden intervals once per direction (including pre-approved blocks).
    blocked_by_dir: dict[str, list[tuple[int, int]]] = {}
    all_dirs = set(deps_by_dir.keys()) | (set(occupied_intervals.keys()) if occupied_intervals else set())
    for direction in all_dirs:
        raw_blocked = build_forbidden_intervals(
            deps_by_dir.get(direction, []), buffer_min, horizon_start, horizon_end
        )
        if occupied_intervals and direction in occupied_intervals:
            raw_blocked = raw_blocked + list(occupied_intervals[direction])
        blocked_by_dir[direction] = merge_intervals(raw_blocked)

    normalized_blocks = [
        (
            str(block.get("id") or f"SB-{idx + 1:03d}"),
            _resolve_direction(block.get("line_direction")),
            _resolve_duration(block),
            _resolve_priority(block),
        )
        for idx, block in enumerate(shadow_blocks)
    ]
    normalized_blocks.sort(key=lambda item: (-item[3], item[0]))

    plans: list[dict[str, Any]] = []
    unscheduled: list[str] = []

    for block_id, direction, duration, priority in normalized_blocks:
        merged_blocked = blocked_by_dir.get(direction, [])
        slot_start = _find_earliest_slot(
            duration=duration,
            merged_blocked=merged_blocked,
            train_deps_min=deps_by_dir.get(direction, []),
            horizon_start=horizon_start,
            horizon_end=horizon_end,
            buffer_min=buffer_min,
        )
        if slot_start is None:
            unscheduled.append(block_id)
            continue

        slot_end = slot_start + duration
        # Insert new block and keep blocked list merged in sorted order
        blocked_by_dir[direction] = merge_intervals(merged_blocked + [(slot_start, slot_end)])
        plans.append(
            {
                "shadow_block_id": block_id,
                "line_direction": direction,
                "start_min": slot_start,
                "end_min": slot_end,
                "duration_min": duration,
                "priority": round(priority, 4),
                "solver_used": "GREEDY_FALLBACK",
                "conflict_count": 0,
                "data_origin": DataOrigin.HEURISTIC_FALLBACK.value,
            }
        )

    conflict_count = verify_plans(plans, train_schedule, buffer_min=buffer_min)
    solve_ms = round((time.perf_counter() - t0) * 1000.0, 4)

    return {
        "plans": plans,
        "unscheduled": unscheduled,
        "status": "FEASIBLE" if not unscheduled else "PARTIAL",
        "solver_used": "GREEDY_FALLBACK",
        "fallback_triggered": False,
        "conflict_count": conflict_count,
        "solve_ms": solve_ms,
        "data_origin": DataOrigin.HEURISTIC_FALLBACK.value,
    }
