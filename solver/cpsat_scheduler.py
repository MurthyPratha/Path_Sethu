"""OR-Tools CP-SAT scheduler with strict UP/DN isolation and headway safety rules.

Key correctness guarantees:
- Overlapping/adjacent train forbidden intervals `[dep - B, dep + B)` are **merged**
  per direction before calling `AddNoOverlap`, preventing false `INFEASIBLE` results
  when two trains depart within `2 * buffer_min` of each other.
- Input validation fails loudly before entering the OR-Tools fallback handler.
- Output `data_origin` is derived honestly via `merge_data_origins()`.
- Automatically falls back to `schedule_greedy()` if CP-SAT returns `INFEASIBLE`,
  `UNKNOWN`, exceeds `time_limit_s`, or encounters a runtime/import error.
"""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from config.corridor_rules import HEADWAY_BUFFER_MIN, merge_data_origins
from solver.greedy_fallback import (
    _resolve_direction,
    _resolve_duration,
    _resolve_priority,
    build_forbidden_intervals,
    extract_train_departures,
    merge_intervals,
    schedule_greedy,
    verify_plans,
)

# Import OR-Tools once at module load so cold-start import latency does not
# inflate measured `solve_ms`, while preserving graceful fallback if missing.
try:
    from ortools.sat.python import cp_model as _cp_model
    _ORTOOLS_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # pragma: no cover - environment fallback path
    _cp_model = None
    _ORTOOLS_IMPORT_ERROR = _exc

HORIZON_START = 0
HORIZON_END = 1440
MULTI_DEPT_BONUS_PER_EXTRA = 15.0
WEIGHT_SCALE = 10


def _bundle_bonus(block: dict[str, Any]) -> float:
    """Compute multi-department bundling bonus for blocks combining TMS/SMMS/TDMS."""
    for key in ("departments", "source_depts"):
        depts = block.get(key)
        if isinstance(depts, (list, tuple, set)):
            unique_depts = {str(d).strip().upper() for d in depts if str(d).strip()}
            if len(unique_depts) > 1:
                return MULTI_DEPT_BONUS_PER_EXTRA * (len(unique_depts) - 1)
    if block.get("is_multi_dept"):
        return MULTI_DEPT_BONUS_PER_EXTRA
    return 0.0


def _derive_origin(
    shadow_blocks: list[dict[str, Any]],
    train_schedule: list[dict[str, Any]],
) -> str:
    origins = [b.get("data_origin") for b in shadow_blocks] + [
        s.get("data_origin") for s in train_schedule
    ]
    return merge_data_origins(origins)


def _run_fallback(
    shadow_blocks: list[dict[str, Any]],
    train_schedule: list[dict[str, Any]],
    buffer_min: int,
    reason: str,
    started_at: float,
    occupied_intervals: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, Any]:
    fallback = schedule_greedy(
        shadow_blocks=shadow_blocks,
        train_schedule=train_schedule,
        horizon_start=HORIZON_START,
        horizon_end=HORIZON_END,
        buffer_min=buffer_min,
        occupied_intervals=occupied_intervals,
    )
    fallback["fallback_triggered"] = True
    fallback["fallback_reason"] = reason
    fallback["solver_used"] = "GREEDY_FALLBACK"
    fallback["solve_ms"] = round((time.perf_counter() - started_at) * 1000.0, 4)
    return fallback


