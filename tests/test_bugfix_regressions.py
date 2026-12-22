"""Regression tests for bugs found and fixed during the Phase 1-3 audit."""

from __future__ import annotations

import math

import pytest

from adapters.defects_adapter import ingest_defects_json
from adapters.timetable_adapter import CanonicalTrainStop
from config.corridor_rules import merge_data_origins
from ml.scorer import build_feature_row, score_stage_a
from solver.cluster import cluster_defects
from solver.cpsat_scheduler import schedule_cpsat
from solver.delay_cascade import simulate_delay_cascade
from solver.greedy_fallback import schedule_greedy, verify_plans


def test_cpsat_overlapping_train_windows_do_not_trigger_false_infeasible() -> None:
    """Two trains 20 min apart must merge forbidden intervals and solve via OR_TOOLS_CPSAT."""
    blocks = [{"id": "SB-UP-1", "line_direction": "UP", "duration_min": 120, "priority": 90}]
    trains = [
        {"line_direction": "UP", "dep_min": 300, "data_origin": "VERIFIED_REAL"},
        {"line_direction": "UP", "dep_min": 320, "data_origin": "VERIFIED_REAL"},
    ]
    res = schedule_cpsat(blocks, trains, time_limit_s=5.0)
    assert res["solver_used"] == "OR_TOOLS_CPSAT"
    assert res["fallback_triggered"] is False
    assert res["conflict_count"] == 0
    assert len(res["plans"]) == 1
    assert verify_plans(res["plans"], trains) == 0


def test_cpsat_derives_provenance_honestly() -> None:
    """CP-SAT must preserve VERIFIED_REAL when inputs are all VERIFIED_REAL, else downgrade."""
    blocks = [
        {
            "id": "SB-REAL",
            "line_direction": "UP",
            "duration_min": 90,
            "priority": 80,
            "data_origin": "VERIFIED_REAL",
        }
    ]
    trains = [{"line_direction": "UP", "dep_min": 400, "data_origin": "VERIFIED_REAL"}]
    real_res = schedule_cpsat(blocks, trains)
    assert real_res["data_origin"] == "VERIFIED_REAL"

    mixed_trains = [
        {"line_direction": "UP", "dep_min": 400, "data_origin": "VERIFIED_REAL"},
        {"line_direction": "UP", "dep_min": 600, "data_origin": "HEURISTIC_FALLBACK"},
    ]
    mixed_res = schedule_cpsat(blocks, mixed_trains)
    assert mixed_res["data_origin"] == "HEURISTIC_FALLBACK"
    assert merge_data_origins(["VERIFIED_REAL", "UNVERIFIED_TARGET"]) == "UNVERIFIED_TARGET"


def test_cpsat_invalid_inputs_fail_loudly_instead_of_fallback() -> None:
    """Invalid block duration or line direction must raise ValueError immediately."""
    with pytest.raises(ValueError, match="duration_min"):
        schedule_cpsat(
            [{"id": "BAD", "line_direction": "UP", "duration_min": -30}],
            [],
        )
    with pytest.raises(ValueError):
        schedule_cpsat(
            [{"id": "BAD", "line_direction": "EAST", "duration_min": 60}],
            [],
        )


def test_zero_buffer_prevents_train_inside_block() -> None:
    """With buffer_min=0, neither CP-SAT nor greedy may place a train strictly inside a block."""
    blocks = [{"id": "SB-Z", "line_direction": "UP", "duration_min": 120, "priority": 80}]
    trains = [{"line_direction": "UP", "dep_min": 60}]

    cpsat_res = schedule_cpsat(blocks, trains, buffer_min=0)
    assert cpsat_res["conflict_count"] == 0
    assert verify_plans(cpsat_res["plans"], trains, buffer_min=0) == 0

    greedy_res = schedule_greedy(blocks, trains, buffer_min=0)
    assert greedy_res["conflict_count"] == 0
    assert verify_plans(greedy_res["plans"], trains, buffer_min=0) == 0


def test_nan_inf_and_negative_validation_consistency() -> None:
    """Adapters, scorer, clustering, and delay cascade must reject NaN/Inf/negatives."""
    # Lowercase valid enums normalize cleanly in adapters
    valid, errors = ingest_defects_json(
        [
            {
                "id": "LOW-1",
                "source_dept": "tms",
                "line_direction": "up",
                "km_post": 180.5,
                "asset_id": "TRK-180",
                "severity": "a",
                "asset_criticality": "d_spl",
                "work_type": "defect_repair",
                "gmt_rate_per_week": 2.5,
                "age_days": 5,
                "data_origin": "synthetic_seeded",
            }
        ]
    )
    assert errors == []
    assert len(valid) == 1
    assert valid[0].asset_criticality.value == "D_SPL"

    stop = CanonicalTrainStop(
        train_no="12621",
        train_name="TN Exp",
        line_direction="dn",
        station_code="nlr",
        arr_min=100,
        dep_min=102,
        data_origin="verified_real",
    )
    assert stop.line_direction.value == "DN"
    assert stop.data_origin.value == "VERIFIED_REAL"

    # Inf / NaN rejected in adapter and scorer
    bad_inf, bad_inf_err = ingest_defects_json(
        [
            {
                "source_dept": "TMS",
                "line_direction": "UP",
                "km_post": float("inf"),
                "asset_id": "TRK-INF",
                "severity": "A",
                "asset_criticality": "A",
                "work_type": "DEFECT_REPAIR",
                "gmt_rate_per_week": 1.0,
                "age_days": 2,
            }
        ]
    )
    assert bad_inf == []
    assert len(bad_inf_err) == 1

    base_defect = {
        "severity": "A",
        "asset_criticality": "A",
        "gmt_rate_per_week": 5.0,
        "age_days": 10,
    }
    with pytest.raises(ValueError):
        score_stage_a({**base_defect, "gmt_rate_per_week": float("nan")})
    with pytest.raises(ValueError):
        build_feature_row({**base_defect, "gmt_rate_per_week": -1.0})
    with pytest.raises(ValueError):
        cluster_defects([{"id": "X", "line_direction": "UP", "km_post": math.nan}])
    with pytest.raises(ValueError):
        simulate_delay_cascade(float("nan"), [20], [80])
    with pytest.raises(ValueError):
        simulate_delay_cascade(10.0, [20], [float("inf")])
