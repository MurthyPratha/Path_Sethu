"""Phase 1 acceptance-gate tests: config purity, schema, adapters, fixtures, and DB round-trip."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from adapters.defects_adapter import (
    ingest_defects_csv,
    ingest_defects_json,
    save_defects,
)
from adapters.timetable_adapter import (
    ingest_timetable_csv,
    save_timetable,
)
from config.corridor_rules import (
    CORRIDOR_DEFAULT,
    HEADWAY_BUFFER_MIN,
    STAGE_A_WEIGHTS,
    AssetCriticality,
    DataOrigin,
    Department,
    LineDirection,
    WorkType,
)
from db.session import get_connection, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES_DIR = REPO_ROOT / "data" / "sample_fixtures"


def test_enum_and_config_purity() -> None:
    """Gate 1: AssetCriticality contains exactly A..E/D_SPL with zero legacy strings."""
    expected = {"A", "B", "C", "D_SPL", "D", "E"}
    actual = {item.value for item in AssetCriticality}
    assert actual == expected

    legacy_forbidden = {"MAINLINE", "FREIGHT_CORRIDOR", "BRANCH"}
    assert actual.isdisjoint(legacy_forbidden)

    assert {d.value for d in Department} == {"TMS", "SMMS", "TDMS"}
    assert {d.value for d in LineDirection} == {"UP", "DN"}
    assert {w.value for w in WorkType} == {
        "DEFECT_REPAIR",
        "RENEWAL",
        "MAJOR_OVERHAUL",
        "PREVENTIVE_CYCLE",
    }
    assert {o.value for o in DataOrigin} == {
        "VERIFIED_REAL",
        "SYNTHETIC_SEEDED",
        "HEURISTIC_FALLBACK",
        "UNVERIFIED_TARGET",
    }
    assert HEADWAY_BUFFER_MIN == 15
    assert CORRIDOR_DEFAULT == "KVZ-NLR"
    assert STAGE_A_WEIGHTS["gmt_cap"] == 20.0
    assert STAGE_A_WEIGHTS["age_cap_days"] == 30
    assert STAGE_A_WEIGHTS["ir_criticality_points"] == {
        "A": 25.0,
        "B": 20.0,
        "C": 15.0,
        "D_SPL": 10.0,
        "D": 6.0,
        "E": 2.0,
    }


def test_valid_csv_and_json_ingestion_persists_to_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gate 2: 100% of sample_defects.csv, JSON payload, and sample_timetable.csv persist."""
    db_file = tmp_path / "phase1_test.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))

    conn = init_db()
    try:
        defects, defect_errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        assert defect_errors == []
        assert len(defects) == 10
        assert save_defects(conn, defects) == 10

        json_payload = json.dumps(
            [
                {
                    "id": "DEF-JSON-001",
                    "source_dept": "TMS",
                    "line_direction": "UP",
                    "km_post": 182.4,
                    "asset_id": "TRK-UP-182J",
                    "severity": "A",
                    "asset_criticality": "A",
                    "work_type": "DEFECT_REPAIR",
                    "gmt_rate_per_week": 1.6,
                    "age_days": 5,
                    "tsr_kmph": 30,
                    "description": "JSON ingestion smoke record",
                }
            ]
        )
        json_defects, json_errors = ingest_defects_json(json_payload)
        assert json_errors == []
        assert len(json_defects) == 1
        assert save_defects(conn, json_defects) == 1

        stops, tt_errors = ingest_timetable_csv(FIXTURES_DIR / "sample_timetable.csv")
        assert tt_errors == []
        assert len(stops) == 12
        assert save_timetable(conn, stops) == 12

        defect_count = conn.execute("SELECT COUNT(*) FROM defects").fetchone()[0]
        stop_count = conn.execute("SELECT COUNT(*) FROM train_schedule").fetchone()[0]
        assert defect_count == 11
        assert stop_count == 12
    finally:
        conn.close()


