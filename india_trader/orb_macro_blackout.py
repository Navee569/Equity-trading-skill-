"""Gemini ORB macro-day and adjacent midweek NSE holiday BUY restrictions.

Official RBI Monetary Policy Committee 2026-27 dates: RBI's 23 March 2026
release "Meeting Schedule of the Monetary Policy Committee for 2026-2027"
https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422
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

RBI_SOURCE = "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422"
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
MACRO_SOURCE_CACHE = Path("trader/state/intraday-official-macro-calendar.json")
MAX_MACRO_CACHE = 65_000


class MacroBlackoutError(ValueError):
    pass


def _official_schedule(root, day, now):
    """Use annual official-source cache; never assume RBI dates indefinitely.

    Only a separate bounded updater fetches RBI pages. This trading gate
    reads cached verified-source metadata offline and cannot authorize
    external network I/O from an order decision.
    """
    from .macro_schedule_review import pending_review
    from .orb_macro_official_sync import OfficialMacroError
    fiscal=day.year if day.month>=4 else day.year-1
    try:
        pending=pending_review(root,fiscal,now)
    except OfficialMacroError as exc:
        raise MacroBlackoutError(str(exc)) from exc
    if pending is not None:
        raise MacroBlackoutError('RBI_PUBLISHED_MEETING_SCHEDULE_CHANGED_REQUIRES_REVIEW')
    path=Path(root)/MACRO_SOURCE_CACHE
    if not path.exists():
        return None
    if (path.is_symlink() or any(part.is_symlink() for part in path.parents) or
            not path.is_file() or
            not 0 < path.stat().st_size <= MAX_MACRO_CACHE):
        raise MacroBlackoutError("RBI_OFFICIAL_MACRO_CACHE_UNVERIFIABLE")
    try:
        doc=json.loads(path.read_text(encoding="utf8"))
        if (not isinstance(doc,dict) or set(doc)!={
                "schema","mode","rbi_schedules","budget_dates","refreshed_at"} or
                doc["schema"]!=1 or doc["mode"]!="PAPER_ONLY" or
                not isinstance(doc["rbi_schedules"],dict) or
                not isinstance(doc["budget_dates"],dict)):
            raise ValueError("bad macro source schema")
        seen=datetime.fromisoformat(doc["refreshed_at"])
        if seen.tzinfo is None or seen.utcoffset() is None or seen>now:
            raise ValueError("bad refresh clock")
        fiscal=day.year if day.month>=4 else day.year-1
        rbi=doc["rbi_schedules"].get(str(fiscal))
        if rbi is None:
            return {"rbi":None,"budget":doc["budget_dates"].get(str(day.year))}
        dates=[date.fromisoformat(x) for x in rbi["meeting_dates"]]
        source=urlsplit(rbi["source_url"])
        from .orb_macro_official_sync import RBI_HOSTS, HASH
        if (rbi.get("fiscal_year")!=fiscal or
                source.scheme!="https" or source.hostname not in RBI_HOSTS or
                source.username or source.password or
                not HASH.fullmatch(rbi.get("source_sha256","")) or
                not isinstance(rbi.get("meeting_dates"),list) or
                len(dates) not in (18,19,20,21,22,23,24) or
                dates!=sorted(set(dates)) or
                dates[0]<date(fiscal,4,1) or
                dates[-1]>date(fiscal+1,3,31) or
                rbi.get("published_through")!=dates[-1].isoformat() or
                datetime.fromisoformat(rbi["observed_at"])>now):
            raise ValueError("unverified fiscal schedule")
        from .macro_schedule_review import validate_rbi_record, EVIDENCE_ROOT, safe
        validate_rbi_record(rbi,now)
        if 'original_source_archived' in rbi:
            if type(rbi['original_source_archived']) is not bool:
                raise ValueError('invalid original-source flag')
            if rbi['original_source_archived']:
                original=safe(Path(root)/EVIDENCE_ROOT/(rbi['source_sha256']+'.html'))
                from .orb_macro_official_sync import MAX_HTML_BYTES
                if (not original.is_file() or not 500<original.stat().st_size<=MAX_HTML_BYTES or
                        hashlib.sha256(original.read_bytes()).hexdigest()!=rbi['source_sha256']):
                    raise ValueError('original RBI source unavailable or changed')
        return {"rbi":rbi,"budget":doc["budget_dates"].get(str(day.year))}
    except (OSError,ValueError,TypeError,KeyError,UnicodeError) as exc:
        raise MacroBlackoutError("RBI_OFFICIAL_MACRO_CACHE_UNVERIFIABLE") from exc


def _official_budget_from_cache(source, day, now):
    if not isinstance(source,dict):
        raise MacroBlackoutError("UNION_BUDGET_OFFICIAL_DATE_UNVERIFIED")
    try:
        parsed=date.fromisoformat(source["published_budget_date"])
        observed=datetime.fromisoformat(source["reviewed_at"])
        uri=urlsplit(source["official_source_url"])
        from .orb_macro_official_sync import BUDGET_HOSTS, HASH
        if (parsed.year!=day.year or
                not date(day.year,1,15)<=parsed<=date(day.year,2,15) or
                observed.tzinfo is None or observed.utcoffset() is None or
                observed>now or uri.scheme!="https" or
                uri.hostname not in BUDGET_HOSTS or
                uri.username or uri.password or
                source.get("source_type")!=
                "PUBLISHED_GOVERNMENT_PRESENTATION_ANNOUNCEMENT" or
                not HASH.fullmatch(source.get("official_sha256",""))):
            raise ValueError("unverified budget cache")
        return parsed,{"official_source_url":source["official_source_url"],
                       "sha256":source["official_sha256"],
                       "reviewed_at":observed.isoformat()}
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise MacroBlackoutError("UNION_BUDGET_OFFICIAL_DATE_UNVERIFIED") from exc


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
    cache=_official_schedule(root,day,at)
    if cache is not None and cache["rbi"] is not None:
        official=cache["rbi"]
        official_dates={date.fromisoformat(text)
                        for text in official["meeting_dates"]}
        cutoff=date.fromisoformat(official["published_through"])
        if day>cutoff:
            raise MacroBlackoutError("RBI_NEXT_FISCAL_YEAR_MPC_SOURCE_UNVERIFIED")
        rbi_source=official["source_url"]
    elif day<=RBI_PUBLISHED_THROUGH:
        # Explicit initial 2026–27 RBI release, never reused beyond it.
        official_dates=RBI_MPC
        cutoff=RBI_PUBLISHED_THROUGH
        rbi_source=RBI_SOURCE
    else:
        raise MacroBlackoutError("RBI_NEXT_FISCAL_YEAR_MPC_SOURCE_UNVERIFIED")
    if day in official_dates:
        raise MacroBlackoutError("ORB_RBI_MPC_POLICY_DAY")
    # February Budget date for 2027 or following years must come from a
    # published government source. Until available, block the conservative
    # event window without inventing a date.
    budget_window = (date(day.year, 1, 24) <= day <=
                     date(day.year, 2, 7))
    budget_source = None
    if budget_window:
        if cache is not None and cache["budget"] is not None:
            budget_day,budget_source=_official_budget_from_cache(
                cache["budget"],day,at)
        else:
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
        "date": day.isoformat(), "rbi_source": rbi_source,
        "rbi_published_through": cutoff.isoformat(),
        "budget_source": budget_source,
        "adjacent_midweek_holiday_checked": True,
        "paper_only": True, "orders_possible": False,
    }
