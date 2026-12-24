"""SQLite database connection and schema initialization helpers for Path-Setu.

Uses `PATHSETU_DB_PATH` env var when set, defaulting to `data/pathsetu.db`
inside the repository root. Tests may pass `:memory:` or a temporary file path.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "data" / "pathsetu.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def resolve_db_path(db_path: str | Path | None = None) -> str:
    """Resolve the database path from argument, env var, or default."""
    if db_path is not None:
        return str(db_path)
    return os.getenv("PATHSETU_DB_PATH", str(DEFAULT_DB_PATH))


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with Row factory and foreign key enforcement."""
    resolved = resolve_db_path(db_path)
    if resolved != ":memory:" and not resolved.startswith("file:"):
        Path(resolved).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if resolved != ":memory:" and not resolved.startswith("file:"):
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(
    conn: sqlite3.Connection | None = None,
    db_path: str | Path | None = None,
) -> sqlite3.Connection:
    """Initialize database tables idempotently from `db/schema.sql`.

    If `conn` is supplied, initializes it in place and returns it.
    Otherwise opens a new connection using `db_path` (or `PATHSETU_DB_PATH`),
    initializes the schema, and returns that connection.
    """
    target_conn = conn if conn is not None else get_connection(db_path)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    target_conn.executescript(schema_sql)
    target_conn.execute("PRAGMA foreign_keys = ON;")
    target_conn.commit()
    return target_conn
