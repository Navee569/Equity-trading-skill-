"""Opt-in Web Push for paper research events, independent of an open dashboard."""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import urlsplit

from .core import IST


class PushError(ValueError):
    pass


_key_lock = Lock()
_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com")
_MAX_SUBSCRIPTIONS = 8


def _db(root):
    from .deployment import connect
    return connect(root)


def _key_path(root):
    return Path(root) / "trader/state/push-vapid-private.pem"


def public_key(root, create=False):
    """Create the private VAPID key only after the owner opts in from Settings."""
    path = _key_path(root)
    if not create and not path.is_file():
        return None
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError as exc:
        raise PushError("install requirements-web.txt to enable browser push") from exc
    with _key_lock:
        if not path.is_file():
            if not create:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            private = ec.generate_private_key(ec.SECP256R1())
            pem = private.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.TraditionalOpenSSL,
                                        serialization.NoEncryption())
            temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
            try:
                with temporary.open("xb") as handle:
                    handle.write(pem)
                if os.name != "nt":
                    temporary.chmod(0o600)
                os.replace(temporary, path)
                # Old browser subscriptions cannot use a newly generated identity.
                with closing(_db(root)) as db, db:
                    db.execute("DELETE FROM push_subscriptions")
                    db.execute("DELETE FROM push_delivery")
                    db.execute("DELETE FROM push_attempts")
            finally:
                temporary.unlink(missing_ok=True)
        try:
            if path.stat().st_size > 4096:
                raise PushError("VAPID key file is oversized")
            private = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(private, ec.EllipticCurvePrivateKey) or \
                    not isinstance(private.curve, ec.SECP256R1):
                raise PushError("VAPID key must be P-256")
            raw = private.public_key().public_bytes(serialization.Encoding.X962,
                                                     serialization.PublicFormat.UncompressedPoint)
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        except (OSError, ValueError, TypeError) as exc:
            raise PushError("VAPID key file is invalid") from exc


def _decode_key(value, length):
    if not isinstance(value, str) or len(value) > 200 or not value:
        raise PushError("invalid subscription key")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise PushError("invalid subscription key") from exc
    if len(raw) != length:
        raise PushError("invalid subscription key length")
    return raw


def _valid_subscription(value):
    if not isinstance(value, dict) or set(value) != {"endpoint", "keys"} or \
            not isinstance(value["keys"], dict) or set(value["keys"]) != {"p256dh", "auth"}:
        raise PushError("invalid browser subscription")
    endpoint = value["endpoint"]
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise PushError("invalid push endpoint")
    parsed = urlsplit(endpoint)
    try:
        host = parsed.hostname or ""
        safe = (parsed.scheme == "https" and
                (host in _HOSTS or host.endswith(".push.apple.com")) and
                parsed.port is None and not parsed.username and not parsed.password and
                bool(parsed.path) and not parsed.fragment)
    except ValueError:
        safe = False
    if not safe:
        raise PushError("unsupported push service endpoint")
    if _decode_key(value["keys"]["p256dh"], 65)[0] != 4:
        raise PushError("invalid browser encryption key")
    _decode_key(value["keys"]["auth"], 16)
    return endpoint


def subscribe(root, subscription):
    endpoint = _valid_subscription(subscription)
    identifier = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    with closing(_db(root)) as db, db:
        count = db.execute("SELECT count(*) FROM push_subscriptions WHERE id != ?",
                           (identifier,)).fetchone()[0]
        if count >= _MAX_SUBSCRIPTIONS:
            raise PushError("maximum browser subscriptions reached")
        db.execute("INSERT INTO push_subscriptions VALUES (?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET endpoint=excluded.endpoint, "
                   "p256dh=excluded.p256dh, auth=excluded.auth",
                   (identifier, endpoint, subscription["keys"]["p256dh"],
                    subscription["keys"]["auth"], now))
    return {"subscribed": True, "device_id": identifier, "paper_only": True}


