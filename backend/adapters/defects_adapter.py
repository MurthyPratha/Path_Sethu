"""Defect records adapter: TMS, SMMS, TDMS CSV/JSON -> canonical Pydantic v2 schema.

Fails loudly on legacy/non-IR asset criticality values (`MAINLINE`, `FREIGHT_CORRIDOR`,
`BRANCH`) by rejecting those rows into the structured error list with explicit messages.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from config.corridor_rules import (
    AssetCriticality,
    DataOrigin,
    Department,
    FORBIDDEN_LEGACY_CRITICALITY,
    LineDirection,
    WorkType,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CanonicalDefect(BaseModel):
    """Canonical normalized defect record across TMS, SMMS, and TDMS."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    source_dept: Department
    line_direction: LineDirection
    km_post: float = Field(ge=0.0, allow_inf_nan=False)
    asset_id: str = Field(min_length=1)
    severity: Literal["A", "B", "C"]
    asset_criticality: AssetCriticality
    work_type: WorkType
    gmt_rate_per_week: float = Field(ge=0.0, allow_inf_nan=False)
    age_days: int = Field(ge=0)
    tsr_kmph: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    description: str = ""
    data_origin: DataOrigin
    created_at: str = Field(default_factory=_utc_now_iso)

    @field_validator(
        "source_dept",
        "line_direction",
        "severity",
        "work_type",
        "data_origin",
        mode="before",
    )
    @classmethod
    def _uppercase_enum_strings(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("id", mode="before")
    @classmethod
    def _default_id_if_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return str(uuid.uuid4())
        return str(value)

    @field_validator("created_at", mode="before")
    @classmethod
    def _default_created_at_if_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return _utc_now_iso()
        return str(value)

    @field_validator("tsr_kmph", mode="before")
    @classmethod
    def _empty_tsr_to_none(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("asset_criticality", mode="before")
    @classmethod
    def _reject_legacy_criticality(cls, value: Any) -> Any:
        if isinstance(value, str):
            normalized = value.strip().upper()
            if normalized in FORBIDDEN_LEGACY_CRITICALITY:
                allowed = ", ".join(item.value for item in AssetCriticality)
                raise ValueError(
                    f"Legacy enum value '{normalized}' is forbidden for asset_criticality. "
                    f"Allowed IR criticality groups: {allowed}."
                )
            return normalized
        return value


def _format_validation_error(row_index: int, exc: ValidationError, raw: Any) -> dict[str, Any]:
    details = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        details.append(
            {
                "field": loc,
                "message": err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
                "input": err.get("input"),
            }
        )
    summary = "; ".join(f"{d['field']}: {d['message']}" for d in details)
    return {
        "row": row_index,
        "error": summary,
        "details": details,
        "raw": raw,
    }


def _validate_records(
    records: list[dict[str, Any]],
    default_origin: str,
) -> tuple[list[CanonicalDefect], list[dict[str, Any]]]:
    valid: list[CanonicalDefect] = []
    errors: list[dict[str, Any]] = []

    for idx, raw_row in enumerate(records, start=1):
        if not isinstance(raw_row, dict):
            errors.append(
                {
                    "row": idx,
                    "error": f"Expected object/dict row, got {type(raw_row).__name__}.",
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
            valid.append(CanonicalDefect.model_validate(row))
        except ValidationError as exc:
            errors.append(_format_validation_error(idx, exc, raw_row))

    return valid, errors


def ingest_defects_csv(
    path: str | Path,
    default_origin: str = DataOrigin.SYNTHETIC_SEEDED.value,
) -> tuple[list[CanonicalDefect], list[dict[str, Any]]]:
    """Read and validate defect records from a CSV file."""
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    return _validate_records(rows, default_origin=default_origin)


def ingest_defects_json(
    payload: str | dict[str, Any] | list[dict[str, Any]],
    default_origin: str = DataOrigin.SYNTHETIC_SEEDED.value,
) -> tuple[list[CanonicalDefect], list[dict[str, Any]]]:
    """Read and validate defect records from a JSON string, dict wrapper, or list of dicts."""
    data: Any
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            return [], [
                {
                    "row": 0,
                    "error": f"Invalid JSON payload: {exc.msg}",
                    "details": [],
                    "raw": payload,
                }
            ]
    else:
        data = payload

    if isinstance(data, dict):
        if "defects" in data and isinstance(data["defects"], list):
            records = data["defects"]
        else:
            records = [data]
    elif isinstance(data, list):
        records = data
    else:
        return [], [
            {
                "row": 0,
                "error": f"Unsupported JSON payload type: {type(data).__name__}",
                "details": [],
                "raw": data,
            }
        ]

    return _validate_records(records, default_origin=default_origin)


def save_defects(conn: sqlite3.Connection, defects: list[CanonicalDefect]) -> int:
    """Persist validated `CanonicalDefect` records into the `defects` table."""
    if not defects:
        return 0

    rows = [
        (
            d.id,
            d.source_dept.value,
            d.line_direction.value,
            d.km_post,
            d.asset_id,
            d.severity,
            d.asset_criticality.value,
            d.work_type.value,
            d.gmt_rate_per_week,
            d.age_days,
            d.tsr_kmph,
            d.description,
            d.data_origin.value,
            d.created_at,
        )
        for d in defects
    ]
    conn.executemany(
        """
        INSERT OR REPLACE INTO defects (
            id, source_dept, line_direction, km_post, asset_id, severity,
            asset_criticality, work_type, gmt_rate_per_week, age_days,
            tsr_kmph, description, data_origin, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return len(rows)
