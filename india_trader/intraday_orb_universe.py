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
HISTORY = Path("trader/state/intraday-gemini-preselect-attempts")
MAX_FAILURE_DETAILS = 32


def _digest(names):
    return hashlib.sha256("\n".join(sorted(names)).encode()).hexdigest()


def _write_report(path, raw, *, immutable=False):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ORBGeminiError("ORB_NIGHTLY_RESEARCH_SYMLINK")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary basename short. Windows test and user-data roots can
    # already be long, and appending another UUID to the report name can exceed
    # the platform path limit before the atomic publish step.
    stream = None
    for _ in range(8):
        temp = path.with_name(".p" + uuid4().hex[:12] + ".tmp")
        try:
            stream = temp.open("xb")
            break
        except FileExistsError:
            continue
    if stream is None:
        raise ORBGeminiError("ORB_RESEARCH_TEMP_COLLISION")
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ORBGeminiError("ORB_NIGHTLY_RESEARCH_SYMLINK")
        if immutable:
            if os.name == "nt":
                # Windows rename is atomic within the directory and fails if
                # the immutable destination already exists. Some Windows
                # accounts cannot create hard links in their temp sandbox.
                os.rename(temp, path)
            else:
                os.link(temp, path)  # publish complete bytes without replacing history
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _atomic(root, result):
    raw = (json.dumps(result, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ORBGeminiError("ORB_RESEARCH_FILE_OVERSIZED")
    day = result.get("research_date")
    day = date.fromisoformat(day).isoformat() if day else "unscoped"
    # Preserve every completed/blocked attempt, including repeated runs for
    # the same source date. Archives are bounded per file and never authorize
    # entries; only the separately validated latest report is consumed.
    archive = Path(root) / HISTORY / day / (uuid4().hex + ".json")
    _write_report(archive, raw, immutable=True)
    _write_report(Path(root) / FILE, raw)


def _failure(exc, doc=None):
    from .failure_diagnostics import exception_details, encode
    details = exception_details(exc, "ORB_PRESELECTION")
    if isinstance(doc, dict) and isinstance(doc.get("attempts"), list):
        details["provider_attempts"] = doc["attempts"][:6]
    return json.loads(encode({"failure": details}))["failure"]


def _history_summary(doc):
    if not isinstance(doc, dict):
        return {"provider": "UNVERIFIED", "bars": 0}
    result = {"provider": (doc.get("provider") if doc.get("provider") in
              ("UPSTOX", "FYERS", "NSE", "YAHOO", "NSE+YAHOO") else "UNVERIFIED")}
    attempts = doc.get("attempts")
    if isinstance(attempts, list) and attempts:
        from .failure_diagnostics import encode
        bounded = [{k: row[k] for k in ("source", "status", "reason") if k in row}
                   for row in attempts[:6] if isinstance(row, dict)]
        result["provider_attempts"] = json.loads(encode({"failure": {
            "provider_attempts": bounded}}))["failure"]["provider_attempts"]
    bars = doc.get("bars")
    result["bars"] = len(bars) if isinstance(bars, list) else 0
    if isinstance(bars, list):
        try:
            result["history_sha256"] = hashlib.sha256(json.dumps(
                bars, sort_keys=True, allow_nan=False).encode()).hexdigest()
        except (TypeError, ValueError, OverflowError):
            pass  # the original candidate validator diagnoses invalid bars
    return result


def attempt(root, as_of, *, now=None, **kwargs):
    """Persist safe whole-attempt failures too; never leave a stale READY view."""
    started = datetime.now(IST) if now is None else now.astimezone(IST)
    try:
        return research(root, as_of, now=now, **kwargs)
    except (ORBGeminiError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        failure = _failure(exc)
        finished = datetime.now(IST) if now is None else started
        result = {
            "schema": 1, "status": "BLOCKED", "profile": PROFILE,
            "paper_only": True, "orders_possible": False,
            "research_date": (as_of.isoformat() if isinstance(as_of, date)
                              and not isinstance(as_of, datetime) else None),
            "entry_date": None,  # do not guess a session when prerequisites failed
            "started_at": started.isoformat(), "generated_at": finished.isoformat(),
            "reason": failure["reason"], "failure": failure, "watchlist": [],
        }
        _atomic(root, result)
        return result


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
    # Recovery reuses hash-verified, dated NSE archives and dual-source action
    # proof. It never makes Yahoo/mixed data official or fabricates old bars.
    daily = fetcher or partial(source.fetch_daily_history,
                               allow_short_history=True, recover_nse=True)
    verified = eligibility if eligibility is not None else (
        load_eligibility(root, as_of, members, now=clock))
    # Keep deterministic clocks supplied by a test/replay, but let the live
    # event collector take a fresh clock. The session watcher writes its proof
    # concurrently, so reusing the scan-start clock can make a newer valid
    # proof look future-dated and block the otherwise verified current session.
    scheduled = events if events is not None else (
        collect_events(root, as_of, sorted(members), entry_day=day, now=now))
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
    failures, histories = {}, {}
    for ticker in sorted(members):
        doc = None
        try:
            doc = daily(ticker, as_of)
            histories[ticker] = _history_summary(doc)
            if isinstance(doc, dict) and doc.get("source") == (
                    "DATED_NSE_RAW_DUAL_SOURCE_PRICE_HISTORY"):
                # A recovery can publish proof after the initial audit load.
                # Re-read through the existing provenance validator rather
                # than deriving positive eligibility flags from a source label.
                if eligibility is None and verified[ticker].get(
                        "price_history_sha256") != doc.get("source_history_sha256"):
                    visible_at = datetime.now(IST) if now is None else clock
                    refreshed = load_eligibility(root, as_of, members, now=visible_at)
                    if not isinstance(refreshed, dict) or set(refreshed) != set(members):
                        raise ORBGeminiError("ORB_DAILY_RECOVERY_ELIGIBILITY_UNAVAILABLE")
                    verified = refreshed
                proof = verified[ticker]
                if (proof.get("_verified_adjusted_ticker") != ticker or
                        not isinstance(proof.get("_verified_adjusted_history"), list) or
                        not isinstance(doc.get("source_history_sha256"), str) or
                        histories[ticker].get("history_sha256") != doc["source_history_sha256"] or
                        proof.get("price_history_sha256") != doc["source_history_sha256"]):
                    raise ORBGeminiError("ORB_DAILY_RECOVERY_PROOF_MISMATCH")
            row = daily_candidate(
                ticker, doc, as_of, verified[ticker],
                scheduled["stocks"][ticker],
                expected_sessions=market["last_51_sessions"])
            qualified.append(row)
        except ORBGeminiError as exc:
            failure = _failure(exc, doc)
            reason = failure["reason"]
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
                "ORB_DAILY_RECOVERY_ELIGIBILITY_UNAVAILABLE",
                "ORB_DAILY_RECOVERY_PROOF_MISMATCH",
            )
            if str(exc).startswith(missing_prefixes):
                missing[ticker] = reason
                if len(failures) < MAX_FAILURE_DETAILS:
                    failures[ticker] = failure
            else:
                excluded[ticker] = reason
        except (KeyError, ValueError, TypeError, OSError, IndexError) as exc:
            failure = _failure(exc, doc)
            missing[ticker] = failure["reason"]
            if len(failures) < MAX_FAILURE_DETAILS:
                failures[ticker] = failure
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
        "started_at": clock.isoformat(),
        "generated_at": (datetime.now(IST) if now is None else clock).isoformat(),
        "index_sha256": _digest(members),
        "market": market, "coverage": coverage,
        "watchlist": selected if not missing else [],
        "exclusions": excluded, "source_failures": missing,
        "source_failure_details": failures,
        "source_failure_details_truncated": len(missing) > len(failures),
        "history_sources": histories,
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
            result = attempt(args.root, cursor)
            print(json.dumps({
                "status": result["status"], "entry_date": result["entry_date"],
                "research_date": result["research_date"],
                "coverage": result.get("coverage"), "paper_only": True,
                **({"reason": result["reason"], "failure": result["failure"]}
                   if result.get("failure") else {}),
            }), flush=True)
        except (ORBGeminiError, OSError, ValueError, KeyError, TypeError) as exc:
            print(json.dumps({"status": "BLOCKED",
                              "reason": _failure(exc)["reason"],
                              "failure": _failure(exc),
                              "paper_only": True}), flush=True)
        if args.command == "once":
            return 0 if "result" in locals() and result["status"] == "READY" else 2
        clocktime.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