def unsubscribe(root, endpoint):
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise PushError("invalid push endpoint")
    identifier = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
    with closing(_db(root)) as db, db:
        db.execute("DELETE FROM push_subscriptions WHERE id=?", (identifier,))
        db.execute("DELETE FROM push_delivery WHERE subscription_id=?", (identifier,))
        db.execute("DELETE FROM push_attempts WHERE subscription_id=?", (identifier,))
    return {"subscribed": False, "paper_only": True}


def subscription_status(root):
    with closing(_db(root)) as db:
        count = db.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0]
        row = db.execute("SELECT at,status FROM push_worker_health WHERE id=1").fetchone()
    status = "NOT_STARTED"
    if row:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(row[0])).total_seconds()
            status = row[1] if 0 <= age <= 120 else "STALE"
        except (TypeError, ValueError):
            status = "STALE"
    return {"devices": count, "available": public_key(root) is not None,
            "worker_status": status}


def _read_state(path):
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > 5_000_000:
            return {}
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("orders_possible") is not False:
            return {}
        return doc
    except (OSError, ValueError, TypeError, UnicodeError):
        return {}


def _paper_state(root):
    """Never announce a simulated fill from a ledger that fails reconciliation."""
    from .paper_lifecycle import _state, load_config
    root = Path(root)
    path = root / "trader/state/paper-lifecycle.json"
    if not path.is_file():
        return {}
    custom = root / "trader/settings/paper_lifecycle.json"
    config = custom if custom.is_file() else root / "examples/paper_lifecycle_config.json"
    try:
        return _state(path, load_config(config))
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _event(kind, identity, at, title, body, now):
    try:
        stamp = datetime.fromisoformat(at)
        if stamp.tzinfo is None or not 0 <= (now - stamp).total_seconds() <= 600:
            return None
    except (ValueError, TypeError, OverflowError):
        return None
    event_id = hashlib.sha256((kind + "|" + identity).encode("utf-8")).hexdigest()
    return {"id": event_id, "at": stamp.astimezone(timezone.utc).isoformat(),
            "title": title, "body": body, "tag": "paper-" + event_id[:20],
            "paper_only": True}


