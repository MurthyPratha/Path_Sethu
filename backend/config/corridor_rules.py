"""Single-source-of-truth corridor configuration, enums, and scoring weights for Path-Setu.

SIH 2026 PS 26027 | Team ViaNova
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Iterable


class AssetCriticality(str, Enum):
    """Indian Railways track/corridor criticality group classification.

    Strictly restricted to IR groups A, B, C, D_SPL, D, and E.
    """

    A = "A"
    B = "B"
    C = "C"
    D_SPL = "D_SPL"
    D = "D"
    E = "E"


class Department(str, Enum):
    """Railway maintenance department / source system."""

    TMS = "TMS"    # Track Management System (Engineering)
    SMMS = "SMMS"  # Signalling Maintenance & Management System (S&T)
    TDMS = "TDMS"  # Traction Distribution Management System (TRD/OHE)


class LineDirection(str, Enum):
    """Track line direction along a double-line corridor."""

    UP = "UP"
    DN = "DN"


class WorkType(str, Enum):
    """Maintenance or engineering work classification."""

    DEFECT_REPAIR = "DEFECT_REPAIR"
    RENEWAL = "RENEWAL"
    MAJOR_OVERHAUL = "MAJOR_OVERHAUL"
    PREVENTIVE_CYCLE = "PREVENTIVE_CYCLE"


class DataOrigin(str, Enum):
    """Explicit data provenance tag preserved across ingestion, storage, and API outputs."""

    VERIFIED_REAL = "VERIFIED_REAL"
    SYNTHETIC_SEEDED = "SYNTHETIC_SEEDED"
    HEURISTIC_FALLBACK = "HEURISTIC_FALLBACK"
    UNVERIFIED_TARGET = "UNVERIFIED_TARGET"


# Worst-case provenance precedence (higher value = lower certainty / must not be upgraded).
PROVENANCE_PRECEDENCE: dict[str, int] = {
    DataOrigin.VERIFIED_REAL.value: 0,
    DataOrigin.SYNTHETIC_SEEDED.value: 1,
    DataOrigin.HEURISTIC_FALLBACK.value: 2,
    DataOrigin.UNVERIFIED_TARGET.value: 3,
}


def merge_data_origins(
    origins: Iterable[DataOrigin | str | None],
    default: DataOrigin = DataOrigin.SYNTHETIC_SEEDED,
) -> str:
    """Return the lowest-certainty `DataOrigin` across inputs so provenance is never upgraded."""
    resolved: list[str] = []
    for raw in origins:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            resolved.append(default.value)
        elif isinstance(raw, DataOrigin):
            resolved.append(raw.value)
        else:
            resolved.append(DataOrigin(str(raw).strip().upper()).value)
    if not resolved:
        return default.value
    return max(resolved, key=lambda item: PROVENANCE_PRECEDENCE[item])


# Legacy/non-IR strings forbidden in asset_criticality fields (enforced by adapters).
FORBIDDEN_LEGACY_CRITICALITY: frozenset[str] = frozenset(
    {"MAINLINE", "FREIGHT_CORRIDOR", "BRANCH"}
)

# Headway safety buffer (in minutes).
# STRICT `<` BOUNDARY RULE:
#   - Gap < HEADWAY_BUFFER_MIN (i.e., < 15 min)  => CONFLICT (rejected / unsafe)
#   - Gap >= HEADWAY_BUFFER_MIN (i.e., >= 15 min) => CLEAR (permitted)
HEADWAY_BUFFER_MIN: int = 15

# Default corridor metadata: Kavali–Nellore (~50 km), South Central Railway / Guntakal division.
CORRIDOR_DEFAULT: str = "KVZ-NLR"
CORRIDOR_ZONE: str = "SCR"
CORRIDOR_DIVISION: str = "GTL"
CORRIDOR_LENGTH_KM: float = 50.0
CORRIDOR_STATIONS: tuple[str, ...] = ("KVZ", "TTU", "BTTR", "SKM", "NLR")

# Unified Stage A deterministic criticality scoring weights.
# Total theoretical max = severity(35) + gmt(15) + age(15) + tsr(10) + ir_criticality(25) = 100.
STAGE_A_WEIGHTS: dict[str, Any] = {
    "severity": {
        "A": 35.0,
        "B": 22.0,
        "C": 10.0,
    },
    "gmt_cap": 20.0,
    "gmt_max_points": 15.0,
    "age_cap_days": 30,
    "age_max_points": 15.0,
    "tsr_flag_points": 10.0,
    "ir_criticality_points": {
        AssetCriticality.A.value: 25.0,
        AssetCriticality.B.value: 20.0,
        AssetCriticality.C.value: 15.0,
        AssetCriticality.D_SPL.value: 10.0,
        AssetCriticality.D.value: 6.0,
        AssetCriticality.E.value: 2.0,
    },
}
