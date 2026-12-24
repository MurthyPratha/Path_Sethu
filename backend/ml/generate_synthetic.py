"""Seeded synthetic dataset generator for Stage B ML training (`SYNTHETIC_SEEDED`).

Safety guardrail: never overwrites or mixes with `VERIFIED_REAL` datasets.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Any

import numpy as np

from config.corridor_rules import (
    AssetCriticality,
    DataOrigin,
    Department,
    LineDirection,
    WorkType,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUTPUT_PATH = REPO_ROOT / "data" / "processed" / "historical_defects_with_outcomes.csv"

CSV_FIELDNAMES = (
    "id",
    "source_dept",
    "line_direction",
    "km_post",
    "asset_id",
    "severity",
    "asset_criticality",
    "work_type",
    "gmt_rate_per_week",
    "age_days",
    "tsr_kmph",
    "outcome_failure",
    "data_origin",
)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def _guard_verified_real_output(output_path: Path) -> None:
    if "verified_real" in output_path.name.lower():
        raise ValueError(
            f"Refusing to write SYNTHETIC_SEEDED data to '{output_path}' "
            "because the filename suggests VERIFIED_REAL data."
        )
    if output_path.exists():
        with output_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                if row.get("data_origin", "").strip().upper() == DataOrigin.VERIFIED_REAL.value:
                    raise ValueError(
                        f"Refusing to overwrite '{output_path}' because it contains "
                        "VERIFIED_REAL records."
                    )


def generate_synthetic_rows(rows: int = 2000, seed: int = 42) -> list[dict[str, Any]]:
    """Generate deterministic synthetic defect records with imbalanced failure outcomes."""
    if rows < 1:
        raise ValueError(f"rows must be >= 1, got {rows}.")

    rng = np.random.default_rng(seed)

    depts = np.array([d.value for d in Department])
    dept_probs = [0.50, 0.25, 0.25]

    directions = np.array([d.value for d in LineDirection])
    dir_probs = [0.52, 0.48]

    severities = np.array(["A", "B", "C"])
    sev_probs = [0.22, 0.43, 0.35]

    criticalities = np.array([c.value for c in AssetCriticality])
    crit_probs = [0.16, 0.22, 0.20, 0.14, 0.16, 0.12]

    work_types = np.array([w.value for w in WorkType])
    wt_probs = [0.42, 0.20, 0.13, 0.25]

    # KVZ-NLR corridor km posts (~175.0 to 225.0 km) with mild hotspot clustering
    hotspot_centers = np.array([178.0, 188.5, 198.0, 209.0, 219.5])
    chosen_centers = rng.choice(hotspot_centers, size=rows)
    km_posts = np.clip(chosen_centers + rng.normal(loc=0.0, scale=2.2, size=rows), 175.0, 225.0)

    sampled_depts = rng.choice(depts, size=rows, p=dept_probs)
    sampled_dirs = rng.choice(directions, size=rows, p=dir_probs)
    sampled_sevs = rng.choice(severities, size=rows, p=sev_probs)
    sampled_crits = rng.choice(criticalities, size=rows, p=crit_probs)
    sampled_wts = rng.choice(work_types, size=rows, p=wt_probs)

    gmt_rates = np.round(np.clip(rng.gamma(shape=2.4, scale=2.8, size=rows), 0.2, 24.0), 2)
    age_days = rng.integers(low=0, high=55, size=rows)

    # TSR active more often on higher severities
    tsr_prob = np.where(sampled_sevs == "A", 0.55, np.where(sampled_sevs == "B", 0.28, 0.08))
    has_tsr = rng.random(size=rows) < tsr_prob
    tsr_choices = np.array([20, 30, 45, 60, 75])
    sampled_tsr = rng.choice(tsr_choices, size=rows)

    # Logistic data-generating process for binary failure outcome
    # (intercept=-3.15 yields ~36.55% positives at rows=2000, seed=42).
    sev_effect = np.where(sampled_sevs == "A", 1.55, np.where(sampled_sevs == "B", 0.45, -0.85))
    crit_map = {"A": 1.15, "B": 0.75, "C": 0.35, "D_SPL": 0.05, "D": -0.35, "E": -0.75}
    crit_effect = np.array([crit_map[c] for c in sampled_crits])
    wt_map = {
        "DEFECT_REPAIR": 0.50,
        "MAJOR_OVERHAUL": 0.25,
        "RENEWAL": 0.10,
        "PREVENTIVE_CYCLE": -0.65,
    }
    wt_effect = np.array([wt_map[w] for w in sampled_wts])

    logit = (
        -3.15
        + sev_effect
        + crit_effect
        + wt_effect
        + 0.10 * np.minimum(gmt_rates, 20.0)
        + 0.032 * np.minimum(age_days, 35)
        + 0.85 * has_tsr.astype(float)
        + rng.normal(loc=0.0, scale=0.45, size=rows)
    )
    failure_probs = _sigmoid(logit)
    outcomes = (rng.random(size=rows) < failure_probs).astype(int)

    dept_prefix = {"TMS": "TRK", "SMMS": "SIG", "TDMS": "OHE"}
    records: list[dict[str, Any]] = []
    for idx in range(rows):
        dept = str(sampled_depts[idx])
        direction = str(sampled_dirs[idx])
        km_val = round(float(km_posts[idx]), 2)
        tsr_val = "" if not bool(has_tsr[idx]) else int(sampled_tsr[idx])
        records.append(
            {
                "id": f"SYN-{idx + 1:04d}",
                "source_dept": dept,
                "line_direction": direction,
                "km_post": km_val,
                "asset_id": f"{dept_prefix[dept]}-{direction}-{int(km_val)}",
                "severity": str(sampled_sevs[idx]),
                "asset_criticality": str(sampled_crits[idx]),
                "work_type": str(sampled_wts[idx]),
                "gmt_rate_per_week": float(gmt_rates[idx]),
                "age_days": int(age_days[idx]),
                "tsr_kmph": tsr_val,
                "outcome_failure": int(outcomes[idx]),
                "data_origin": DataOrigin.SYNTHETIC_SEEDED.value,
            }
        )
    return records


def write_synthetic_csv(
    output_path: str | Path = DEFAULT_OUTPUT_PATH,
    rows: int = 2000,
    seed: int = 42,
) -> tuple[Path, int, int]:
    """Generate and save synthetic dataset CSV. Returns `(path, total_rows, positive_count)`."""
    out = Path(output_path)
    _guard_verified_real_output(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    records = generate_synthetic_rows(rows=rows, seed=seed)
    positives = sum(r["outcome_failure"] for r in records)

    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        writer.writerows(records)

    return out, len(records), positives


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate seeded synthetic Path-Setu defect outcomes.")
    parser.add_argument("--rows", type=int, default=2000, help="Number of synthetic rows (default: 2000)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    parser.add_argument(
        "--output",
        type=str,
        default=str(DEFAULT_OUTPUT_PATH),
        help="Output CSV path",
    )
    args = parser.parse_args()

    out_path, total, positives = write_synthetic_csv(
        output_path=args.output,
        rows=args.rows,
        seed=args.seed,
    )
    pos_rate = (positives / total) * 100.0 if total else 0.0
    print(
        f"Generated {total} SYNTHETIC_SEEDED rows (seed={args.seed}, "
        f"positives={positives} [{pos_rate:.2f}%]) -> {out_path}"
    )


if __name__ == "__main__":
    main()
