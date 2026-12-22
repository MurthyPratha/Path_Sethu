"""Unified Stage A deterministic scorer and optional Stage B XGBoost inference.

All weights, caps, and enum constraints are imported strictly from
`config.corridor_rules` (single source of truth; max Stage A score = 100).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from config.corridor_rules import (
    AssetCriticality,
    DataOrigin,
    Department,
    FORBIDDEN_LEGACY_CRITICALITY,
    LineDirection,
    STAGE_A_WEIGHTS,
    WorkType,
)

# Deterministic Stage B feature schema shared by training and inference.
FEATURE_COLUMNS: tuple[str, ...] = (
    "gmt_rate_per_week",
    "age_days",
    "has_tsr",
    "tsr_kmph_val",
    "severity_ord",
    "crit_rank",
    "dept_TMS",
    "dept_SMMS",
    "dept_TDMS",
    "wt_DEFECT_REPAIR",
    "wt_RENEWAL",
    "wt_MAJOR_OVERHAUL",
    "wt_PREVENTIVE_CYCLE",
    "dir_UP",
)

_SEVERITY_ORD: dict[str, float] = {"A": 3.0, "B": 2.0, "C": 1.0}
_CRITICALITY_RANK: dict[str, float] = {
    AssetCriticality.A.value: 6.0,
    AssetCriticality.B.value: 5.0,
    AssetCriticality.C.value: 4.0,
    AssetCriticality.D_SPL.value: 3.0,
    AssetCriticality.D.value: 2.0,
    AssetCriticality.E.value: 1.0,
}


def validate_asset_criticality(raw_value: Any) -> str:
    """Validate IR asset criticality group and fail loudly on legacy strings."""
    if raw_value is None:
        raise ValueError("asset_criticality is required and cannot be None.")
    normalized = str(raw_value.value if isinstance(raw_value, AssetCriticality) else raw_value).strip().upper()
    if normalized in FORBIDDEN_LEGACY_CRITICALITY:
        allowed = ", ".join(item.value for item in AssetCriticality)
        raise ValueError(
            f"Legacy enum value '{normalized}' is forbidden for asset_criticality. "
            f"Allowed IR criticality groups: {allowed}."
        )
    try:
        return AssetCriticality(normalized).value
    except ValueError as exc:
        allowed = ", ".join(item.value for item in AssetCriticality)
        raise ValueError(
            f"Invalid asset_criticality '{raw_value}'. Allowed IR groups: {allowed}."
        ) from exc


def _parse_non_negative_finite(value: Any, field_name: str, default: float = 0.0) -> float:
    raw = default if value is None else value
    parsed = float(raw)
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ValueError(f"{field_name} must be finite and non-negative, got {value}.")
    return parsed


def _parse_tsr_kmph(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    tsr = float(value)
    if not math.isfinite(tsr) or tsr < 0:
        raise ValueError(f"tsr_kmph must be finite and non-negative, got {value}.")
    return tsr if tsr > 0 else None


def score_stage_a(defect: dict[str, Any]) -> dict[str, Any]:
    """Compute unified Stage A criticality score in [0, 100] with contribution breakdown."""
    severity_raw = str(defect.get("severity", "")).strip().upper()
    sev_weights: dict[str, float] = STAGE_A_WEIGHTS["severity"]
    if severity_raw not in sev_weights:
        raise ValueError(
            f"Invalid severity '{defect.get('severity')}'. Allowed values: A, B, C."
        )

    criticality = validate_asset_criticality(defect.get("asset_criticality"))
    crit_points_map: dict[str, float] = STAGE_A_WEIGHTS["ir_criticality_points"]

    gmt_raw = _parse_non_negative_finite(defect.get("gmt_rate_per_week", 0.0), "gmt_rate_per_week")
    gmt_cap = float(STAGE_A_WEIGHTS["gmt_cap"])
    gmt_max_pts = float(STAGE_A_WEIGHTS["gmt_max_points"])
    gmt_pts = (min(gmt_raw, gmt_cap) / gmt_cap) * gmt_max_pts

    age_raw = _parse_non_negative_finite(defect.get("age_days", 0), "age_days")
    age_cap = float(STAGE_A_WEIGHTS["age_cap_days"])
    age_max_pts = float(STAGE_A_WEIGHTS["age_max_points"])
    age_pts = (min(age_raw, age_cap) / age_cap) * age_max_pts

    tsr_val = _parse_tsr_kmph(defect.get("tsr_kmph"))
    has_tsr = tsr_val is not None or bool(defect.get("tsr_flag", False))
    tsr_pts = float(STAGE_A_WEIGHTS["tsr_flag_points"]) if has_tsr else 0.0

    sev_pts = float(sev_weights[severity_raw])
    crit_pts = float(crit_points_map[criticality])

    total_raw = sev_pts + gmt_pts + age_pts + tsr_pts + crit_pts
    score = max(0, min(100, int(round(total_raw))))

    raw_origin = defect.get("data_origin") or DataOrigin.SYNTHETIC_SEEDED.value
    origin_val = raw_origin.value if isinstance(raw_origin, DataOrigin) else str(raw_origin).strip()
    data_origin = DataOrigin(origin_val).value

    return {
        "score": score,
        "breakdown": {
            "severity": round(sev_pts, 2),
            "gmt": round(gmt_pts, 2),
            "age": round(age_pts, 2),
            "tsr": round(tsr_pts, 2),
            "criticality": round(crit_pts, 2),
        },
        "data_origin": data_origin,
    }


def build_feature_row(features: dict[str, Any]) -> list[float]:
    """Encode a defect/feature dict into the canonical Stage B feature vector."""
    criticality = validate_asset_criticality(features.get("asset_criticality"))

    severity_raw = str(features.get("severity", "C")).strip().upper()
    if severity_raw not in _SEVERITY_ORD:
        raise ValueError(f"Invalid severity '{severity_raw}'. Allowed values: A, B, C.")

    dept_raw = str(
        features["source_dept"].value
        if isinstance(features.get("source_dept"), Department)
        else features.get("source_dept", Department.TMS.value)
    ).strip().upper()
    dept = Department(dept_raw).value

    wt_raw = str(
        features["work_type"].value
        if isinstance(features.get("work_type"), WorkType)
        else features.get("work_type", WorkType.DEFECT_REPAIR.value)
    ).strip().upper()
    work_type = WorkType(wt_raw).value

    dir_raw = str(
        features["line_direction"].value
        if isinstance(features.get("line_direction"), LineDirection)
        else features.get("line_direction", LineDirection.UP.value)
    ).strip().upper()
    line_dir = LineDirection(dir_raw).value

    gmt = _parse_non_negative_finite(features.get("gmt_rate_per_week", 0.0), "gmt_rate_per_week")
    age = _parse_non_negative_finite(features.get("age_days", 0), "age_days")
    tsr_val = _parse_tsr_kmph(features.get("tsr_kmph"))
    has_tsr = 1.0 if (tsr_val is not None or bool(features.get("tsr_flag", False))) else 0.0
    tsr_kmph_val = float(tsr_val) if tsr_val is not None else 0.0

    return [
        gmt,
        age,
        has_tsr,
        tsr_kmph_val,
        _SEVERITY_ORD[severity_raw],
        _CRITICALITY_RANK[criticality],
        1.0 if dept == Department.TMS.value else 0.0,
        1.0 if dept == Department.SMMS.value else 0.0,
        1.0 if dept == Department.TDMS.value else 0.0,
        1.0 if work_type == WorkType.DEFECT_REPAIR.value else 0.0,
        1.0 if work_type == WorkType.RENEWAL.value else 0.0,
        1.0 if work_type == WorkType.MAJOR_OVERHAUL.value else 0.0,
        1.0 if work_type == WorkType.PREVENTIVE_CYCLE.value else 0.0,
        1.0 if line_dir == LineDirection.UP.value else 0.0,
    ]


def _load_model_metadata(model_path: Path) -> tuple[str, str]:
    metrics_path = model_path.parent / "xgb_metrics.json"
    model_version = "xgb-stage-b-v1.0"
    data_origin = DataOrigin.SYNTHETIC_SEEDED.value
    if metrics_path.exists():
        try:
            meta = json.loads(metrics_path.read_text(encoding="utf-8"))
            model_version = str(meta.get("model_version", model_version))
            origin_candidate = str(meta.get("data_origin", data_origin))
            data_origin = DataOrigin(origin_candidate).value
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return model_version, data_origin


# In-process artifact cache keyed by resolved path, invalidated on file mtime change.
_MODEL_CACHE: dict[Path, tuple[int, Any, str, str]] = {}


def _load_model_cached(path: Path) -> tuple[Any, str, str]:
    resolved = path.resolve()
    mtime_ns = resolved.stat().st_mtime_ns
    cached = _MODEL_CACHE.get(resolved)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1], cached[2], cached[3]

    from xgboost import XGBClassifier

    clf = XGBClassifier()
    clf.load_model(str(resolved))
    model_version, data_origin = _load_model_metadata(resolved)
    _MODEL_CACHE[resolved] = (mtime_ns, clf, model_version, data_origin)
    return clf, model_version, data_origin


def predict_stage_b(
    features: dict[str, Any],
    model_path: str | Path = "artifacts/xgb_stage_b.json",
) -> dict[str, Any]:
    """Run optional Stage B XGBoost inference with mtime-validated artifact caching.

    Returns an explicit `status="MODEL_MISSING"` payload when no trained model
    artifact exists instead of fabricating probabilities.
    """
    path = Path(model_path)
    if not path.is_file():
        return {
            "status": "MODEL_MISSING",
            "failure_prob": None,
            "model_version": None,
            "data_origin": None,
            "message": f"Trained Stage B model artifact not found at '{path}'.",
        }

    vector = build_feature_row(features)

    import numpy as np

    clf, model_version, data_origin = _load_model_cached(path)
    proba = float(clf.predict_proba(np.asarray([vector], dtype=float))[0][1])

    return {
        "status": "OK",
        "failure_prob": round(proba, 6),
        "model_version": model_version,
        "data_origin": data_origin,
    }
