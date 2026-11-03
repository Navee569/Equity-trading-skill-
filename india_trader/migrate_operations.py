"""One-time, stopped-worker migration of the operations database to PostgreSQL."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .deployment import DeploymentError, _database_path, connect


TABLES = (
    "worker_status", "worker_events", "state_snapshots", "push_subscriptions",
    "push_delivery", "push_attempts", "push_worker_health",
    "orchestration_events", "orchestration_jobs", "orchestration_state",
)
IDENTITY_TABLES = ("worker_events", "orchestration_events", "orchestration_jobs")


def migrate(root):
    if not os.environ.get("DAY_TRADER_DATABASE_URL"):
        raise DeploymentError("set DAY_TRADER_DATABASE_URL before migrating to PostgreSQL")
    source_path = _database_path(root).resolve()
    if not source_path.is_file() or source_path.is_symlink():
        raise DeploymentError("SQLite operations database is missing or is a link")
    counts = {}
    source_uri = source_path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as source, closing(connect(root)) as target:
        if source.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise DeploymentError("source SQLite database failed integrity check")
        for role, digest, content in source.execute(
                "SELECT role,sha256,content FROM state_snapshots"):
            if role not in ("scanner", "committee", "paper") or \
                    hashlib.sha256(content).hexdigest() != digest or \
                    json.loads(content).get("orders_possible") is not False:
                raise DeploymentError("source has an invalid paper-only state snapshot")
        for table in TABLES:
            if target.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                raise DeploymentError("PostgreSQL target is not empty; migration stopped")
        try:
            for table in TABLES:
                source_cursor = source.execute(f"SELECT * FROM {table}")
                source_columns = [column[0] for column in source_cursor.description]
                target_columns = [column.name for column in target.execute(
                    f"SELECT * FROM {table} LIMIT 0").description]
                if source_columns != target_columns:
                    raise DeploymentError(f"schema mismatch in {table}")
                placeholders = ",".join("?" for _ in source_columns)
                sql = f"INSERT INTO {table} ({','.join(source_columns)}) VALUES ({placeholders})"
                count = 0
                for row in source_cursor:
                    target.execute(sql, row)
                    count += 1
                counts[table] = count
            for table in IDENTITY_TABLES:
                maximum = target.execute(f"SELECT max(id) FROM {table}").fetchone()[0]
                if maximum is not None:
                    target.execute("SELECT setval(pg_get_serial_sequence(?::text, 'id')::regclass, "
                                   "?::bigint, true)",
                                   (f"public.{table}", maximum))
            target.commit()
        except Exception:
            target.rollback()
            raise
    return {"source": str(source_path), "rows": counts, "paper_only": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers-stopped", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(migrate(Path.cwd()), sort_keys=True))
        return 0
    except (DeploymentError, sqlite3.DatabaseError, OSError, ValueError) as exc:
        parser.exit(2, f"migration: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