def test_legacy_enum_rejection() -> None:
    """Gate 3: sample_defects_invalid.csv yields 0 accepted rows and explicit errors."""
    valid, errors = ingest_defects_csv(FIXTURES_DIR / "sample_defects_invalid.csv")
    assert valid == []
    assert len(errors) == 2

    combined_errors = " | ".join(err["error"] for err in errors)
    assert "MAINLINE" in combined_errors
    assert "FREIGHT_CORRIDOR" in combined_errors

    branch_valid, branch_errors = ingest_defects_json(
        [
            {
                "id": "DEF-BRANCH-001",
                "source_dept": "TMS",
                "line_direction": "DN",
                "km_post": 190.0,
                "asset_id": "TRK-DN-190",
                "severity": "C",
                "asset_criticality": "BRANCH",
                "work_type": "PREVENTIVE_CYCLE",
                "gmt_rate_per_week": 0.5,
                "age_days": 3,
            }
        ]
    )
    assert branch_valid == []
    assert len(branch_errors) == 1
    assert "BRANCH" in branch_errors[0]["error"]


def test_data_provenance_preserved() -> None:
    """Gate 4: Every persisted row in defects and train_schedule carries a valid data_origin."""
    valid_origins = {o.value for o in DataOrigin}
    conn = init_db(get_connection(":memory:"))
    try:
        defects, d_err = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        stops, t_err = ingest_timetable_csv(FIXTURES_DIR / "sample_timetable.csv")
        assert d_err == []
        assert t_err == []
        save_defects(conn, defects)
        save_timetable(conn, stops)

        for table in ("defects", "train_schedule"):
            rows = conn.execute(f"SELECT data_origin FROM {table}").fetchall()
            assert len(rows) > 0
            for row in rows:
                origin = row["data_origin"]
                assert isinstance(origin, str) and origin.strip() != ""
                assert origin in valid_origins
    finally:
        conn.close()


def test_timetable_boundary_checks(tmp_path: Path) -> None:
    """Gate 5: Invalid times (dep_min < arr_min or dep_min > 1440) are rejected."""
    bad_csv = tmp_path / "bad_timetable.csv"
    with bad_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "id",
                "train_no",
                "train_name",
                "line_direction",
                "station_code",
                "arr_min",
                "dep_min",
                "train_class",
                "data_origin",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "id": "TT-BAD-1",
                "train_no": "99991",
                "train_name": "Bad Order Express",
                "line_direction": "UP",
                "station_code": "KVZ",
                "arr_min": 400,
                "dep_min": 390,
                "train_class": "EXPRESS",
                "data_origin": "SYNTHETIC_SEEDED",
            }
        )
        writer.writerow(
            {
                "id": "TT-BAD-2",
                "train_no": "99992",
                "train_name": "Past Midnight Express",
                "line_direction": "DN",
                "station_code": "NLR",
                "arr_min": 1430,
                "dep_min": 1445,
                "train_class": "EXPRESS",
                "data_origin": "SYNTHETIC_SEEDED",
            }
        )

    valid, errors = ingest_timetable_csv(bad_csv)
    assert valid == []
    assert len(errors) == 2
    assert "dep_min" in errors[0]["error"]
    assert "1440" in errors[1]["error"]


def test_db_init_idempotency_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gate 6: init_db() runs twice cleanly and persisted row counts match inserted records."""
    db_file = tmp_path / "idempotent.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))

    conn1 = init_db()
    conn1.close()

    conn2 = init_db()
    try:
        defects, d_err = ingest_defects_csv(FIXTURES_DIR / "sample_defects.csv")
        stops, t_err = ingest_timetable_csv(FIXTURES_DIR / "sample_timetable.csv")
        assert d_err == []
        assert t_err == []

        inserted_defects = save_defects(conn2, defects)
        inserted_stops = save_timetable(conn2, stops)
        # Re-run init_db on an already populated connection
        init_db(conn2)

        assert conn2.execute("SELECT COUNT(*) FROM defects").fetchone()[0] == inserted_defects
        assert conn2.execute("SELECT COUNT(*) FROM train_schedule").fetchone()[0] == inserted_stops
        tables = {
            row[0]
            for row in conn2.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "defects",
            "train_schedule",
            "shadow_blocks",
            "plans",
            "plan_audit_log",
        }.issubset(tables)
    finally:
        conn2.close()
