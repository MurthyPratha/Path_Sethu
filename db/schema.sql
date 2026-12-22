-- Path-Setu Database Schema (SQLite dev DDL with Postgres/PostGIS equivalents noted)
-- SIH 2026 PS 26027 | Team ViaNova
--
-- Postgres/PostGIS migration notes:
--   - Enable PostGIS: `CREATE EXTENSION IF NOT EXISTS postgis;`
--   - Replace TEXT ISO-8601 timestamps with `TIMESTAMPTZ NOT NULL DEFAULT NOW()`
--   - Replace `task_ids_json TEXT` with `JSONB`
--   - Optionally add `geom geometry(LineString, 4326)` / `geometry(Point, 4326)` columns
--     for linear-referenced corridor segments and defects.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS defects (
    id TEXT PRIMARY KEY,                         -- Postgres: TEXT PRIMARY KEY or UUID
    source_dept TEXT NOT NULL
        CHECK (source_dept IN ('TMS', 'SMMS', 'TDMS')),
    line_direction TEXT NOT NULL
        CHECK (line_direction IN ('UP', 'DN')),
    km_post REAL NOT NULL
        CHECK (km_post >= 0),                    -- Postgres: DOUBLE PRECISION
    asset_id TEXT NOT NULL,
    severity TEXT NOT NULL
        CHECK (severity IN ('A', 'B', 'C')),
    asset_criticality TEXT NOT NULL
        CHECK (asset_criticality IN ('A', 'B', 'C', 'D_SPL', 'D', 'E')),
    work_type TEXT NOT NULL
        CHECK (work_type IN ('DEFECT_REPAIR', 'RENEWAL', 'MAJOR_OVERHAUL', 'PREVENTIVE_CYCLE')),
    gmt_rate_per_week REAL NOT NULL
        CHECK (gmt_rate_per_week >= 0),          -- Postgres: DOUBLE PRECISION
    age_days INTEGER NOT NULL
        CHECK (age_days >= 0),
    tsr_kmph REAL
        CHECK (tsr_kmph IS NULL OR tsr_kmph >= 0), -- Postgres: DOUBLE PRECISION
    description TEXT NOT NULL DEFAULT '',
    data_origin TEXT NOT NULL
        CHECK (data_origin IN ('VERIFIED_REAL', 'SYNTHETIC_SEEDED', 'HEURISTIC_FALLBACK', 'UNVERIFIED_TARGET')),
    created_at TEXT NOT NULL                     -- Postgres: TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_defects_dir_km
    ON defects (line_direction, km_post);
CREATE INDEX IF NOT EXISTS idx_defects_dept
    ON defects (source_dept);

CREATE TABLE IF NOT EXISTS train_schedule (
    id TEXT PRIMARY KEY,                         -- Postgres: TEXT PRIMARY KEY or UUID
    train_no TEXT NOT NULL,
    train_name TEXT NOT NULL,
    line_direction TEXT NOT NULL
        CHECK (line_direction IN ('UP', 'DN')),
    station_code TEXT NOT NULL,
    arr_min INTEGER NOT NULL
        CHECK (arr_min >= 0 AND arr_min <= 1440),
    dep_min INTEGER NOT NULL
        CHECK (dep_min >= arr_min AND dep_min <= 1440),
    train_class TEXT NOT NULL DEFAULT 'EXPRESS',
    data_origin TEXT NOT NULL
        CHECK (data_origin IN ('VERIFIED_REAL', 'SYNTHETIC_SEEDED', 'HEURISTIC_FALLBACK', 'UNVERIFIED_TARGET'))
);

CREATE INDEX IF NOT EXISTS idx_train_schedule_dir_time
    ON train_schedule (line_direction, arr_min, dep_min);
CREATE INDEX IF NOT EXISTS idx_train_schedule_train_no
    ON train_schedule (train_no);

CREATE TABLE IF NOT EXISTS shadow_blocks (
    id TEXT PRIMARY KEY,                         -- Postgres: TEXT PRIMARY KEY or UUID
    line_direction TEXT NOT NULL
        CHECK (line_direction IN ('UP', 'DN')),
    km_start REAL NOT NULL
        CHECK (km_start >= 0),                   -- Postgres: DOUBLE PRECISION
    km_end REAL NOT NULL
        CHECK (km_end >= km_start),              -- Postgres: DOUBLE PRECISION
    task_ids_json TEXT NOT NULL,                 -- Postgres: JSONB NOT NULL
    cluster_mode TEXT NOT NULL,
    data_origin TEXT NOT NULL
        CHECK (data_origin IN ('VERIFIED_REAL', 'SYNTHETIC_SEEDED', 'HEURISTIC_FALLBACK', 'UNVERIFIED_TARGET')),
    created_at TEXT NOT NULL                     -- Postgres: TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,                         -- Postgres: TEXT PRIMARY KEY or UUID
    shadow_block_id TEXT NOT NULL,
    start_min INTEGER NOT NULL
        CHECK (start_min >= 0 AND start_min <= 1440),
    end_min INTEGER NOT NULL
        CHECK (end_min >= start_min AND end_min <= 1440),
    solver_used TEXT NOT NULL,
    solve_ms REAL NOT NULL
        CHECK (solve_ms >= 0),                   -- Postgres: DOUBLE PRECISION
    conflict_count INTEGER NOT NULL DEFAULT 0
        CHECK (conflict_count >= 0),
    status TEXT NOT NULL DEFAULT 'PROPOSED',
    data_origin TEXT NOT NULL
        CHECK (data_origin IN ('VERIFIED_REAL', 'SYNTHETIC_SEEDED', 'HEURISTIC_FALLBACK', 'UNVERIFIED_TARGET')),
    created_at TEXT NOT NULL,                    -- Postgres: TIMESTAMPTZ NOT NULL DEFAULT NOW()
    FOREIGN KEY (shadow_block_id) REFERENCES shadow_blocks (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_plans_shadow_block_id
    ON plans (shadow_block_id);

CREATE TABLE IF NOT EXISTS plan_audit_log (
    id TEXT PRIMARY KEY,                         -- Postgres: TEXT PRIMARY KEY or UUID
    plan_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason_code TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL,                    -- Postgres: TIMESTAMPTZ NOT NULL DEFAULT NOW()
    FOREIGN KEY (plan_id) REFERENCES plans (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_plan_audit_log_plan_id
    ON plan_audit_log (plan_id);
