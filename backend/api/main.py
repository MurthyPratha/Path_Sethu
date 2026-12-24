"""FastAPI backend for Path-Setu (SIH 2026 PS 26027 | Team ViaNova).

Wires Phase 1–3 config, SQLite persistence, adapters, Stage A/B scoring,
UP/DN DBSCAN clustering, OR-Tools CP-SAT (+ greedy fallback), delay cascade,
human-in-the-loop review audit log, and Celery-safe strategic rolling worker.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError

from adapters.defects_adapter import (
    ingest_defects_csv,
    ingest_defects_json,
    save_defects,
)
from adapters.timetable_adapter import (
    CanonicalTrainStop,
    _format_validation_error as _format_tt_error,
    ingest_timetable_csv,
    save_timetable,
)
from config.corridor_rules import (
    CORRIDOR_DEFAULT,
    CORRIDOR_DIVISION,
    CORRIDOR_LENGTH_KM,
    CORRIDOR_STATIONS,
    CORRIDOR_ZONE,
    DataOrigin,
    HEADWAY_BUFFER_MIN,
    LineDirection,
    merge_data_origins,
)
from db.session import get_connection, init_db, resolve_db_path
from ml.scorer import predict_stage_b, score_stage_a
from solver.cluster import cluster_defects
from solver.cpsat_scheduler import schedule_cpsat
from solver.delay_cascade import simulate_delay_cascade
from solver.greedy_fallback import verify_plans
from workers.tasks import CELERY_AVAILABLE, run_26week_strategic_roll

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_STAGE_B_MODEL = REPO_ROOT / "artifacts" / "xgb_stage_b.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_db() -> sqlite3.Connection:
    return init_db(get_connection())


@asynccontextmanager
async def _lifespan(_: FastAPI):
    conn = _get_db()
    conn.close()
    yield


app = FastAPI(
    title="Path-Setu API",
    version="1.0.0",
    description="Railway Corridor Maintenance Co-Pilot (SIH 2026 PS 26027, Team ViaNova)",
    lifespan=_lifespan,
)

_default_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
_env_origins = os.getenv("CORS_ORIGINS", "")
_cors_origins = [
    origin.strip() for origin in _env_origins.split(",") if origin.strip()
] or _default_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Pydantic v2 Request / Response Schemas
# ---------------------------------------------------------------------------


class ScoreRequest(BaseModel):
    line_direction: LineDirection | None = None
    include_stage_b: bool = True


class ClusterRequest(BaseModel):
    eps_km: float = Field(default=2.0, gt=0.0)
    min_samples: int = Field(default=2, ge=1)
    window_tolerance_min: int | None = Field(default=None, ge=0)
    line_direction: LineDirection | None = None
    replace_existing: bool = True


class OptimizeRequest(BaseModel):
    time_limit_s: float = Field(default=5.0, ge=0.0, le=60.0)
    buffer_min: int = Field(default=HEADWAY_BUFFER_MIN, ge=0)
    line_direction: LineDirection | None = None
    replace_pending: bool = True


class PlanDecisionRequest(BaseModel):
    actor: str = Field(min_length=1)
    decision: Literal["APPROVED", "MODIFIED", "REJECTED"]
    reason_code: str = Field(min_length=1)
    notes: str = ""
    new_start_min: int | None = Field(default=None, ge=0, le=1440)
    new_end_min: int | None = Field(default=None, ge=0, le=1440)


class DelayCascadeRequest(BaseModel):
    initial_delay_min: float = Field(ge=0.0, allow_inf_nan=False)
    follower_gaps_min: list[float]
    priority_scores: list[float]


class StrategicHorizonRequest(BaseModel):
    weeks: int = Field(default=26, ge=1, le=52)
    eps_km: float = Field(default=2.0, gt=0.0)
    time_limit_s: float = Field(default=5.0, gt=0.0, le=30.0)


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _stage_b_exists() -> bool:
    return DEFAULT_STAGE_B_MODEL.is_file()


def _parse_csv_bytes_to_temp(content: bytes) -> Path:
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".csv")
    try:
        tmp.write(content)
        tmp.flush()
    finally:
        tmp.close()
    return Path(tmp.name)


def _validate_timetable_records(
    records: list[dict[str, Any]],
    default_origin: str = DataOrigin.VERIFIED_REAL.value,
) -> tuple[list[CanonicalTrainStop], list[dict[str, Any]]]:
    valid: list[CanonicalTrainStop] = []
    errors: list[dict[str, Any]] = []
    for idx, raw_row in enumerate(records, start=1):
        if not isinstance(raw_row, dict):
            errors.append(
                {
                    "row": idx,
                    "error": f"Expected object row, got {type(raw_row).__name__}.",
                    "details": [],
                    "raw": raw_row,
                }
            )
            continue
        row = dict(raw_row)
        origin_val = row.get("data_origin")
        if origin_val is None or (isinstance(origin_val, str) and not origin_val.strip()):
            row["data_origin"] = default_origin
        try:
            valid.append(CanonicalTrainStop.model_validate(row))
        except ValidationError as exc:
            errors.append(_format_tt_error(idx, exc, raw_row))
        except Exception as exc:
            errors.append(
                {
                    "row": idx,
                    "error": str(exc),
                    "details": [],
                    "raw": raw_row,
                }
            )
    return valid, errors


def _enrich_shadow_blocks(
    conn: sqlite3.Connection,
    block_rows: list[sqlite3.Row],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    defect_rows = [dict(r) for r in conn.execute("SELECT * FROM defects").fetchall()]
    defects_by_id = {d["id"]: d for d in defect_rows}
    score_cache: dict[str, dict[str, Any]] = {}
    for d in defect_rows:
        score_cache[d["id"]] = score_stage_a(d)

    enriched: list[dict[str, Any]] = []
    for row in block_rows:
        b = dict(row)
        task_ids = json.loads(b.pop("task_ids_json"))
        member_defects = [defects_by_id[tid] for tid in task_ids if tid in defects_by_id]
        member_scores = [score_cache[tid]["score"] for tid in task_ids if tid in score_cache]
        departments = sorted({str(d["source_dept"]) for d in member_defects})
        avg_priority = round(sum(member_scores) / len(member_scores), 2) if member_scores else 50.0
        duration_min = 120 if len(task_ids) >= 2 else 90
        enriched.append(
            {
                **b,
                "task_ids": task_ids,
                "task_count": len(task_ids),
                "departments": departments,
                "priority": avg_priority,
                "duration_min": duration_min,
            }
        )
    return enriched, defects_by_id


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/")
def root() -> dict[str, Any]:
    """Service root pointing users and clients to Swagger UI and health check."""
    return {
        "service": "Path-Setu API",
        "status": "OK",
        "corridor": CORRIDOR_DEFAULT,
        "docs_url": "/docs",
        "health_url": "/health",
        "frontend_url": "http://127.0.0.1:5173/",
        "data_origin": DataOrigin.SYNTHETIC_SEEDED.value,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    conn = _get_db()
    try:
        counts = {
            "defects": _table_count(conn, "defects"),
            "train_schedule": _table_count(conn, "train_schedule"),
            "shadow_blocks": _table_count(conn, "shadow_blocks"),
            "plans": _table_count(conn, "plans"),
            "plan_audit_log": _table_count(conn, "plan_audit_log"),
        }
        origins: list[str] = []
        for tbl in ("defects", "train_schedule", "shadow_blocks", "plans"):
            origins.extend(
                r[0] for r in conn.execute(f"SELECT DISTINCT data_origin FROM {tbl}").fetchall()
            )
        return {
            "status": "OK",
            "corridor": CORRIDOR_DEFAULT,
            "zone": CORRIDOR_ZONE,
            "division": CORRIDOR_DIVISION,
            "length_km": CORRIDOR_LENGTH_KM,
            "stations": list(CORRIDOR_STATIONS),
            "headway_buffer_min": HEADWAY_BUFFER_MIN,
            "db_path": resolve_db_path(),
            "counts": counts,
            "stage_b_model_loaded": _stage_b_exists(),
            "stage_b_model_path": str(DEFAULT_STAGE_B_MODEL),
            "celery_available": CELERY_AVAILABLE,
            "data_origin": merge_data_origins(origins) if origins else DataOrigin.SYNTHETIC_SEEDED.value,
        }
    finally:
        conn.close()


@app.post("/ingest/defects")
async def ingest_defects_endpoint(request: Request) -> dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    valid_defects = []
    errors: list[dict[str, Any]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="Expected multipart form field 'file'.")
        raw_bytes = await upload.read()
        tmp_path = _parse_csv_bytes_to_temp(raw_bytes)
        try:
            valid_defects, errors = ingest_defects_csv(tmp_path)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid CSV file encoding or format: {exc}"
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
    elif "text/csv" in content_type:
        raw_bytes = await request.body()
        tmp_path = _parse_csv_bytes_to_temp(raw_bytes)
        try:
            valid_defects, errors = ingest_defects_csv(tmp_path)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid CSV body encoding or format: {exc}"
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
    else:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON body: {exc}") from exc
        valid_defects, errors = ingest_defects_json(payload)

    conn = _get_db()
    try:
        accepted_count = save_defects(conn, valid_defects)
    finally:
        conn.close()

    origin = merge_data_origins([d.data_origin for d in valid_defects])
    return {
        "accepted_count": accepted_count,
        "rejected_count": len(errors),
        "errors": errors,
        "data_origin": origin,
    }


@app.post("/ingest/timetable")
async def ingest_timetable_endpoint(request: Request) -> dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    valid_stops: list[CanonicalTrainStop] = []
    errors: list[dict[str, Any]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="Expected multipart form field 'file'.")
        raw_bytes = await upload.read()
        tmp_path = _parse_csv_bytes_to_temp(raw_bytes)
        try:
            valid_stops, errors = ingest_timetable_csv(tmp_path)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid CSV file encoding or format: {exc}"
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
    elif "text/csv" in content_type:
        raw_bytes = await request.body()
        tmp_path = _parse_csv_bytes_to_temp(raw_bytes)
        try:
            valid_stops, errors = ingest_timetable_csv(tmp_path)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid CSV body encoding or format: {exc}"
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
    else:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON body: {exc}") from exc

        if isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict):
            if isinstance(payload.get("stops"), list):
                records = payload["stops"]
            elif isinstance(payload.get("train_schedule"), list):
                records = payload["train_schedule"]
            else:
                records = [payload]
        else:
            raise HTTPException(status_code=400, detail="Expected JSON array or object.")
        valid_stops, errors = _validate_timetable_records(records)

    conn = _get_db()
    try:
        accepted_count = save_timetable(conn, valid_stops)
    finally:
        conn.close()

    origin = merge_data_origins(
        [s.data_origin for s in valid_stops],
        default=DataOrigin.VERIFIED_REAL,
    )
    return {
        "accepted_count": accepted_count,
        "rejected_count": len(errors),
        "errors": errors,
        "data_origin": origin,
    }


@app.post("/score")
def score_defects_endpoint(req: ScoreRequest | None = None) -> dict[str, Any]:
    body = req or ScoreRequest()
    conn = _get_db()
    try:
        if body.line_direction is not None:
            rows = conn.execute(
                "SELECT * FROM defects WHERE line_direction = ? ORDER BY id",
                (body.line_direction.value,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM defects ORDER BY id").fetchall()
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    stage_b_loaded = _stage_b_exists()
    for row in rows:
        d = dict(row)
        stage_a = score_stage_a(d)
        stage_b = (
            predict_stage_b(d, model_path=DEFAULT_STAGE_B_MODEL)
            if body.include_stage_b
            else {
                "status": "SKIPPED",
                "failure_prob": None,
                "model_version": None,
                "data_origin": None,
            }
        )
        items.append(
            {
                "defect_id": d["id"],
                "source_dept": d["source_dept"],
                "line_direction": d["line_direction"],
                "km_post": d["km_post"],
                "severity": d["severity"],
                "asset_criticality": d["asset_criticality"],
                "work_type": d["work_type"],
                "score": stage_a["score"],
                "breakdown": stage_a["breakdown"],
                "stage_b": stage_b,
                "data_origin": stage_a["data_origin"],
            }
        )

    items.sort(key=lambda item: (-item["score"], item["defect_id"]))
    origin = merge_data_origins([i["data_origin"] for i in items])
    return {
        "count": len(items),
        "stage_b_loaded": stage_b_loaded,
        "items": items,
        "data_origin": origin,
    }


@app.post("/cluster")
def cluster_defects_endpoint(req: ClusterRequest | None = None) -> dict[str, Any]:
    body = req or ClusterRequest()
    conn = _get_db()
    try:
        if body.line_direction is not None:
            rows = conn.execute(
                "SELECT * FROM defects WHERE line_direction = ? ORDER BY id",
                (body.line_direction.value,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM defects ORDER BY id").fetchall()
        defects = [dict(r) for r in rows]

        blocks = cluster_defects(
            defects,
            eps_km=body.eps_km,
            min_samples=body.min_samples,
            window_tolerance_min=body.window_tolerance_min,
        )

        locked_block_ids = {
            r[0]
            for r in conn.execute(
                """
                SELECT DISTINCT shadow_block_id
                FROM plans
                WHERE status != 'PENDING_REVIEW'
                   OR id IN (SELECT plan_id FROM plan_audit_log)
                """
            ).fetchall()
        }

        if body.replace_existing:
            if body.line_direction is not None:
                replaceable_rows = conn.execute(
                    "SELECT id FROM shadow_blocks WHERE line_direction = ?",
                    (body.line_direction.value,),
                ).fetchall()
            else:
                replaceable_rows = conn.execute("SELECT id FROM shadow_blocks").fetchall()

            deletable_ids = [r[0] for r in replaceable_rows if r[0] not in locked_block_ids]
            for bid in deletable_ids:
                conn.execute(
                    "DELETE FROM plans WHERE shadow_block_id = ? AND status = 'PENDING_REVIEW'",
                    (bid,),
                )
                conn.execute("DELETE FROM shadow_blocks WHERE id = ?", (bid,))

        now_iso = _utc_now_iso()
        existing_ids = {
            r[0] for r in conn.execute("SELECT id FROM shadow_blocks").fetchall()
        }
        persisted_blocks: list[dict[str, Any]] = []
        for b in blocks:
            target_id = b["id"]
            if target_id in locked_block_ids or target_id in existing_ids:
                target_id = f"{b['id']}-{uuid.uuid4().hex[:4].upper()}"
            existing_ids.add(target_id)
            block_out = {**b, "id": target_id}
            persisted_blocks.append(block_out)
            conn.execute(
                """
                INSERT INTO shadow_blocks (
                    id, line_direction, km_start, km_end, task_ids_json,
                    cluster_mode, data_origin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    block_out["id"],
                    block_out["line_direction"],
                    block_out["km_start"],
                    block_out["km_end"],
                    json.dumps(block_out["task_ids"]),
                    block_out["cluster_mode"],
                    block_out["data_origin"],
                    now_iso,
                ),
            )
        conn.commit()
    finally:
        conn.close()

    cluster_modes = sorted({b["cluster_mode"] for b in persisted_blocks})
    origin = merge_data_origins([b["data_origin"] for b in persisted_blocks])
    return {
        "count": len(persisted_blocks),
        "preserved_audited_blocks": len(locked_block_ids),
        "eps_km": body.eps_km,
        "window_tolerance_min": body.window_tolerance_min,
        "cluster_modes": cluster_modes,
        "shadow_blocks": persisted_blocks,
        "data_origin": origin,
    }


