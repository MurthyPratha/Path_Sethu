# Provenance and Limitations — Path-Setu

**SIH 2026 Problem Statement `26027` | Team ViaNova | Corridor `KVZ-NLR` (SCR / GTL)**

This document is the truth ledger for **Path-Setu**. Every dataset, module, and metric is tagged with one of the four canonical `DataOrigin` values defined in `backend/config/corridor_rules.py` (worst-case precedence ensures lower-certainty inputs can never be upgraded):

1. `VERIFIED_REAL` — Real public reference extracts or directly measured local test/harness outputs.
2. `SYNTHETIC_SEEDED` — Deterministically generated (`seed=42`) synthetic data and models trained exclusively on synthetic data.
3. `HEURISTIC_FALLBACK` — Rule-based fallbacks, attenuation constants, or synchronous local execution defaults.
4. `UNVERIFIED_TARGET` — Planned production integrations or target outcomes not yet validated on live Indian Railways feeds.

---

## Truth Ledger (Modules, Datasets & Metrics)

| Component / Dataset / Metric | Status (`DataOrigin`) | Details & Evidence |
| --- | --- | --- |
| `data/sample_fixtures/sample_timetable.csv` (12 stops) | `VERIFIED_REAL` | Public timetable fixture rows (`12621`/`12622` Tamil Nadu Express, `12711` Pinakini Express, `17209` Seshadri Express along `KVZ`–`NLR`). |
| Local `pytest` & `tests/benchmarks/benchmark_harness.py` wall-clock timings | `VERIFIED_REAL` | Directly measured on local hardware via `time.perf_counter()`: `latency_p50_ms=17.8162`, `latency_p95_ms=19.6372`, `total_harness_ms=649.9421` (10 iterations, `OR_TOOLS_CPSAT`, saved in `artifacts/eval_report.json`). |
| Safety invariant gates (`eval_report.json`) | `VERIFIED_REAL` | `schema_enum_leakage=0` (2,026 checks across enum, CSV, DB), `stage_a_bounds_ok=true` (2,012 cases in `[12, 100]`), `cross_line_merges=0` (40 blocks), `headway_boundary_checks_passed=true` (`8/8`, strict `< 15` min), `cascade_monotonic_ok=true`. |
| `data/sample_fixtures/sample_defects.csv` (10 rows) | `SYNTHETIC_SEEDED` | Synthetic TMS/SMMS/TDMS sample defects for local demos and E2E verification. |
| `data/processed/historical_defects_with_outcomes.csv` (2,000 rows) | `SYNTHETIC_SEEDED` | Generated deterministically by `backend/ml/generate_synthetic.py --rows 2000 --seed 42`. Never overwrites or mixes with `VERIFIED_REAL` datasets. |
| Stage B XGBoost model (`artifacts/xgb_stage_b.json`) & metrics (`artifacts/xgb_metrics.json`) | `SYNTHETIC_SEEDED` | `xgb-stage-b-v1.0` trained exclusively on the 2,000-row synthetic CSV (`recall=0.6789`, `precision=0.6379`, `f1=0.6578`, `roc_auc=0.7816`, `pr_auc=0.7214`, `brier_score=0.1812` on holdout test split). Verifies pipeline plumbing, imbalance weighting, and calibration—**not** live Indian Railways failure accuracy. |
| Stage A deterministic criticality scoring (`backend/ml/scorer.py`) | `SYNTHETIC_SEEDED` / Rule-based | Deterministic weights from `backend/config/corridor_rules.py` bounded strictly to `[0, 100]`. Preserves input `data_origin`. |
| `backend/solver/greedy_fallback.py` | `HEURISTIC_FALLBACK` | Deterministic strict-headway (`< 15` min) fallback triggered if OR-Tools CP-SAT is infeasible, times out, or encounters an error. |
| `backend/solver/delay_cascade.py` | `HEURISTIC_FALLBACK` | Chain-aware linear decay over follower gaps (`MAX_CASCADE_GAP_MIN=90.0`, `BASE_MITIGATION_FRACTION=0.25`, `PRIORITY_MITIGATION_GAIN=0.35`). Sample run (`init=45 min`) outputs `105.679` min without vs `30.4542` min with co-pilot attenuation—these are **heuristic simulation values**, not measured operational savings. |
| `backend/workers/tasks.py` (`LOCAL_SYNC_FALLBACK` & 26-week strategic roll) | `HEURISTIC_FALLBACK` | Executes synchronously in-process when Celery/Redis is absent or unreachable. Multi-week backlog carryover uses deterministic inflow assumptions (`0.15` inflow ratio). |
| Live CRIS TMS / SMMS / TDMS / COA / RTIS API integrations | `UNVERIFIED_TARGET` | Adapter schemas (`backend/adapters/`) accept CSV/JSON matching canonical fields, but live authenticated CRIS/RTIS production connectors are not yet integrated. |
| Production 26-week divisional ROI & punctuality gains | `UNVERIFIED_TARGET` | Requires live divisional shadow-mode pilot logs and post-block outcome feedback before claiming real-world savings. |
| Air-gapped target-machine offline wheelhouse deployment | `UNVERIFIED_TARGET` | `backend/Dockerfile` and `docker-compose.yml` document offline `--find-links=/app/wheelhouse` installation, and Compose config is validated only when Docker CLI is installed on the target host. |

---

## External Railway Context Benchmarks (Not Path-Setu Savings)

Any external railway references—such as the Indian Railways **15-minute punctuality allowance** (which motivates the strict `< 15`-minute headway buffer), **PAC / C&AG maintenance-block delay audit context**, or **literature block-delay case studies**—are cited strictly as **domain context benchmarks** to frame problem severity and design constraints. They are **not** measured production savings, accuracy figures, or live operational results achieved by Path-Setu.

---

## Known Limitations & Operational Guardrails

1. **Synthetic ML Metrics:** Stage B XGBoost metrics (`artifacts/xgb_metrics.json`, `SYNTHETIC_SEEDED`) reflect synthetic data distributions only. Retrain on `VERIFIED_REAL` historical defect-outcome logs before operational decision use.
2. **Spatial vs. Window Clustering Honesty:** When valid `window_start_min`/`window_end_min` fields are absent, `backend/solver/cluster.py` explicitly emits `cluster_mode = "SPATIAL_DBSCAN_ONLY"` rather than claiming temporal window optimization.
3. **Human-in-the-Loop Co-Pilot Boundary:** All generated plans default to `PROPOSED` and require explicit operator review/approval (`POST /plans/{plan_id}/decision`) logged to `plan_audit_log`.
4. **Offline / Manual Fallback SOP:** Path-Setu is strictly advisory. If the API, solver, or UI is unavailable or returns unexpected output, divisional controllers must revert immediately to the **manual BDMS (Block & Defect Management System) workflow**.
5. **Single-Line/Corridor Scope:** Current configuration targets the double-line `KVZ-NLR` corridor (`UP` / `DN`, ~50 km, SCR / GTL division). Multi-junction yards, single-line token sections, and rolling-stock crew rostering are outside current MVP scope.
6. **Legacy Enum Enforcement:** Non-IR criticality strings (`MAINLINE`, `FREIGHT_CORRIDOR`, `BRANCH`) are hard-rejected by adapters, scorers, and SQLite `CHECK` constraints. Only `A`, `B`, `C`, `D_SPL`, `D`, and `E` are accepted.
