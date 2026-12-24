"""End-to-end integration tests verifying Phase 1 + Phase 2 contracts together."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from adapters.defects_adapter import (
    ingest_defects_csv,
    ingest_defects_json,
    save_defects,
)
from config.corridor_rules import AssetCriticality, DataOrigin, WorkType
from db.session import init_db
from ml.scorer import predict_stage_b, score_stage_a
from solver.cluster import cluster_defects

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES_DIR = REPO_ROOT / "data" / "sample_fixtures"
SYNTHETIC_CSV = REPO_ROOT / "data" / "processed" / "historical_defects_with_outcomes.csv"
ARTIFACTS_DIR = REPO_ROOT / "artifacts"


def _load_defects_from_db(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM defects ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def test_scenario_1_ingestion_db_to_stage_a_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 1: sample_defects.csv -> SQLite -> score_stage_a with zero key mismatches."""
    db_file = tmp_path / "integration_s1.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))

    conn = init_db()
    try:
        defects, errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        assert errors == []
        saved = save_defects(conn, defects)
        assert saved == len(defects) == 10

        db_rows = _load_defects_from_db(conn)
        assert len(db_rows) == 10

        for row in db_rows:
            result = score_stage_a(row)
            assert isinstance(result["score"], int)
            assert 0 <= result["score"] <= 100
            assert set(result["breakdown"].keys()) == {
                "severity",
                "gmt",
                "age",
                "tsr",
                "criticality",
            }
            assert result["data_origin"] == row["data_origin"]
            assert result["data_origin"] in {o.value for o in DataOrigin}
    finally:
        conn.close()


def test_scenario_2_invalid_enum_firewall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 2: Legacy enums rejected by adapter (0 DB rows) and by direct score_stage_a."""
    db_file = tmp_path / "integration_s2.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))

    conn = init_db()
    try:
        valid_csv, csv_errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects_invalid.csv")
        assert valid_csv == []
        assert len(csv_errors) == 2
        assert save_defects(conn, valid_csv) == 0

        # Also verify BRANCH is blocked by the adapter firewall
        valid_branch, branch_errors = ingest_defects_json(
            [
                {
                    "id": "DEF-BAD-BRANCH",
                    "source_dept": "TMS",
                    "line_direction": "UP",
                    "km_post": 185.0,
                    "asset_id": "TRK-UP-185",
                    "severity": "B",
                    "asset_criticality": "BRANCH",
                    "work_type": "DEFECT_REPAIR",
                    "gmt_rate_per_week": 1.0,
                    "age_days": 4,
                }
            ]
        )
        assert valid_branch == []
        assert len(branch_errors) == 1
        assert "BRANCH" in branch_errors[0]["error"]
        assert save_defects(conn, valid_branch) == 0

        assert conn.execute("SELECT COUNT(*) FROM defects").fetchone()[0] == 0

        # Verify direct bypass into score_stage_a fails loudly for all legacy strings
        for legacy in ("MAINLINE", "FREIGHT_CORRIDOR", "BRANCH"):
            with pytest.raises(ValueError, match=legacy):
                score_stage_a(
                    {
                        "severity": "A",
                        "asset_criticality": legacy,
                        "gmt_rate_per_week": 5.0,
                        "age_days": 10,
                        "tsr_kmph": 30,
                        "data_origin": "SYNTHETIC_SEEDED",
                    }
                )
    finally:
        conn.close()


def test_scenario_3_db_to_clustering_isolation_and_labeling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 3: SQLite defects + same-km opposite-line boundary pair stay UP/DN isolated."""
    db_file = tmp_path / "integration_s3.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))

    conn = init_db()
    try:
        defects, errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        assert errors == []
        save_defects(conn, defects)

        boundary_pair, b_errors = ingest_defects_json(
            [
                {
                    "id": "BND-UP-199",
                    "source_dept": "TMS",
                    "line_direction": "UP",
                    "km_post": 199.0,
                    "asset_id": "TRK-UP-199",
                    "severity": "A",
                    "asset_criticality": "A",
                    "work_type": "DEFECT_REPAIR",
                    "gmt_rate_per_week": 1.8,
                    "age_days": 7,
                    "data_origin": "SYNTHETIC_SEEDED",
                },
                {
                    "id": "BND-DN-199",
                    "source_dept": "TMS",
                    "line_direction": "DN",
                    "km_post": 199.0,
                    "asset_id": "TRK-DN-199",
                    "severity": "A",
                    "asset_criticality": "A",
                    "work_type": "DEFECT_REPAIR",
                    "gmt_rate_per_week": 1.8,
                    "age_days": 7,
                    "data_origin": "SYNTHETIC_SEEDED",
                },
            ]
        )
        assert b_errors == []
        save_defects(conn, boundary_pair)

        db_rows = _load_defects_from_db(conn)
        assert len(db_rows) == 12
        dir_lookup = {row["id"]: row["line_direction"] for row in db_rows}

        # Without windows -> SPATIAL_DBSCAN_ONLY
        spatial_blocks = cluster_defects(db_rows, eps_km=2.0, min_samples=2)
        assert len(spatial_blocks) > 0
        for block in spatial_blocks:
            member_dirs = {dir_lookup[tid] for tid in block["task_ids"]}
            assert member_dirs == {block["line_direction"]}
            assert block["cluster_mode"] == "SPATIAL_DBSCAN_ONLY"

        # With valid windows -> SPATIAL_AND_WINDOW_DBSCAN
        windowed_rows = [
            {**row, "window_start_min": 120, "window_end_min": 210}
            for row in db_rows
        ]
        win_blocks = cluster_defects(
            windowed_rows, eps_km=2.0, min_samples=2, window_tolerance_min=15
        )
        assert len(win_blocks) > 0
        for block in win_blocks:
            member_dirs = {dir_lookup[tid] for tid in block["task_ids"]}
            assert member_dirs == {block["line_direction"]}
            assert block["cluster_mode"] == "SPATIAL_AND_WINDOW_DBSCAN"
    finally:
        conn.close()