@app.post("/optimize")
def optimize_schedule_endpoint(req: OptimizeRequest | None = None) -> dict[str, Any]:
    body = req or OptimizeRequest()
    conn = _get_db()
    try:
        if body.line_direction is not None:
            block_rows = conn.execute(
                "SELECT * FROM shadow_blocks WHERE line_direction = ? ORDER BY id",
                (body.line_direction.value,),
            ).fetchall()
            tt_rows = conn.execute(
                "SELECT * FROM train_schedule WHERE line_direction = ? ORDER BY dep_min",
                (body.line_direction.value,),
            ).fetchall()
        else:
            block_rows = conn.execute("SELECT * FROM shadow_blocks ORDER BY id").fetchall()
            tt_rows = conn.execute("SELECT * FROM train_schedule ORDER BY dep_min").fetchall()

        # Exclude shadow blocks that already have finalized APPROVED/MODIFIED plans
        # and reserve their time windows so re-optimization never duplicates or overlaps them.
        active_finalized = conn.execute(
            """
            SELECT p.shadow_block_id, p.start_min, p.end_min, sb.line_direction
            FROM plans p
            JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
            WHERE p.status IN ('APPROVED', 'MODIFIED')
            """
        ).fetchall()
        finalized_block_ids = {r["shadow_block_id"] for r in active_finalized}
        occupied_intervals: dict[str, list[tuple[int, int]]] = {}
        for r in active_finalized:
            occupied_intervals.setdefault(r["line_direction"], []).append(
                (int(r["start_min"]), int(r["end_min"]))
            )

        eligible_block_rows = [r for r in block_rows if r["id"] not in finalized_block_ids]
        enriched_blocks, _ = _enrich_shadow_blocks(conn, eligible_block_rows)
        train_schedule = [dict(r) for r in tt_rows]

        solve_res = schedule_cpsat(
            shadow_blocks=enriched_blocks,
            train_schedule=train_schedule,
            time_limit_s=body.time_limit_s,
            buffer_min=body.buffer_min,
            occupied_intervals=occupied_intervals,
        )

        if body.replace_pending:
            conn.execute("DELETE FROM plans WHERE status = 'PENDING_REVIEW'")

        now_iso = _utc_now_iso()
        persisted_plans: list[dict[str, Any]] = []
        for p in solve_res["plans"]:
            plan_id = f"PLAN-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """
                INSERT INTO plans (
                    id, shadow_block_id, start_min, end_min, solver_used,
                    solve_ms, conflict_count, status, data_origin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    p["shadow_block_id"],
                    p["start_min"],
                    p["end_min"],
                    p["solver_used"],
                    solve_res["solve_ms"],
                    p["conflict_count"],
                    "PENDING_REVIEW",
                    p["data_origin"],
                    now_iso,
                ),
            )
            persisted_plans.append(
                {
                    "id": plan_id,
                    **p,
                    "solve_ms": solve_res["solve_ms"],
                    "status": "PENDING_REVIEW",
                    "created_at": now_iso,
                }
            )
        conn.commit()
    finally:
        conn.close()

    return {
        "status": solve_res["status"],
        "solver_used": solve_res["solver_used"],
        "fallback_triggered": solve_res["fallback_triggered"],
        "fallback_reason": solve_res.get("fallback_reason"),
        "solve_ms": solve_res["solve_ms"],
        "conflict_count": solve_res["conflict_count"],
        "unscheduled": solve_res["unscheduled"],
        "plans": persisted_plans,
        "data_origin": solve_res["data_origin"],
    }


