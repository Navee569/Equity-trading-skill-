"""Linux deployment loops and a persistent, paper-only operations database.

The validated JSON ledgers remain authoritative. The operations database records worker health and
the last checked copy of each ledger for explicit, offline recovery only.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import time
from threading import Event
from urllib.request import urlopen

from .web_api import create_app, ensure_ui_token
from .provider_credentials import (COMPOSE_FILES, EXPIRY_FIELDS, FIELDS, CredentialError,
                                   _read_compose, resolve_credentials)


ROLES = {
    "scanner": ("market-engine", "market-engine.json", 300),
    "committee": ("ai-committee", "ai-committee.json", 240),
    "paper": ("paper-lifecycle", "paper-lifecycle.json", 120),
    "overnight": ("overnight-automation", "overnight-automation.json", 1200),
}
SECRET_FILES = dict(COMPOSE_FILES)
STALE_SECONDS = 420
# Overnight jobs run about every 15 minutes and may take up to 20 minutes.
# Allow the scheduling interval plus the worker timeout, with margin.
OVERNIGHT_STALE_SECONDS = 2400


class DeploymentError(ValueError):
    pass


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _database_path(root):
    return Path(root) / "trader/state/operations.sqlite3"


SCHEMA = """
        CREATE TABLE IF NOT EXISTS worker_status (
            role TEXT PRIMARY KEY, at TEXT NOT NULL, last_success_at TEXT,
            status TEXT NOT NULL, exit_code INTEGER NOT NULL,
            consecutive_failures INTEGER NOT NULL, state_sha256 TEXT
        );
        CREATE TABLE IF NOT EXISTS worker_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL,
            at TEXT NOT NULL, status TEXT NOT NULL, exit_code INTEGER NOT NULL,
            duration_ms INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS worker_events_at ON worker_events(at);
        -- Diagnostics never replace or restore authoritative paper ledgers.
        CREATE TABLE IF NOT EXISTS worker_diagnostics (
            id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL,
            at TEXT NOT NULL, status TEXT NOT NULL, details TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS worker_diagnostics_at ON worker_diagnostics(at);
        CREATE TABLE IF NOT EXISTS state_snapshots (
            role TEXT PRIMARY KEY, at TEXT NOT NULL, sha256 TEXT NOT NULL,
            content BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, p256dh TEXT NOT NULL,
            auth TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS push_delivery (
            event_id TEXT NOT NULL, subscription_id TEXT NOT NULL,
            sent_at TEXT NOT NULL, PRIMARY KEY(event_id, subscription_id)
        );
        CREATE INDEX IF NOT EXISTS push_delivery_at ON push_delivery(sent_at);
        CREATE TABLE IF NOT EXISTS push_attempts (
            event_id TEXT NOT NULL, subscription_id TEXT NOT NULL,
            attempted_at TEXT NOT NULL, failures INTEGER NOT NULL,
            PRIMARY KEY(event_id, subscription_id)
        );
        CREATE INDEX IF NOT EXISTS push_attempts_at ON push_attempts(attempted_at);
        CREATE TABLE IF NOT EXISTS push_worker_health (
            id INTEGER PRIMARY KEY CHECK(id=1), at TEXT NOT NULL,
            status TEXT NOT NULL
        );
        -- F-08: durable evidence-backed protective-risk notification episodes.
        -- State is separate from all order, fill, accounting and broker tables.
        CREATE TABLE IF NOT EXISTS protective_alert_state (
            identity TEXT PRIMARY KEY,
            strategy TEXT NOT NULL, ticker TEXT NOT NULL,
            category TEXT NOT NULL, reason TEXT NOT NULL,
            order_id TEXT NOT NULL, first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL, state TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS protective_alert_open
            ON protective_alert_state(state, strategy);
        CREATE TABLE IF NOT EXISTS orchestration_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
            event_key TEXT NOT NULL, at TEXT NOT NULL, routed_at TEXT,
            UNIQUE(kind,event_key)
        );
        CREATE INDEX IF NOT EXISTS orchestration_events_pending
            ON orchestration_events(routed_at,id);
        CREATE TABLE IF NOT EXISTS orchestration_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL,
            reason TEXT NOT NULL, job_key TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL, created_at TEXT NOT NULL,
            available_at TEXT NOT NULL, lease_until TEXT, lease_token TEXT,
            attempts INTEGER NOT NULL, finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS orchestration_jobs_claim
            ON orchestration_jobs(role,state,available_at,id);
        CREATE TABLE IF NOT EXISTS orchestration_state (
            name TEXT PRIMARY KEY, value TEXT NOT NULL, at TEXT NOT NULL
        );
    """


class PostgresConnection:
    """Small DB-API bridge for the operations queries shared with SQLite."""

    is_postgres = True

    def __init__(self, connection, error_type=Exception):
        self.connection = connection
        self.error_type = error_type

    def execute(self, sql, parameters=()):
        try:
            return self.connection.execute(sql.replace("?", "%s"), parameters)
        except self.error_type as exc:
            raise DeploymentError("PostgreSQL operations query failed") from exc

    def commit(self):
        try:
            self.connection.commit()
        except self.error_type as exc:
            raise DeploymentError("PostgreSQL operations commit failed") from exc

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.commit()
        else:
            self.rollback()


def connect(root):
    url = os.environ.get("DAY_TRADER_DATABASE_URL")
    if url:
        if not url.startswith(("postgresql://", "postgres://")):
            raise DeploymentError("DAY_TRADER_DATABASE_URL must be a PostgreSQL URL")
        try:
            import psycopg
        except ImportError as exc:
            raise DeploymentError("PostgreSQL option requires psycopg; install requirements-postgres.txt") from exc
        error_type = psycopg.Error
        try:
            connection = psycopg.connect(url, connect_timeout=5)
        except error_type as exc:
            raise DeploymentError("PostgreSQL operations connection failed") from exc
        try:
            postgres_schema = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT",
                                             "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
            postgres_schema = postgres_schema.replace("content BLOB", "content BYTEA")
            for statement in postgres_schema.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.commit()
            return PostgresConnection(connection, error_type)
        except error_type as exc:
            connection.close()
            raise DeploymentError("PostgreSQL operations schema setup failed") from exc
        except Exception:
            connection.close()
            raise
    path = _database_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    connection.executescript(SCHEMA)
    return connection


def database_check(root):
    with closing(connect(root)) as db:
        if isinstance(db, PostgresConnection):
            if db.execute("SELECT 1").fetchone() != (1,):
                raise DeploymentError("PostgreSQL operations database check failed")
        elif db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise DeploymentError("operations database integrity check failed")
    return True


def _secret_environment(base=None, directory="/run/secrets", root=None):
    result = dict(os.environ if base is None else base)
    selected = resolve_credentials(root, environ=result, compose_dir=directory)
    for provider in FIELDS:
        try:
            _read_compose(directory, provider)
        except CredentialError as exc:
            raise DeploymentError(str(exc)) from exc
    for name in SECRET_FILES:
        result.pop(name, None)
    for name in EXPIRY_FIELDS.values():
        result.pop(name, None)
    result.update(selected)
    return result


def _checked_state(root, role):
    filename = ROLES[role][1]
    path = Path(root) / "trader/state" / filename
    if not path.is_file():
        return None
    if path.stat().st_size > 5_000_000:
        raise DeploymentError("worker state exceeds size limit")
    content = path.read_bytes()
    doc = json.loads(content)
    if not isinstance(doc, dict) or doc.get("orders_possible") is not False:
        raise DeploymentError("worker state is not paper-only")
    if role == "paper":
        from .paper_lifecycle import _state, load_config
        root = Path(root)
        setting = root / "trader/settings/paper_lifecycle.json"
        cfg = load_config(setting if setting.is_file() else
                          root / "examples/paper_lifecycle_config.json")
        _state(path, cfg)  # Full cash, fills and holdings reconciliation.
    if role == "overnight":
        from .overnight_paper import _load, _path
        for strategy in ("swing", "positional"):
            ledger = _path(root, strategy)
            if ledger.is_file():
                _load(ledger, strategy)  # Reuse original full reconciliation.
    return content


def _record(root, role, status, exit_code, duration_ms, content=None, *, diagnostics=None):
    at = _stamp()
    digest = hashlib.sha256(content).hexdigest() if content is not None else None
    with closing(connect(root)) as db, db:
        previous = db.execute("SELECT last_success_at, consecutive_failures, state_sha256 "
                              "FROM worker_status WHERE role=?", (role,)).fetchone()
        healthy = exit_code == 0 or role == "committee" and exit_code == 1 and \
            status == "AI_UNAVAILABLE_NO_SELECTION"
        last_success = at if healthy else (previous[0] if previous else None)
        failures = 0 if healthy else (previous[1] if previous else 0) + 1
        state_digest = digest or (previous[2] if previous else None)
        db.execute("INSERT INTO worker_status VALUES (?,?,?,?,?,?,?) "
                   "ON CONFLICT(role) DO UPDATE SET at=excluded.at, "
                   "last_success_at=excluded.last_success_at, status=excluded.status, "
                   "exit_code=excluded.exit_code, "
                   "consecutive_failures=excluded.consecutive_failures, "
                   "state_sha256=excluded.state_sha256",
                   (role, at, last_success, status, exit_code, failures, state_digest))
        db.execute("INSERT INTO worker_events(role,at,status,exit_code,duration_ms) "
                   "VALUES (?,?,?,?,?)", (role, at, status, exit_code, duration_ms))
        if content is not None and healthy:
            previous_content = db.execute(
                "SELECT content FROM state_snapshots WHERE role=?", (role,)).fetchone()
            db.execute("INSERT INTO state_snapshots VALUES (?,?,?,?) "
                       "ON CONFLICT(role) DO UPDATE SET at=excluded.at, "
                       "sha256=excluded.sha256, content=excluded.content",
                       (role, at, digest, content))
            from .orchestrator import record_state_events
            record_state_events(db, role, content,
                                previous_content[0] if previous_content else None, at)
        # The ISO timestamps are UTC; a bounded event history limits disk use.
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        db.execute("DELETE FROM worker_events WHERE at < ?", (cutoff,))
        db.execute("DELETE FROM worker_diagnostics WHERE at < ?", (cutoff,))
    result = {"role": role, "at": at, "status": status, "exit_code": exit_code,
              "consecutive_failures": failures, "state_sha256": state_digest}
    if diagnostics is not None:
        from .failure_diagnostics import encode, MAX_RECORDS
        # Diagnostic I/O cannot roll back checked state or stop the next SELL cycle.
        try:
            with closing(connect(root)) as db, db:
                db.execute("INSERT INTO worker_diagnostics(role,at,status,details) VALUES (?,?,?,?)",
                           (role, at, status, encode(diagnostics)))
                db.execute("DELETE FROM worker_diagnostics WHERE id NOT IN "
                           "(SELECT id FROM worker_diagnostics ORDER BY id DESC LIMIT ?)",
                           (MAX_RECORDS,))
            result["diagnostics_recorded"] = True
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            from .failure_diagnostics import exception_details
            result["diagnostics_recorded"] = False
            result["diagnostic_failure"] = exception_details(exc, "DIAGNOSTIC_HISTORY")
    return result


def _last_json(output):
    if not output or len(output) > 2_000_000:
        return None
    for line in reversed(output.splitlines()):
        try:
            value = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _record_disabled_committee(root, started):
    recorded = _record(root, "committee", "DISABLED", 0,
                       round((time.monotonic() - started) * 1000))
    print(json.dumps({key: value for key, value in recorded.items()
                      if key != "state_sha256"}, separators=(",", ":")), flush=True)
    return recorded


def _committee_disabled(root):
    from .paper_lifecycle import load_config as paper_config
    root = Path(root)
    setting = root / "trader/settings/paper_lifecycle.json"
    fallback = root / "examples/paper_lifecycle_config.json"
    return not paper_config(setting if setting.is_file() else fallback)["ai_debate_enabled"]


def run_cycle(root, role, runner=subprocess.run, secret_dir="/run/secrets"):
    if role not in ROLES:
        raise DeploymentError("unknown worker role")
    root = Path(root)
    command_name, _, timeout = ROLES[role]
    started = time.monotonic()
    status, code = "PROCESS_FAILED", 2
    content = None
    result, stdout, stderr, failure = None, "", "", None
    from .failure_diagnostics import exception_details, cycle_details, COLLECTIONS
    stage = "CREDENTIAL_RESOLUTION"
    try:
        environment = _secret_environment(directory=secret_dir, root=root) if role in (
            "scanner", "paper", "overnight") else dict(os.environ)
        if role == "committee":
            if _committee_disabled(root):
                return _record_disabled_committee(root, started)
        # Market-engine loads and verifies today's NIFTY 500 directly.
        # Never bootstrap the former broad NSE EQ master or use it as fallback.
        stage = "CHILD_PROCESS"
        completed = runner([sys.executable, "-m", "india_trader", command_name, "once"],
                           cwd=root, env=environment, capture_output=True, text=True,
                           timeout=timeout, check=False)
        code = completed.returncode
        stdout, stderr = completed.stdout or "", completed.stderr or ""
        stage = "CHILD_RESPONSE"
        result = _last_json(stdout) or (_last_json(stderr) if code != 0 else None)
        raw_status = result.get("status") if result else None
        status = raw_status if isinstance(raw_status, str) and re.fullmatch(
            r"[A-Z][A-Z0-9_]{0,63}", raw_status) else "PROCESS_FAILED"
        if role == "paper" and code == 0 and result and \
                result.get("mode") == "PAPER_ONLY" and result.get("orders_possible") is False:
            status = ("EXIT_DATA_UNAVAILABLE" if result.get("exit_data_unavailable")
                      else "CYCLE_OK")
        if code == 0 and status == "PROCESS_FAILED":
            status, code = "INVALID_RESPONSE", 2
        if code == 0 or role == "committee" and code == 1 and \
                status == "AI_UNAVAILABLE_NO_SELECTION":
            stage = "STATE_VALIDATION"
            content = _checked_state(root, role)
            if content is None:
                status, code = "STATE_MISSING", 2
    except subprocess.TimeoutExpired as exc:
        status, code = "TIMEOUT", 2
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        failure = exception_details(exc, stage)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        failure = exception_details(exc, stage)
        if status != "UNIVERSE_UNAVAILABLE":
            status, code = "STATE_OR_PROCESS_ERROR", 2
    elapsed = round((time.monotonic() - started) * 1000)
    strategies = result.get("strategies") if isinstance(result, dict) else None
    strategies = strategies if isinstance(strategies, list) else []
    issues = isinstance(result, dict) and (result.get("failure") or
        any(result.get(key) for key in COLLECTIONS) or
        any(isinstance(row, dict) and any(word in str(row.get("status", ""))
            for word in ("ERROR", "FAILED", "BLOCKED", "UNAVAILABLE"))
            for row in strategies))
    diagnostic = cycle_details(result, stdout, stderr, failure=failure) if code != 0 or issues or failure else None
    recorded = _record(root, role, status, code, elapsed, content, diagnostics=diagnostic)
    print(json.dumps({key: value for key, value in recorded.items()
                      if key != "state_sha256"}, separators=(",", ":")), flush=True)
    return recorded


def failure_history(root, *, role=None, limit=20):
    """Read bounded sanitized history; never restore state or trigger a worker."""
    if role is not None and role not in ROLES or type(limit) is not int or not 1 <= limit <= 200:
        raise DeploymentError("invalid failure-history filter")
    query = "SELECT id,role,at,status,details FROM worker_diagnostics"
    params = ()
    if role is not None:
        query += " WHERE role=?"
        params = (role,)
    with closing(connect(root)) as db:
        rows = db.execute(query + " ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
    return {"paper_only": True, "orders_possible": False, "retention_days": 30,
            "records": [{"id": identifier, "role": worker, "at": at, "status": state,
                         "details": json.loads(details)}
                        for identifier, worker, at, state, details in rows]}


def status(root):
    with closing(connect(root)) as db:
        rows = db.execute("SELECT role,at,last_success_at,status,exit_code,"
                          "consecutive_failures,state_sha256 FROM worker_status").fetchall()
    return {role: {"at": at, "last_success_at": success, "status": state,
                   "exit_code": code, "consecutive_failures": failures,
                   "state_sha256": digest}
            for role, at, success, state, code, failures, digest in rows}


def worker_health(root, role, now=None):
    if role not in ROLES:
        raise DeploymentError("unknown worker role")
    row = status(root).get(role)
    if not row:
        raise DeploymentError("worker has not completed a cycle")
    clock = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    age = (clock - datetime.fromisoformat(row["at"])).total_seconds()
    stale_after = OVERNIGHT_STALE_SECONDS if role == "overnight" else STALE_SECONDS
    if age < -30 or age > stale_after or row["consecutive_failures"] > 0 or \
            role == "paper" and row["status"] == "EXIT_DATA_UNAVAILABLE":
        raise DeploymentError("worker is stale or failing")
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader deploy",
                                     description="Private Linux paper deployment")
    commands = parser.add_subparsers(dest="command", required=True)
    worker = commands.add_parser("worker")
    worker.add_argument("role", choices=tuple(ROLES))
    worker.add_argument("--max-cycles", type=int)
    worker.add_argument("--event-driven", action="store_true")
    coordinator = commands.add_parser("orchestrator")
    coordinator.add_argument("--once", action="store_true")
    coordinator.add_argument("--max-cycles", type=int)
    database = commands.add_parser("database")
    database.add_argument("--once", action="store_true")
    notifications = commands.add_parser("notifications")
    notifications.add_argument("--once", action="store_true")
    notifications.add_argument("--event-driven", action="store_true")
    commands.add_parser("web")
    health = commands.add_parser("health")
    health.add_argument("role", choices=("database", "backend", "notifications",
                                         "orchestrator", *ROLES))
    commands.add_parser("status")
    failures = commands.add_parser("failures", help="read sanitized worker failure history")
    failures.add_argument("--role", choices=tuple(ROLES))
    failures.add_argument("--limit", type=int, default=20)
    backup = commands.add_parser("backup")
    backup.add_argument("--out", required=True)
    backup.add_argument("--workers-stopped", action="store_true", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--from", dest="archive", required=True)
    restore.add_argument("--workers-stopped", action="store_true", required=True)
    restore.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    root = Path.cwd()
    stop_requested = Event()
    if args.command in ("worker", "database", "notifications", "orchestrator"):
        signal.signal(signal.SIGTERM, lambda _signal, _frame: stop_requested.set())
    try:
        if args.command == "orchestrator":
            from .orchestrator import step
            if args.max_cycles is not None and args.max_cycles < 1:
                raise DeploymentError("max-cycles must be positive")
            count = 0
            while not stop_requested.is_set():
                result = step(root)
                print(json.dumps(result, separators=(",", ":")), flush=True)
                count += 1
                if args.once or args.max_cycles is not None and count >= args.max_cycles:
                    return 0
                stop_requested.wait(2)
            return 0
        if args.command == "database":
            while not stop_requested.is_set():
                database_check(root)
                if args.once:
                    return 0
                stop_requested.wait(60)
            return 0
        if args.command == "notifications":
            from .push_notifications import notification_loop
            return notification_loop(root, stop_requested, once=args.once,
                                     event_driven=args.event_driven)
        if args.command == "worker":
            if args.max_cycles is not None and args.max_cycles < 1:
                raise DeploymentError("max-cycles must be positive")
            # The dedicated market_stream container is the only Upstox Full
            # socket owner. Scanner cycles remain read-only candle research;
            # no duplicate 2,000-key connection is started here.
            bridge = None
            try:
                count = 0
                while not stop_requested.is_set():
                    job = None
                    if args.event_driven:
                        from .orchestrator import claim
                        job = claim(root, args.role,
                                    lease_seconds=ROLES[args.role][2] + 120)
                        if job is None and not (
                                args.role == "committee" and _committee_disabled(root)):
                            stop_requested.wait(1)
                            continue
                        # Direct strategy mode queues no committee work. Let
                        # the running worker record DISABLED on its ordinary
                        # cadence so health proves liveness without invoking
                        # models or hiding enabled-worker failures.
                    if bridge:
                        bridge.credentials = _secret_environment(root=root)
                        bridge.sync()
                    # A configuration change after the idle check must not
                    # start a model process without a claimed job.
                    result = (_record_disabled_committee(root, time.monotonic())
                              if args.event_driven and job is None
                              else run_cycle(root, args.role))
                    if job is not None:
                        from .orchestrator import finish
                        finish(root, job, result["consecutive_failures"] == 0)
                    if bridge:
                        bridge.credentials = _secret_environment(root=root)
                        bridge.sync()
                    count += 1
                    if args.max_cycles is not None and count >= args.max_cycles:
                        return 0 if result["consecutive_failures"] == 0 else 2
                    interval = 30
                    if args.role == "committee":
                        from .ai_committee import load_config
                        interval = load_config()["poll_seconds"]
                    elif args.role == "paper":
                        from .paper_lifecycle import load_config
                        interval = load_config()["poll_seconds"]
                    stop_requested.wait(interval)
                return 0
            finally:
                if bridge:
                    bridge.stop()
        if args.command == "web":
            if os.environ.get("DAY_TRADER_CONTAINER") != "1":
                raise DeploymentError("container-only backend listener")
            import uvicorn
            token, source = ensure_ui_token(root)
            print(json.dumps({"service": "backend", "token_location": source,
                              "paper_only": True}), flush=True)
            uvicorn.run(create_app(root, token, root / "nonexistent-frontend-dist"),
                        host="0.0.0.0", port=8765, access_log=False,
                        log_level="warning")
            return 0
        if args.command == "health":
            if args.role == "database":
                database_check(root)
            elif args.role == "backend":
                with urlopen("http://127.0.0.1:8765/healthz", timeout=5) as response:
                    if response.status != 200:
                        raise DeploymentError("backend health endpoint failed")
            elif args.role == "notifications":
                with closing(connect(root)) as db:
                    row = db.execute("SELECT at,status FROM push_worker_health WHERE id=1").fetchone()
                if not row or not 0 <= (datetime.now(timezone.utc) -
                                         datetime.fromisoformat(row[0])).total_seconds() <= 120 or \
                        row[1] == "UNAVAILABLE":
                    raise DeploymentError("notification worker is stale or unavailable")
            elif args.role == "orchestrator":
                from .orchestrator import health as orchestrator_health
                orchestrator_health(root)
            else:
                worker_health(root, args.role)
            print("healthy")
            return 0
        if args.command == "failures":
            print(json.dumps(failure_history(root, role=args.role, limit=args.limit), sort_keys=True))
            return 0
        if args.command == "status":
            from .orchestrator import health as orchestrator_health
            try:
                coordination = orchestrator_health(root)
            except ValueError:
                coordination = {"status": "STALE_OR_NOT_STARTED"}
            print(json.dumps({**status(root), "orchestrator": coordination}, indent=2))
            return 0
        from .deployment_backup import backup_archive, restore_archive
        if args.command == "backup":
            print(backup_archive(root, args.out))
        elif args.command == "restore":
            print(restore_archive(root, args.archive, force=args.force))
        return 0
    except KeyboardInterrupt:
        return 0
    except (DeploymentError, OSError, ValueError, sqlite3.DatabaseError) as exc:
        print("deploy: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
