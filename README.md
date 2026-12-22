# Path-Setu

**Smart India Hackathon 2026 — Problem Statement `26027` | Team ViaNova**

Decision-support and corridor maintenance block-scheduling platform designed to ingest multi-source defect records (TMS, SMMS, TDMS) and timetable schedules, score defect criticality, cluster UP/DN maintenance blocks, and optimize schedules under safety and headway constraints.

> **Status:** Initial repository scaffold. Core ML, solver, API, and frontend implementations are pending.

## Repository Structure

```text
path-setu/
├── config/       # Corridor rules and shared configuration
├── adapters/     # TMS/SMMS/TDMS defect and timetable ingestion adapters
├── db/           # SQLite dev / Postgres+PostGIS-ready schema and session setup
├── data/         # Raw, processed, and sample fixture directories
├── ml/           # Seeded synthetic generator, XGBoost training, Stage A/B scorer
├── solver/       # DBSCAN clustering, OR-Tools CP-SAT scheduler, greedy fallback, delay cascade
├── api/          # FastAPI backend service
├── workers/      # Weekly tactical and 26-week strategic rolling tasks
├── frontend/     # Vite + React UI scaffold
├── tests/        # Unit, integration, and benchmark harness stubs
├── artifacts/    # Model metrics and eval_report.json outputs
└── docs/         # Data provenance and system limitations
```

## Quick Setup (Scaffold)

1. Copy `.env.example` to `.env` and configure local values as needed.
2. Create a Python virtual environment and install dependencies from `requirements.txt`.
3. Install frontend dependencies inside `frontend/` with `npm install` when ready to implement the UI.

## Data Provenance & Limitations

See [docs/PROVENANCE_AND_LIMITS.md](docs/PROVENANCE_AND_LIMITS.md).
