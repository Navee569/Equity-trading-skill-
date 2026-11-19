"""Stage 4: complete Nifty 500 EOD research for next-session intraday ORB.

Runs as an independent, read-only market-data worker. It creates a versioned
25-stock research selection, never a paper order or quote subscription.
Incomplete membership, benchmark/VIX, date-scoped surveillance or event
history produces a BLOCKED report, not a guessed shortlist. No NSE-EQ
universe and no Yahoo feed grants an entry.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import time as clocktime
from uuid import uuid4

from .core import IST
from .market_scanner import trading_day
from .market_data_manager import MarketDataManager
from .nifty500_universe import current_nifty500_master
from .positional_eligibility import load as load_eligibility
from .swing_entry_session import first_session
from .swing_nse_events import collect as collect_events
from .orb_gemini import ORBGeminiError, benchmark, daily_candidate, PROFILE

FILE = Path("trader/state/intraday-gemini-preselect.json")
MAX_BYTES = 512_000


def _digest(names):
    return hashlib.sha256("\n".join(sorted(names)).encode()).hexdigest()


def _atomic(root, result):
    path = Path(root) / FILE
    if path.is_symlink():
        raise ORBGeminiError("ORB_NIGHTLY_RESEARCH_SYMLINK")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(result, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ORBGeminiError("ORB_RESEARCH_FILE_OVERSIZED")
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def research(root, as_of, *, now=None, manager=None, fetcher=None,
             memberships=None, eligibility=None, events=None):
    clock = datetime.now(IST) if now is None else now.astimezone(IST)
    if (not isinstance(as_of, date) or isinstance(as_of, datetime) or
            clock < datetime.combine(as_of, time(18, 0), IST) or
            as_of > clock.date() or
            not trading_day(as_of, now=clock, root=root)[0]):
        raise ORBGeminiError("ORB_RESEARCH_MUST_USE_COMPLETED_NSE_EOD")
    members = memberships if memberships is not None else (
        current_nifty500_master(root, now=clock))
    if (not isinstance(members, dict) or
            not 495 <= len(members) <= 510 or
            any(not t.endswith(".NS") for t in members)):
        raise ORBGeminiError("ORB_REQUIRES_FULL_OFFICIAL_NIFTY500")
    day = first_session(as_of, now=(datetime.now(IST) if now is None else clock), root=root)
    if manager is None:
        from .overnight_universe import _refresh_credentials
        _refresh_credentials(root, clock)
    source = manager or MarketDataManager(now=clock, root=root)
    # Obtain genuine shorter histories too; the ORB-specific validator still
    # requires all 51 aligned sessions and all independent eligibility proof.
    daily = fetcher or partial(source.fetch_daily_history, allow_short_history=True)
    verified = eligibility if eligibility is not None else (
        load_eligibility(root, as_of, members, now=clock))
    scheduled = events if events is not None else (
        collect_events(root, as_of, sorted(members), entry_day=day, now=clock))
    if (not isinstance(verified, dict) or
            set(verified) != set(members) or
            not isinstance(scheduled, dict) or
            set(scheduled.get("stocks", {})) != set(members)):
        raise ORBGeminiError("ORB_FULL_ELIGIBILITY_AND_EVENT_COVERAGE_REQUIRED")
    index = daily("^NIFTY500", as_of)
    vix = daily("^INDIAVIX", as_of)
    if index.get("provider") != "UPSTOX" or vix.get("provider") != "UPSTOX":
        raise ORBGeminiError("ORB_VERIFIED_UPSTOX_NIFTY500_VIX_REQUIRED")
    market = benchmark(as_of, index, vix)
    qualified, excluded, missing = [], {}, {}
    for ticker in sorted(members):
        try:
            doc = daily(ticker, as_of)
            row = daily_candidate(
                ticker, doc, as_of, verified[ticker],
                scheduled["stocks"][ticker],
                expected_sessions=market["last_51_sessions"])
            qualified.append(row)
        except ORBGeminiError as exc:
            reason = str(exc)
            # A source outage, malformed/misaligned bar, or incomplete
            # history is NOT a legitimate low-quality stock exclusion.
            # Never report 500 checked/complete if one source was missing.
            missing_prefixes = (
                "ORB_OFFICIAL_DAILY_HISTORY_UNAVAILABLE",
                "ORB_DAILY_PRICE_PROOF_INVALID",
                "ORB_MALFORMED_DAILY_BAR",
                "ORB_DAILY_OHLCV_INVALID",
                "ORB_DAILY_HISTORY_SESSION_ALIGNMENT_FAILED",
                "ORB_DAILY_STOCK_BENCHMARK_SESSION_MISMATCH",
            )
            if reason.startswith(missing_prefixes):
                missing[ticker] = reason
            else:
                excluded[ticker] = reason
        except (KeyError, ValueError, TypeError, OSError, IndexError) as exc:
            missing[ticker] = type(exc).__name__
    selected = sorted(qualified, key=lambda r: (
        -r["prior_day_relative_volume"], r["ticker"]))[:25]
    coverage = {"universe": len(members), "checked": len(members),
                "qualified": len(qualified), "excluded": len(excluded),
                "source_failures": len(missing), "selected": len(selected)}
    outcome = (
        "DATA_INCOMPLETE" if missing else
        "READY" if selected else "NO_ELIGIBLE_STOCKS")
    result = {
        "schema": 1, "status": outcome,
        "profile": PROFILE, "paper_only": True, "orders_possible": False,
        "research_date": as_of.isoformat(), "entry_date": day.isoformat(),
        "generated_at": clock.isoformat(), "index_sha256": _digest(members),
        "market": market, "coverage": coverage,
        "watchlist": selected if not missing else [],
        "exclusions": excluded, "source_failures": missing,
        "events_sources": scheduled["sources"],
    }
    _atomic(root, result)
    return result


def load(root, when, members):
    path = Path(root) / FILE
    if path.is_symlink() or not path.is_file() or (
            path.stat().st_size > MAX_BYTES):
        raise ORBGeminiError("ORB_PREMARKET_WATCHLIST_MISSING")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(report["generated_at"])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("NAIVE_GENERATION")
        clock = when.astimezone(IST)
        if (report.get("schema") != 1 or
                report.get("status") != "READY" or
                report.get("profile") != PROFILE or
                report.get("orders_possible") is not False or
                report.get("entry_date") != clock.date().isoformat() or
                stamp.astimezone(IST) > clock or
                report.get("index_sha256") != _digest(members) or
                not isinstance(report.get("watchlist"), list) or
                not 1 <= len(report["watchlist"]) <= 25 or
                report.get("coverage", {}).get("universe") != len(members) or
                report["coverage"].get("source_failures") != 0 or
                report["coverage"].get("checked") != len(members)):
            raise ValueError("WATCHLIST_NOT_VERIFIED")
        names = [r["ticker"] for r in report["watchlist"]]
        if (len(names) != len(set(names)) or
                any(t not in members for t in names) or
                any(row.get("strategy_version") != PROFILE or
                    row.get("nse_event_clear") is not True
                    for row in report["watchlist"])):
            raise ValueError("WATCHLIST_NOT_NIFTY500_VERIFIED")
        return report
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise ORBGeminiError("ORB_STALE_OR_CORRUPT_PRESELECTION") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Stage4 complete Nifty500 paper-only EOD ORB preselection")
    parser.add_argument("command", choices=("once", "run", "status"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--interval", type=int, default=600)
    args = parser.parse_args(argv)
    if not 60 <= args.interval <= 3600:
        parser.error("ORB research interval must be 60..3600 seconds")
    if args.command == "status":
        path = Path(args.root) / FILE
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            print(json.dumps({k: report.get(k) for k in (
                "status", "profile", "research_date", "entry_date",
                "generated_at", "coverage", "paper_only")}, sort_keys=True))
            return 0 if report["status"] == "READY" else 2
        except (OSError, ValueError, TypeError, KeyError):
            print('{"status":"ORB_RESEARCH_UNAVAILABLE"}')
            return 2
    while True:
        at = datetime.now(IST)
        cursor = at.date()
        # Allow past five dates for weekends/known exchange holidays; never
        # use a future, partial, or unverified cash-day EOD.
        for _ in range(7):
            if (trading_day(cursor, now=at, root=args.root)[0] and
                    at >= datetime.combine(cursor, time(18, 0), IST)):
                break
            cursor -= timedelta(days=1)
        try:
            result = research(args.root, cursor)
            print(json.dumps({
                "status": result["status"], "entry_date": result["entry_date"],
                "coverage": result["coverage"], "paper_only": True,
            }), flush=True)
        except (ORBGeminiError, OSError, ValueError, KeyError, TypeError) as exc:
            print(json.dumps({"status": "BLOCKED",
                              "reason": type(exc).__name__,
                              "paper_only": True}), flush=True)
        if args.command == "once":
            return 0 if "result" in locals() and result["status"] == "READY" else 2
        clocktime.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
