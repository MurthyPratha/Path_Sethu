"""End-to-end FastAPI tests verifying all Phase 4 endpoints, safety gates, and audit logging."""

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
    db_file = tmp_path / "api_e2e.db"
    monkeypatch.setenv("PATHSETU_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        yield tc


def test_full_api_pipeline_and_audit_flow(client: TestClient) -> None:
    """Exercise health -> ingest -> score -> cluster -> optimize -> review -> audit -> delay -> strategic."""
    # 1. Health on fresh DB
    h0 = client.get("/health")
    assert h0.status_code == 200
    health_data = h0.json()
    assert health_data["status"] == "OK"
    assert health_data["counts"]["defects"] == 0
    assert isinstance(health_data["stage_b_model_loaded"], bool)
    assert health_data["celery_available"] is False

    # 2. Ingest defects via multipart CSV upload
    csv_bytes = (FIXTURES_DIR / "sample_defects.csv").read_bytes()
    d_res = client.post(
        "/ingest/defects",
        files={"file": ("sample_defects.csv", csv_bytes, "text/csv")},
    )
    assert d_res.status_code == 200
    d_body = d_res.json()
    assert d_body["accepted_count"] == 10
    assert d_body["rejected_count"] == 0
    assert d_body["data_origin"] == DataOrigin.SYNTHETIC_SEEDED.value

    # Reject legacy enums via JSON body
    bad_res = client.post(
        "/ingest/defects",
        json=[
            {
                "id": "API-BAD-1",
                "source_dept": "TMS",
                "line_direction": "UP",
                "km_post": 180.0,
                "asset_id": "TRK-180",
                "severity": "A",
                "asset_criticality": "MAINLINE",
                "work_type": "DEFECT_REPAIR",
                "gmt_rate_per_week": 1.0,
                "age_days": 5,
            },
            {
                "id": "API-BAD-2",
                "source_dept": "SMMS",
                "line_direction": "DN",
                "km_post": 185.0,
                "asset_id": "SIG-185",
                "severity": "B",
                "asset_criticality": "FREIGHT_CORRIDOR",
                "work_type": "RENEWAL",
                "gmt_rate_per_week": 1.0,
                "age_days": 5,
            },
        ],
    )
    assert bad_res.status_code == 200
    assert bad_res.json()["accepted_count"] == 0
    assert bad_res.json()["rejected_count"] == 2

    # 3. Ingest timetable via multipart CSV upload
    tt_bytes = (FIXTURES_DIR / "sample_timetable.csv").read_bytes()
    t_res = client.post(
        "/ingest/timetable",
        files={"file": ("sample_timetable.csv", tt_bytes, "text/csv")},
    )
    assert t_res.status_code == 200
    assert t_res.json()["accepted_count"] == 12
    assert t_res.json()["rejected_count"] == 0

    # 4. Score defects (Stage A + optional Stage B)
    s_res = client.post("/score", json={"include_stage_b": True})
    assert s_res.status_code == 200
    s_body = s_res.json()
    assert s_body["count"] == 10
    assert all(0 <= item["score"] <= 100 for item in s_body["items"])
    assert s_body["data_origin"] == DataOrigin.SYNTHETIC_SEEDED.value

    # 5. Cluster UP/DN strictly
    c_res = client.post("/cluster", json={"eps_km": 3.0, "min_samples": 2})
    assert c_res.status_code == 200
    c_body = c_res.json()
    assert c_body["count"] > 0
    assert c_body["cluster_modes"] == ["SPATIAL_DBSCAN_ONLY"]

    # 6. Optimize via CP-SAT (with real solve_ms and 0 conflicts)
    o_res = client.post("/optimize", json={"time_limit_s": 5.0, "buffer_min": 15})
    assert o_res.status_code == 200
    o_body = o_res.json()
    assert o_body["solver_used"] in ("OR_TOOLS_CPSAT", "GREEDY_FALLBACK")
    assert o_body["conflict_count"] == 0
    assert o_body["solve_ms"] > 0.0
    assert len(o_body["plans"]) > 0

    # 7. Pending review endpoint includes shadow block + defect explainability details
    p_res = client.get("/plans/pending-review")
    assert p_res.status_code == 200
    p_body = p_res.json()
    assert p_body["count"] == len(o_body["plans"])
    first_plan = p_body["plans"][0]
    assert len(first_plan["tasks"]) >= 1
    assert "breakdown" in first_plan["tasks"][0]

    # 8. Decision gate: unsafe MODIFIED window touching train dep must return 409 Conflict
    # Use a UP plan and move it right across train 12621 NLR dep_min=302
    up_plan = next(p for p in p_body["plans"] if p["line_direction"] == "UP")
    conflict_res = client.post(
        f"/plans/{up_plan['id']}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "MODIFIED",
            "reason_code": "MANUAL_SHIFT",
            "new_start_min": 290,
            "new_end_min": 350,
        },
    )
    assert conflict_res.status_code == 409

    # Valid APPROVED decision persists to immutable audit log
    approve_res = client.post(
        f"/plans/{up_plan['id']}/decision",
        json={
            "actor": "Sr.DEN/GTL",
            "decision": "APPROVED",
            "reason_code": "WINDOW_CLEAR_VERIFIED",
            "notes": "Verified against daily running chart",
        },
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == "APPROVED"

    # 9. Audit log returns the recorded decision with joined block metadata
    a_res = client.get("/audit-log")
    assert a_res.status_code == 200
    a_body = a_res.json()
    assert a_body["count"] == 1
    assert a_body["entries"][0]["plan_id"] == up_plan["id"]
    assert a_body["entries"][0]["decision"] == "APPROVED"
    assert a_body["entries"][0]["reason_code"] == "WINDOW_CLEAR_VERIFIED"

    # 10. Delay cascade simulation
    dc_res = client.post(
        "/simulate/inject-delay",
        json={
            "initial_delay_min": 18.0,
            "follower_gaps_min": [20, 45, 75],
            "priority_scores": [100, 75, 50],
        },
    )
    assert dc_res.status_code == 200
    dc_body = dc_res.json()
    assert dc_body["data_origin"] == DataOrigin.HEURISTIC_FALLBACK.value
    assert dc_body["compute_ms"] > 0.0
    assert dc_body["total_minutes_with"] < dc_body["total_minutes_without"]

    # 11. Strategic 26-week horizon local sync fallback
    st_res = client.post("/strategic/horizon", json={"weeks": 26, "eps_km": 2.0})
    assert st_res.status_code == 200
    st_body = st_res.json()
    assert st_body["worker_mode"] == "LOCAL_SYNC_FALLBACK"
    assert st_body["weeks"] == 26
    assert len(st_body["weekly_roll"]) == 26

    # Bonus corridor-state read endpoint for live UI rendering
    cs_res = client.get("/corridor-state")
    assert cs_res.status_code == 200
    cs_body = cs_res.json()
    assert len(cs_body["defects"]) == 10
    assert len(cs_body["train_schedule"]) == 12