@app.get("/plans/pending-review")
def get_pending_review_plans(
    line_direction: LineDirection | None = Query(default=None),
) -> dict[str, Any]:
    conn = _get_db()
    try:
        sql = """
            SELECT
                p.id, p.shadow_block_id, p.start_min, p.end_min, p.solver_used,
                p.solve_ms, p.conflict_count, p.status, p.data_origin, p.created_at,
                sb.line_direction, sb.km_start, sb.km_end, sb.task_ids_json,
                sb.cluster_mode, sb.data_origin AS block_data_origin
            FROM plans p
            JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
            WHERE p.status = 'PENDING_REVIEW'
        """
        params: list[Any] = []
        if line_direction is not None:
            sql += " AND sb.line_direction = ?"
            params.append(line_direction.value)
        sql += " ORDER BY sb.line_direction, p.start_min, p.id"
        rows = conn.execute(sql, params).fetchall()

        defect_rows = [dict(r) for r in conn.execute("SELECT * FROM defects").fetchall()]
        defects_by_id = {d["id"]: d for d in defect_rows}
        stage_b_loaded = _stage_b_exists()

        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            task_ids = json.loads(item.pop("task_ids_json"))
            tasks_detail = []
            for tid in task_ids:
                if tid in defects_by_id:
                    d = defects_by_id[tid]
                    sa = score_stage_a(d)
                    sb = predict_stage_b(d, model_path=DEFAULT_STAGE_B_MODEL) if stage_b_loaded else {
                        "status": "MODEL_MISSING",
                        "failure_prob": None,
                        "model_version": None,
                        "data_origin": None,
                    }
                    tasks_detail.append(
                        {
                            "id": d["id"],
                            "source_dept": d["source_dept"],
                            "km_post": d["km_post"],
                            "severity": d["severity"],
                            "asset_criticality": d["asset_criticality"],
                            "work_type": d["work_type"],
                            "tsr_kmph": d["tsr_kmph"],
                            "score": sa["score"],
                            "breakdown": sa["breakdown"],
                            "stage_b": sb,
                            "data_origin": d["data_origin"],
                        }
                    )
            avg_score = (
                round(sum(t["score"] for t in tasks_detail) / len(tasks_detail), 1)
                if tasks_detail
                else None
            )
            items.append(
                {
                    **item,
                    "task_ids": task_ids,
                    "departments": sorted({t["source_dept"] for t in tasks_detail}),
                    "avg_stage_a_score": avg_score,
                    "tasks": tasks_detail,
                }
            )
    finally:
        conn.close()

    origin = merge_data_origins([i["data_origin"] for i in items])
    return {
        "count": len(items),
        "plans": items,
        "data_origin": origin,
    }


