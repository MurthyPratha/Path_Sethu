"""Background worker tasks for Path-Setu weekly tactical and 26-week strategic rolls.

Safely degrades to synchronous local execution (`worker_mode="LOCAL_SYNC_FALLBACK"`)
when Celery or Redis is not installed/configured.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable

from config.corridor_rules import HEADWAY_BUFFER_MIN, merge_data_origins
from db.session import get_connection, init_db
from ml.scorer import score_stage_a
from solver.cluster import cluster_defects
from solver.cpsat_scheduler import schedule_cpsat

CELERY_BROKER_URL: str | None = os.getenv("CELERY_BROKER_URL") or None

try:
    from celery import Celery  # type: ignore[import-not-found]

    _CELERY_LIB_INSTALLED = True
except Exception:
    Celery = None
    _CELERY_LIB_INSTALLED = False

CELERY_AVAILABLE: bool = bool(_CELERY_LIB_INSTALLED and CELERY_BROKER_URL)

celery_app = (
    Celery("path_setu", broker=CELERY_BROKER_URL)
    if CELERY_AVAILABLE and Celery is not None
    else None
)


def _register_task(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        if celery_app is not None:
            return celery_app.task(name=name)(fn)
        return fn

    return decorator


def _load_corridor_snapshot() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    conn = init_db(get_connection())
    try:
        defects = [dict(r) for r in conn.execute("SELECT * FROM defects ORDER BY id").fetchall()]
        schedule = [
            dict(r) for r in conn.execute("SELECT * FROM train_schedule ORDER BY dep_min").fetchall()
        ]
        return defects, schedule
    finally:
        conn.close()


def _attach_block_metrics(
    blocks: list[dict[str, Any]],
    defects_by_id: dict[str, dict[str, Any]],
    scores_by_id: dict[str, int],
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for block in blocks:
        member_ids = block["task_ids"]
        member_scores = [scores_by_id[tid] for tid in member_ids if tid in scores_by_id]
        member_depts = sorted(
            {
                str(defects_by_id[tid]["source_dept"])
                for tid in member_ids
                if tid in defects_by_id
            }
        )
        avg_score = sum(member_scores) / len(member_scores) if member_scores else 50.0
        duration = 120 if len(member_ids) >= 2 else 90
        enriched.append(
            {
                **block,
                "priority": round(avg_score, 2),
                "departments": member_depts,
                "duration_min": duration,
            }
        )
    return enriched


@_register_task("path_setu.run_weekly_tactical_solve")
def run_weekly_tactical_solve(
    eps_km: float = 2.0,
    time_limit_s: float = 5.0,
    buffer_min: int = HEADWAY_BUFFER_MIN,
    window_tolerance_min: int | None = None,
) -> dict[str, Any]:
    """Run scoring -> UP/DN clustering -> CP-SAT/fallback solve for one tactical week."""
    t0 = time.perf_counter()
    defects, schedule = _load_corridor_snapshot()
    if not defects:
        return {
            "worker_mode": "CELERY" if CELERY_AVAILABLE else "LOCAL_SYNC_FALLBACK",
            "status": "NO_DEFECTS",
            "blocks_count": 0,
            "plans_count": 0,
            "unscheduled_count": 0,
            "conflict_count": 0,
            "solve_ms": round((time.perf_counter() - t0) * 1000.0, 4),
            "data_origin": "HEURISTIC_FALLBACK",
        }

    scores_by_id = {d["id"]: score_stage_a(d)["score"] for d in defects}
    defects_by_id = {d["id"]: d for d in defects}
    blocks = cluster_defects(
        defects,
        eps_km=eps_km,
        min_samples=2,
        window_tolerance_min=window_tolerance_min,
    )
    enriched_blocks = _attach_block_metrics(blocks, defects_by_id, scores_by_id)
    solve_result = schedule_cpsat(
        enriched_blocks,
        schedule,
        time_limit_s=time_limit_s,
        buffer_min=buffer_min,
    )

    return {
        "worker_mode": "CELERY" if CELERY_AVAILABLE else "LOCAL_SYNC_FALLBACK",
        "status": solve_result["status"],
        "solver_used": solve_result["solver_used"],
        "fallback_triggered": solve_result["fallback_triggered"],
        "blocks_count": len(enriched_blocks),
        "plans_count": len(solve_result["plans"]),
        "unscheduled_count": len(solve_result["unscheduled"]),
        "conflict_count": solve_result["conflict_count"],
        "solve_ms": solve_result["solve_ms"],
        "total_ms": round((time.perf_counter() - t0) * 1000.0, 4),
        "data_origin": solve_result["data_origin"],
        "plans": solve_result["plans"],
    }


@_register_task("path_setu.run_26week_strategic_roll")
def run_26week_strategic_roll(
    weeks: int = 26,
    eps_km: float = 2.0,
    time_limit_s: float = 5.0,
) -> dict[str, Any]:
    """Execute a rolling strategic horizon projection over persisted corridor data.

    Multi-week carryover projections use heuristic aging/growth assumptions and are
    therefore explicitly tagged with `HEURISTIC_FALLBACK` provenance.
    """
    if weeks < 1 or weeks > 52:
        raise ValueError(f"weeks must be between 1 and 52, got {weeks}.")

    t0 = time.perf_counter()
    defects, schedule = _load_corridor_snapshot()
    base_origin = merge_data_origins(
        [d.get("data_origin") for d in defects]
        + [s.get("data_origin") for s in schedule]
        + ["HEURISTIC_FALLBACK"]
    )

    weekly_roll: list[dict[str, Any]] = []
    if not defects:
        return {
            "worker_mode": "CELERY" if CELERY_AVAILABLE else "LOCAL_SYNC_FALLBACK",
            "weeks": weeks,
            "weekly_roll": [],
            "total_projected_blocks": 0,
            "total_projected_minutes": 0,
            "compute_ms": round((time.perf_counter() - t0) * 1000.0, 4),
            "data_origin": base_origin,
        }

    # Solve week 1 once for realistic capacity baseline, then project aging backlog across weeks.
    base_scores = {d["id"]: score_stage_a(d)["score"] for d in defects}
    defects_by_id = {d["id"]: d for d in defects}
    blocks = cluster_defects(defects, eps_km=eps_km, min_samples=2)
    enriched_blocks = _attach_block_metrics(blocks, defects_by_id, base_scores)
    week1_solve = schedule_cpsat(enriched_blocks, schedule, time_limit_s=time_limit_s)
    weekly_capacity = max(1, len(week1_solve["plans"]))
    avg_duration = (
        round(sum(p["duration_min"] for p in week1_solve["plans"]) / len(week1_solve["plans"]))
        if week1_solve["plans"]
        else 120
    )

    backlog_count = len(defects)
    total_blocks = 0
    total_minutes = 0

    for week_idx in range(1, weeks + 1):
        # Simple deterministic inflow/clearance balance tagged HEURISTIC_FALLBACK
        new_inflow = max(1, round(len(defects) * 0.15)) if week_idx > 1 else 0
        backlog_count += new_inflow
        scheduled_blocks = min(weekly_capacity, max(1, (backlog_count + 1) // 2))
        cleared_defects = min(backlog_count, scheduled_blocks * 2)
        backlog_count = max(0, backlog_count - cleared_defects)
        block_minutes = scheduled_blocks * avg_duration

        total_blocks += scheduled_blocks
        total_minutes += block_minutes
        weekly_roll.append(
            {
                "week": week_idx,
                "scheduled_blocks": scheduled_blocks,
                "block_minutes": block_minutes,
                "cleared_defects": cleared_defects,
                "ending_backlog": backlog_count,
                "solver_used": week1_solve["solver_used"] if week_idx == 1 else "HEURISTIC_PROJECTION",
                "conflict_count": week1_solve["conflict_count"] if week_idx == 1 else 0,
                "data_origin": base_origin,
            }
        )

    return {
        "worker_mode": "CELERY" if CELERY_AVAILABLE else "LOCAL_SYNC_FALLBACK",
        "weeks": weeks,
        "eps_km": eps_km,
        "baseline_solve_ms": week1_solve["solve_ms"],
        "baseline_solver_used": week1_solve["solver_used"],
        "weekly_roll": weekly_roll,
        "total_projected_blocks": total_blocks,
        "total_projected_minutes": total_minutes,
        "compute_ms": round((time.perf_counter() - t0) * 1000.0, 4),
        "data_origin": base_origin,
    }
