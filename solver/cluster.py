"""DBSCAN Shadow Block clustering strictly partitioned per UP/DN track direction.

Honesty rule:
- Sets `cluster_mode = "SPATIAL_DBSCAN_ONLY"` when `window_tolerance_min` is None
  or valid maintenance window timestamps are absent.
- Sets `cluster_mode = "SPATIAL_AND_WINDOW_DBSCAN"` only when valid window
  start/end minutes are present and overlap tolerance is enforced.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

import numpy as np
from sklearn.cluster import DBSCAN

from config.corridor_rules import DataOrigin, LineDirection, merge_data_origins


def _resolve_line_direction(raw: Any) -> str:
    if isinstance(raw, LineDirection):
        return raw.value
    normalized = str(raw or "").strip().upper()
    return LineDirection(normalized).value


def _resolve_task_id(defect: dict[str, Any], fallback_idx: int) -> str:
    task_id = defect.get("id") or defect.get("task_id")
    if task_id is None or not str(task_id).strip():
        return f"TASK-{fallback_idx:04d}"
    return str(task_id).strip()


def _extract_window(defect: dict[str, Any]) -> tuple[int, int] | None:
    start = defect.get("window_start_min")
    end = defect.get("window_end_min")
    if start is None or end is None:
        return None
    if isinstance(start, str) and not start.strip():
        return None
    if isinstance(end, str) and not end.strip():
        return None
    s_val = int(start)
    e_val = int(end)
    if e_val < s_val:
        raise ValueError(
            f"Invalid window: window_end_min ({e_val}) < window_start_min ({s_val})."
        )
    return s_val, e_val


def _merge_data_origin(members: list[dict[str, Any]]) -> str:
    return merge_data_origins(m.get("data_origin") for m in members)


def cluster_defects(
    defects: list[dict[str, Any]],
    eps_km: float = 2.0,
    min_samples: int = 2,
    window_tolerance_min: int | None = None,
) -> list[dict[str, Any]]:
    """Cluster defects into same-line Shadow Blocks using DBSCAN.

    Tasks are strictly partitioned by `line_direction` (`UP` vs `DN`) before
    clustering so cross-line merges are mathematically impossible. Noise points
    from DBSCAN are emitted as singleton Shadow Blocks so no defect is dropped
    and block-count sweeps across `eps_km` remain monotonic.
    """
    if eps_km <= 0:
        raise ValueError(f"eps_km must be positive, got {eps_km}.")
    if min_samples < 1:
        raise ValueError(f"min_samples must be >= 1, got {min_samples}.")
    if window_tolerance_min is not None and window_tolerance_min < 0:
        raise ValueError(
            f"window_tolerance_min must be non-negative, got {window_tolerance_min}."
        )
    if not defects:
        return []

    partitions: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for idx, defect in enumerate(defects, start=1):
        direction = _resolve_line_direction(defect.get("line_direction"))
        partitions[direction].append((idx, defect))

    shadow_blocks: list[dict[str, Any]] = []
    for direction in sorted(partitions.keys()):
        items = partitions[direction]
        km_list: list[float] = []
        for _, defect in items:
            km_val = float(defect["km_post"])
            if not math.isfinite(km_val) or km_val < 0.0:
                raise ValueError(f"km_post must be finite and non-negative, got {km_val}.")
            km_list.append(km_val)
        km_values = np.asarray(km_list, dtype=float)

        windows = [_extract_window(item[1]) for item in items]
        all_windows_present = all(w is not None for w in windows)
        use_windows = window_tolerance_min is not None and all_windows_present
        cluster_mode = (
            "SPATIAL_AND_WINDOW_DBSCAN" if use_windows else "SPATIAL_DBSCAN_ONLY"
        )

        if len(items) == 1:
            labels = np.array([-1], dtype=int)
        elif use_windows:
            starts = np.asarray([w[0] for w in windows], dtype=float)  # type: ignore[index]
            ends = np.asarray([w[1] for w in windows], dtype=float)    # type: ignore[index]
            gap_matrix = np.maximum(starts[:, None], starts[None, :]) - np.minimum(
                ends[:, None], ends[None, :]
            )
            dist_matrix = np.abs(km_values[:, None] - km_values[None, :])
            unreachable = eps_km + 1_000_000.0
            dist_matrix = np.where(gap_matrix <= window_tolerance_min, dist_matrix, unreachable)  # type: ignore[operator]
            np.fill_diagonal(dist_matrix, 0.0)
            labels = DBSCAN(
                eps=eps_km,
                min_samples=min_samples,
                metric="precomputed",
            ).fit_predict(dist_matrix)
        else:
            labels = DBSCAN(
                eps=eps_km,
                min_samples=min_samples,
                metric="euclidean",
            ).fit_predict(km_values.reshape(-1, 1))

        grouped: list[list[tuple[int, dict[str, Any], tuple[int, int] | None]]] = []
        cluster_buckets: dict[int, list[tuple[int, dict[str, Any], tuple[int, int] | None]]] = defaultdict(list)

        for (orig_idx, defect), label, win in zip(items, labels, windows):
            if int(label) == -1:
                grouped.append([(orig_idx, defect, win)])
            else:
                cluster_buckets[int(label)].append((orig_idx, defect, win))

        for bucket in cluster_buckets.values():
            grouped.append(bucket)

        # Deterministic ordering by km_start, km_end, task_ids
        dir_blocks: list[dict[str, Any]] = []
        for group in grouped:
            member_dicts = [entry[1] for entry in group]
            member_kms = [float(entry[1]["km_post"]) for entry in group]
            task_ids = sorted(_resolve_task_id(entry[1], entry[0]) for entry in group)

            block: dict[str, Any] = {
                "line_direction": direction,
                "km_start": round(min(member_kms), 3),
                "km_end": round(max(member_kms), 3),
                "task_ids": task_ids,
                "task_count": len(task_ids),
                "is_singleton": len(task_ids) == 1,
                "cluster_mode": cluster_mode,
                "eps_km": float(eps_km),
                "window_tolerance_min": window_tolerance_min if use_windows else None,
                "data_origin": _merge_data_origin(member_dicts),
            }
            if use_windows:
                member_wins = [entry[2] for entry in group if entry[2] is not None]
                block["window_start_min"] = min(w[0] for w in member_wins)
                block["window_end_min"] = max(w[1] for w in member_wins)
            else:
                block["window_start_min"] = None
                block["window_end_min"] = None

            dir_blocks.append(block)

        dir_blocks.sort(key=lambda b: (b["km_start"], b["km_end"], b["task_ids"]))
        for seq, block in enumerate(dir_blocks, start=1):
            block["id"] = f"SB-{direction}-{seq:03d}"
            shadow_blocks.append(block)

    return shadow_blocks
