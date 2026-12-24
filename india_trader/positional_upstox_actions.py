"""Read-only Upstox corporate-action evidence for Stage 2.

Upstox documents GET /v2/fundamentals/:isin/corporate-actions, authenticated
with the analytics token. This component conservatively EXCLUDES a stock if
it has any split, bonus, consolidation, rights, demerger, merger or ambiguous
action in the entire required raw daily-history window. It never asserts
that an unadjusted historical price has somehow been adjusted.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from uuid import uuid4

from .core import IST
from .provider_credentials import get_credential
from .intraday_sources import UPSTOX_HEADERS

API_ROOT = "https://api.upstox.com/v2/fundamentals/"
CACHE = Path("trader/state/overnight/actions-evidence")
MAX_BYTES = 200_000
ADJUSTING_WORDS = ("bonus", "split", "consolidat", "rights", "demerg",
                   "merger", "amalgamat", "subdivi", "face value",
                   "capital reduct", "scheme of arrangement")


class ActionUnavailable(ValueError):
    pass


def _date(text):
    if not isinstance(text, str):
        raise ActionUnavailable("CORPORATE_ACTION_DATE_UNKNOWN")
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise ActionUnavailable("CORPORATE_ACTION_DATE_UNKNOWN")


def event_ex_date(row):
    """One strict ex-date interpretation for classification and ratio proof."""
    if not isinstance(row, dict):
        raise ActionUnavailable("UPSTOX_ACTION_INVALID_ROW")
    details = row.get("event_details", [])
    if not isinstance(details, list):
        raise ActionUnavailable("UPSTOX_ACTION_INVALID_DETAILS")
    dates = []
    for item in details:
        if not isinstance(item, dict):
            raise ActionUnavailable("UPSTOX_ACTION_INVALID_DETAILS")
        label = str(item.get("name", "")).lower()
        if "ex " in label or label.startswith("ex-") or (
                "effective" in label and "date" in label):
            dates.append(_date(item.get("value")))
    if dates:
        if len(set(dates)) != 1:
            raise ActionUnavailable("UPSTOX_ACTION_CONFLICTING_EX_DATES")
        return dates[0]
    return _date(row.get("expiry_date"))


def classify(data, isin, first_session, as_of):
    """Return auditable proof. Unknown/relevant capital action blocks BUY.

    Check only the completed-session price history window. Events after
    the as-of day cannot silently modify the past scoring window; they
    remain visible for an explicit next-session event blackout policy.
    """
    if (not isinstance(data, dict) or data.get("status") != "success" or
            not isinstance(data.get("data"), list) or
            not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or
            not isinstance(first_session, date) or
            not isinstance(as_of, date) or first_session > as_of):
        raise ActionUnavailable("UPSTOX_ACTIONS_UNVERIFIED_RESPONSE")
    events = data["data"]
    if len(events) > 1500:
        raise ActionUnavailable("UPSTOX_ACTIONS_OVERSIZED_LIST")
    affected, next_events = [], []
    for row in events:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ActionUnavailable("UPSTOX_ACTION_INVALID_ROW")
        title = row["name"].strip()
        if not 1 <= len(title) <= 200:
            raise ActionUnavailable("UPSTOX_ACTION_INVALID_NAME")
        ex = event_ex_date(row)
        if any(word in title.lower() for word in ADJUSTING_WORDS):
            if first_session <= ex <= as_of:
                affected.append({"name": title, "ex_date": ex.isoformat()})
            elif ex > as_of:
                next_events.append({"name": title, "ex_date": ex.isoformat()})
        elif title.lower() not in ("dividend", "interest", "agm",
                                    "board meeting", "other"):
            # Unknown events may change the share-count or raw price base.
            if first_session <= ex <= as_of:
                affected.append({"name": title, "ex_date": ex.isoformat(),
                                 "unknown_type": True})
    affected.sort(key=lambda r: (r["ex_date"], r["name"]))
    next_events.sort(key=lambda r: (r["ex_date"], r["name"]))
    return {"isin": isin, "adjusted_prices_verified": not affected,
            "identity_adjustment_only": not affected,
            "events_requiring_rebuild": affected,
            "future_price_actions": next_events,
            "source": API_ROOT + isin + "/corporate-actions",
            "provider": "UPSTOX",
            "response_sha256": hashlib.sha256(
                json.dumps(data, sort_keys=True,
                           allow_nan=False).encode()).hexdigest(),
            "paper_only": True, "orders_possible": False}


def _download(isin, token, *, opener=None):
    if not re.fullmatch(r"IN[A-Z0-9]{10}", isin):
        raise ActionUnavailable("UPSTOX_ACTION_INVALID_ISIN")
    if not token or any(c.isspace() for c in token):
        raise ActionUnavailable("UPSTOX_ACTION_TOKEN_UNAVAILABLE")
    url = API_ROOT + isin + "/corporate-actions"
    request = urllib.request.Request(
        url, headers={**UPSTOX_HEADERS,
                      "Authorization": "Bearer " + token})
    fetch = opener or urllib.request.urlopen
    try:
        with fetch(request, timeout=18) as reply:
            raw = reply.read(MAX_BYTES + 1)
            final_url = reply.geturl()
    except (OSError, TimeoutError, ValueError) as exc:
        raise ActionUnavailable("UPSTOX_CORPORATE_ACTION_PROVIDER_UNAVAILABLE") from exc
    if final_url != url or not 12 <= len(raw) <= MAX_BYTES:
        raise ActionUnavailable("UPSTOX_CORPORATE_ACTION_UNTRUSTED_REPLY")
    try:
        return json.loads(raw)
    except (UnicodeError, TypeError, ValueError) as exc:
        raise ActionUnavailable("UPSTOX_CORPORATE_ACTION_INVALID_JSON") from exc


def _atomic_once(path, record):
    if path.is_symlink():
        raise ActionUnavailable("CORPORATE_ACTION_CACHE_SYMLINK")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(record, sort_keys=True,
                      allow_nan=False) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ActionUnavailable("CORPORATE_ACTION_CACHE_OVERSIZE")
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_file() or path.is_symlink():
            raise ActionUnavailable("CORPORATE_ACTION_EVIDENCE_ALREADY_EXISTS")
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def one(root, ticker, isin, first_session, as_of, *, token, opener=None):
    if not re.fullmatch(r"[A-Z0-9_.&-]+\.NS", ticker):
        raise ActionUnavailable("UPSTOX_ACTION_INVALID_SYMBOL")
    cache = Path(root) / CACHE / as_of.isoformat() / (ticker + ".json")
    if cache.is_symlink():
        raise ActionUnavailable("CORPORATE_ACTION_CACHE_SYMLINK")
    if cache.is_file():
        try:
            item = json.loads(cache.read_text(encoding="utf-8"))
            if (item.get("isin") == isin and item.get("as_of") == as_of.isoformat()
                    and item.get("first_session") == first_session.isoformat()
                    and item.get("provider") == "UPSTOX"
                    and type(item.get("adjusted_prices_verified")) is bool):
                return item
        except (OSError, UnicodeError, TypeError, ValueError) as exc:
            raise ActionUnavailable(
                "CORPORATE_ACTION_EVIDENCE_UNREADABLE_REQUIRES_REVIEW") from exc
        raise ActionUnavailable(
            "CORPORATE_ACTION_EVIDENCE_MISMATCH_REQUIRES_REVIEW")
    doc = classify(_download(isin, token, opener=opener),
                   isin, first_session, as_of)
    doc.update({"as_of": as_of.isoformat(),
                "first_session": first_session.isoformat(),
                "ticker": ticker})
    _atomic_once(cache, doc)
    return doc


def all_members(root, members, first_session, as_of, *, token=None,
                opener=None, workers=4):
    """Bounded concurrency, per-ticker restart cache, no incomplete good flags."""
    access = token if token is not None else get_credential("UPSTOX_ANALYTICS_TOKEN")
    if not access:
        raise ActionUnavailable("READ_ONLY_UPSTOX_ACTIONS_TOKEN_REQUIRED")
    if not 1 <= workers <= 6:
        raise ActionUnavailable("ACTION_FETCH_WORKERS_OUT_OF_BOUNDS")
    output, errors = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, root, ticker, isin, first_session, as_of,
                               token=access, opener=opener): ticker
                   for ticker, isin in sorted(members.items())}
        for future in as_completed(futures):
            name = futures[future]
            try:
                output[name] = future.result()
            except (ActionUnavailable, ValueError, OSError, KeyError,
                    TypeError) as exc:
                errors[name] = type(exc).__name__
    return {"as_of": as_of.isoformat(), "stocks": output,
            "missing": errors, "complete": not errors,
            "source": "https://upstox.com/developer/api-documentation/get-corporate-actions/",
            "paper_only": True, "orders_possible": False}