@app.post("/plans/{plan_id}/decision")
def decide_plan(plan_id: str, body: PlanDecisionRequest) -> dict[str, Any]:
    reason_code = body.reason_code.strip()
    actor = body.actor.strip()
    if not reason_code:
        raise HTTPException(status_code=422, detail="reason_code must be non-empty.")
    if not actor:
        raise HTTPException(status_code=422, detail="actor must be non-empty.")

    conn = _get_db()
    try:
        plan_row = conn.execute(
            """
            SELECT p.*, sb.line_direction
            FROM plans p
            JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
            WHERE p.id = ?
            """,
            (plan_id,),
        ).fetchone()
        if plan_row is None:
            raise HTTPException(status_code=404, detail=f"Plan '{plan_id}' not found.")

        new_start = int(plan_row["start_min"])
        new_end = int(plan_row["end_min"])

        if body.decision == "MODIFIED":
            if body.new_start_min is None or body.new_end_min is None:
                raise HTTPException(
                    status_code=422,
                    detail="MODIFIED decision requires both new_start_min and new_end_min.",
                )
            if body.new_end_min <= body.new_start_min:
                raise HTTPException(
                    status_code=422,
                    detail="new_end_min must be strictly greater than new_start_min.",
                )
            new_start = int(body.new_start_min)
            new_end = int(body.new_end_min)

            tt_rows = conn.execute(
                "SELECT line_direction, dep_min FROM train_schedule WHERE line_direction = ?",
                (plan_row["line_direction"],),
            ).fetchall()
            other_active = conn.execute(
                """
                SELECT p.start_min, p.end_min, sb.line_direction
                FROM plans p
                JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
                WHERE p.id != ? AND p.status IN ('PENDING_REVIEW', 'APPROVED', 'MODIFIED')
                  AND sb.line_direction = ?
                """,
                (plan_id, plan_row["line_direction"]),
            ).fetchall()

            candidate_plans = [
                {
                    "line_direction": plan_row["line_direction"],
                    "start_min": new_start,
                    "end_min": new_end,
                }
            ] + [dict(r) for r in other_active]
            conflicts = verify_plans(
                candidate_plans,
                [dict(r) for r in tt_rows],
                buffer_min=HEADWAY_BUFFER_MIN,
            )
            if conflicts > 0:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Modified window [{new_start}, {new_end}] violates strict "
                        f"<{HEADWAY_BUFFER_MIN}m headway or overlaps an active block "
                        f"({conflicts} conflict(s))."
                    ),
                )

        now_iso = _utc_now_iso()
        conn.execute(
            """
            UPDATE plans
            SET status = ?, start_min = ?, end_min = ?, conflict_count = 0
            WHERE id = ?
            """,
            (body.decision, new_start, new_end, plan_id),
        )
        audit_id = f"AUD-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """
            INSERT INTO plan_audit_log (
                id, plan_id, actor, decision, reason_code, notes, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (audit_id, plan_id, actor, body.decision, reason_code, body.notes.strip(), now_iso),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "plan_id": plan_id,
        "status": body.decision,
        "start_min": new_start,
        "end_min": new_end,
        "audit_entry": {
            "id": audit_id,
            "plan_id": plan_id,
            "actor": actor,
            "decision": body.decision,
            "reason_code": reason_code,
            "notes": body.notes.strip(),
            "decided_at": now_iso,
        },
        "data_origin": plan_row["data_origin"],
    }


