"""Adversarial & edge-case tests for Phase 4 FastAPI backend, safety gates, and audit integrity."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import app
from config.corridor_rules import DataOrigin

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES_DIR = REPO_ROOT / "data" / "sample_fixtures"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "phase4_adv.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        yield tc


def test_empty_db_endpoints_return_clean_responses(client: TestClient) -> None:
    """Empty DB must never trigger unhandled 500s on read/pipeline endpoints."""
    assert client.post("/score").status_code == 200
    assert client.post("/score").json()["count"] == 0

    assert client.post("/cluster").status_code == 200
    assert client.post("/cluster").json()["count"] == 0

    opt = client.post("/optimize")
    assert opt.status_code == 200
    assert opt.json()["plans"] == []
    assert opt.json()["conflict_count"] == 0

    assert client.get("/plans/pending-review").status_code == 200
    assert client.get("/plans/pending-review").json()["count"] == 0

    assert client.get("/audit-log").status_code == 200
    assert client.get("/audit-log").json()["count"] == 0


def test_binary_csv_upload_returns_400_not_500(client: TestClient) -> None:
    """Invalid UTF-8 CSV uploads must fail cleanly with HTTP 400."""
    res_def = client.post(
        "/ingest/defects",
        files={"file": ("corrupt.csv", b"\xff\xfe\x00\x00", "text/csv")},
    )
    assert res_def.status_code == 400

    res_tt = client.post(
        "/ingest/timetable",
        files={"file": ("corrupt.csv", b"\xff\xfe\x00\x00", "text/csv")},
    )
    assert res_tt.status_code == 400


def test_health_reflects_timetable_only_verified_real_origin(client: TestClient) -> None:
    """GET /health must not misreport SYNTHETIC_SEEDED when only VERIFIED_REAL timetable exists."""
    r = client.post(
        "/ingest/timetable",
        json=[
            {
                "train_no": "12621",
                "train_name": "Tamil Nadu Express",
                "line_direction": "UP",
                "station_code": "NLR",
                "arr_min": 300,
                "dep_min": 302,
                "data_origin": "VERIFIED_REAL",
            }
        ],
    )
    assert r.status_code == 200
    assert r.json()["accepted_count"] == 1
    assert client.get("/health").json()["data_origin"] == DataOrigin.VERIFIED_REAL.value


def test_recluster_and_reoptimize_preserve_audit_and_prevent_duplicates(
    client: TestClient,
) -> None:
    """Re-clustering must never cascade-delete audit history; re-optimizing must not duplicate approved blocks."""
    client.post("/fixtures/load-sample")
    c1 = client.post("/cluster", json={"eps_km": 2.0}).json()
    assert c1["count"] > 0

    o1 = client.post("/optimize").json()
    approved_plan = o1["plans"][0]
    pid = approved_plan["id"]
    bid = approved_plan["shadow_block_id"]

    dec = client.post(
        f"/plans/{pid}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "APPROVED",
            "reason_code": "WINDOW_CLEAR_VERIFIED",
        },
    )
    assert dec.status_code == 200
    assert client.get("/audit-log").json()["count"] == 1

    # Re-optimize: must NOT create a duplicate pending plan for the already-APPROVED block
    o2 = client.post("/optimize").json()
    assert all(p["shadow_block_id"] != bid for p in o2["plans"])
    assert client.get("/audit-log").json()["count"] == 1

    # Re-cluster with different eps_km: must preserve audited block & audit log row!
    c2 = client.post("/cluster", json={"eps_km": 3.0}).json()
    assert c2["preserved_audited_blocks"] >= 1
    audit = client.get("/audit-log").json()
    assert audit["count"] == 1
    assert audit["entries"][0]["plan_id"] == pid


def test_decision_validation_and_strict_headway_boundary(client: TestClient) -> None:
    """Blank reason_code rejected (422); exact 15m boundary allowed; 14m overlap blocked (409)."""
    client.post(
        "/ingest/defects",
        json=[
            {
                "id": "ADV-UP-1",
                "source_dept": "TMS",
                "line_direction": "UP",
                "km_post": 180.0,
                "asset_id": "TRK-UP-180",
                "severity": "A",
                "asset_criticality": "A",
                "work_type": "DEFECT_REPAIR",
                "gmt_rate_per_week": 2.0,
                "age_days": 5,
            }
        ],
    )
    client.post(
        "/ingest/timetable",
        json=[
            {
                "id": "TT-UP-1",
                "train_no": "12621",
                "train_name": "Test UP",
                "line_direction": "UP",
                "station_code": "NLR",
                "arr_min": 598,
                "dep_min": 600,
                "data_origin": "VERIFIED_REAL",
            }
        ],
    )
    client.post("/cluster", json={"eps_km": 2.0})
    plan = client.post("/optimize").json()["plans"][0]
    pid = plan["id"]

    # Blank/whitespace reason_code must return 422
    blank_reason = client.post(
        f"/plans/{pid}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "REJECTED",
            "reason_code": "   ",
        },
    )
    assert blank_reason.status_code == 422

    # 14m gap (dep=600, block=[614, 700]) -> strict < 15m conflict -> 409
    bad_mod = client.post(
        f"/plans/{pid}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "MODIFIED",
            "reason_code": "SHIFT_TRY",
            "new_start_min": 614,
            "new_end_min": 700,
        },
    )
    assert bad_mod.status_code == 409

    # Plan state must remain untouched PENDING_REVIEW after 409 rejection
    pending = client.get("/plans/pending-review").json()
    assert pending["count"] == 1
    assert pending["plans"][0]["id"] == pid

    # Exact 15m boundary touch (dep=600, block=[615, 700]) -> ALLOWED
    ok_mod = client.post(
        f"/plans/{pid}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "MODIFIED",
            "reason_code": "BOUNDARY_CLEAR",
            "new_start_min": 615,
            "new_end_min": 700,
        },
    )
    assert ok_mod.status_code == 200
    assert ok_mod.json()["start_min"] == 615

    # Full reject round-trip + audit check + pending cleared
    rej = client.post(
        f"/plans/{pid}/decision",
        json={
            "actor": "DOM/GTL",
            "decision": "REJECTED",
            "reason_code": "CREW_UNAVAILABLE",
            "notes": "Deferred to next cycle",
        },
    )
    assert rej.status_code == 200
    assert client.get("/plans/pending-review").json()["count"] == 0
    audit = client.get("/audit-log").json()
    assert audit["count"] == 2
    assert {e["decision"] for e in audit["entries"]} == {"MODIFIED", "REJECTED"}


def test_delay_cascade_edge_inputs(client: TestClient) -> None:
    """Zero, empty, large, and negative follower gaps behave safely with real compute_ms."""
    zero = client.post(
        "/simulate/inject-delay",
        json={"initial_delay_min": 0.0, "follower_gaps_min": [20, 45], "priority_scores": [90, 50]},
    )
    assert zero.status_code == 200
    assert zero.json()["without_system_delays"] == [0.0, 0.0]
    assert zero.json()["compute_ms"] > 0.0

    empty = client.post(
        "/simulate/inject-delay",
        json={"initial_delay_min": 18.0, "follower_gaps_min": [], "priority_scores": []},
    )
    assert empty.status_code == 200
    assert empty.json()["without_system_delays"] == []
    assert empty.json()["compute_ms"] > 0.0

    large = client.post(
        "/simulate/inject-delay",
        json={
            "initial_delay_min": 20.0,
            "follower_gaps_min": [30, 90, 120],
            "priority_scores": [80, 60, 40],
        },
    )
    assert large.status_code == 200
    wd = large.json()["without_system_delays"]
    assert wd[0] >= wd[1] >= wd[2] == 0.0
    assert large.json()["data_origin"] == DataOrigin.HEURISTIC_FALLBACK.value

    neg = client.post(
        "/simulate/inject-delay",
        json={"initial_delay_min": 18.0, "follower_gaps_min": [-5], "priority_scores": [80]},
    )
    assert neg.status_code == 422
