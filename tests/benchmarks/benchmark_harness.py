"""Deterministic benchmark harness for Path-Setu (Phase 5).

Produces `artifacts/eval_report.json` with safety/invariant verification gates,
real wall-clock latency measurements (`p50`/`p95`), and explicit data-origin
provenance accounting. Exits 0 iff all gates pass; exits 1 otherwise.

Usage:
    python tests/benchmarks/benchmark_harness.py
    python tests/benchmarks/benchmark_harness.py --iterations 15 --output artifacts/eval_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _path in (BACKEND_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from adapters.defects_adapter import ingest_defects_csv
from adapters.timetable_adapter import ingest_timetable_csv
from config.corridor_rules import (
    AssetCriticality,
    CORRIDOR_DEFAULT,
    DataOrigin,
    FORBIDDEN_LEGACY_CRITICALITY,
    HEADWAY_BUFFER_MIN,
    LineDirection,
)
from db.session import get_connection, init_db
from ml.scorer import score_stage_a
from solver.cluster import cluster_defects
from solver.cpsat_scheduler import schedule_cpsat
from solver.delay_cascade import simulate_delay_cascade
from solver.greedy_fallback import has_headway_conflict, verify_plans

DEFAULT_OUTPUT = REPO_ROOT / "artifacts" / "eval_report.json"
SAMPLE_DEFECTS_CSV = REPO_ROOT / "data" / "sample_fixtures" / "sample_defects.csv"
SAMPLE_TIMETABLE_CSV = REPO_ROOT / "data" / "sample_fixtures" / "sample_timetable.csv"
HISTORICAL_SYNTH_CSV = REPO_ROOT / "data" / "processed" / "historical_defects_with_outcomes.csv"
STAGE_B_METRICS_JSON = REPO_ROOT / "artifacts" / "xgb_metrics.json"
STAGE_B_MODEL_JSON = REPO_ROOT / "artifacts" / "xgb_stage_b.json"


def _percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile on non-empty float list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 4)
    weight = rank - low
    return round(ordered[low] * (1.0 - weight) + ordered[high] * weight, 4)


def _check_schema_enum_leakage(sample_defects: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """Count forbidden legacy criticality enums across config, fixtures, CSV, and DB."""
    leakage = 0
    checked_sources: dict[str, int] = {}

    allowed_values = {item.value for item in AssetCriticality}
    cfg_leaks = len(allowed_values & FORBIDDEN_LEGACY_CRITICALITY)
    leakage += cfg_leaks
    checked_sources["config_enum"] = len(allowed_values)

    sample_leaks = sum(
        1
        for d in sample_defects
        if str(d.get("asset_criticality", "")).strip().upper() in FORBIDDEN_LEGACY_CRITICALITY
    )
    leakage += sample_leaks
    checked_sources["sample_defects"] = len(sample_defects)

    hist_count = 0
    if HISTORICAL_SYNTH_CSV.is_file():
        with HISTORICAL_SYNTH_CSV.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                hist_count += 1
                if str(row.get("asset_criticality", "")).strip().upper() in FORBIDDEN_LEGACY_CRITICALITY:
                    leakage += 1
    checked_sources["historical_defects_csv"] = hist_count

    db_count = 0
    db_file = REPO_ROOT / "data" / "pathsetu.db"
    if db_file.is_file():
        conn = init_db(get_connection(db_file))
        try:
            rows = conn.execute("SELECT asset_criticality FROM defects").fetchall()
            db_count = len(rows)
            for (crit,) in rows:
                if str(crit or "").strip().upper() in FORBIDDEN_LEGACY_CRITICALITY:
                    leakage += 1
        finally:
            conn.close()
    checked_sources["sqlite_defects_table"] = db_count

    return leakage, checked_sources


def _check_stage_a_bounds(sample_defects: list[dict[str, Any]]) -> tuple[bool, int, int, int]:
    """Verify Stage A scores stay strict integers within [0, 100]."""
    probe_cases: list[dict[str, Any]] = [
        {
            "severity": "C",
            "asset_criticality": "E",
            "gmt_rate_per_week": 0.0,
            "age_days": 0,
            "tsr_kmph": None,
            "data_origin": DataOrigin.SYNTHETIC_SEEDED.value,
        },
        {
            "severity": "A",
            "asset_criticality": "A",
            "gmt_rate_per_week": 999.0,
            "age_days": 999,
            "tsr_kmph": 15,
            "data_origin": DataOrigin.SYNTHETIC_SEEDED.value,
        },
        *sample_defects,
    ]
    if HISTORICAL_SYNTH_CSV.is_file():
        with HISTORICAL_SYNTH_CSV.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                probe_cases.append(dict(row))

    min_score = 100
    max_score = 0
    all_ok = True
    for row in probe_cases:
        result = score_stage_a(row)
        s = result["score"]
        if not isinstance(s, int) or isinstance(s, bool) or s < 0 or s > 100:
            all_ok = False
        min_score = min(min_score, s)
        max_score = max(max_score, s)
    return all_ok, len(probe_cases), min_score, max_score


def _check_cross_line_merges(sample_defects: list[dict[str, Any]]) -> tuple[int, int]:
    """Confirm DBSCAN strictly partitions UP and DN even at identical km posts."""
    adversarial: list[dict[str, Any]] = [
        {"id": "ADV-UP-1", "line_direction": "UP", "km_post": 180.0, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "ADV-DN-1", "line_direction": "DN", "km_post": 180.0, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "ADV-UP-2", "line_direction": "UP", "km_post": 180.2, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "ADV-DN-2", "line_direction": "DN", "km_post": 180.2, "data_origin": "SYNTHETIC_SEEDED"},
    ]
    datasets = [sample_defects, adversarial]
    cross_merges = 0
    blocks_checked = 0

    for dataset in datasets:
        dir_by_id = {str(d["id"]): str(d["line_direction"]).strip().upper() for d in dataset}
        for eps in (0.5, 2.0, 5.0, 20.0):
            blocks = cluster_defects(dataset, eps_km=eps, min_samples=2)
            for block in blocks:
                blocks_checked += 1
                expected_dir = block["line_direction"]
                for tid in block["task_ids"]:
                    if dir_by_id.get(tid) != expected_dir:
                        cross_merges += 1
    return cross_merges, blocks_checked


def _check_headway_boundaries(sample_schedule: list[dict[str, Any]]) -> tuple[bool, int, int]:
    """Validate strict `< HEADWAY_BUFFER_MIN` boundary semantics and solver output."""
    checks: list[bool] = []
    block_start, block_end = 100, 200
    buf = HEADWAY_BUFFER_MIN  # 15

    # Exact conflict boundaries (gap = 14 min < 15 min)
    checks.append(has_headway_conflict(block_start, block_end, [block_start - (buf - 1)], buf) is True)
    checks.append(has_headway_conflict(block_start, block_end, [block_end + (buf - 1)], buf) is True)
    # Exact permitted boundaries (gap = 15 min == 15 min, NOT strict `<`)
    checks.append(has_headway_conflict(block_start, block_end, [block_start - buf], buf) is False)
    checks.append(has_headway_conflict(block_start, block_end, [block_end + buf], buf) is False)
    # Interior overlap
    checks.append(has_headway_conflict(block_start, block_end, [150], buf) is True)
    # Direction isolation in verify_plans
    up_only_plan = [{"id": "P1", "line_direction": "UP", "start_min": 100, "end_min": 200}]
    dn_only_train = [{"line_direction": "DN", "dep_min": 150}]
    v_cross = verify_plans(up_only_plan, dn_only_train, buffer_min=buf)
    checks.append(v_cross == 0)

    # Overlapping forbidden intervals inside CP-SAT scheduler (trains 10 min apart)
    tight_trains = [
        {"line_direction": "UP", "dep_min": 300, "data_origin": "VERIFIED_REAL"},
        {"line_direction": "UP", "dep_min": 310, "data_origin": "VERIFIED_REAL"},
        {"line_direction": "UP", "dep_min": 320, "data_origin": "VERIFIED_REAL"},
    ]
    test_blocks = [
        {"id": "SB-UP-001", "line_direction": "UP", "duration_min": 120, "priority": 80, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "SB-DN-001", "line_direction": "DN", "duration_min": 90, "priority": 70, "data_origin": "SYNTHETIC_SEEDED"},
    ]
    solve_tight = schedule_cpsat(test_blocks, tight_trains, time_limit_s=2.0, buffer_min=buf)
    checks.append(solve_tight["conflict_count"] == 0)

    # Also verify solver on actual sample schedule with exact boundary check
    solve_sample = schedule_cpsat(test_blocks, sample_schedule, time_limit_s=2.0, buffer_min=buf)
    checks.append(solve_sample["conflict_count"] == 0)

    passed_count = sum(1 for c in checks if c)
    return all(checks), passed_count, len(checks)


def _check_cascade_monotonic() -> tuple[bool, dict[str, Any]]:
    """Verify chain-aware linear decay is non-negative, non-increasing, and mitigated."""
    scenarios = [
        (45.0, [10.0, 20.0, 30.0, 45.0, 60.0], [80.0, 65.0, 50.0, 40.0, 30.0]),
        (30.0, [0.0, 15.0, 30.0, 90.0, 120.0], [50.0, 50.0, 50.0, 50.0, 50.0]),
        (0.0, [10.0, 20.0, 30.0], [90.0, 60.0, 30.0]),
    ]
    ok = True
    sample_summary: dict[str, Any] = {}
    for idx, (init_d, gaps, prios) in enumerate(scenarios):
        res = simulate_delay_cascade(init_d, gaps, prios)
        wo = res["without_system_delays"]
        wi = res["with_system_delays"]
        if res.get("data_origin") != DataOrigin.HEURISTIC_FALLBACK.value:
            ok = False
        for seq in (wo, wi):
            for i in range(len(seq)):
                if seq[i] < 0.0:
                    ok = False
                if i > 0 and seq[i] > seq[i - 1] + 1e-9:
                    ok = False
        for w_out, w_in in zip(wo, wi):
            if w_in > w_out + 1e-9:
                ok = False
        if idx == 0:
            sample_summary = {
                "initial_delay_min": res["initial_delay_min"],
                "total_minutes_without": res["total_minutes_without"],
                "total_minutes_with": res["total_minutes_with"],
                "data_origin": res["data_origin"],
            }
    return ok, sample_summary


def _measure_pipeline_latencies(
    sample_defects: list[dict[str, Any]],
    sample_schedule: list[dict[str, Any]],
    iterations: int,
) -> tuple[list[float], dict[str, float], str]:
    """Run scoring -> clustering -> CP-SAT -> verification -> cascade for real wall-clock timings."""
    latencies_ms: list[float] = []
    stage_totals: dict[str, float] = {
        "score_ms": 0.0,
        "cluster_ms": 0.0,
        "schedule_ms": 0.0,
        "verify_ms": 0.0,
        "cascade_ms": 0.0,
    }
    last_solver_used = "UNKNOWN"

    for _ in range(iterations):
        t_iter = time.perf_counter()

        t0 = time.perf_counter()
        scores_by_id = {d["id"]: score_stage_a(d)["score"] for d in sample_defects}
        stage_totals["score_ms"] += (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        blocks = cluster_defects(sample_defects, eps_km=2.0, min_samples=2)
        defects_by_id = {d["id"]: d for d in sample_defects}
        enriched_blocks = [
            {
                **b,
                "priority": round(
                    sum(scores_by_id.get(tid, 50) for tid in b["task_ids"])
                    / max(1, len(b["task_ids"])),
                    2,
                ),
                "departments": sorted(
                    {defects_by_id[tid]["source_dept"] for tid in b["task_ids"] if tid in defects_by_id}
                ),
                "duration_min": 120 if len(b["task_ids"]) >= 2 else 90,
            }
            for b in blocks
        ]
        stage_totals["cluster_ms"] += (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        solve_res = schedule_cpsat(
            enriched_blocks,
            sample_schedule,
            time_limit_s=2.0,
            buffer_min=HEADWAY_BUFFER_MIN,
        )
        last_solver_used = str(solve_res["solver_used"])
        stage_totals["schedule_ms"] += (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        verify_res = verify_plans(solve_res["plans"], sample_schedule, buffer_min=HEADWAY_BUFFER_MIN)
        if verify_res != 0:
            raise RuntimeError(f"Headway verification failed inside benchmark: conflict_count={verify_res}")
        stage_totals["verify_ms"] += (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        simulate_delay_cascade(35.0, [10.0, 20.0, 35.0, 50.0], [85.0, 70.0, 55.0, 40.0])
        stage_totals["cascade_ms"] += (time.perf_counter() - t0) * 1000.0

        latencies_ms.append((time.perf_counter() - t_iter) * 1000.0)

    avg_stages = {k: round(v / max(1, iterations), 4) for k, v in stage_totals.items()}
    return latencies_ms, avg_stages, last_solver_used


def run_benchmark(iterations: int = 10, output_path: Path = DEFAULT_OUTPUT) -> dict[str, Any]:
    """Execute all Phase 5 benchmark checks and write deterministic JSON report."""
    t_harness_start = time.perf_counter()

    # Load fixtures via canonical Phase 1 adapters
    defects_models, defects_errors = ingest_defects_csv(SAMPLE_DEFECTS_CSV)
    stops_models, stops_errors = ingest_timetable_csv(SAMPLE_TIMETABLE_CSV)
    if defects_errors or stops_errors:
        raise RuntimeError(
            f"Sample fixture validation errors: defects={defects_errors}, timetable={stops_errors}"
        )

    sample_defects = [d.model_dump(mode="json") for d in defects_models]
    sample_schedule = [s.model_dump(mode="json") for s in stops_models]

    # Gate checks
    enum_leakage, enum_sources = _check_schema_enum_leakage(sample_defects)
    stage_a_ok, stage_a_count, stage_a_min, stage_a_max = _check_stage_a_bounds(sample_defects)
    cross_line_merges, blocks_checked = _check_cross_line_merges(sample_defects)
    headway_ok, headway_passed, headway_total = _check_headway_boundaries(sample_schedule)
    cascade_ok, cascade_sample = _check_cascade_monotonic()

    # Real wall-clock latency measurements
    latencies_ms, avg_stages_ms, solver_used = _measure_pipeline_latencies(
        sample_defects=sample_defects,
        sample_schedule=sample_schedule,
        iterations=max(1, iterations),
    )

    # Read Stage B metrics if available (never fabricate missing values)
    stage_b_summary: dict[str, Any] = {
        "model_present": STAGE_B_MODEL_JSON.is_file(),
        "metrics_present": STAGE_B_METRICS_JSON.is_file(),
        "data_origin": None,
    }
    if STAGE_B_METRICS_JSON.is_file():
        meta = json.loads(STAGE_B_METRICS_JSON.read_text(encoding="utf-8"))
        stage_b_summary.update(
            {
                "model_version": meta.get("model_version"),
                "data_origin": meta.get("data_origin"),
                "recall": meta.get("recall"),
                "precision": meta.get("precision"),
                "pr_auc": meta.get("pr_auc"),
                "brier_score": meta.get("brier_score"),
            }
        )

    # Explicit provenance ledger
    verified_real_count = sum(1 for s in sample_schedule if s.get("data_origin") == DataOrigin.VERIFIED_REAL.value)
    synthetic_defect_count = sum(1 for d in sample_defects if d.get("data_origin") == DataOrigin.SYNTHETIC_SEEDED.value)
    data_origin_summary: dict[str, Any] = {
        DataOrigin.VERIFIED_REAL.value: {
            "sample_timetable_stops": verified_real_count,
            "notes": "Public timetable fixture stops in sample_timetable.csv and local harness wall-clock timings.",
        },
        DataOrigin.SYNTHETIC_SEEDED.value: {
            "sample_defects": synthetic_defect_count,
            "historical_training_rows": enum_sources.get("historical_defects_csv", 0),
            "stage_b_model_origin": stage_b_summary.get("data_origin"),
            "notes": "Seeded synthetic defect records and XGBoost Stage B training/evaluation artifacts.",
        },
        DataOrigin.HEURISTIC_FALLBACK.value: {
            "components": [
                "solver.greedy_fallback",
                "solver.delay_cascade",
                "workers.tasks (LOCAL_SYNC_FALLBACK)",
                "workers.tasks.run_26week_strategic_roll",
            ],
            "notes": "Deterministic fallback scheduling, cascade attenuation constants, and sync local worker mode.",
        },
        DataOrigin.UNVERIFIED_TARGET.value: {
            "components": [
                "Live CRIS TMS/SMMS/TDMS/COA APIs",
                "Production 26-week divisional ROI claims",
                "Air-gapped target-machine offline wheelhouse deployment",
            ],
            "notes": "Future integration targets; not validated against live railway production feeds.",
        },
    }

    total_harness_ms = round((time.perf_counter() - t_harness_start) * 1000.0, 4)
    all_gates_passed = (
        enum_leakage == 0
        and stage_a_ok
        and cross_line_merges == 0
        and headway_ok
        and cascade_ok
    )

    report: dict[str, Any] = {
        "corridor": CORRIDOR_DEFAULT,
        "headway_buffer_min": HEADWAY_BUFFER_MIN,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "all_gates_passed": all_gates_passed,
        "schema_enum_leakage": enum_leakage,
        "schema_enum_sources_checked": enum_sources,
        "stage_a_bounds_ok": stage_a_ok,
        "stage_a_cases_checked": stage_a_count,
        "stage_a_score_range": [stage_a_min, stage_a_max],
        "cross_line_merges": cross_line_merges,
        "cross_line_blocks_checked": blocks_checked,
        "headway_boundary_checks_passed": headway_ok,
        "headway_boundary_details": {
            "passed": headway_passed,
            "total": headway_total,
            "strict_less_than_min": HEADWAY_BUFFER_MIN,
        },
        "cascade_monotonic_ok": cascade_ok,
        "cascade_sample": cascade_sample,
        "iterations": max(1, iterations),
        "solver_used": solver_used,
        "latency_p50_ms": _percentile(latencies_ms, 50.0),
        "latency_p95_ms": _percentile(latencies_ms, 95.0),
        "latency_mean_ms": round(statistics.mean(latencies_ms), 4),
        "stage_avg_ms": avg_stages_ms,
        "total_harness_ms": total_harness_ms,
        "stage_b_summary": stage_b_summary,
        "data_origin_summary": data_origin_summary,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Path-Setu Phase 5 benchmark harness.")
    parser.add_argument("--iterations", type=int, default=10, help="Latency measurement iterations (default: 10)")
    parser.add_argument("--output", type=str, default=str(DEFAULT_OUTPUT), help="Output JSON report path")
    args = parser.parse_args()

    report = run_benchmark(iterations=args.iterations, output_path=Path(args.output))
    summary = {
        "output": str(Path(args.output)),
        "all_gates_passed": report["all_gates_passed"],
        "schema_enum_leakage": report["schema_enum_leakage"],
        "stage_a_bounds_ok": report["stage_a_bounds_ok"],
        "cross_line_merges": report["cross_line_merges"],
        "headway_boundary_checks_passed": report["headway_boundary_checks_passed"],
        "cascade_monotonic_ok": report["cascade_monotonic_ok"],
        "latency_p50_ms": report["latency_p50_ms"],
        "latency_p95_ms": report["latency_p95_ms"],
        "total_harness_ms": report["total_harness_ms"],
        "solver_used": report["solver_used"],
    }
    print(json.dumps(summary, indent=2))
    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
