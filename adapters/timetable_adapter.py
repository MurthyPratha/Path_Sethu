"""Timetable adapter: data.gov.in / GTFS / CSV -> canonical train_schedule records."""

from __future__ import annotations

import csv
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from config.corridor_rules import DataOrigin, LineDirection


class CanonicalTrainStop(BaseModel):
    """Canonical normalized train stop entry (minutes from midnight)."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    train_no: str = Field(min_length=1)
    train_name: str = Field(min_length=1)
    line_direction: LineDirection
    station_code: str = Field(min_length=1)
    arr_min: int = Field(ge=0, le=1440)
    dep_min: int = Field(ge=0, le=1440)
    train_class: str = Field(default="EXPRESS", min_length=1)
    data_origin: DataOrigin

    @field_validator("id", mode="before")
    @classmethod
    def _default_id_if_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return str(uuid.uuid4())
        return str(value)

    @field_validator("train_class", mode="before")
    @classmethod
    def _default_train_class(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "EXPRESS"
        return str(value).strip().upper()

    @field_validator("line_direction", "data_origin", mode="before")
    @classmethod
    def _uppercase_enum_strings(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("station_code", mode="before")
    @classmethod
    def _normalize_station_code(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @model_validator(mode="after")
    def _check_dep_not_before_arr(self) -> "CanonicalTrainStop":
        if self.dep_min < self.arr_min:
            raise ValueError(
                f"dep_min ({self.dep_min}) must be greater than or equal to arr_min ({self.arr_min})."
            )
        return self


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
    summary = "; ".join(f"{d['field'] or 'record'}: {d['message']}" for d in details)
    return {
        "row": row_index,
        "error": summary,
        "details": details,
        "raw": raw,
    }


def ingest_timetable_csv(
    path: str | Path,
    default_origin: str = DataOrigin.VERIFIED_REAL.value,
) -> tuple[list[CanonicalTrainStop], list[dict[str, Any]]]:
    """Read and validate train timetable stop records from a CSV file."""
    csv_path = Path(path)
    valid: list[CanonicalTrainStop] = []
    errors: list[dict[str, Any]] = []

    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, raw_row in enumerate(reader, start=1):
            row = dict(raw_row)
            origin_val = row.get("data_origin")
            if origin_val is None or (isinstance(origin_val, str) and not origin_val.strip()):
                row["data_origin"] = default_origin

            try:
                valid.append(CanonicalTrainStop.model_validate(row))
            except ValidationError as exc:
                errors.append(_format_validation_error(idx, exc, raw_row))

    return valid, errors


def save_timetable(conn: sqlite3.Connection, stops: list[CanonicalTrainStop]) -> int:
    """Persist validated `CanonicalTrainStop` records into the `train_schedule` table."""
    if not stops:
        return 0

    rows = [
        (
            s.id,
            s.train_no,
            s.train_name,
            s.line_direction.value,
            s.station_code,
            s.arr_min,
            s.dep_min,
            s.train_class,
            s.data_origin.value,
        )
        for s in stops
    ]
    conn.executemany(
        """
        INSERT OR REPLACE INTO train_schedule (
            id, train_no, train_name, line_direction, station_code,
            arr_min, dep_min, train_class, data_origin
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return len(rows)
