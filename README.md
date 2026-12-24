# Path-Setu

**Smart India Hackathon 2026 — Problem Statement `26027` | Team ViaNova**

Decision-support and corridor maintenance co-pilot for Indian Railways (**`KVZ-NLR`** corridor, ~50 km, SCR / GTL division, **`UP` / `DN`** double-line isolation, strict **`< 15`-minute** headway safety buffer). Ingests multi-source defect records (TMS, SMMS, TDMS) and train timetables, scores defect criticality (Stage A deterministic + optional Stage B XGBoost), clusters same-line Shadow Blocks (DBSCAN), optimizes maintenance windows (OR-Tools CP-SAT with strict-headway greedy fallback), simulates chain-aware delay cascades, and logs human-in-the-loop review decisions.

> **Data Provenance Notice:** Every dataset, model, and metric in this repo is explicitly tagged with `VERIFIED_REAL`, `SYNTHETIC_SEEDED`, `HEURISTIC_FALLBACK`, or `UNVERIFIED_TARGET`. See [docs/PROVENANCE_AND_LIMITS.md](docs/PROVENANCE_AND_LIMITS.md) for the full truth ledger.

---

## One-Command Quickstart (`run_pathsetu.py`)

From inside `path-setu/`:

```powershell
# Launch full stack (SQLite init + auto-seed if empty + FastAPI + React UI)
python run_pathsetu.py

# Verify all gates (pytest + benchmarks/benchmark_harness.py + frontend build check)
python run_pathsetu.py --verify-only

# Run API + DB only (no frontend process)
python run_pathsetu.py --no-ui

# Check Celery/Redis broker health (reports LOCAL_SYNC_FALLBACK if unverified)
python run_pathsetu.py --worker-mode

# Delegate to Docker Compose (requires reachable Docker daemon)
python run_pathsetu.py --docker
```

**Default local endpoints:**
- **Frontend UI:** `http://127.0.0.1:5173` (proxies `/api/*` → `http://127.0.0.1:8000` in both `dev` and `preview` modes)
- **FastAPI Backend:** `http://127.0.0.1:8000`
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`

Optional flags on `run_pathsetu.py`: `--api-port 8000`, `--ui-port 5173`, `--with-bench`, `--no-seed-if-missing`.

---

## Corridor Scope & Safety Invariants

| Parameter | Value | Source of Truth |
| --- | --- | --- |
| Default Corridor | `KVZ-NLR` (`KVZ`, `TTU`, `BTTR`, `SKM`, `NLR`, ~50 km) | `backend/config/corridor_rules.py` |
| Zone / Division | `SCR` / `GTL` | `backend/config/corridor_rules.py` |
| Track Directions | `UP`, `DN` (strictly partitioned; `0` cross-line merges) | `backend/config/corridor_rules.py`, `backend/solver/cluster.py` |
| Asset Criticality Enum | `A`, `B`, `C`, `D_SPL`, `D`, `E` (rejects legacy `MAINLINE`/`FREIGHT_CORRIDOR`/`BRANCH`) | `backend/config/corridor_rules.py`, `backend/db/schema.sql` |
| Headway Safety Rule | Strict `< 15` min conflict (`gap == 15` permitted) | `backend/config/corridor_rules.py`, `backend/solver/greedy_fallback.py` |
| Worker Execution Mode | `LOCAL_SYNC_FALLBACK` unless Redis + Celery verified | `backend/workers/tasks.py`, `run_pathsetu.py` |

---

## API Endpoint Summary

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/` | Service metadata pointing to `/docs` and `/health` |
| `GET` | `/health` | DB counts, corridor config, Stage B model presence, Celery status, provenance |
| `POST` | `/fixtures/load-sample` | Load bundled `KVZ-NLR` sample CSV fixtures (`sample_defects.csv` `SYNTHETIC_SEEDED`, `sample_timetable.csv` `VERIFIED_REAL`) |
| `POST` | `/ingest/defects` | Ingest JSON/CSV TMS, SMMS, or TDMS defects with strict enum validation |
| `POST` | `/ingest/timetable` | Ingest JSON/CSV train timetable stops |
| `POST` | `/score` | Run Stage A deterministic `[0, 100]` scoring + optional Stage B (`SYNTHETIC_SEEDED`) XGBoost |
| `POST` | `/cluster` | Run UP/DN-partitioned DBSCAN Shadow Block clustering |
| `POST` | `/optimize` | Optimize block slots via OR-Tools CP-SAT (+ verified `GREEDY_FALLBACK`) |
| `GET` | `/plans/pending-review` | Fetch proposed maintenance blocks pending operator review |
| `POST` | `/plans/{plan_id}/decision` | Submit human-in-the-loop decision (`APPROVE` / `REJECT` / `MODIFY`) to `plan_audit_log` |
| `GET` | `/audit-log` | Retrieve immutable operator review audit history |
| `POST` | `/simulate/inject-delay` | Run chain-aware delay cascade simulation (`HEURISTIC_FALLBACK`) |
| `POST` | `/strategic/horizon` | Execute 26-week rolling backlog projection (`HEURISTIC_FALLBACK`, `LOCAL_SYNC_FALLBACK`) |
| `GET` | `/corridor-state` | Full dashboard snapshot for React polling UI |

---

## Reproducing Benchmarks & ML Artifacts

