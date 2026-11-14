"""Gemini ORB macro-day and adjacent midweek NSE holiday BUY restrictions.

Official RBI Monetary Policy Committee 2026-27 dates: RBI's 23 March 2026
release "Meeting Schedule of the Monetary Policy Committee for 2026-2027"
https://www.rbi.org.in/scripts/FS_PressRelease.aspx?prid=62422
This is source-pinned schedule data, NOT a provider-guaranteed calendar of
extraordinary unscheduled RBI meetings. The user must update the calendar
when a new fiscal year is published. Until then, source scope fails closed.

The 2027 Union Budget date is not verified here; no default of "Feb 1" is
silently assumed. A conservative 24 Jan–7 Feb window denies BUYs until a
specific official, reviewed publication is supplied in a bounded local file.
OUTSIDE that ambiguous window, missing Budget news is not falsely framed as
official event evidence.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from .core import IST
from .market_scanner import trading_day

RBI_SOURCE = "https://www.rbi.org.in/scripts/FS_PressRelease.aspx?prid=62422"
RBI_MPC = frozenset(
    date(y, m, d)
    for y, m, a, b in (
        (2026, 4, 6, 8), (2026, 6, 3, 5),
        (2026, 8, 3, 5), (2026, 10, 5, 7),
        (2026, 12, 2, 4), (2027, 2, 3, 5)
    ) for d in range(a, b+1))
RBI_PUBLISHED_THROUGH = date(2027, 2, 5)
BUDGET = Path("trader/state/intraday-official-budget-calendar.json")
MAX_BUDGET_FILE = 30_000


class MacroBlackoutError(ValueError):
    pass


def _official_budget(root, day, now):
    """Only reviewed, official published dates; never extrapolate February 1."""
    path = Path(root) / BUDGET
    if path.is_symlink() or not path.is_file() or (
            path.stat().st_size > MAX_BUDGET_FILE):
        raise MacroBlackoutError("UNION_BUDGET_OFFICIAL_DATE_UNVERIFIED")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(doc["reviewed_at"])
        published = date.fromisoformat(doc["published_budget_date"])
        uri = urlsplit(doc["official_source_url"])
        if (at.tzinfo is None or at.utcoffset() is None or
                at.astimezone(IST) > now or
                not date(day.year, 1, 15) <= published <= date(day.year, 2, 15)
                or uri.scheme != "https" or
                uri.hostname not in (
                    "www.indiabudget.gov.in", "indiabudget.gov.in",
                    "pib.gov.in", "www.pib.gov.in") or
                uri.username or uri.password or doc.get("budget_year") != day.year or
                doc.get("reviewed_by_operator") is not True or
                not isinstance(doc.get("official_sha256"), str) or
                len(doc["official_sha256"]) != 64):
            raise ValueError("INVALID_BUDGET_SOURCE")
        return published, {"official_source_url": doc["official_source_url"],
                           "sha256": doc["official_sha256"],
                           "reviewed_at": at.isoformat()}
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise MacroBlackoutError("UNION_BUDGET_OFFICIAL_DATE_UNVERIFIED") from exc


def entry_clear(day, *, root, now):
    """Evaluate read-only restrictions independent of ANY exit or quote path."""
    if (not isinstance(day, date) or isinstance(day, datetime) or
            now.tzinfo is None or now.utcoffset() is None):
        raise MacroBlackoutError("ORB_MACRO_CLOCK_OR_DATE_UNVERIFIED")
    at = now.astimezone(IST)
    if day != at.date():
        raise MacroBlackoutError("ORB_MACRO_NONCURRENT_SESSION")
    if day > RBI_PUBLISHED_THROUGH:
        raise MacroBlackoutError("RBI_NEXT_FISCAL_YEAR_MPC_SOURCE_UNVERIFIED")
    if day in RBI_MPC:
        raise MacroBlackoutError("ORB_RBI_MPC_POLICY_DAY")
    # February Budget date for 2027 or following years must come from a
    # published government source. Until available, block the conservative
    # event window without inventing a date.
    budget_window = (date(day.year, 1, 24) <= day <=
                     date(day.year, 2, 7))
    budget_source = None
    if budget_window:
        budget_day, budget_source = _official_budget(root, day, at)
        if day == budget_day:
            raise MacroBlackoutError("ORB_UNION_BUDGET_DAY")
        if abs((day-budget_day).days) <= 1:
            raise MacroBlackoutError("ORB_UNION_BUDGET_ADJACENT_DAY")
    holidays = []
    for neighbor in (day-timedelta(days=1), day+timedelta(days=1)):
        # Weekend adjacency is not a midweek exchange holiday. The exchange
        # must positively attest the neighbor's date (or known holiday).
        if neighbor.weekday() >= 5:
            continue
        valid, reason = trading_day(neighbor, root=root, now=at)
        if valid:
            continue
        explanation = str(reason).lower()
        if any(word in explanation for word in (
                "not verified", "unverified", "unavailable", "unknown")):
            raise MacroBlackoutError("ORB_ADJACENT_EXCHANGE_CALENDAR_UNVERIFIED")
        if "nse holiday:" in explanation or "nse closed:" in explanation:
            holidays.append({"date": neighbor.isoformat(), "reason": str(reason)})
    if holidays:
        raise MacroBlackoutError("ORB_ADJACENT_MIDWEEK_NSE_HOLIDAY")
    return {
        "status": "CLEAR_FOR_ENTRY_RESEARCH",
        "date": day.isoformat(), "rbi_source": RBI_SOURCE,
        "rbi_published_through": RBI_PUBLISHED_THROUGH.isoformat(),
        "budget_source": budget_source,
        "adjacent_midweek_holiday_checked": True,
        "paper_only": True, "orders_possible": False,
    }