def collect_events(root, now=None):
    """Only recent, saved paper events; no fetched quotes or model claims."""
    now = now or datetime.now(IST)
    root = Path(root)
    result = []
    paper = _paper_state(root)
    order_rows = paper.get("orders") if isinstance(paper.get("orders"), list) else []
    fill_rows = paper.get("events") if isinstance(paper.get("events"), list) else []
    orders = {row.get("id"): row for row in order_rows if isinstance(row, dict)}
    for row in fill_rows[-200:]:
        if not isinstance(row, dict) or row.get("kind") != "SIMULATED_FILL" or \
                row.get("paper_only") is not True:
            continue
        order = orders.get(row.get("order_id")) or {}
        side = "buy" if order.get("side") == "BUY" else "sell" if order.get("side") == "SELL" else None
        if not side or not isinstance(row.get("ticker"), str) or \
                not re.fullmatch(r"[A-Z0-9.\-]{1,24}", row["ticker"]):
            continue
        try:
            identity = json.dumps(row, sort_keys=True, allow_nan=False)
        except (ValueError, TypeError):
            continue
        event = _event("FILL", identity,
                       row.get("at"), "Paper fill recorded",
                       f"Simulated {side} for {row['ticker']}. Review the paper ledger.", now)
        if event:
            result.append(event)
    from .entry_control import control_path, read_control
    control = read_control(control_path(root / "trader/state/paper-lifecycle.json"))
    if control["halted"] and control["changed_at"]:
        event = _event("ENTRY_HALT", control["changed_at"], control["changed_at"],
                       "New paper entries stopped", "Review the entry control and open paper positions.", now)
        if event:
            result.append(event)
    audit = root / "trader/state/data-provider-events.jsonl"
    if audit.is_file():
        with audit.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 200_000))
            tail = stream.read().decode("utf-8", errors="replace")
        for line in tail.splitlines()[-200:]:
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(row, dict):
                continue
            provider = row.get("provider") if row.get("kind") == "provider_failed" else row.get("to")
            if provider not in ("UPSTOX", "FYERS", "NSE", "YAHOO"):
                continue
            if row.get("kind") == "provider_switch":
                kind, title = "PROVIDER_SWITCH", "Paper data provider changed"
            elif row.get("kind") == "provider_failed" and row.get("reason") == "AUTH":
                kind, title = "TOKEN_PROBLEM", "Paper data credential needs attention"
            else:
                continue
            identity = json.dumps([kind, row.get("at"), provider, row.get("ticker"),
                                   row.get("capability")])
            event = _event(kind, identity, row.get("at"), title,
                           f"{provider} data needs review. New paper entries require fresh verified data.", now)
            if event:
                result.append(event)
    cycle = paper.get("last_cycle") or {}
    if isinstance(cycle, dict) and cycle.get("exit_data_unavailable"):
        event = _event("EXIT_DATA", str(cycle.get("at")), cycle.get("at"),
                       "Paper exit data unavailable", "An open paper position could not be checked. Review the dashboard.", now)
        if event:
            result.append(event)
    committee = _read_state(root / "trader/state/ai-committee.json")
    decisions = committee.get("decisions") if isinstance(committee.get("decisions"), list) else []
    for row in decisions[-100:]:
        if not isinstance(row, dict) or row.get("outcome") != "SELECT":
            continue
        ticker = row.get("ticker") if isinstance(row.get("ticker"), str) and \
            re.fullmatch(r"[A-Z0-9.\-]{1,24}", row["ticker"]) else "a candidate"
        event = _event("AI_SELECT", str(row.get("signal_id")) + "|" + str(row.get("decided_at")),
                       row.get("decided_at"), "Paper research selection",
                       f"AI selected {ticker} for paper review only.", now)
        if event:
            result.append(event)
    engine = _read_state(root / "trader/state/market-engine.json")
    signals = engine.get("signals") if isinstance(engine.get("signals"), list) else []
    for row in signals[-100:]:
        if not isinstance(row, dict):
            continue
        ticker = row.get("ticker") if isinstance(row.get("ticker"), str) and \
            re.fullmatch(r"[A-Z0-9.\-]{1,24}", row["ticker"]) else "A symbol"
        event = _event("SCAN", str(row.get("id")), row.get("recorded_at"),
                       "Scanner paper handoff", f"{ticker} awaits AI review.", now)
        if event:
            result.append(event)
    return sorted(result, key=lambda row: row["at"])[-50:]


