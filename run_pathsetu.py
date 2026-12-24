"""Single-file launcher and verifier for Path-Setu (Phase 5).

SIH 2026 PS 26027 | Team ViaNova

Launches the existing modular repository (`backend/`, `frontend/`, `data/`,
`artifacts/`, `tests/`) from one command without merging source modules into a
monolith.

Examples:
    python run_pathsetu.py                  # Full stack (API + UI)
    python run_pathsetu.py --no-ui          # API + DB only
    python run_pathsetu.py --with-bench     # Run benchmark harness on startup
    python run_pathsetu.py --verify-only    # pytest + benchmark + frontend build
    python run_pathsetu.py --worker-mode    # Probe Celery/Redis vs LOCAL_SYNC_FALLBACK
    python run_pathsetu.py --docker         # Delegate to docker compose up --build
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent
BACKEND_DIR = REPO_ROOT / "backend"
for _path in (BACKEND_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

REQUIRED_DIRS = (
    "backend/config",
    "backend/db",
    "backend/adapters",
    "backend/ml",
    "backend/solver",
    "backend/api",
    "frontend",
)
DEFAULT_API_PORT = 8000
DEFAULT_UI_PORT = 5173
HEALTH_TIMEOUT_S = 30.0
SYNTHETIC_CSV = REPO_ROOT / "data" / "processed" / "historical_defects_with_outcomes.csv"
STAGE_B_MODEL = REPO_ROOT / "artifacts" / "xgb_stage_b.json"
EVAL_REPORT = REPO_ROOT / "artifacts" / "eval_report.json"
SAMPLE_DEFECTS_CSV = REPO_ROOT / "data" / "sample_fixtures" / "sample_defects.csv"
SAMPLE_TIMETABLE_CSV = REPO_ROOT / "data" / "sample_fixtures" / "sample_timetable.csv"

_CHILD_PROCS: list[tuple[str, subprocess.Popen[Any]]] = []
_CLEANING_UP = False
_STOP_REQUESTED = False


def _log(msg: str) -> None:
    print(f"[path-setu] {msg}", flush=True)


def _terminate_proc_tree(name: str, proc: subprocess.Popen[Any], timeout_s: float = 5.0) -> None:
    """Terminate a child process (and its process tree on Windows/POSIX) safely."""
    if proc.poll() is not None:
        return
    _log(f"Stopping {name} (pid={proc.pid})...")
    try:
        if os.name == "nt":
            # Stop entire tree so npm.cmd -> node child processes do not orphan ports.
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_s,
                check=False,
            )
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                proc.terminate()
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except OSError:
                    proc.kill()
                proc.wait(timeout=2.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _cleanup_children() -> None:
    global _CLEANING_UP
    if _CLEANING_UP:
        return
    _CLEANING_UP = True
    for name, proc in reversed(_CHILD_PROCS):
        _terminate_proc_tree(name, proc)
    _CHILD_PROCS.clear()


def _handle_signal(signum: int, _frame: Any) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    _log(f"Received signal {signum}; shutting down child processes...")
    _cleanup_children()


def _register_cleanup() -> None:
    atexit.register(_cleanup_children)
    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_signal)


def _check_prereqs(require_node: bool = True) -> dict[str, Any]:
    """Validate Python/Node executables and required repository directories."""
    missing_dirs = [d for d in REQUIRED_DIRS if not (REPO_ROOT / d).is_dir()]
    if missing_dirs:
        raise RuntimeError(f"Missing required repository directories: {', '.join(missing_dirs)}")

    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    if require_node and (not node_bin or not npm_bin):
        raise RuntimeError(
            "Node.js and npm are required to start or build frontend/. "
            "Install Node.js 18+ or pass --no-ui."
        )

    return {
        "python": sys.executable,
        "node": node_bin,
        "npm": npm_bin,
    }


def _probe_worker_mode() -> dict[str, Any]:
    """Explicitly verify Celery/Redis broker health before claiming CELERY mode."""
    broker_url = (os.getenv("CELERY_BROKER_URL") or "").strip()
    try:
        import celery  # type: ignore[import-not-found]  # noqa: F401

        celery_installed = True
    except Exception:
        celery_installed = False

    if not celery_installed:
        return {
            "worker_mode": "LOCAL_SYNC_FALLBACK",
            "broker_configured": bool(broker_url),
            "broker_reachable": False,
            "celery_installed": False,
            "reason": "Celery package is not installed in the active Python environment.",
        }

    if not broker_url:
        return {
            "worker_mode": "LOCAL_SYNC_FALLBACK",
            "broker_configured": False,
            "broker_reachable": False,
            "celery_installed": True,
            "reason": "CELERY_BROKER_URL is not configured.",
        }

    parsed = urllib.parse.urlparse(broker_url)
    host = parsed.hostname
    default_port = 6379 if parsed.scheme.startswith("redis") else 5672
    port = parsed.port or default_port
    if not host:
        return {
            "worker_mode": "LOCAL_SYNC_FALLBACK",
            "broker_configured": True,
            "broker_reachable": False,
            "celery_installed": True,
            "reason": f"Could not parse host from CELERY_BROKER_URL='{broker_url}'.",
        }

    try:
        with socket.create_connection((host, port), timeout=1.5):
            return {
                "worker_mode": "CELERY",
                "broker_configured": True,
                "broker_reachable": True,
                "celery_installed": True,
                "broker_host": host,
                "broker_port": port,
                "reason": "Celery installed and broker TCP endpoint is reachable.",
            }
    except OSError as exc:
        return {
            "worker_mode": "LOCAL_SYNC_FALLBACK",
            "broker_configured": True,
            "broker_reachable": False,
            "celery_installed": True,
            "broker_host": host,
            "broker_port": port,
            "reason": f"Broker unreachable at {host}:{port} ({exc}).",
        }


def _init_and_seed_db(seed_if_missing: bool = True) -> dict[str, Any]:
    """Initialize SQLite schema idempotently and seed sample fixtures when empty."""
    from backend.adapters.defects_adapter import ingest_defects_csv, save_defects
    from backend.adapters.timetable_adapter import ingest_timetable_csv, save_timetable
    from backend.db.session import get_connection, init_db, resolve_db_path

    conn = init_db(get_connection())
    try:
        defects_row = conn.execute("SELECT COUNT(*) FROM defects").fetchone()
        schedule_row = conn.execute("SELECT COUNT(*) FROM train_schedule").fetchone()
        defects_count = int(defects_row[0]) if defects_row is not None else 0
        schedule_count = int(schedule_row[0]) if schedule_row is not None else 0
        seeded = False

        if seed_if_missing and (defects_count == 0 or schedule_count == 0):
            if defects_count == 0 and SAMPLE_DEFECTS_CSV.is_file():
                defects, d_err = ingest_defects_csv(SAMPLE_DEFECTS_CSV)
                if d_err:
                    raise RuntimeError(f"Sample defects validation failed: {d_err}")
                defects_count = save_defects(conn, defects)
                seeded = True
            if schedule_count == 0 and SAMPLE_TIMETABLE_CSV.is_file():
                stops, t_err = ingest_timetable_csv(SAMPLE_TIMETABLE_CSV)
                if t_err:
                    raise RuntimeError(f"Sample timetable validation failed: {t_err}")
                schedule_count = save_timetable(conn, stops)
                seeded = True

        return {
            "db_path": resolve_db_path(),
            "defects": defects_count,
            "train_schedule": schedule_count,
            "seeded": seeded,
        }
    finally:
        conn.close()


def _ensure_artifacts(run_bench: bool = False) -> dict[str, Any]:
    """Check Stage B model artifact and optionally regenerate eval_report.json."""
    status: dict[str, Any] = {
        "stage_b_model_present": STAGE_B_MODEL.is_file(),
        "eval_report_present": EVAL_REPORT.is_file(),
        "bench_ran": False,
    }
    if not status["stage_b_model_present"]:
        _log(
            "Note: artifacts/xgb_stage_b.json not found. API will run Stage A scoring "
            "and return status='MODEL_MISSING' for Stage B until trained via "
            "`python -m ml.train_xgboost --seed 42` (from backend/)."
        )
    if run_bench or not status["eval_report_present"]:
        _log("Running deterministic benchmark harness -> artifacts/eval_report.json ...")
        from tests.benchmarks.benchmark_harness import run_benchmark

        report = run_benchmark(output_path=EVAL_REPORT)
        status["bench_ran"] = True
        status["eval_report_present"] = EVAL_REPORT.is_file()
        status["bench_passed"] = report["all_gates_passed"]
        if not report["all_gates_passed"]:
            _log("WARNING: Benchmark harness reported failing gate(s) in artifacts/eval_report.json.")
    return status


def _wait_for_health(url: str, api_proc: subprocess.Popen[Any], timeout_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err: str = "no response yet"
    while time.monotonic() < deadline:
        if _STOP_REQUESTED:
            raise RuntimeError("Interrupted before API became healthy.")
        if api_proc.poll() is not None:
            raise RuntimeError(f"API process exited prematurely with code {api_proc.returncode}.")
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    return payload
                last_err = f"HTTP {resp.status}"
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            last_err = str(exc)
        time.sleep(0.35)
    raise RuntimeError(f"Timed out waiting for {url} after {timeout_s:.1f}s (last error: {last_err}).")


def _spawn_process(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
) -> subprocess.Popen[Any]:
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def _find_docker_compose() -> list[str] | None:
    docker_bin = shutil.which("docker")
    if docker_bin:
        probe = subprocess.run(
            [docker_bin, "compose", "version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if probe.returncode == 0:
            return [docker_bin, "compose"]
    legacy = shutil.which("docker-compose")
    if legacy:
        return [legacy]
    return None


def _run_docker_mode() -> int:
    compose_cmd = _find_docker_compose()
    if compose_cmd is None:
        _log("ERROR: Neither `docker compose` nor `docker-compose` was found on PATH.")
        _log("Action: Install Docker Desktop / Docker Engine with the Compose plugin, then retry.")
        return 1

    docker_bin = shutil.which("docker")
    if not docker_bin:
        _log("ERROR: Docker CLI binary not found on PATH.")
        return 1

    daemon_check = subprocess.run(
        [docker_bin, "info"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if daemon_check.returncode != 0:
        err = (daemon_check.stderr or "").strip().splitlines()[:2]
        detail = " | ".join(err) if err else "daemon unreachable"
        _log(f"ERROR: Docker daemon is not reachable ({detail}).")
        _log("Action: Start Docker Desktop / dockerd, verify `docker info`, then retry `--docker`.")
        return 1

    cmd = [*compose_cmd, "up", "--build"]
    _log(f"Launching Compose stack: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), check=False)
    return int(proc.returncode)


def _run_verify_only() -> int:
    """Run pytest, benchmark harness, and frontend production build check."""
    prereqs = _check_prereqs(require_node=True)
    npm_bin = str(prereqs["npm"])
    frontend_dir = REPO_ROOT / "frontend"

    checks: list[tuple[str, list[str], Path]] = [
        ("pytest", [sys.executable, "-m", "pytest", "-v"], REPO_ROOT),
        ("benchmark_harness", [sys.executable, str(REPO_ROOT / "tests" / "benchmarks" / "benchmark_harness.py")], REPO_ROOT),
        ("frontend_build", [npm_bin, "run", "build"], frontend_dir),
    ]

    all_ok = True
    results: list[dict[str, Any]] = []
    for label, cmd, cwd in checks:
        _log(f"[verify] Running {label}: {' '.join(cmd)}")
        t0 = time.perf_counter()
        res = subprocess.run(cmd, cwd=str(cwd), check=False)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        passed = res.returncode == 0
        all_ok = all_ok and passed
        results.append(
            {
                "check": label,
                "passed": passed,
                "returncode": res.returncode,
                "elapsed_ms": elapsed_ms,
            }
        )
        _log(f"[verify] {label}: {'PASS' if passed else 'FAIL'} ({elapsed_ms:.1f} ms)")

    worker_info = _probe_worker_mode()
    _log(f"[verify] worker_mode={worker_info['worker_mode']} ({worker_info['reason']})")
    _log(f"[verify] Summary: {json.dumps({'all_passed': all_ok, 'checks': results})}")
    return 0 if all_ok else 1


def _run_stack(args: argparse.Namespace) -> int:
    _register_cleanup()
    prereqs = _check_prereqs(require_node=not args.no_ui)

    worker_info = _probe_worker_mode()
    _log(f"Worker mode: {worker_info['worker_mode']} ({worker_info['reason']})")

    db_info = _init_and_seed_db(seed_if_missing=args.seed_if_missing)
    _log(
        f"SQLite ready: path={db_info['db_path']} "
        f"(defects={db_info['defects']}, train_schedule={db_info['train_schedule']}, seeded={db_info['seeded']})"
    )

    art_info = _ensure_artifacts(run_bench=args.with_bench)
    _log(
        f"Artifacts: stage_b_model={art_info['stage_b_model_present']}, "
        f"eval_report={art_info['eval_report_present']}"
    )

    api_env = os.environ.copy()
    existing_py_path = api_env.get("PYTHONPATH", "")
    api_env["PYTHONPATH"] = (
        f"{BACKEND_DIR}{os.pathsep}{existing_py_path}" if existing_py_path else str(BACKEND_DIR)
    )
    api_url = f"http://127.0.0.1:{args.api_port}"
    health_url = f"{api_url}/health"
    api_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "api.main:app",
        "--app-dir",
        str(BACKEND_DIR),
        "--host",
        "127.0.0.1",
        "--port",
        str(args.api_port),
    ]
    _log(f"Starting API server on {api_url} ...")
    api_proc = _spawn_process(api_cmd, REPO_ROOT, api_env)
    _CHILD_PROCS.append(("api", api_proc))

    health_payload = _wait_for_health(health_url, api_proc, timeout_s=HEALTH_TIMEOUT_S)
    _log(
        f"API healthy (corridor={health_payload.get('corridor')}, "
        f"data_origin={health_payload.get('data_origin')}, docs={api_url}/docs)"
    )

    if not args.no_ui:
        npm_bin = str(prereqs["npm"])
        frontend_dir = REPO_ROOT / "frontend"
        dist_dir = frontend_dir / "dist"
        ui_env = os.environ.copy()
        ui_env["VITE_PROXY_TARGET"] = api_url
        ui_script = "preview" if dist_dir.is_dir() else "dev"
        ui_cmd = [
            npm_bin,
            "run",
            ui_script,
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.ui_port),
        ]
        _log(
            f"Starting frontend ({ui_script}) on http://127.0.0.1:{args.ui_port} "
            f"(proxying /api -> {api_url}) ..."
        )
        ui_proc = _spawn_process(ui_cmd, frontend_dir, ui_env)
        _CHILD_PROCS.append(("frontend", ui_proc))
    else:
        _log("UI disabled (--no-ui). Press Ctrl+C (or send SIGTERM) to stop.")

    try:
        while not _STOP_REQUESTED:
            for name, proc in list(_CHILD_PROCS):
                code = proc.poll()
                if code is not None:
                    if _STOP_REQUESTED:
                        return 0
                    _log(f"ERROR: Child process '{name}' exited unexpectedly with code {code}.")
                    return int(code) if code != 0 else 1
            time.sleep(0.3)
    except KeyboardInterrupt:
        _log("KeyboardInterrupt received; cleaning up...")
    finally:
        _cleanup_children()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Single-file launcher and verifier for Path-Setu.",
    )
    parser.add_argument("--api-port", type=int, default=DEFAULT_API_PORT, help="FastAPI port (default: 8000)")
    parser.add_argument("--ui-port", type=int, default=DEFAULT_UI_PORT, help="Frontend port (default: 5173)")
    parser.add_argument("--no-ui", action="store_true", help="Run API + DB only (skip frontend)")
    parser.add_argument(
        "--with-bench",
        action="store_true",
        help="Force-run tests/benchmarks/benchmark_harness.py on startup to refresh artifacts/eval_report.json",
    )
    parser.add_argument(
        "--seed-if-missing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Seed sample KVZ-NLR fixtures if SQLite tables are empty (default: true)",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Run pytest, benchmark_harness.py, and frontend build check, then exit 0/1",
    )
    parser.add_argument(
        "--docker",
        action="store_true",
        help="Delegate to `docker compose up --build` if Docker daemon is reachable",
    )
    parser.add_argument(
        "--worker-mode",
        action="store_true",
        help="Check Celery/Redis broker health (reports LOCAL_SYNC_FALLBACK if unverified) and exit",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.worker_mode:
        info = _probe_worker_mode()
        print(json.dumps(info, indent=2))
        return 0
    if args.docker:
        return _run_docker_mode()
    if args.verify_only:
        return _run_verify_only()
    try:
        return _run_stack(args)
    except Exception as exc:
        _cleanup_children()
        if _STOP_REQUESTED:
            return 0
        _log(f"FATAL: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