def test_scenario_4_synthetic_adapter_and_stage_b_compatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 4: Synthetic CSV passes Phase 1 adapter; predict_stage_b works on DB rows."""
    assert SYNTHETIC_CSV.is_file(), (
        f"Missing synthetic dataset at {SYNTHETIC_CSV}; run backend/ml/generate_synthetic.py first."
    )
    syn_defects, syn_errors = ingest_defects_csv(SYNTHETIC_CSV)
    assert syn_errors == []
    assert len(syn_defects) == 2000

    valid_crits = set(AssetCriticality)
    valid_wts = set(WorkType)
    for item in syn_defects:
        assert item.asset_criticality in valid_crits
        assert item.work_type in valid_wts
        assert item.data_origin == DataOrigin.SYNTHETIC_SEEDED

    db_file = tmp_path / "integration_s4.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))
    conn = init_db()
    try:
        sample_defects, sample_errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        assert sample_errors == []
        save_defects(conn, sample_defects)

        db_rows = _load_defects_from_db(conn)[:3]
        assert len(db_rows) == 3

        model_path = ARTIFACTS_DIR / "xgb_stage_b.json"
        for row in db_rows:
            pred = predict_stage_b(row, model_path=model_path)
            if model_path.is_file():
                assert pred["status"] == "OK"
                assert isinstance(pred["failure_prob"], float)
                assert 0.0 <= pred["failure_prob"] <= 1.0
                assert pred["data_origin"] == DataOrigin.SYNTHETIC_SEEDED.value
            else:
                assert pred["status"] == "MODEL_MISSING"
                assert pred["failure_prob"] is None
    finally:
        conn.close()


def test_scenario_5_artifact_and_metrics_gate() -> None:
    """Scenario 5: xgb_metrics.json and MODEL_CARD_STAGE_B.md pass schema & disclosure checks."""
    metrics_path = ARTIFACTS_DIR / "xgb_metrics.json"
    card_path = ARTIFACTS_DIR / "MODEL_CARD_STAGE_B.md"

    assert metrics_path.is_file()
    assert card_path.is_file()

    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    required_keys = {
        "recall",
        "precision",
        "f1",
        "roc_auc",
        "pr_auc",
        "brier_score",
        "confusion_matrix",
    }
    assert required_keys.issubset(metrics.keys())
    assert metrics["data_origin"] == DataOrigin.SYNTHETIC_SEEDED.value

    cm = metrics["confusion_matrix"]
    assert isinstance(cm, list) and len(cm) == 2 and all(len(r) == 2 for r in cm)

    card_text = card_path.read_text(encoding="utf-8")
    assert DataOrigin.SYNTHETIC_SEEDED.value in card_text