```powershell
# 1. Generate deterministic benchmark report -> artifacts/eval_report.json
python tests/benchmarks/benchmark_harness.py

# 2. Run full verification test suite (reads pytest.ini)
pytest -v

# 3. Regenerate synthetic dataset & retrain Stage B XGBoost (`SYNTHETIC_SEEDED`)
#    -> data/processed/historical_defects_with_outcomes.csv
#    -> artifacts/xgb_stage_b.json, artifacts/xgb_metrics.json, artifacts/MODEL_CARD_STAGE_B.md
cd backend
python -m ml.generate_synthetic --rows 2000 --seed 42
python -m ml.train_xgboost --seed 42
cd ..

# 4. Build production React bundle -> frontend/dist/
cd frontend
npm run build
```

**Measured snapshot (`artifacts/eval_report.json` — `VERIFIED_REAL` local harness run):**
- `all_gates_passed`: `true` (`schema_enum_leakage=0`, `stage_a_bounds_ok=true`, `cross_line_merges=0`, `headway_boundary_checks_passed=true` `8/8`, `cascade_monotonic_ok=true`)
- Pipeline latency (10 iterations, `OR_TOOLS_CPSAT`): `latency_p50_ms=17.8162`, `latency_p95_ms=19.6372`, `total_harness_ms=649.9421`

**Stage B ML snapshot (`artifacts/xgb_metrics.json` — `SYNTHETIC_SEEDED`, holdout test split only, NOT live IR accuracy):**
- `xgb-stage-b-v1.0` (`seed=42`, `2,000` synthetic rows): `recall=0.6789`, `precision=0.6379`, `f1=0.6578`, `roc_auc=0.7816`, `pr_auc=0.7214`, `brier_score=0.1812`

---

## Docker & Air-Gapped Packaging

See [docker-compose.yml](docker-compose.yml), [backend/Dockerfile](backend/Dockerfile), [frontend/Dockerfile](frontend/Dockerfile), and [.env.example](.env.example):

```powershell
# Default stack (SQLite + FastAPI + React/Nginx)
docker compose up --build

# Optional PostgreSQL + PostGIS parity profile
docker compose --profile prod-db up --build

# Optional Redis + Celery worker profile
docker compose --profile celery up --build
```

For air-gapped target hosts, pre-populate `./wheelhouse` and uncomment `--no-index --find-links=/app/wheelhouse` inside [backend/Dockerfile](backend/Dockerfile). Note: live target-machine wheelhouse deployment is tagged `UNVERIFIED_TARGET` until run on the offline host.

---

## Rollback & Co-Pilot Standard Operating Procedure (SOP)

Path-Setu is strictly an **advisory co-pilot**—it never dispatches track blocks autonomously.
1. Every generated plan defaults to `PROPOSED` and requires explicit approval via `POST /plans/{plan_id}/decision` (recorded in `plan_audit_log`).
2. **Offline / Incident Rollback:** If the API, solver, or dashboard is unreachable, stale, or raises validation errors, controllers immediately revert to the **manual BDMS (Block & Defect Management System) workflow**. No automated overrides occur while offline.
3. To reset local demo state cleanly, stop `run_pathsetu.py`, delete `data/pathsetu.db`, and re-run `python run_pathsetu.py` to re-initialize schema and sample fixtures.

---

## Repository Structure

```text
path-setu/
├── README.md                  # Project overview, quickstart & folder guide
├── run_pathsetu.py            # Single-command launcher & verifier (API + UI + checks)
├── docker-compose.yml         # API, Nginx frontend, optional PostGIS & Redis/Celery profiles
├── pytest.ini                 # Pytest config (adds backend/ to pythonpath)
├── .env.example               # Documented environment variables
│
├── backend/                   # All Python server, ML, solver & database code
│   ├── Dockerfile             # Backend container image (air-gapped wheelhouse notes)
│   ├── requirements.txt       # Python dependencies
│   ├── config/                # Single-source-of-truth enums, weights, headway & corridor rules
│   ├── api/                   # FastAPI HTTP endpoints & Pydantic schemas
│   ├── adapters/              # TMS/SMMS/TDMS defect and timetable CSV/JSON ingestion
│   ├── db/                    # SQLite dev schema (Postgres/PostGIS notes) & session helpers
│   ├── ml/                    # Synthetic generator, XGBoost trainer, Stage A/B scorer
│   ├── solver/                # UP/DN DBSCAN clustering, CP-SAT scheduler, greedy fallback, delay cascade
│   └── workers/               # Celery-optional tactical/strategic rolling tasks (LOCAL_SYNC_FALLBACK)
│
├── frontend/                  # Vite + React dashboard (+ Dockerfile & nginx.conf)
│   └── src/
│       ├── api/               # Backend API client
│       └── components/        # Map, Gantt timeline, explainability, review modal & audit table
│
├── data/                      # Local SQLite DB, raw, processed CSV & KVZ-NLR sample fixtures
├── artifacts/                 # Trained model, metrics, model card & benchmark eval_report.json
├── tests/                     # Automated test suite & benchmark harness
│   ├── unit/                  # Unit & regression tests
│   ├── integration/           # End-to-end API, Phase 1-2 integration & adversarial tests
│   └── benchmarks/            # benchmark_harness.py (latency & safety gates)
└── docs/                      # PROVENANCE_AND_LIMITS.md truth ledger
```