@app.get("/audit-log")
def get_audit_log() -> dict[str, Any]:
    conn = _get_db()
    try:
        rows = conn.execute(
            """
            SELECT
                a.id, a.plan_id, a.actor, a.decision, a.reason_code, a.notes, a.decided_at,
                p.shadow_block_id, p.start_min, p.end_min, p.solver_used, p.status AS plan_status,
                p.data_origin,
                sb.line_direction, sb.km_start, sb.km_end
            FROM plan_audit_log a
            JOIN plans p ON p.id = a.plan_id
            JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
            ORDER BY a.decided_at DESC, a.id DESC
            """
        ).fetchall()
        entries = [dict(r) for r in rows]
    finally:
        conn.close()

    origin = merge_data_origins([e["data_origin"] for e in entries])
    return {
        "count": len(entries),
        "entries": entries,
        "data_origin": origin,
    }


@app.post("/simulate/inject-delay")
def inject_delay(body: DelayCascadeRequest) -> dict[str, Any]:
    try:
        return simulate_delay_cascade(
            initial_delay_min=body.initial_delay_min,
            follower_gaps_min=body.follower_gaps_min,
            priority_scores=body.priority_scores,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/strategic/horizon")
def trigger_strategic_horizon(req: StrategicHorizonRequest | None = None) -> dict[str, Any]:
    body = req or StrategicHorizonRequest()
    if CELERY_AVAILABLE:
        try:
            async_result = run_26week_strategic_roll.delay(  # type: ignore[attr-defined]
                weeks=body.weeks,
                eps_km=body.eps_km,
                time_limit_s=body.time_limit_s,
            )
            return {
                "worker_mode": "CELERY",
                "status": "ENQUEUED",
                "task_id": str(async_result.id),
                "weeks": body.weeks,
                "data_origin": DataOrigin.HEURISTIC_FALLBACK.value,
            }
        except Exception as exc:
            fallback_res = run_26week_strategic_roll(
                weeks=body.weeks,
                eps_km=body.eps_km,
                time_limit_s=body.time_limit_s,
            )
            fallback_res["broker_error"] = str(exc)
            return fallback_res

    result = run_26week_strategic_roll(
        weeks=body.weeks,
        eps_km=body.eps_km,
        time_limit_s=body.time_limit_s,
    )
    return result


@app.get("/corridor-state")
def corridor_state(
    line_direction: LineDirection | None = Query(default=None),
) -> dict[str, Any]:
    """Read-only corridor snapshot so the React UI renders 100% live DB state."""
    conn = _get_db()
    try:
        if line_direction is not None:
            d_rows = conn.execute(
                "SELECT * FROM defects WHERE line_direction = ? ORDER BY km_post",
                (line_direction.value,),
            ).fetchall()
            t_rows = conn.execute(
                "SELECT * FROM train_schedule WHERE line_direction = ? ORDER BY dep_min",
                (line_direction.value,),
            ).fetchall()
            sb_rows = conn.execute(
                "SELECT * FROM shadow_blocks WHERE line_direction = ? ORDER BY km_start",
                (line_direction.value,),
            ).fetchall()
            p_rows = conn.execute(
                """
                SELECT p.*, sb.line_direction, sb.km_start, sb.km_end, sb.cluster_mode, sb.task_ids_json
                FROM plans p
                JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
                WHERE sb.line_direction = ?
                ORDER BY p.start_min
                """,
                (line_direction.value,),
            ).fetchall()
        else:
            d_rows = conn.execute("SELECT * FROM defects ORDER BY line_direction, km_post").fetchall()
            t_rows = conn.execute("SELECT * FROM train_schedule ORDER BY line_direction, dep_min").fetchall()
            sb_rows = conn.execute("SELECT * FROM shadow_blocks ORDER BY line_direction, km_start").fetchall()
            p_rows = conn.execute(
                """
                SELECT p.*, sb.line_direction, sb.km_start, sb.km_end, sb.cluster_mode, sb.task_ids_json
                FROM plans p
                JOIN shadow_blocks sb ON sb.id = p.shadow_block_id
                ORDER BY sb.line_direction, p.start_min
                """
            ).fetchall()

        defects = []
        for r in d_rows:
            d = dict(r)
            d["stage_a"] = score_stage_a(d)
            defects.append(d)

        blocks = []
        for r in sb_rows:
            b = dict(r)
            b["task_ids"] = json.loads(b.pop("task_ids_json"))
            blocks.append(b)

        plans = []
        for r in p_rows:
            p = dict(r)
            p["task_ids"] = json.loads(p.pop("task_ids_json"))
            plans.append(p)

        trains = [dict(r) for r in t_rows]
    finally:
        conn.close()

    origin = merge_data_origins(
        [d["data_origin"] for d in defects]
        + [t["data_origin"] for t in trains]
    )
    return {
        "corridor": CORRIDOR_DEFAULT,
        "stations": list(CORRIDOR_STATIONS),
        "headway_buffer_min": HEADWAY_BUFFER_MIN,
        "defects": defects,
        "train_schedule": trains,
        "shadow_blocks": blocks,
        "plans": plans,
        "data_origin": origin,
    }


@app.post("/fixtures/load-sample")
def load_sample_fixtures() -> dict[str, Any]:
    """Convenience endpoint to ingest the bundled KVZ-NLR sample CSV fixtures."""
    fixtures_dir = REPO_ROOT / "data" / "sample_fixtures"
    defects, d_err = ingest_defects_csv(fixtures_dir / "sample_defects.csv")
    stops, t_err = ingest_timetable_csv(fixtures_dir / "sample_timetable.csv")
    conn = _get_db()
    try:
        d_count = save_defects(conn, defects)
        t_count = save_timetable(conn, stops)
    finally:
        conn.close()
    return {
        "defects_accepted": d_count,
        "defects_rejected": len(d_err),
        "timetable_accepted": t_count,
        "timetable_rejected": len(t_err),
        "data_origin": merge_data_origins(
            [d.data_origin for d in defects] + [s.data_origin for s in stops]
        ),
    }