def deliver_once(root, now=None, send=None):
    """Retry until push service accepts a message; browser tag absorbs crash duplicates."""
    now = now or datetime.now(IST)
    if public_key(root) is None:
        return {"status": "NOT_CONFIGURED", "attempted": 0, "sent": 0}
    if send is None:
        try:
            from pywebpush import webpush, WebPushException
        except ImportError as exc:
            raise PushError("install requirements-web.txt to enable browser push") from exc
        def send(subscription, payload):
            try:
                webpush(subscription_info=subscription, data=json.dumps(payload),
                        vapid_private_key=str(_key_path(root)),
                        vapid_claims={"sub": "https://github.com/Navee569/Day-Trader-INDIA"},
                        ttl=600, timeout=8)
                return "SENT"
            except WebPushException as exc:
                return "EXPIRED" if exc.status_code in (404, 410) else "FAILED"
    # F-08: actively evaluate durable Swing/Positional protective paper risk.
    # Unfilled STOP/TARGET sells are prioritized before informational AI/scans.
    from .protective_notifications import collect_protective_events
    events = collect_protective_events(root, now) + collect_events(root, now)
    attempted = sent = failed = 0
    limit = 10
    with closing(_db(root)) as db:
        subscribers = db.execute("SELECT id, endpoint, p256dh, auth, created_at "
                                 "FROM push_subscriptions").fetchall()
        for identifier, endpoint, p256dh, auth, created_at in subscribers:
            for event in events:
                if attempted >= limit:
                    break
                if event["at"] < created_at or db.execute(
                        "SELECT 1 FROM push_delivery WHERE event_id=? AND subscription_id=?",
                        (event["id"], identifier)).fetchone():
                    continue
                previous = db.execute("SELECT attempted_at,failures FROM push_attempts "
                                      "WHERE event_id=? AND subscription_id=?",
                                      (event["id"], identifier)).fetchone()
                if previous and (now - datetime.fromisoformat(previous[0])).total_seconds() < \
                        min(60 * 2 ** min(previous[1] - 1, 3), 300):
                    continue
                attempted += 1
                try:
                    outcome = send({"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}, event)
                except Exception:
                    # A push-service or crypto failure must not stop paper monitoring.
                    outcome = "FAILED"
                if outcome == "SENT":
                    db.execute("INSERT INTO push_delivery VALUES (?,?,?) ON CONFLICT DO NOTHING",
                               (event["id"], identifier, now.astimezone(timezone.utc).isoformat()))
                    db.execute("DELETE FROM push_attempts WHERE event_id=? AND subscription_id=?",
                               (event["id"], identifier))
                    db.commit()
                    sent += 1
                elif outcome == "EXPIRED":
                    db.execute("DELETE FROM push_subscriptions WHERE id=?", (identifier,))
                    db.execute("DELETE FROM push_delivery WHERE subscription_id=?", (identifier,))
                    db.execute("DELETE FROM push_attempts WHERE subscription_id=?", (identifier,))
                    db.commit()
                    break
                else:
                    failed += 1
                    db.execute("INSERT INTO push_attempts VALUES (?,?,?,1) "
                               "ON CONFLICT(event_id,subscription_id) DO UPDATE SET "
                               "attempted_at=excluded.attempted_at, failures=failures+1",
                               (event["id"], identifier, now.astimezone(timezone.utc).isoformat()))
                    db.commit()
        # Normal informational events expire after 2 days. Preserve critical
        # protective deduplication/attempt evidence for up to 30 days, including
        # service restarts; distinct escalation IDs are sent by age.
        old = (now - timedelta(days=2)).astimezone(timezone.utc).isoformat()
        critical_old = (now - timedelta(days=30)).astimezone(timezone.utc).isoformat()
        db.execute("DELETE FROM push_delivery WHERE sent_at < ? "
                   "AND event_id NOT LIKE 'protective-%'", (old,))
        db.execute("DELETE FROM push_attempts WHERE attempted_at < ? "
                   "AND event_id NOT LIKE 'protective-%'", (old,))
        db.execute("DELETE FROM push_delivery WHERE sent_at < ? "
                   "AND event_id LIKE 'protective-%'", (critical_old,))
        db.execute("DELETE FROM push_attempts WHERE attempted_at < ? "
                   "AND event_id LIKE 'protective-%'", (critical_old,))
        db.commit()
    return {"status": "DELIVERY_FAILED" if failed else "OK",
            "attempted": attempted, "sent": sent, "failed": failed}


def notification_loop(root, stop, interval=30, once=False, event_driven=False):
    while not stop.is_set():
        job = None
        if event_driven:
            from .orchestrator import claim
            job = claim(root, "notifications", lease_seconds=120)
            if job is None:
                if once:
                    return 0
                stop.wait(1)
                continue
        try:
            result = deliver_once(root)
            print(json.dumps({"role": "notifications", "at": datetime.now(timezone.utc).isoformat(),
                              **result, "orders_possible": False}), flush=True)
        except (PushError, OSError, ValueError) as exc:
            result = {"status": "UNAVAILABLE"}
            print(json.dumps({"role": "notifications", "status": "UNAVAILABLE",
                              "reason": type(exc).__name__, "orders_possible": False}), flush=True)
        with closing(_db(root)) as db, db:
            db.execute("INSERT INTO push_worker_health VALUES (1,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET at=excluded.at,status=excluded.status",
                       (datetime.now(timezone.utc).isoformat(), result["status"]))
        if job is not None:
            from .orchestrator import finish
            finish(root, job, result["status"] != "UNAVAILABLE")
        if once:
            return 0 if result["status"] != "UNAVAILABLE" else 2
        if not event_driven:
            stop.wait(interval)
    return 0
