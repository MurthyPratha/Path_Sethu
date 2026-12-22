"""Phase 3 acceptance-gate tests: strict 15m headway, CP-SAT, fallback, delay cascade."""

from __future__ import annotations

from config.corridor_rules import DataOrigin, HEADWAY_BUFFER_MIN
from solver.cpsat_scheduler import schedule_cpsat
from solver.delay_cascade import simulate_delay_cascade
from solver.greedy_fallback import has_headway_conflict, schedule_greedy, verify_plans


def test_strict_15min_headway_boundary() -> None:
    """Gate 1: Strict `<` 15-min boundary around departure at 1380 (23:00)."""
    assert HEADWAY_BUFFER_MIN == 15
    deps = [1380]

    assert has_headway_conflict(1395, 1515, deps) is False  # exact touch after
    assert has_headway_conflict(1394, 1514, deps) is True   # 14m after -> conflict
    assert has_headway_conflict(1260, 1365, deps) is False  # exact touch before
    assert has_headway_conflict(1260, 1366, deps) is True   # 14m before -> conflict


def test_cpsat_feasible_kvz_nlr_solve() -> None:
    """Gate 2: Feasible KVZ-NLR UP/DN corridor schedule solves via OR_TOOLS_CPSAT with 0 conflicts."""
    shadow_blocks = [
        {
            "id": "SB-UP-001",
            "line_direction": "UP",
            "duration_min": 120,
            "priority": 85,
            "departments": ["TMS", "SMMS"],
        },
        {
            "id": "SB-DN-001",
            "line_direction": "DN",
            "duration_min": 120,
            "priority": 78,
            "departments": ["TDMS"],
        },
        {
            "id": "SB-UP-002",
            "line_direction": "UP",
            "duration_min": 90,
            "priority": 65,
            "departments": ["TMS"],
        },
    ]
    train_schedule = [
        {"line_direction": "UP", "dep_min": 302},
        {"line_direction": "UP", "dep_min": 542},
        {"line_direction": "UP", "dep_min": 900},
        {"line_direction": "DN", "dep_min": 412},
        {"line_direction": "DN", "dep_min": 692},
        {"line_direction": "DN", "dep_min": 1020},
    ]

    result = schedule_cpsat(shadow_blocks, train_schedule, time_limit_s=5.0)
    assert result["solver_used"] == "OR_TOOLS_CPSAT"
    assert result["fallback_triggered"] is False
    assert result["conflict_count"] == 0
    assert result["unscheduled"] == []
    assert len(result["plans"]) == 3
    assert isinstance(result["solve_ms"], float)
    assert 0.0 < result["solve_ms"] < 2000.0
    assert verify_plans(result["plans"], train_schedule) == 0


def test_up_and_dn_independence() -> None:
    """Gate 3: UP and DN blocks can overlap in time without false conflict."""
    shadow_blocks = [
        {"id": "SB-UP-ONLY", "line_direction": "UP", "duration_min": 120, "priority": 90},
        {"id": "SB-DN-ONLY", "line_direction": "DN", "duration_min": 120, "priority": 90},
    ]
    # Single tight free slot [600, 720] on both lines? Use greedy directly with identical trains
    # on both UP and DN so both lines are forced to pick overlapping timestamps [0, 120].
    train_schedule = [
        {"line_direction": "UP", "dep_min": 200},
        {"line_direction": "DN", "dep_min": 200},
    ]
    greedy_res = schedule_greedy(shadow_blocks, train_schedule)
    assert len(greedy_res["plans"]) == 2
    assert greedy_res["conflict_count"] == 0
    p_up = next(p for p in greedy_res["plans"] if p["line_direction"] == "UP")
    p_dn = next(p for p in greedy_res["plans"] if p["line_direction"] == "DN")
    assert p_up["start_min"] == p_dn["start_min"] == 0
    assert p_up["end_min"] == p_dn["end_min"] == 120

    cpsat_res = schedule_cpsat(shadow_blocks, train_schedule, time_limit_s=5.0)
    assert cpsat_res["conflict_count"] == 0
    assert len(cpsat_res["plans"]) == 2


def test_dense_corridor_and_timeout_fallback() -> None:
    """Gate 4: Dense train departures (every 20m) and tiny time_limit_s stay conflict-free."""
    shadow_blocks = [
        {"id": "SB-UP-TIGHT-1", "line_direction": "UP", "duration_min": 120, "priority": 95},
        {"id": "SB-UP-TIGHT-2", "line_direction": "UP", "duration_min": 60, "priority": 70},
    ]
    # Departure every 20 min leaves no room for a 120-min or 60-min block with 15m buffers
    dense_trains = [{"line_direction": "UP", "dep_min": t} for t in range(0, 1441, 20)]

    dense_res = schedule_cpsat(shadow_blocks, dense_trains, time_limit_s=5.0)
    assert dense_res["conflict_count"] == 0
    assert dense_res["plans"] == []
    assert set(dense_res["unscheduled"]) == {"SB-UP-TIGHT-1", "SB-UP-TIGHT-2"}

    # Forced tiny/zero time_limit_s must cleanly trigger GREEDY_FALLBACK
    fallback_res = schedule_cpsat(shadow_blocks, [], time_limit_s=0.0)
    assert fallback_res["fallback_triggered"] is True
    assert fallback_res["solver_used"] == "GREEDY_FALLBACK"
    assert fallback_res["conflict_count"] == 0
    assert fallback_res["data_origin"] == DataOrigin.HEURISTIC_FALLBACK.value
    assert len(fallback_res["plans"]) == 2


def test_delay_cascade_monotonicity_and_non_negativity() -> None:
    """Gate 5: Chain-aware linear decay is non-negative and monotonically non-increasing."""
    res = simulate_delay_cascade(
        initial_delay_min=18.0,
        follower_gaps_min=[20, 45, 75],
        priority_scores=[100, 75, 50],
    )
    without_d = res["without_system_delays"]
    with_d = res["with_system_delays"]

    assert len(without_d) == len(with_d) == 3
    assert all(val >= 0.0 for val in without_d)
    assert all(val >= 0.0 for val in with_d)
    assert without_d[0] >= without_d[1] >= without_d[2]
    assert with_d[0] >= with_d[1] >= with_d[2]
    assert res["total_minutes_with"] < res["total_minutes_without"]
    assert res["data_origin"] == DataOrigin.HEURISTIC_FALLBACK.value


def test_latency_measurements_are_real() -> None:
    """Gate 6: solve_ms and compute_ms are real floats (> 0 and < 2000 ms)."""
    shadow_blocks = [
        {"id": "SB-UP-LAT", "line_direction": "UP", "duration_min": 90, "priority": 80},
    ]
    train_schedule = [{"line_direction": "UP", "dep_min": 400}]

    solve_res = schedule_cpsat(shadow_blocks, train_schedule, time_limit_s=5.0)
    assert isinstance(solve_res["solve_ms"], float)
    assert 0.0 < solve_res["solve_ms"] < 2000.0

    cascade_res = simulate_delay_cascade(
        initial_delay_min=18.0,
        follower_gaps_min=[20, 45, 75],
        priority_scores=[100, 75, 50],
    )
    assert isinstance(cascade_res["compute_ms"], float)
    assert 0.0 < cascade_res["compute_ms"] < 2000.0
