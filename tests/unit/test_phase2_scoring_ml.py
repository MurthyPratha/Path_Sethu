"""Phase 2 acceptance-gate tests: Stage A scoring, DBSCAN clustering, synthetic data, XGBoost."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from config.corridor_rules import AssetCriticality, DataOrigin
from ml.generate_synthetic import generate_synthetic_rows, write_synthetic_csv
from ml.scorer import predict_stage_b, score_stage_a
from ml.train_xgboost import train_stage_b
from solver.cluster import cluster_defects

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ARTIFACTS_DIR = REPO_ROOT / "artifacts"


def test_stage_a_bounds_and_enum_purity() -> None:
    """Gate 1: Stage A stays in [0, 100] and rejects legacy criticality strings."""
    min_defect = {
        "severity": "C",
        "asset_criticality": "E",
        "gmt_rate_per_week": 0.0,
        "age_days": 0,
        "tsr_kmph": None,
        "data_origin": "SYNTHETIC_SEEDED",
    }
    max_defect = {
        "severity": "A",
        "asset_criticality": "A",
        "gmt_rate_per_week": 99.0,  # exceeds cap (20.0)
        "age_days": 365,            # exceeds cap (30 days)
        "tsr_kmph": 30,
        "data_origin": "VERIFIED_REAL",
    }
    min_res = score_stage_a(min_defect)
    max_res = score_stage_a(max_defect)

    assert 0 <= min_res["score"] <= 100
    assert min_res["score"] == 12  # severity C (10) + IR E (2)
    assert min_res["data_origin"] == "SYNTHETIC_SEEDED"

    assert max_res["score"] == 100
    assert max_res["breakdown"] == {
        "severity": 35.0,
        "gmt": 15.0,
        "age": 15.0,
        "tsr": 10.0,
        "criticality": 25.0,
    }
    assert max_res["data_origin"] == "VERIFIED_REAL"

    for legacy in ("MAINLINE", "FREIGHT_CORRIDOR", "BRANCH"):
        with pytest.raises(ValueError, match=legacy):
            score_stage_a({**min_defect, "asset_criticality": legacy})


def test_cluster_up_dn_isolation() -> None:
    """Gate 2: UP and DN defects at identical km_post produce 0 cross-line Shadow Blocks."""
    defects = [
        {"id": "U1", "line_direction": "UP", "km_post": 180.0, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "U2", "line_direction": "UP", "km_post": 180.5, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "D1", "line_direction": "DN", "km_post": 180.0, "data_origin": "SYNTHETIC_SEEDED"},
        {"id": "D2", "line_direction": "DN", "km_post": 180.5, "data_origin": "SYNTHETIC_SEEDED"},
    ]
    dir_lookup = {d["id"]: d["line_direction"] for d in defects}
    blocks = cluster_defects(defects, eps_km=2.0, min_samples=2)

    assert len(blocks) == 2
    for block in blocks:
        member_dirs = {dir_lookup[tid] for tid in block["task_ids"]}
        assert len(member_dirs) == 1
        assert member_dirs == {block["line_direction"]}


def test_honest_cluster_mode_labeling() -> None:
    """Gate 3: Spatial-only vs window-constrained DBSCAN labels match actual inputs."""
    spatial_defects = [
        {"id": "T1", "line_direction": "UP", "km_post": 190.0},
        {"id": "T2", "line_direction": "UP", "km_post": 190.4},
    ]
    spatial_blocks = cluster_defects(spatial_defects, eps_km=2.0, min_samples=2)
    assert len(spatial_blocks) == 1
    assert spatial_blocks[0]["cluster_mode"] == "SPATIAL_DBSCAN_ONLY"

    # Even if tolerance is passed, missing timestamps must stay SPATIAL_DBSCAN_ONLY
    missing_ts_blocks = cluster_defects(
        spatial_defects, eps_km=2.0, min_samples=2, window_tolerance_min=30
    )
    assert missing_ts_blocks[0]["cluster_mode"] == "SPATIAL_DBSCAN_ONLY"

    windowed_compatible = [
        {
            "id": "W1",
            "line_direction": "UP",
            "km_post": 190.0,
            "window_start_min": 60,
            "window_end_min": 150,
        },
        {
            "id": "W2",
            "line_direction": "UP",
            "km_post": 190.4,
            "window_start_min": 140,
            "window_end_min": 220,
        },
    ]
    win_blocks = cluster_defects(
        windowed_compatible, eps_km=2.0, min_samples=2, window_tolerance_min=15
    )
    assert len(win_blocks) == 1
    assert win_blocks[0]["cluster_mode"] == "SPATIAL_AND_WINDOW_DBSCAN"

    # Incompatible windows must stay separate even at identical km_post
    windowed_incompatible = [
        {
            "id": "W3",
            "line_direction": "UP",
            "km_post": 190.0,
            "window_start_min": 60,
            "window_end_min": 120,
        },
        {
            "id": "W4",
            "line_direction": "UP",
            "km_post": 190.1,
            "window_start_min": 300,
            "window_end_min": 360,
        },
    ]
    split_blocks = cluster_defects(
        windowed_incompatible, eps_km=2.0, min_samples=2, window_tolerance_min=15
    )
    assert len(split_blocks) == 2
    assert all(b["cluster_mode"] == "SPATIAL_AND_WINDOW_DBSCAN" for b in split_blocks)


def test_epsilon_sweep_monotonic_merging() -> None:
    """Gate 4: eps_km sweep (1.0, 2.0, 3.0) merges monotonically."""
    defects = [
        {"id": "E1", "line_direction": "UP", "km_post": 176.0},
        {"id": "E2", "line_direction": "UP", "km_post": 177.5},
        {"id": "E3", "line_direction": "UP", "km_post": 180.0},
        {"id": "E4", "line_direction": "UP", "km_post": 182.8},
    ]
    counts = [
        len(cluster_defects(defects, eps_km=eps, min_samples=2))
        for eps in (1.0, 2.0, 3.0)
    ]
    # eps=1.0 -> 4 singletons; eps=2.0 -> E1+E2 + 2 singletons (3); eps=3.0 -> 1 merged block
    assert counts[0] >= counts[1] >= counts[2]
    assert counts == [4, 3, 1]


def test_deterministic_synthetic_generation(tmp_path: Path) -> None:
    """Gate 5: Re-running generator with seed=42 yields identical rows and valid enums."""
    rows_a = generate_synthetic_rows(rows=200, seed=42)
    rows_b = generate_synthetic_rows(rows=200, seed=42)
    assert rows_a == rows_b

    valid_crits = {c.value for c in AssetCriticality}
    for row in rows_a:
        assert row["asset_criticality"] in valid_crits
        assert row["data_origin"] == DataOrigin.SYNTHETIC_SEEDED.value
        assert row["outcome_failure"] in (0, 1)

    csv_path = tmp_path / "syn_test.csv"
    write_synthetic_csv(csv_path, rows=200, seed=42)
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        loaded = list(csv.DictReader(fh))
    assert len(loaded) == 200
    assert all(r["data_origin"] == "SYNTHETIC_SEEDED" for r in loaded)


def test_predict_stage_b_missing_model_fallback(tmp_path: Path) -> None:
    """Missing Stage B artifact returns explicit MODEL_MISSING without fake probabilities."""
    res = predict_stage_b(
        {
            "source_dept": "TMS",
            "line_direction": "UP",
            "severity": "A",
            "asset_criticality": "A",
            "work_type": "DEFECT_REPAIR",
            "gmt_rate_per_week": 10.0,
            "age_days": 15,
            "tsr_kmph": 30,
        },
        model_path=tmp_path / "does_not_exist.json",
    )
    assert res["status"] == "MODEL_MISSING"
    assert res["failure_prob"] is None


def test_xgboost_training_and_artifacts(tmp_path: Path) -> None:
    """Gate 6: Stage B training outputs model, metrics JSON, and model card with valid keys."""
    model_path = ARTIFACTS_DIR / "xgb_stage_b.json"
    metrics_path = ARTIFACTS_DIR / "xgb_metrics.json"
    card_path = ARTIFACTS_DIR / "MODEL_CARD_STAGE_B.md"

    # Train on a temp dataset to ensure test is self-contained even without pre-run artifacts
    tmp_csv = tmp_path / "syn_train.csv"
    write_synthetic_csv(tmp_csv, rows=400, seed=42)
    tmp_model = tmp_path / "xgb_stage_b.json"
    tmp_metrics = tmp_path / "xgb_metrics.json"
    tmp_card = tmp_path / "MODEL_CARD_STAGE_B.md"

    metrics = train_stage_b(
        input_path=tmp_csv,
        model_out=tmp_model,
        metrics_out=tmp_metrics,
        card_out=tmp_card,
        seed=42,
    )
    required_keys = {
        "recall",
        "precision",
        "f1",
        "roc_auc",
        "pr_auc",
        "brier_score",
        "confusion_matrix",
        "data_origin",
    }
    assert required_keys.issubset(metrics.keys())
    assert tmp_model.is_file()
    assert tmp_metrics.is_file()
    assert tmp_card.is_file()

    # Verify inference works against the freshly saved artifact
    pred = predict_stage_b(
        {
            "source_dept": "TMS",
            "line_direction": "UP",
            "severity": "A",
            "asset_criticality": "A",
            "work_type": "DEFECT_REPAIR",
            "gmt_rate_per_week": 14.0,
            "age_days": 20,
            "tsr_kmph": 30,
        },
        model_path=tmp_model,
    )
    assert pred["status"] == "OK"
    assert 0.0 <= pred["failure_prob"] <= 1.0
    assert pred["data_origin"] == "SYNTHETIC_SEEDED"

    # Also verify repo-level artifacts produced by CLI run
    assert model_path.is_file()
    assert metrics_path.is_file()
    assert card_path.is_file()
    repo_metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert required_keys.issubset(repo_metrics.keys())
    assert repo_metrics["data_origin"] == "SYNTHETIC_SEEDED"
