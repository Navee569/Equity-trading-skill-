"""Durable, paper-only event coordination for the deployment workers.

The operations database is the message boundary. State files remain authoritative; messages carry
only identifiers and hashes, never model output, quotes, or credentials.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets

from .core import IST


ROUTES = {"SCANNER_SIGNAL": ("committee", "notifications"),
          "AI_SELECTION": ("paper", "notifications"),
          "PAPER_FILL": ("notifications",),
          "EXIT_DATA_WARNING": ("notifications",),
          "SESSION_CHANGED": ("scanner", "paper")}
JOB_ROLES = ("scanner", "committee", "paper", "notifications", "overnight")


def _db(root):
    from .deployment import connect
    return connect(root)


def _begin_write(db):
    if getattr(db, "is_postgres", False):
        # One transaction-wide lock preserves SQLite's single-writer coordination.
        db.execute("SELECT pg_advisory_xact_lock(62504321)")
    else:
        db.execute("BEGIN IMMEDIATE")


def _utc(now=None):
    value = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return value, value.isoformat()


def _event(db, kind, key, at):
    if kind not in ROUTES and kind != "PAPER_RECONCILED":
        raise ValueError("unknown orchestration event")
    key = hashlib.sha256((kind + "|" + key).encode("utf-8")).hexdigest()
    db.execute("INSERT INTO orchestration_events(kind,event_key,at) VALUES (?,?,?) "
               "ON CONFLICT DO NOTHING",
               (kind, key, at))


def _rows(content, field):
    if not content:
        return []
    value = json.loads(content).get(field, [])
    return value if isinstance(value, list) else []


def record_state_events(db, role, content, previous, at):
    """Called in the same transaction as a checked worker snapshot."""
    if role == "scanner":
        seen = {row.get("id") for row in _rows(previous, "signals") if isinstance(row, dict)}
        for row in _rows(content, "signals"):
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] not in seen:
                _event(db, "SCANNER_SIGNAL", row["id"], at)
    elif role == "committee":
        def selected(blob):
            return {str(row.get("signal_id")) + "|" + str(row.get("decided_at"))
                    for row in _rows(blob, "decisions") if isinstance(row, dict)
                    and row.get("outcome") == "SELECT"}
        for key in selected(content) - selected(previous):
            _event(db, "AI_SELECTION", key, at)
    elif role == "paper":
        def fills(blob):
            return {hashlib.sha256(json.dumps(row, sort_keys=True,
                    allow_nan=False).encode()).hexdigest() for row in _rows(blob, "events")
                    if isinstance(row, dict) and row.get("kind") == "SIMULATED_FILL"
                    and row.get("paper_only") is True}
        for key in fills(content) - fills(previous):
            _event(db, "PAPER_FILL", key, at)
        state = json.loads(content)
        cycle = state.get("last_cycle") or {}
        if isinstance(cycle, dict) and cycle.get("exit_data_unavailable"):
            _event(db, "EXIT_DATA_WARNING", str(cycle.get("at")), at)
        _event(db, "PAPER_RECONCILED", hashlib.sha256(content).hexdigest(), at)


def enqueue(db, role, reason, key, at):
    if role not in JOB_ROLES or not isinstance(key, str) or len(key) > 256:
        raise ValueError("invalid orchestration job")
    # A queued worker reads the newest authoritative state, so one ready job
    # covers a burst of signals. Keep a follow-up when the current job is running.
    if db.execute("SELECT 1 FROM orchestration_jobs WHERE role=? AND state='queued' "
                  "AND available_at<=? LIMIT 1", (role, at)).fetchone():
        return False
    inserted = db.execute("INSERT INTO orchestration_jobs"
               "(role,reason,job_key,state,created_at,available_at,attempts) "
               "VALUES (?,?,?,'queued',?,?,0) ON CONFLICT DO NOTHING",
               (role, reason, key, at, at))
    return inserted.rowcount > 0


def _session(now, root="."):
    """Use one verified NSE continuous-cash window for work dispatch.

    A fixed 09:15–15:30 assumption can label CAS-only trading or a special
    pre-open/closed interval OPEN despite the independent session watcher.
    """
    from .market_scanner import session as nse_session
    local = now.astimezone(IST)
    window = nse_session(local.date(), now=local, root=root)
    if not window:
        return "CLOSED"
    start, end = window
    return ("WAIT" if local.time() < start else
            "OPEN" if local.time() < end else "CLOSED")


def step(root, now=None):
    """Dispatch saved events and due timers. Safe to replay after a crash."""
    clock, at = _utc(now)
    from .ai_committee import load_config as ai_config
    from .paper_lifecycle import load_config as paper_config
    root = Path(root)
    ai_path = root / "trader/settings/ai_committee.json"
    paper_path = root / "trader/settings/paper_lifecycle.json"
    paper_settings = paper_config(paper_path if paper_path.is_file() else
                                  root / "examples/paper_lifecycle_config.json")
    intervals = {"scanner": 30, "paper": paper_settings["poll_seconds"],
                 "notifications": 30}
    if paper_settings["ai_debate_enabled"]:
        intervals["committee"] = ai_config(ai_path if ai_path.is_file() else
                                           root / "examples/ai_committee_config.json")["poll_seconds"]
    from .overnight_settings import load as overnight_settings
    overnight = overnight_settings(root)
    has_accounts = any(
        (root / "trader/state/overnight" / strat / "ledger.json").is_file()
        for strat in ("swing", "positional"))
    # Default-enabled research is dormant until the user explicitly creates
    # at least one isolated paper account; avoid endless unnecessary EOD jobs.
    if has_accounts and (overnight["automation_enabled"] or overnight["monitor_stops"]):
        # Reuse existing queue/lease/retry DB, not an independent scheduler.
        intervals["overnight"] = 900
    queued = routed = 0
    with closing(_db(root)) as db:
        _begin_write(db)
        session = _session(clock, root=root)
        previous = db.execute("SELECT value FROM orchestration_state WHERE name='session'").fetchone()
        if previous is None or previous[0] != session:
            db.execute("INSERT INTO orchestration_state(name,value,at) VALUES ('session',?,?) "
                       "ON CONFLICT(name) DO UPDATE SET value=excluded.value,at=excluded.at",
                       (session, at))
            _event(db, "SESSION_CHANGED", clock.astimezone(IST).date().isoformat() + ":" + session, at)
        for event_id, kind, key in db.execute(
                "SELECT id,kind,event_key FROM orchestration_events "
                "WHERE routed_at IS NULL ORDER BY id LIMIT 200").fetchall():
            roles = ROUTES.get(kind, ())
            if kind == "SCANNER_SIGNAL" and not paper_settings["ai_debate_enabled"]:
                roles = ("paper", "notifications")
            elif kind == "AI_SELECTION" and not paper_settings["ai_debate_enabled"]:
                roles = ("notifications",)
            for role in roles:
                queued += enqueue(db, role, kind, f"event:{event_id}:{role}", at)
            db.execute("UPDATE orchestration_events SET routed_at=? WHERE id=?", (at, event_id))
            routed += 1
        for role, interval in intervals.items():
            outstanding = db.execute("SELECT 1 FROM orchestration_jobs WHERE role=? "
                                     "AND state IN ('queued','running') LIMIT 1", (role,)).fetchone()
            last = db.execute("SELECT created_at FROM orchestration_jobs WHERE role=? "
                              "ORDER BY id DESC LIMIT 1", (role,)).fetchone()
            if not outstanding and (not last or
                    (clock - datetime.fromisoformat(last[0])).total_seconds() >= interval):
                queued += enqueue(db, role, "TIMER", f"timer:{role}:{int(clock.timestamp() // interval)}", at)
        db.execute("INSERT INTO orchestration_state(name,value,at) VALUES ('heartbeat',?,?) "
                   "ON CONFLICT(name) DO UPDATE SET value=excluded.value,at=excluded.at",
                   (session, at))
        cutoff = (clock - timedelta(days=30)).isoformat()
        db.execute("DELETE FROM orchestration_jobs WHERE state IN ('done','dead') AND "
                   "created_at < ?", (cutoff,))
        db.execute("DELETE FROM orchestration_events WHERE routed_at IS NOT NULL AND at < ?",
                   (cutoff,))
        db.commit()
    return {"status": "COORDINATING", "session": session, "events_routed": routed,
            "jobs_queued": queued, "paper_only": True, "orders_possible": False}


def claim(root, role, now=None, lease_seconds=600):
    """One active lease per role; expired leases are retried after interruption."""
    if role not in JOB_ROLES or not 30 <= lease_seconds <= 3600:
        raise ValueError("invalid worker lease")
    clock, at = _utc(now)
    with closing(_db(root)) as db:
        _begin_write(db)
        active = db.execute("SELECT 1 FROM orchestration_jobs WHERE role=? AND "
                            "state='running' AND lease_until>? LIMIT 1", (role, at)).fetchone()
        if active:
            db.commit()
            return None
        row = db.execute("SELECT id,reason,attempts FROM orchestration_jobs WHERE role=? "
                         "AND ((state='queued' AND available_at<=?) OR "
                         "(state='running' AND lease_until<=?)) ORDER BY id LIMIT 1",
                         (role, at, at)).fetchone()
        if not row:
            db.commit()
            return None
        token = secrets.token_hex(16)
        lease_until = (clock + timedelta(seconds=lease_seconds)).isoformat()
        db.execute("UPDATE orchestration_jobs SET state='running', lease_token=?, "
                   "lease_until=?, attempts=attempts+1 WHERE id=?",
                   (token, lease_until, row[0]))
        db.commit()
    return {"id": row[0], "reason": row[1], "attempt": row[2] + 1, "token": token}


def finish(root, job, success, now=None):
    clock, at = _utc(now)
    with closing(_db(root)) as db:
        _begin_write(db)
        row = db.execute("SELECT attempts,state,lease_token FROM orchestration_jobs WHERE id=?",
                         (job["id"],)).fetchone()
        if not row or row[1] != "running" or row[2] != job["token"]:
            db.rollback()
            return False
        state = "done" if success else "dead" if row[0] >= 3 else "queued"
        available = (clock + timedelta(seconds=min(120, 15 * 2 ** (row[0] - 1)))).isoformat()
        db.execute("UPDATE orchestration_jobs SET state=?, available_at=?, "
                   "lease_token=NULL,lease_until=NULL,finished_at=? WHERE id=?",
                   (state, available, at if state in ("done", "dead") else None, job["id"]))
        db.commit()
    return True


def health(root, now=None):
    clock, _ = _utc(now)
    with closing(_db(root)) as db:
        row = db.execute("SELECT value,at FROM orchestration_state WHERE name='heartbeat'").fetchone()
        counts = dict(db.execute("SELECT state,count(*) FROM orchestration_jobs GROUP BY state"))
        pending = db.execute("SELECT count(*) FROM orchestration_events WHERE routed_at IS NULL").fetchone()[0]
    # A dashboard snapshot can start just before the next heartbeat commits.
    # Allow a small negative age from that read race; old heartbeats still fail.
    if not row or not -30 <= (clock - datetime.fromisoformat(row[1])).total_seconds() <= 120:
        raise ValueError("orchestrator heartbeat is stale")
    return {"session": row[0], "at": row[1], "jobs": counts,
            "pending_events": pending, "paper_only": True}