def schedule_cpsat(
    shadow_blocks: list[dict[str, Any]],
    train_schedule: list[dict[str, Any]],
    time_limit_s: float = 5.0,
    buffer_min: int = HEADWAY_BUFFER_MIN,
    occupied_intervals: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, Any]:
    """Optimize Shadow Block placement via OR-Tools CP-SAT with strict safety rules."""
    t0 = time.perf_counter()

    # Validate inputs loudly BEFORE entering solver fallback try/except.
    if buffer_min < 0:
        raise ValueError(f"buffer_min must be non-negative, got {buffer_min}.")
    deps_by_dir = extract_train_departures(train_schedule)
    normalized_blocks = [
        {
            "id": str(block.get("id") or f"SB-{idx + 1:03d}"),
            "direction": _resolve_direction(block.get("line_direction")),
            "duration": _resolve_duration(block),
            "priority": _resolve_priority(block),
            "bonus": _bundle_bonus(block),
        }
        for idx, block in enumerate(shadow_blocks)
    ]
    derived_origin = _derive_origin(shadow_blocks, train_schedule)

    if time_limit_s <= 0:
        return _run_fallback(
            shadow_blocks,
            train_schedule,
            buffer_min,
            reason=f"Non-positive time_limit_s ({time_limit_s})",
            started_at=t0,
            occupied_intervals=occupied_intervals,
        )

    if not normalized_blocks:
        return {
            "plans": [],
            "unscheduled": [],
            "status": "OPTIMAL",
            "solver_used": "OR_TOOLS_CPSAT",
            "fallback_triggered": False,
            "conflict_count": 0,
            "solve_ms": round((time.perf_counter() - t0) * 1000.0, 4),
            "data_origin": derived_origin,
        }

    if _cp_model is None:
        return _run_fallback(
            shadow_blocks,
            train_schedule,
            buffer_min,
            reason=f"OR-Tools import error: {_ORTOOLS_IMPORT_ERROR}",
            started_at=t0,
            occupied_intervals=occupied_intervals,
        )
    cp_model = _cp_model

    try:
        model = cp_model.CpModel()
        intervals_by_dir: dict[str, list[Any]] = defaultdict(list)

        # Merge overlapping/adjacent train forbidden intervals and pre-approved block
        # windows per direction so AddNoOverlap never hits false INFEASIBLE.
        all_dirs = set(deps_by_dir.keys()) | (
            set(occupied_intervals.keys()) if occupied_intervals else set()
        )
        for direction in all_dirs:
            raw_forbidden: list[tuple[int, int]] = []
            if buffer_min > 0:
                raw_forbidden.extend(
                    build_forbidden_intervals(
                        deps_by_dir.get(direction, []), buffer_min, HORIZON_START, HORIZON_END
                    )
                )
            if occupied_intervals and direction in occupied_intervals:
                raw_forbidden.extend(occupied_intervals[direction])
            merged_forbidden = merge_intervals(raw_forbidden)
            for seg_idx, (f_start, f_end) in enumerate(merged_forbidden):
                intervals_by_dir[direction].append(
                    model.NewFixedSizeIntervalVar(
                        f_start, f_end - f_start, f"blocked_{direction}_{seg_idx}"
                    )
                )

        decision_vars: list[dict[str, Any]] = []
        objective_terms: list[Any] = []

        for idx, block in enumerate(normalized_blocks):
            if block["duration"] > (HORIZON_END - HORIZON_START):
                decision_vars.append(
                    {
                        **block,
                        "present": None,
                        "start": None,
                        "end": None,
                    }
                )
                continue

            start_var = model.NewIntVar(HORIZON_START, HORIZON_END - block["duration"], f"s_{idx}")
            end_var = model.NewIntVar(HORIZON_START + block["duration"], HORIZON_END, f"e_{idx}")
            present_var = model.NewBoolVar(f"p_{idx}")
            interval_var = model.NewOptionalIntervalVar(
                start_var, block["duration"], end_var, present_var, f"iv_{idx}"
            )
            intervals_by_dir[block["direction"]].append(interval_var)

            # With buffer_min == 0, enforce no train strictly inside (start, end).
            if buffer_min == 0:
                for dep in sorted(set(deps_by_dir.get(block["direction"], []))):
                    if HORIZON_START < dep < HORIZON_END:
                        before = model.NewBoolVar(f"b_{idx}_{dep}")
                        after = model.NewBoolVar(f"a_{idx}_{dep}")
                        model.Add(end_var <= dep).OnlyEnforceIf(before)
                        model.Add(start_var >= dep).OnlyEnforceIf(after)
                        model.AddBoolOr([present_var.Not(), before, after])

            weight = max(1, int(round((block["priority"] + block["bonus"]) * WEIGHT_SCALE)))
            objective_terms.append(weight * present_var)

            decision_vars.append(
                {
                    **block,
                    "present": present_var,
                    "start": start_var,
                    "end": end_var,
                }
            )

        for direction_intervals in intervals_by_dir.values():
            if len(direction_intervals) > 1:
                model.AddNoOverlap(direction_intervals)

        if objective_terms:
            model.Maximize(sum(objective_terms))

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = float(time_limit_s)
        solver.parameters.num_search_workers = 1

        status_code = solver.Solve(model)
        status_name = solver.StatusName(status_code)

        if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return _run_fallback(
                shadow_blocks,
                train_schedule,
                buffer_min,
                reason=f"CP-SAT returned status {status_name}",
                started_at=t0,
                occupied_intervals=occupied_intervals,
            )

        plans: list[dict[str, Any]] = []
        unscheduled: list[str] = []
        for entry in decision_vars:
            if entry["present"] is not None and solver.Value(entry["present"]) == 1:
                start_val = int(solver.Value(entry["start"]))
                end_val = int(solver.Value(entry["end"]))
                plans.append(
                    {
                        "shadow_block_id": entry["id"],
                        "line_direction": entry["direction"],
                        "start_min": start_val,
                        "end_min": end_val,
                        "duration_min": entry["duration"],
                        "priority": round(entry["priority"], 4),
                        "solver_used": "OR_TOOLS_CPSAT",
                        "conflict_count": 0,
                        "data_origin": derived_origin,
                    }
                )
            else:
                unscheduled.append(entry["id"])

        conflict_count = verify_plans(plans, train_schedule, buffer_min=buffer_min)
        if conflict_count > 0:
            return _run_fallback(
                shadow_blocks,
                train_schedule,
                buffer_min,
                reason=f"Post-solve verification detected {conflict_count} conflicts",
                started_at=t0,
                occupied_intervals=occupied_intervals,
            )

        plans.sort(key=lambda p: (p["line_direction"], p["start_min"], p["shadow_block_id"]))
        solve_ms = round((time.perf_counter() - t0) * 1000.0, 4)

        return {
            "plans": plans,
            "unscheduled": unscheduled,
            "status": status_name,
            "solver_used": "OR_TOOLS_CPSAT",
            "fallback_triggered": False,
            "conflict_count": conflict_count,
            "solve_ms": solve_ms,
            "data_origin": derived_origin,
        }
    except Exception as exc:
        return _run_fallback(
            shadow_blocks,
            train_schedule,
            buffer_min,
            reason=f"CP-SAT runtime error: {exc}",
            started_at=t0,
            occupied_intervals=occupied_intervals,
        )
