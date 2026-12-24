"""Stage 3: audited pre-open paper split/bonus normalization.

Automatic application is allowed ONLY for an exact, integer share multiplier
corroborated by the official NSE ex-date filing and authenticated Upstox ISIN
corporate actions. No rounding away fractional entitlements or guessing event
ratios. Historical BUY/SELL events, fees, capital, and closed trades remain
immutable. The synthetic quantity event is reconciled chronologically by
paper_accounting and has no cash movement.

This isolated worker never submits orders. Unsupported dividend, demerger,
merger, consolidation or unclear actions require operator review; never
silently "fix" shares using an approximate ratio.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, time
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import re
import time as clock_time

from .auto_paper_broker import LocalPaperBroker, dec, money
from .core import IST
from .nifty500_universe import current_nifty500_master
from .overnight_paper import _path, _load
from .paper_lifecycle import _save, _state_lock
from .positional_nse_actions import collect as nse_actions
from .positional_upstox_actions import (
    _download as upstox_action_download, classify as upstox_classify)
from .provider_credentials import resolve_credentials, credential_status
from .strategy_contracts import CANDIDATES, PARTICIPATION


class CorporateNormalizationError(ValueError):
    pass


def multiplier(purpose):
    """Strict NSE text -> *exact* count multiplier.

    Supported: a clearly stated split face-value FROM x TO y; a bonus
    new:old ratio, e.g. bonus 1:1 doubles shares. Unsupported/ambiguous
    language is NOT parsed via a lucky digit match.
    """
    if not isinstance(purpose, str) or not 4 <= len(purpose) <= 300:
        raise CorporateNormalizationError("CAPITAL_ACTION_PURPOSE_INVALID")
    low = purpose.lower()
    if "bonus" in low and any(
            word in low for word in ("split", "sub-div", "subdiv")):
        raise CorporateNormalizationError("MULTIPLE_CAPITAL_ACTIONS_AMBIGUOUS")
    if "bonus" in low:
        matches = re.findall(r"(?<!\d)(\d{1,4})\s*:\s*(\d{1,4})(?!\d)", low)
        if len(matches) != 1:
            raise CorporateNormalizationError("BONUS_RATIO_AMBIGUOUS")
        bonus, owned = (int(part) for part in matches[0])
        if not 1 <= bonus <= 100 or not 1 <= owned <= 100:
            raise CorporateNormalizationError("BONUS_RATIO_OUT_OF_BOUNDS")
        return Fraction(bonus + owned, owned), "BONUS"
    if any(word in low for word in ("split", "sub-div", "subdiv", "sub division")):
        # Explicit face-value reduction is a reliable count multiplier.
        # "Split 1:5" alone is too ambiguous to authorize an adjustment.
        match = re.search(
            r"(?:face value|f\.v\.|equity shares?).{0,140}?"
            r"from\s*(?:rs\.?|re\.?|inr|₹)?\s*(\d+(?:\.\d{1,2})?)"
            r"(?:\s*/\s*-)?(?:\s*per\s+(?:equity\s+)?share)?\s*(?:to|into)\s*"
            r"(?:rs\.?|re\.?|inr|₹)?\s*(\d+(?:\.\d{1,2})?)",
            low)
        if not match:
            raise CorporateNormalizationError("SPLIT_FACE_VALUES_UNVERIFIED")
        before, after = Decimal(match.group(1)), Decimal(match.group(2))
        if after <= 0 or before <= after or before > 1000:
            raise CorporateNormalizationError("INVALID_SPLIT_FACE_VALUE_REDUCTION")
        return Fraction(before / after), "SPLIT"
    raise CorporateNormalizationError("UNSUPPORTED_CAPITAL_ACTION_KIND")


def corroborated_upstox_ratio(provider, event, kind, factor):
    """Require a matching authenticated upstream numeric share ratio.

    NSE's explanatory text owns the ratio interpretation. Upstox's
    structured ratio must independently agree, regardless of the two
    displayed sides' ordering for split conversion. Absent, multiple,
    contradictory, or vague provider event rows block rebasing.
    """
    if (not isinstance(provider, dict) or
            provider.get("status") != "success" or
            not isinstance(provider.get("data"), list) or
            not isinstance(event, dict) or
            not isinstance(event.get("name"), str)):
        raise CorporateNormalizationError("UPSTOX_RATIO_SOURCE_UNVERIFIED")
    rows = [
        row for row in provider["data"]
        if isinstance(row, dict) and
        row.get("name") == event["name"] and
        isinstance(row.get("ratio"), str)
    ]
    if event.get("ex_date") is not None:
        from datetime import date
        from .positional_upstox_actions import event_ex_date
        try:
            expected_day = date.fromisoformat(event["ex_date"])
            rows = [row for row in rows if event_ex_date(row) == expected_day]
        except (ValueError, TypeError, KeyError) as exc:
            raise CorporateNormalizationError("UPSTOX_RATIO_EVENT_DATE_UNVERIFIED") from exc
    if len(rows) != 1:
        raise CorporateNormalizationError("UPSTOX_RATIO_PROOF_MISSING_OR_DUPLICATE")
    match = re.fullmatch(
        r"\s*(\d{1,4})\s*:\s*(\d{1,4})\s*", rows[0]["ratio"])
    if not match:
        raise CorporateNormalizationError("UPSTOX_RATIO_FORMAT_UNVERIFIED")
    first, second = int(match.group(1)), int(match.group(2))
    if not 1 <= first <= 1000 or not 1 <= second <= 1000:
        raise CorporateNormalizationError("UPSTOX_RATIO_INVALID")
    if kind == "BONUS":
        allowable = {
            Fraction(first + second, second),
            Fraction(first + second, first),
        }
    elif kind == "SPLIT":
        allowable = {Fraction(first, second), Fraction(second, first)}
    else:
        raise CorporateNormalizationError("UNSUPPORTED_UPSTOX_RATIO_KIND")
    if factor not in allowable:
        raise CorporateNormalizationError("NSE_UPSTOX_SHARE_RATIO_DISAGREES")
    return rows[0]["ratio"]


def adjusted_daily_history(rows, position):
    """Build a non-mutating, provenance-backed continuous candle view.

    Corporate share multipliers apply only to prices/volumes BEFORE their
    ex-dates. The raw broker/exchange bars are never rewritten. Multiple
    corroborated actions compose chronologically. Missing or malformed
    factors fail closed rather than fabricating adjusted ATR/trailing exits.
    """
    from datetime import date
    if not isinstance(rows, (list, tuple)) or not isinstance(position, dict):
        raise CorporateNormalizationError("ADJUSTED_CANDLE_INPUT_INVALID")
    actions = position.get("corporate_adjustments", ())
    if not isinstance(actions, (list, tuple)):
        raise CorporateNormalizationError("CORPORATE_FACTOR_HISTORY_INVALID")
    seen = set()
    result = [dict(row) for row in rows]
    for item in actions:
        if not isinstance(item, dict) or not isinstance(
                item.get("ex_date"), str):
            raise CorporateNormalizationError("CORPORATE_FACTOR_PROVENANCE_INVALID")
        try:
            at = date.fromisoformat(item["ex_date"])
        except ValueError as exc:
            raise CorporateNormalizationError("CORPORATE_FACTOR_DATE_INVALID") from exc
        n, d = item.get("numerator"), item.get("denominator")
        proof = item.get("official_nse_sha256")
        if (at in seen or type(n) is not int or type(d) is not int or
                not 1 <= d < n <= 1000 or
                not isinstance(proof, str) or len(proof) != 64):
            raise CorporateNormalizationError("CORPORATE_FACTOR_HISTORY_UNVERIFIED")
        seen.add(at)
        factor = Decimal(d) / Decimal(n)
        # Before applying ANY split factor to old Upstox candles, determine
        # whether the provider already adjusted them. The official dated
        # NSE bhavcopy gives the actual (unadjusted) pre-ex closing price.
        # Without that independent anchor, avoid a second artificial split.
        prior = [row for row in result if date.fromisoformat(row["date"]) < at]
        if not prior:
            continue  # the fetched EOD range is already wholly post-event
        saved_day = item.get("official_pre_ex_session")
        saved_sha = item.get("official_pre_ex_bhav_sha256")
        saved_close = item.get("official_pre_ex_close")
        if (not isinstance(saved_day, str) or
                not isinstance(saved_sha, str) or
                len(saved_sha) != 64):
            raise CorporateNormalizationError("OFFICIAL_PRE_EX_BHAV_PROOF_REQUIRED")
        try:
            previous_day = date.fromisoformat(saved_day)
            official_close = dec(saved_close)
        except (ValueError, TypeError) as exc:
            raise CorporateNormalizationError("OFFICIAL_PRE_EX_CLOSE_INVALID") from exc
        if previous_day >= at or official_close <= 0:
            raise CorporateNormalizationError("OFFICIAL_PRE_EX_CLOSE_INVALID")
        found = [row for row in result if row.get("date") == saved_day]
        if len(found) != 1:
            raise CorporateNormalizationError("PROVIDER_PRE_EX_SESSION_CANDLE_MISSING")
        actual = dec(found[0]["close"])
        tolerance = max(Decimal(".02"), official_close * Decimal(".0002"))
        raw_match = abs(actual - official_close) <= tolerance
        adjusted_match = abs(actual - official_close * factor) <= tolerance
        if raw_match == adjusted_match:
            # False/false = unverifiable feed. True/true = ambiguous.
            raise CorporateNormalizationError("UPSTOX_CORPORATE_HISTORY_MODE_UNVERIFIED")
        if adjusted_match:
            continue  # provider had already adjusted this date and older bars
        # Proven raw unadjusted history: multiply *earlier* daily prices by
        # split/bonus factor and volume by inverse factor. Never mutate raw.
        for candle in result:
            if not isinstance(candle, dict) or not isinstance(
                    candle.get("date"), str):
                raise CorporateNormalizationError("CORPORATE_DAILY_BAR_INVALID")
            try:
                session = date.fromisoformat(candle["date"])
            except ValueError as exc:
                raise CorporateNormalizationError("CORPORATE_DAILY_DATE_INVALID") from exc
            if session < at:
                for key in ("open", "high", "low", "close"):
                    price = dec(candle[key])
                    if price <= 0:
                        raise CorporateNormalizationError("CORPORATE_DAILY_PRICE_INVALID")
                    candle[key] = float(price * factor)
                if "volume" in candle:
                    volume = dec(candle["volume"])
                    if volume <= 0:
                        raise CorporateNormalizationError("CORPORATE_DAILY_VOLUME_INVALID")
                    candle["volume"] = float(
                        volume * Decimal(n) / Decimal(d))
    return result


PRICE_KEYS = (
    "average_cost_inr", "stop_inr", "trailing_stop_inr", "high_water_inr",
    "initial_fill_inr", "initial_atr14", "initial_risk_inr",
    "initial_stop_inr", "catastrophe_stop_inr",
    "highest_completed_close_inr", "participation_close_high_inr",
)


def apply(state, position, *, when, official, provider_sha256, factor):
    """Mutate only the new-profile holding and append one matched ledger event.

    Caller must own the ledger lock and only save after reconcile succeeds.
    Unsupported events/partial entitlements block before any mutation.
    """
    from .paper_accounting import reconcile
    if (position.get("strategy_version") not in (CANDIDATES["swing"],PARTICIPATION) or
            state.get("account_kind") != "OVERNIGHT_PAPER" or
            state.get("overnight_strategy") != "swing" or
            state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False or
            not isinstance(official, dict) or
            not isinstance(official.get("sha256"), str) or
            len(official["sha256"]) != 64 or
            not isinstance(provider_sha256, str) or
            len(provider_sha256) != 64 or
            not isinstance(factor, Fraction) or
            factor <= 1 or factor.numerator > 1000 or
            factor.denominator > 1000):
        raise CorporateNormalizationError("CAPITAL_ADJUSTMENT_NOT_AUTHORIZED")
    if when.tzinfo is None or when.utcoffset() is None or (
            when.astimezone(IST).time() >= time(9, 0)):
        raise CorporateNormalizationError("CAPITAL_ADJUSTMENT_AFTER_PREOPEN_CUTOFF")
    name = position["ticker"]
    original_qty = position["quantity"]
    if type(original_qty) is not int or original_qty < 1 or (
            original_qty * factor.numerator % factor.denominator):
        raise CorporateNormalizationError("FRACTIONAL_ENTITLEMENT_REQUIRES_REVIEW")
    resulting = original_qty * factor.numerator // factor.denominator
    if resulting < 1 or resulting > 10_000_000:
        raise CorporateNormalizationError("CORPORATE_SHARE_COUNT_OUT_OF_BOUNDS")
    # Corporate normalization uses only the paper event journal and
    # pending-order inspection; it never needs a quote, fee or live broker.
    broker = LocalPaperBroker(state, {})
    if broker.pending(name, "BUY") or broker.pending(name, "SELL"):
        raise CorporateNormalizationError("OUTSTANDING_ORDER_REQUIRES_REVIEW")
    source_order = next((row for row in state["orders"]
                         if row["id"] == position["signal_id"] and
                         row.get("ticker") == name and row.get("side") == "BUY"
                         and row.get("strategy_version") == position.get("strategy_version")),
                        None)
    if source_order is None:
        raise CorporateNormalizationError("CAPITAL_EVENT_SOURCE_FILL_UNKNOWN")
    eid = hashlib.sha256(json.dumps([
        name, position["signal_id"], official["ex_date"],
        official["purpose"], factor.numerator, factor.denominator
    ], sort_keys=True).encode()).hexdigest()
    if any(event.get("corporate_action_id") == eid for event in state["events"]):
        return {"status": "ALREADY_APPLIED", "ticker": name,
                "corporate_action_id": eid}
    if official["ex_date"] != when.astimezone(IST).date().isoformat():
        raise CorporateNormalizationError("CORPORATE_ACTION_EX_DATE_MISMATCH")
    # All price levels scale inversely with shares. Historical original
    # transactions and total cost basis stay identical. The event restores
    # the exact reconstructed current quantity during later reconciliation.
    for key in PRICE_KEYS:
        value = position.get(key)
        if value is None:
            continue
        scaled = money(dec(value) * factor.denominator / factor.numerator)
        if scaled <= 0:
            raise CorporateNormalizationError("CORPORATE_PRICE_REBASE_INVALID")
        position[key] = float(scaled)
    position["quantity"] = resulting
    position.setdefault("corporate_adjustments", []).append({
        "ex_date": official["ex_date"],
        "numerator": factor.numerator,
        "denominator": factor.denominator,
        "official_nse_sha256": official["sha256"],
        "upstox_sha256": provider_sha256,
        "official_pre_ex_session": official.get("pre_ex_session"),
        "official_pre_ex_close": official.get("pre_ex_close"),
        "official_pre_ex_bhav_sha256": official.get("pre_ex_bhav_sha256"),
        "corporate_action_id": eid,
    })
    position["last_corporate_adjusted_at"] = when.isoformat()
    broker._event(
        when, source_order, "CORPORATE_SHARE_MULTIPLIER",
        multiplier_numerator=factor.numerator,
        multiplier_denominator=factor.denominator,
        shares_before=original_qty, shares_after=resulting,
        ex_date=official["ex_date"],
        official_nse_sha256=official["sha256"],
        upstox_sha256=provider_sha256,
        corporate_action_id=eid,
        purpose_class=official.get("kind", "VERIFIED_CAPITAL_ACTION"),
    )
    reconcile(state)
    return {
        "status": "APPLIED", "ticker": name,
        "shares_before": original_qty, "shares_after": resulting,
        "corporate_action_id": eid, "paper_only": True,
    }


def _audit_instant(value):
    if (not isinstance(value, datetime) or value.tzinfo is None or
            value.utcoffset() is None):
        raise CorporateNormalizationError("CORPORATE_AUDIT_CLOCK_UNVERIFIED")
    return value.astimezone(IST)


def _provider_token(root, clock, *, required):
    """Resolve current private credentials without copying them to logs/env."""
    token = resolve_credentials(root, compose_dir="/run/secrets", now=clock).get(
        "UPSTOX_ANALYTICS_TOKEN", "")
    if token or not required:
        return token  # explicit fetch injection remains available to offline tests
    status = credential_status(root, compose_dir="/run/secrets", now=clock)["upstox"]["status"]
    if status == "EXPIRED":
        raise CorporateNormalizationError("CORPORATE_PROVIDER_TOKEN_EXPIRED")
    if status in ("STORAGE_ERROR", "INCOMPLETE"):
        raise CorporateNormalizationError("CORPORATE_PROVIDER_CREDENTIAL_INVALID")
    raise CorporateNormalizationError("CORPORATE_PROVIDER_TOKEN_MISSING")


def once(root=".", *, now=None, nse_fetch=None, upstox_fetch=None,
         official_members=None, real_clock=None):
    """Reconcile actual ex-date action with broker proof, before NSE opens.

    Production rechecks the real clock across external calls and at commit.
    Explicit `now` retains deterministic offline replay; no CLI clock override
    exists. No late result can be backdated to this attempt's starting time.
    """
    started = _audit_instant(datetime.now(IST) if now is None else now)
    clock = started
    read_clock = real_clock or ((lambda: datetime.now(IST)) if now is None else
                               (lambda: started))

    def check_clock():
        nonlocal clock
        previous = clock
        clock = _audit_instant(read_clock())
        if clock < previous:
            raise CorporateNormalizationError("CORPORATE_AUDIT_CLOCK_MOVED_BACKWARD")
        if (clock.date() != started.date() or
                not time(7, 45) <= clock.time() < time(9, 0)):
            raise CorporateNormalizationError("CORPORATE_AUDIT_PREOPEN_WINDOW_ELAPSED")
        return clock

    if not time(7, 45) <= clock.time() < time(9, 0):
        return {"status": "OUTSIDE_PREOPEN_WINDOW", "paper_only": True}
    path = _path(root, "swing")
    if not path.exists():
        return {"status": "SWING_ACCOUNT_NOT_INITIALIZED", "paper_only": True}
    with _state_lock(path):
        state = _load(path, "swing")
        # Work on a private copy: a later symbol's source failure must
        # discard ALL earlier symbol adjustments from this attempted pass.
        working = copy.deepcopy(state)
        holdings = [p for p in working["positions"]
                    if p.get("strategy_version") in (CANDIDATES["swing"],PARTICIPATION)]
        if not holdings:
            return {"status": "NO_DONCHIAN_HOLDINGS", "paper_only": True}
        tickers = [p["ticker"] for p in holdings]
        phase, failed_ticker = "CREDENTIAL_RESOLUTION", None
        try:
            # Fail before public-source work when the required private source
            # cannot be accessed. Resolve again for each authenticated request
            # so dashboard/secret rotation and expiry take effect on retries.
            _provider_token(root, check_clock(), required=upstox_fetch is None)
            phase = "MEMBERSHIP"
            members = (official_members if official_members is not None else
                       current_nifty500_master(root, now=clock))
            isin_map = {ticker: members[ticker] for ticker in tickers}
            phase = "NSE_ACTIONS"
            check_clock()
            source = (nse_fetch or nse_actions)(
                clock.date(), clock.date(), tickers)
            check_clock()
            if not isinstance(source, dict) or source.get("as_of") != (
                    clock.date().isoformat()) or not isinstance(
                    source.get("sha256"), str) or len(source["sha256"]) != 64 or (
                    set(source.get("stocks", {})) != set(tickers)):
                raise CorporateNormalizationError("CORPORATE_OFFICIAL_SOURCE_UNVERIFIED")

            from .swing_official_prevclose import collect as official_prevclose
            official_bhav = None
            # Most mornings contain NO capital ex-date. The extra official
            # pre-ex bhavcopy is mandatory only when a real adjustment is
            # confirmed, not a global new-BUY dependency on quiet days.
            outcome, provider_proofs = [], {}
            # Every held name is independently verified with Upstox.
            for ticker in tickers:
                failed_ticker, phase = ticker, "CREDENTIAL_RESOLUTION"
                token = _provider_token(root, check_clock(),
                                        required=upstox_fetch is None)
                phase = "UPSTOX_ACTIONS"
                provider = (upstox_fetch or upstox_action_download)(
                    isin_map[ticker], token)
                check_clock()
                phase = "ACTION_RECONCILIATION"
                parsed = upstox_classify(
                    provider, isin_map[ticker], clock.date(), clock.date())
                provider_proofs[ticker] = parsed["response_sha256"]
                provider_events = parsed["events_requiring_rebuild"]
                today_events = [
                    row for row in source["stocks"][ticker]
                    if row["ex_date"] == clock.date().isoformat()]
                # Dividends require a separately proven per-share cash
                # entitlement; an equity price adjustment is not a safe
                # substitute. A same-date split+dividend is ambiguous and
                # must be resolved by a human before any new BUY authorizes.
                if any("dividend" in str(row.get("purpose", "")).lower()
                       for row in today_events):
                    raise CorporateNormalizationError(
                        "EX_DIVIDEND_CASH_ENTITLEMENT_REQUIRES_REVIEW")
                official_events = [
                    row for row in today_events
                    if row["classification"] != "NON_CAPITAL_EVENT"]
                if not official_events and not provider_events:
                    outcome.append({"ticker": ticker,
                                    "status": "NO_CORPORATE_ACTION"})
                    continue
                if len(official_events) != 1 or len(provider_events) != 1:
                    raise CorporateNormalizationError(
                        "CORPORATE_SOURCES_DISAGREE_OR_MULTIPLE_ACTIONS")
                official_action = official_events[0]
                factor, kind = multiplier(official_action["purpose"])
                title = provider_events[0]["name"].lower()
                if not (kind.lower() in title or (
                        kind == "SPLIT" and "sub-div" in title)):
                    raise CorporateNormalizationError(
                        "NSE_UPSTOX_CORPORATE_ACTION_KIND_MISMATCH")
                verified_ratio = corroborated_upstox_ratio(
                    provider, provider_events[0], kind, factor)
                if official_bhav is None:
                    phase = "NSE_PRE_EX_CLOSE"
                    check_clock()
                    official_bhav = official_prevclose(
                        root, clock.date(), tickers, now=clock)
                    if (not isinstance(official_bhav, dict) or
                            set(official_bhav.get("closes", {})) != set(tickers) or
                            not isinstance(official_bhav.get("sha256"), str) or
                            len(official_bhav["sha256"]) != 64):
                        raise CorporateNormalizationError(
                            "OFFICIAL_PRE_EX_CLOSE_REQUIRED")
                approved = {**official_action, "sha256": source["sha256"],
                            "kind": kind, "upstox_verified_ratio": verified_ratio,
                            "pre_ex_session": official_bhav["as_of"],
                            "pre_ex_close": official_bhav["closes"][ticker],
                            "pre_ex_bhav_sha256": official_bhav["sha256"]}
                phase = "ADJUSTMENT"
                check_clock()
                outcome.append(apply(
                    working, next(p for p in holdings if p["ticker"] == ticker),
                    when=clock, official=approved,
                    provider_sha256=parsed["response_sha256"], factor=factor))
            phase, failed_ticker = "FINAL_PREOPEN_VALIDATION", None
            check_clock()
            working["swing_corporate_preopen"] = {
                "date": clock.date().isoformat(),
                "checked_at": clock.isoformat(),
                "nse_sha256": source["sha256"],
                "upstox_sha256_by_ticker": provider_proofs,
                "outcomes": outcome, "status": "VERIFIED",
                "paper_only": True,
            }
            _save(path, working)
            return {"status": "VERIFIED", "outcomes": outcome,
                    "date": clock.date().isoformat(),
                    "checked_at": clock.isoformat(), "paper_only": True}
        except (ValueError, TypeError, KeyError, OSError) as exc:
            # Only bounded, source-owned codes and sanitized exception chains
            # are retained. Provider messages, headers and token values never
            # belong in a ledger, dashboard response or worker log.
            from .failure_diagnostics import exception_details, encode
            failure = json.loads(encode({"failure": exception_details(
                exc, "SWING_PREOPEN_CORPORATE_AUDIT")}))["failure"]
            blocked = {
                "date": started.date().isoformat(),
                "checked_at": clock.isoformat(),
                "status": "BLOCKED_REVIEW_REQUIRED", "phase": phase,
                "reason": failure["reason"], "failure": failure,
                "paper_only": True,
            }
            if failed_ticker is not None:
                blocked["ticker"] = failed_ticker
            # Discard ALL working adjustments on any stock/source/timing
            # failure. Keep the original financial ledger and closed history.
            state["swing_corporate_preopen"] = blocked
            _save(path, state)
            return copy.deepcopy(blocked)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Conservative paper-only Donchian corporate normalization")
    parser.add_argument("command", choices=("once", "run", "status"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--interval", type=int, default=600)
    args = parser.parse_args(argv)
    if not 60 <= args.interval <= 3600:
        parser.error("interval must be between 60 and 3600 seconds")
    if args.command == "status":
        path = _path(args.root, "swing")
        if not path.exists():
            print(json.dumps({"status": "NOT_INITIALIZED"}))
            return 2
        try:
            state = _load(path, "swing")
            result = state.get("swing_corporate_preopen", {
                "status": "NO_VERIFIED_PREOPEN_CORPORATE_AUDIT"})
            print(json.dumps(result, sort_keys=True))
            return 0 if result.get("status") == "VERIFIED" else 2
        except (ValueError, OSError, TypeError):
            print(json.dumps({"status": "UNVERIFIABLE_PREOPEN_CORPORATE_AUDIT"}))
            return 2
    if args.command == "once":
        result = once(args.root)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in (
            "VERIFIED", "NO_DONCHIAN_HOLDINGS", "OUTSIDE_PREOPEN_WINDOW") else 2
    while True:
        result = once(args.root)
        if result["status"] != "OUTSIDE_PREOPEN_WINDOW":
            print(json.dumps(result, sort_keys=True), flush=True)
        clock_time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
