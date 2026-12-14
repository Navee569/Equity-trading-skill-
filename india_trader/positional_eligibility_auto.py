"""Stage 2 automated audited Nifty 500 eligibility artifact builder.

Combines official same-day constituent/industry classification; the NSE
REG1 regulatory report; 126 dated NSE price-band/bhavcopy sessions; and
authenticated read-only Upstox corporate-action events. Every constituent
is written, including excluded/unavailable members. No guessed safe flags,
live orders, ledger edits, historical price adjustment or Yahoo fallback.

Initial circuit archive backfill can be long. Per-day SHA256 snapshots are
durable so a restart resumes missing days. Operator should run this separately
from time-sensitive order execution (and regularly after final NSE EOD).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, time
import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from .core import IST
from .provider_credentials import FIELDS, EXPIRY_FIELDS, resolve_credentials
from .nifty500_universe import current_nifty500_master, verified_industries
from .market_data_manager import MarketDataManager
from .positional_eligibility import load as load_eligibility, audit_path
from .positional_momentum import _bars
from . import positional_nse_surveillance as surveillance
from . import positional_nse_circuits as circuits
from . import positional_upstox_actions as actions
from . import positional_nse_actions as nse_actions
from . import positional_upstox_sectors as sectors

DEST = Path("trader/state/overnight/eligibility")
MAX_BYTES = 2_000_000
_CREDENTIAL_NAMES = {name for fields in FIELDS.values() for name in fields} | set(EXPIRY_FIELDS.values())
_BASE_CREDENTIAL_ENV = {name: os.environ[name] for name in _CREDENTIAL_NAMES if name in os.environ}


def _refresh_credentials(root, now):
    """Refresh private data keys on each attempt, without retaining expired keys.

    Match the overnight worker: mounted secrets take precedence, then original
    process credentials, then the dashboard store under this worker's root.
    Never feed previously resolved dashboard/mount values back as environment
    overrides: removal, rotation and expiry must take effect on the next try.
    """
    base = {name: value for name, value in os.environ.items()
            if name not in _CREDENTIAL_NAMES}
    base.update(_BASE_CREDENTIAL_ENV)
    selected = resolve_credentials(root, environ=base,
                                   compose_dir="/run/secrets", now=now)
    for name in _CREDENTIAL_NAMES:
        os.environ.pop(name, None)
    os.environ.update(selected)
    return selected.get("UPSTOX_ANALYTICS_TOKEN", "")


class AutoEligibilityError(ValueError):
    pass


def _clock(now):
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None:
        raise AutoEligibilityError("AUTO_ELIGIBILITY_AWARE_CLOCK_REQUIRED")
    return at.astimezone(IST)


def _write_once(path, document):
    if path.is_symlink() or path.exists():
        raise AutoEligibilityError("ELIGIBILITY_AUDIT_EXISTS_IMMUTABLE")
    blob = (json.dumps(document, allow_nan=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode()
    if len(blob) > MAX_BYTES:
        raise AutoEligibilityError("ELIGIBILITY_AUTOMATION_DOCUMENT_OVERSIZED")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    linked = False
    try:
        with temp.open("xb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() or path.is_symlink():
            raise AutoEligibilityError("ELIGIBILITY_AUDIT_CONCURRENT_WRITE")
        os.link(temp, path)
        linked = True
    except Exception:
        if linked:
            path.unlink(missing_ok=True)
        raise
    finally:
        temp.unlink(missing_ok=True)


def build(root, as_of, *, manager=None, now=None, opener=None,
          token=None, action_workers=4):
    """Fetch source-complete evidence and publish a single immutable audit.

    The strategy can screen only the affected constituent when missing input:
    its flags are explicit FALSE. Missing whole-file NSE reports fail closed.
    """
    at = _clock(now)
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise AutoEligibilityError("INVALID_AS_OF")
    if at < datetime.combine(as_of, time(17, 0), IST):
        raise AutoEligibilityError("NSE_EOD_NOT_FINAL")
    base = Path(root)
    members = current_nifty500_master(base, now=at)
    target = audit_path(base, as_of, members)
    if target.is_symlink():
        raise AutoEligibilityError("ELIGIBILITY_AUDIT_SYMLINK")
    if target.is_file():
        saved = load_eligibility(base, as_of, members, now=at)
        if len(saved) != len(members):
            raise AutoEligibilityError("EXISTING_ELIGIBILITY_AUDIT_PARTIAL")
        from .positional_sector_recovery import recover, quality
        result = {"status": "ALREADY_AUDITED", "as_of": as_of.isoformat(),
                  "members": len(saved), "paper_only": True,
                  "orders_possible": False, "evidence_quality": quality(saved)}
        if result["evidence_quality"]["sector_missing"]:
            access = _refresh_credentials(base, at) if token is None else token
            result["sector_recovery"] = recover(
                base, as_of, members, token=access, now=at, opener=opener)
            result["evidence_quality"] = result["sector_recovery"]["quality"]
        if saved and any(row.get(k) is not True for row in saved.values()
                         for k in ('adjusted_prices_verified', 'circuit_history_verified')):
            from .positional_evidence_recovery import recover as recover_sources
            access = _refresh_credentials(base, at) if token is None else token
            feed = manager if manager is not None else MarketDataManager(now=at, root=base)
            try:
                result['source_recovery'] = recover_sources(
                    base, as_of, manager=feed, token=access, now=at, opener=opener, members=members)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                result['source_recovery'] = {'status': 'BLOCKED',
                    'reason': str(exc) if re.fullmatch('[A-Z][A-Z0-9_]{2,120}', str(exc)) else type(exc).__name__}
            result['evidence_quality'] = quality(load_eligibility(base, as_of, members, now=at))
        return result
    access = _refresh_credentials(base, at)
    if token is not None:
        # Explicit dependency injection remains supported for offline tests.
        access = token
        os.environ["UPSTOX_ANALYTICS_TOKEN"] = access
    industries = verified_industries(base, now=at)
    feed = manager if manager is not None else MarketDataManager(now=at, root=base)
    index = feed.fetch_daily_history("^NIFTY500", as_of)
    if not isinstance(index, dict) or index.get("provider") != "UPSTOX":
        raise AutoEligibilityError("NIFTY500_INDEX_BENCHMARK_NOT_VERIFIED")
    series = _bars(index["bars"], as_of, minimum=260, require_volume=False)
    dates = [row["date"] for row in series[-126:]]
    if len(set(dates)) != 126 or dates[-1] != as_of:
        raise AutoEligibilityError("NIFTY500_OFFICIAL_DAILY_SESSIONS_MISSING")
    oldest = series[-260]["date"]
    reg = surveillance.collect(as_of, members, now=at, opener=opener, root=base)
    circuit = circuits.rolling(base, dates, members, now=at, opener=opener)
    corporate = actions.all_members(
        base, members, oldest, as_of, token=access,
        opener=opener, workers=action_workers)
    official_actions = nse_actions.collect(
        oldest, as_of + timedelta(days=3), members, opener=opener)
    reconciliation = nse_actions.reconcile(
        corporate, official_actions, first=oldest, as_of=as_of)
    company_sectors = sectors.collect(
        base, as_of, members, token=access, opener=opener)
    stocks = {}
    excluded = {"surveillance": 0, "corporate_action": 0,
                "circuit_unverified": 0, "corporate_feed_missing": 0,
                "sector_unverified": 0}
    for ticker in sorted(members):
        regs = reg["stocks"][ticker]
        ci = circuit["stocks"][ticker]
        corp = corporate["stocks"].get(ticker)
        matched = reconciliation[ticker]
        verified_corp = matched["adjusted_prices_verified"] is True
        if corp is None:
            excluded["corporate_feed_missing"] += 1
        elif not verified_corp:
            excluded["corporate_action"] += 1
        if not ci["circuit_history_verified"]:
            excluded["circuit_unverified"] += 1
        if regs["asm_stage"] or regs["gsm_stage"] or regs["t2t"]:
            excluded["surveillance"] += 1
        sector_proof = company_sectors["stocks"].get(ticker)
        if sector_proof is None:
            excluded["sector_unverified"] += 1
        # The official index's Industry remains as separate provenance.
        # Use ONLY the real Upstox company-profile 'sector' for the
        # concentration rule; missing provider data excludes the stock.
        stocks[ticker] = {
            "as_of": as_of.isoformat(),
            "sector": sector_proof["sector"] if sector_proof else "",
            "sector_taxonomy": "UPSTOX_COMPANY_PROFILE_SECTOR",
            "official_index_industry": industries[ticker],
            "sector_profile_sha256":
                sector_proof.get("response_sha256") if sector_proof else None,
            "adjusted_prices_verified": verified_corp,
            "surveillance_verified": True,
            "circuit_history_verified": ci["circuit_history_verified"],
            "asm_stage": regs["asm_stage"],
            "gsm_stage": regs["gsm_stage"],
            "t2t": regs["t2t"],
            "circuit_hits_126": ci["circuit_hits_126"],
            # Extra independently dated window for the swing Donchian
            # <6 / 120 rule; existing positional evidence remains intact.
            "circuit_hits_120": ci["circuit_hits_120"],
            "circuit_hits_5": ci["circuit_hits_5"],
            "nse_gsm_code": regs["nse_gsm_code"],
            "nse_long_asm_code": regs["nse_long_asm_code"],
            "nse_short_asm_code": regs["nse_short_asm_code"],
            "nse_series": regs["nse_series"],
            "nse_status": regs["nse_status"],
            "corporate_action_evidence_sha256":
                corp.get("response_sha256") if corp else None,
            "corporate_action_evidence_missing": corp is None,
            "unadjusted_price_history_has_actions":
                bool((corp and corp.get("events_requiring_rebuild")) or
                     matched.get("nse_capital_events")),
            "nse_corporate_action_evidence_sha256":
                matched["nse_corporate_actions_sha256"],
            "future_price_actions": matched["future_price_actions"],
            "source_instrument_isin": members[ticker],
        }
    digest = hashlib.sha256("\n".join(sorted(members)).encode()).hexdigest()
    audit = {
        "schema": 1,
        "as_of": as_of.isoformat(), "benchmark": "NIFTY500",
        "source_kind": "DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT",
        "audit_method": "AUTOMATED_NSE_REG1_BHAVCOPY_BANDS_UPSTOX_ACTIONS",
        "captured_at": at.isoformat(), "universe_sha256": digest,
        "orders_possible": False, "paper_only": True,
        "source": {
            "sector": "https://upstox.com/developer/api-documentation/get-company-profile/" +
                      " (index Industry: https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv)",
            "surveillance": reg["source_url"],
            "circuit": "NSE_BHAVCOPY_BANDS_126_SESSIONS_SHA256:" + circuit["sha256"],
            "adjustments": official_actions["source_url"] + " AND " +
                           "https://upstox.com/developer/api-documentation/get-corporate-actions/",
        },
        "source_checksums": {"reg1_sha256": reg["sha256"],
                             "circuit_126_sha256": circuit["sha256"],
                             "nse_corporate_actions_sha256": official_actions["sha256"]},
        "source_day_count": len(dates), "stock_count": len(members),
        "unavailable_corporate_action_tickers": sorted(corporate["missing"]),
        "unavailable_sector_profile_tickers": sorted(company_sectors["missing"]),
        "sector_profile_failure_reasons": company_sectors["missing"],
        "exclusions": excluded, "stocks": stocks,
    }
    if target.parent != base / DEST:
        audit["membership_revision"] = True
        audit["membership_observed_at"] = at.isoformat()
        audit["historically_point_in_time_verified"] = False
    # Refuse publication if a concurrent official universe refresh changed inputs.
    if current_nifty500_master(base, now=_clock(now)) != members:
        raise AutoEligibilityError("ELIGIBILITY_MEMBERSHIP_CHANGED_DURING_BUILD")
    _write_once(target, audit)
    loaded = load_eligibility(base, as_of, members, now=at)
    if len(loaded) != len(members):
        # No false claim of readiness; this artifact must be investigated
        # and explicitly repaired, never silently overwritten.
        raise AutoEligibilityError("AUTOMATED_ELIGIBILITY_FAILED_RELOAD")
    return {"status": "AUTO_AUDIT_WRITTEN", "as_of": as_of.isoformat(),
            "members": len(members), "excluded": excluded,
            "corporate_action_fetch_failures": len(corporate["missing"]),
            "reg1_sha256": reg["sha256"], "circuit_sha256": circuit["sha256"],
            "nse_actions_sha256": official_actions["sha256"],
            "path": str(target), "orders_possible": False, "paper_only": True}


def _latest_completed_session(now):
    from .overnight_universe import _source_day
    return _source_day(now)


def _existing_final_audit(root, now):
    days = []
    for path in (Path(root) / DEST).glob("????-??-??.json"):
        try:
            day = date.fromisoformat(path.stem)
            if datetime.combine(day, time(17, 0), IST) <= now:
                days.append(day)
        except ValueError:
            continue
    return max(days) if days else None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Generate daily evidence from official NSE & Upstox, paper only")
    parser.add_argument("command", choices=("once", "run", "status"))
    parser.add_argument("--interval", type=int, default=900)
    parser.add_argument("--root", default=".")
    parser.add_argument("--as-of", default=None,
                        help="Required YYYY-MM-DD only for historical replay")
    parser.add_argument("--action-workers", type=int, default=4)
    args = parser.parse_args(argv)
    if not 300 <= args.interval <= 86400:
        parser.error("interval must be between 300 and 86400 seconds")
    if args.command == "run":
        import time as sleep
        while True:
            try:
                clock = datetime.now(IST)
                target = date.fromisoformat(args.as_of) if args.as_of else _latest_completed_session(clock)
                outcome = build(args.root, target, now=clock,
                                action_workers=args.action_workers)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                outcome = {"status": "BLOCKED", "reason": str(exc),
                           "paper_only": True, "orders_possible": False}
            print(json.dumps(outcome, sort_keys=True), flush=True)
            sleep.sleep(args.interval)
    now = datetime.now(IST)
    try:
        from . import swing_scan
        day = date.fromisoformat(args.as_of) if args.as_of else _latest_completed_session(now)
        root = Path(args.root)
        if args.command == "status":
            members = current_nifty500_master(root, now=now)
            record = load_eligibility(root, day, members, now=now)
            from .positional_sector_recovery import quality
            result = {"status": "AUDITED", "as_of": day.isoformat(),
                      "members": len(record),
                      "ready": len(record) == len(members),
                      "readiness_scope": "MEMBERSHIP_COVERAGE_ONLY",
                      "evidence_quality": quality(record),
                      "paper_only": True, "orders_possible": False}
        else:
            result = build(root, day, now=now, action_workers=args.action_workers)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("status") not in ("BLOCKED",) else 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc),
                          "paper_only": True, "orders_possible": False},
                         sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
