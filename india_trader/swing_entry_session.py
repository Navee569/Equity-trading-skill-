"""Opt-in Swing next-session intraday paper entries.

Existing EOD research and NEXT_COMPLETED_SESSION_CLOSE settlement are unchanged.
This module only handles batches explicitly marked NEXT_SESSION_INTRADAY_PAPER.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR

from .auto_paper_broker import dec, money
from .core import IST
from .entry_control import control_path, read_control
from .market_scanner import trading_day, session as nse_session
from .overnight_paper import _policy, _stamp, _date, _pct_floor, OvernightError
from .paper_costs import fill_charges
from .paper_lifecycle import _save

MODEL = "NEXT_SESSION_INTRADAY_PAPER"
END_OF_SESSION = "15:30"
MAX_ENTRY_SPREAD_PCT = Decimal("0.5")  # Execution-quality gate; not a Swing signal rule.


# Diagnostics contain source-owned codes only, never exception messages,
# provider response bodies, URLs or credential values.
_ENTRY_SOURCE_CODES = frozenset((
    'ATR14_REQUIRES_FIFTEEN_COMPLETED_SESSIONS',
    'ATR14_UNAVAILABLE',
    'BREAKOUT_CLOSE_NOT_UPPER_30_PERCENT',
    'BREAKOUT_RELATIVE_VOLUME_LT_1_3',
    'CIRCUIT_120_SESSION_PROOF_REQUIRED',
    'CORPORATE_ACTION_EVENT_UNVERIFIED',
    'CURRENT_OFFICIAL_NIFTY500_INDUSTRIES_UNAVAILABLE',
    'DATED_EXCHANGE_ELIGIBILITY_EVIDENCE_UNAVAILABLE',
    'DONCHIAN_ELIGIBILITY_SCHEMA_INVALID',
    'ELIGIBILITY_AUDIT_OVERSIZED',
    'ELIGIBILITY_AUDIT_SOURCES_MISSING',
    'ELIGIBILITY_AUDIT_SYMLINK',
    'ELIGIBILITY_MEMBERSHIP_FINGERPRINT_MISMATCH',
    'ELIGIBILITY_NOT_FINAL_OR_FUTURE_DATED',
    'ELIGIBILITY_RECOVERY_SYMLINK',
    'ELIGIBILITY_STOCK_RECORDS_INVALID',
    'EXCHANGE_ELIGIBILITY_DATE_UNVERIFIED',
    'EXCHANGE_OR_CORPORATE_EVENT_EVIDENCE_UNAVAILABLE',
    'FULL_OFFICIAL_NIFTY500_UNIVERSE_REQUIRED',
    'INCOMPLETE_EVENT_UNIVERSE',
    'INDEX_CHANGED_DURING_SECTOR_REFRESH',
    'INVALID_ELIGIBILITY_DATE',
    'INVALID_ELIGIBILITY_MEMBERSHIP_DIGEST',
    'INVALID_ELIGIBILITY_SNAPSHOT_SCHEMA',
    'INVALID_INDIAVIX_BROKER_HISTORY',
    'INVALID_SWING_EQUITY',
    'INVALID_SWING_REPORT_CAP',
    'INVALID_VERSIONED_HOLDINGS',
    'MEDIAN_TURNOVER_BELOW_25_CRORE',
    'MOMENTUM_VOLATILITY_ZERO',
    'NAIVE_ELIGIBILITY_AUDIT_TIME',
    'NAIVE_EVENT_CLOCK',
    'NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE',
    'NIFTY500_INDUSTRY_CACHE_SYMLINK',
    'NIFTY500_INDUSTRY_CLASSIFICATION_INVALID',
    'NIFTY500_INDUSTRY_COVERAGE_INCOMPLETE',
    'NIFTY500_INDUSTRY_CSV_INVALID',
    'NIFTY500_OFFICIAL_INDUSTRY_COLUMN_UNAVAILABLE',
    'NIFTY500_SOURCE_NOT_UPSTOX',
    'NONFINITE_SWING_RANK',
    'NO_FRESH_DONCHIAN_BREAKOUT',
    'NSE_120_SESSION_CIRCUIT_EXCLUSION',
    'NSE_EARNINGS_OR_EX_ACTION_BLACKOUT_UNVERIFIED',
    'NSE_ENTRY_DATE_INVALID',
    'NSE_EVENT_CAPITAL_EVENT_MALFORMED',
    'NSE_EVENT_CAPITAL_EVENT_SCHEMA_INVALID',
    'NSE_EVENT_CORPORATE_ACTIONS_UNVERIFIED',
    'NSE_EVENT_DATE_UNVERIFIED',
    'NSE_EVENT_FEED_UNAVAILABLE',
    'NSE_EVENT_JSON_INVALID',
    'NSE_EVENT_MARKET_COVERAGE_UNVERIFIED',
    'NSE_EVENT_OUTSIDE_REQUEST_WINDOW',
    'NSE_EVENT_PURPOSE_UNVERIFIED',
    'NSE_EVENT_REQUEST_INVALID',
    'NSE_EVENT_ROW_MALFORMED',
    'NSE_EVENT_SOURCE_OR_SIZE_UNVERIFIED',
    'NSE_EVENT_SYMBOL_UNVERIFIED',
    'NSE_FUTURE_SESSION_HOLIDAYS_UNVERIFIED',
    'NSE_FUTURE_TRADING_SESSIONS_UNAVAILABLE',
    'NSE_SURVEILLANCE_EXCLUSION',
    'PRICE_OR_STOCK_TREND_EXCLUSION',
    'PRIOR_SESSION_ALREADY_BROKEN_OUT',
    'SECTOR_MAPPING_REQUIRED',
    'SWING_2ATR_STOP_DISTANCE_GT_10_PERCENT',
    'SWING_BENCHMARK_OR_VIX_BLOCKS_ENTRY',
    'SWING_DRAWDOWN_PAUSED',
    'SWING_EVENT_MEMBERSHIP_OR_DATE_INVALID',
    'SWING_EVENT_PROOF_INVALID',
    'SWING_EVENT_PROOF_STALE',
    'SWING_EVENT_PROOF_TIMESTAMP_INVALID',
    'SWING_EVENT_PROVENANCE_INVALID',
    'SWING_EVENT_TICKER_PROOF_UNAVAILABLE',
    'VIX_SOURCE_NOT_UPSTOX',
    'WRONG_EOD_EVENT_DATE',
))


def _prerequisite_failure(stage, exc):
    from .market_data_manager import _category
    import traceback
    code = exc.args[0] if exc.args and isinstance(exc.args[0], str) else None
    result = {
        "status": "DONCHIAN_ENTRY_PREREQUISITE_UNAVAILABLE",
        "failure_stage": stage, "verified": False,
        "reason": code if code in _ENTRY_SOURCE_CODES else stage + "_" + _category(exc),
        "error_category": type(exc).__name__,
        "locations": [{"module": frame.filename.replace("\\", "/").rsplit("/", 1)[-1],
                       "function": frame.name, "line": frame.lineno}
                      for frame in traceback.extract_tb(exc.__traceback__)[-3:]],
    }
    attempts = getattr(exc, "attempts", None)
    if isinstance(attempts, list):
        providers = {"UPSTOX", "FYERS", "NSE", "YAHOO", "NSE+YAHOO"}
        statuses = {"FAILED", "NOT_CONFIGURED", "UNAVAILABLE", "NEEDS_OLDER_HISTORY",
                    "NOT_SUPPORTED_FOR_BSE", "OVERLAP_UNVERIFIED"}
        reasons = {"AUTH", "RATE_LIMIT", "OUTAGE", "HTTP_ERROR", "INVALID_DATA",
                   "UNAVAILABLE", "MARKET_STATUS_OR_FEED_UNAVAILABLE"}
        result["provider_attempts"] = [
            {key: value for key, value in attempt.items()
             if key in ("source", "status", "reason") and isinstance(value, str)
             and value in {"source": providers, "status": statuses, "reason": reasons}[key]}
            for attempt in attempts[:4] if isinstance(attempt, dict)]
    return result


def _record_entry_validation(batch, outcome, now):
    """Keep bounded diagnostics with the original batch, including after expiry."""
    row = {"at": now.isoformat(), **outcome}
    history = batch.get("entry_validation_history")
    history = history if isinstance(history, list) else []
    # Fold repeated worker attempts without erasing their first timestamp.
    previous = next((item for item in reversed(history) if isinstance(item, dict)
                     and item.get("ticker") == row.get("ticker")), None)
    keys = ("status", "failure_stage", "reason", "verified", "error_category",
            "provider_attempts", "locations")
    if previous is not None and all(previous.get(k) == row.get(k) for k in keys):
        previous["last_seen_at"] = now.isoformat()
        previous["observations"] = min(int(previous.get("observations", 1)) + 1, 1_000_000)
    else:
        history.append(row)
    batch["entry_validation_history"] = history[-16:]


def _donchian_prerequisites(account_root, state, batch, manager, now):
    """Refresh BUY evidence; return its actual failed step without touching orders."""
    from .swing_donchian import benchmark_regime
    from .positional_eligibility import load as load_eligibility
    from .nifty500_universe import current_nifty500_master
    from .swing_nse_events import collect as collect_scheduled, check as check_scheduled
    stage = "SOURCE_DATE"
    try:
        prior_day = _date(batch["source_date"])
        stage = "NIFTY500_HISTORY"
        index_doc = manager.fetch_daily_history("^NIFTY500", prior_day)
        if index_doc.get("provider") != "UPSTOX":
            raise ValueError("NIFTY500_SOURCE_NOT_UPSTOX")
        stage = "VIX_HISTORY"
        vix_doc = manager.fetch_daily_history("^INDIAVIX", prior_day)
        if vix_doc.get("provider") != "UPSTOX":
            raise ValueError("VIX_SOURCE_NOT_UPSTOX")
        stage = "BENCHMARK_REGIME"
        if benchmark_regime(index_doc["bars"], vix_doc["bars"], prior_day)["state"] != "RISK-ON":
            return {}, {"status": "SWING_BENCHMARK_OR_VIX_BLOCKS_ENTRY",
                        "failure_stage": stage, "reason": "RISK_OFF", "verified": True}
        stage = "NIFTY500_MEMBERSHIP"
        master = current_nifty500_master(account_root, now=now)
        stage = "DATED_ELIGIBILITY"
        flags = load_eligibility(account_root, prior_day, master, now=now)
        if not isinstance(flags, dict):
            raise ValueError("DONCHIAN_ELIGIBILITY_SCHEMA_INVALID")
        stage = "NSE_SCHEDULED_EVENTS"
        def validate(events):
            if events.get("as_of") != prior_day.isoformat():
                raise ValueError("WRONG_EOD_EVENT_DATE")
            if set(events.get("stocks", {})) != set(master):
                raise ValueError("INCOMPLETE_EVENT_UNIVERSE")
            check_scheduled(events, sorted(master)[0], now.date(),
                            max_age_seconds=300, now=now)
        events = state.get("swing_event_proof")
        try:
            validate(events)
        except (ValueError, TypeError, AttributeError, KeyError, IndexError):
            events = collect_scheduled(account_root, prior_day, sorted(master),
                                       entry_day=now.date(), now=now)
            validate(events)
        state["swing_event_proof"] = events
        stage = "DRAWDOWN"
        if state.get("swing_drawdown_paused") is True:
            return {}, {"status": "SWING_DRAWDOWN_PAUSED", "failure_stage": stage,
                        "reason": "SWING_DRAWDOWN_PAUSED", "verified": True}
        return flags, None
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError) as exc:
        return {}, _prerequisite_failure(stage, exc)


def _application_root(ledger_path):
    """Return the root of the isolated overnight paper ledger."""
    return ledger_path.parents[4]


def first_session(source_day, *, now=None, root="."):
    cursor = source_day + timedelta(days=1)
    for _ in range(15):
        if trading_day(cursor, now=now, root=root)[0]:
            return cursor
        cursor += timedelta(days=1)
    raise OvernightError("SWING_NEXT_SESSION_CALENDAR_UNAVAILABLE")


def _pending_batch(state):
    batches = [b for b in state["overnight_batches"]
               if b["status"] == "STAGED" and b.get("execution_model") == MODEL]
    if len(batches) > 1:
        raise OvernightError("MULTIPLE_ACTIVE_SWING_ENTRY_BATCHES")
    return batches[0] if batches else None


def _finish(state, broker, batch, now, *, order_prefix="SWINGE|",
            strategy="swing"):
    """Expire only the selected strategy's paper orders, not other accounts."""
    filled = 0
    for item in batch["actions"]:
        for order in state["orders"]:
            if order.get("id", "").startswith(order_prefix + batch["id"] + "|") and (
                    order.get("ticker") == item["ticker"]):
                filled += order["filled_quantity"]
                if order["status"] in ("PENDING", "PARTIAL"):
                    broker.cancel(order, now, "NEXT_SESSION_INTRADAY_ENTRY_EXPIRED")
    batch.update({
        "status": "SETTLED" if filled > 0 else "EXPIRED",
        "settlement_session": now.date().isoformat(),
        "settled_at": now.isoformat(),
        "simulated_fills": sum(1 for event in state["events"]
                               if event.get("kind") == "SIMULATED_FILL" and
                               event.get("order_id", "").startswith(
                                   order_prefix + batch["id"] + "|")),
        "execution_model": MODEL})
    state["last_settlement_session"] = now.date().isoformat()
    if strategy == "positional":
        from .strategy_contracts import CANDIDATES
        if batch.get("strategy_version") == CANDIDATES["positional"]:
            state["monthly_reviews"] = state.get("monthly_reviews", 0) + 1
            state["last_monthly_review"] = batch["source_date"][:7]
        else:
            state["weekly_reviews"] += 1


def expire_if_due(root, state, broker, now, *, strategy="swing",
                  order_prefix="SWINGE|"):
    batch = _pending_batch(state)
    if not batch:
        return None
    account_root = _application_root(root)
    target_day = first_session(_date(batch["source_date"]),
                               now=now, root=account_root)
    from .strategy_contracts import PARTICIPATION
    if batch.get("strategy_version") == PARTICIPATION:
        from .participation_swing import weekly_entry_day
        target_day = _date(batch["actions"][0]["entry_session"])
    bounds = nse_session(target_day, now=now, root=account_root)
    from .strategy_contracts import CANDIDATES
    from .strategy_contracts import PARTICIPATION
    closing = (datetime.strptime("09:20", "%H:%M").time() if batch.get("strategy_version") == PARTICIPATION else datetime.strptime("09:25", "%H:%M").time()
               if batch.get("strategy_version") == CANDIDATES["swing"] else
               bounds[1] if bounds else
               datetime.strptime(END_OF_SESSION, "%H:%M").time())
    if now.date() > target_day or (now.date() == target_day and
                                   now.time() >= closing):
        _finish(state, broker, batch, now, order_prefix=order_prefix, strategy=strategy)
        _save(root, state)
        return {"status": batch["status"], "batch_id": batch["id"],
                "execution_model": MODEL}
    return None


def _entry_spread_ok(quote):
    bid, ask = dec(quote["bid"]), dec(quote["ask"])
    if bid <= 0 or ask < bid:
        return False
    return (ask - bid) * 100 / ((ask + bid) / 2) <= MAX_ENTRY_SPREAD_PCT


def _budget(state, broker, plan, quote):
    """Use the existing overnight capital/risk schedule and delivery charges."""
    policy = _policy(state)
    entry = money(plan["reference_close"])
    stop, target = money(plan["stop"]), money(plan["target"])
    ask = money(quote["ask"])
    if not _entry_spread_ok(quote):
        return 0, None, "SWING_ENTRY_SPREAD_TOO_WIDE"
    if not stop < entry < target:
        return 0, None, "SWING_ENTRY_BRACKET_INVALID"
    if ask < entry:
        return 0, None, "AWAITING_SWING_BUY_STOP_TRIGGER"
    max_gap = min(entry * (1 + dec(policy["max_gap_pct"]) / 100),
                  entry + (entry - stop) / 2)
    if ask > max_gap:
        return 0, None, "SWING_ENTRY_GAP_EXCEEDED"
    slip = dec(policy["slippage_bps_per_side"]) / 10000
    expected = money(ask * (1 + slip))
    if not stop < expected < target:
        return 0, None, "SWING_ENTRY_BRACKET_INVALIDATED"
    if state["positions"] and len(state["positions"]) >= policy["max_positions"]:
        return 0, None, "SWING_MAX_POSITIONS"
    cash = dec(broker.available_cash())
    # Conservative valuation for unmarked pre-EOD holdings: never count
    # unrealized price increases as entry capital.
    exposure = sum(dec(p["average_cost_inr"]) * p["quantity"] for p in state["positions"])
    equity = dec(state["cash_inr"]) + exposure
    risk_room = equity * dec(policy["max_loss_per_buy_pct"]) / 100
    position_room = equity * dec(policy["max_position_pct"]) / 100
    portfolio_room = equity * dec(policy["max_portfolio_exposure_pct"]) / 100 - exposure
    cash_room = cash - equity * dec(policy["cash_buffer_pct"]) / 100
    qty = min(plan["quantity"],
              _pct_floor(position_room, expected),
              _pct_floor(portfolio_room, expected),
              _pct_floor(cash_room, expected * Decimal("1.02")),
              _pct_floor(risk_room - Decimal("2"), expected - stop))
    schedule = state["overnight_cost_schedule"]
    while qty > 0:
        fee = dec(fill_charges(schedule, "BUY", money(expected * qty))["total_inr"])
        reserve_unit = money(expected + (fee + Decimal("2")) / qty + Decimal("0.01"))
        reserve = money(reserve_unit * qty)
        risk = money(qty * (expected - stop) + fee + Decimal("1"))
        if (reserve <= cash_room and reserve <= cash and risk <= risk_room and
                reserve > 0 and reserve_unit > expected):
            return qty, (reserve_unit, reserve, risk, expected), "READY"
        qty -= 1
    return 0, None, "SWING_RISK_OR_CASH_LIMIT"


def process(root, state, broker, manager, now, real_clock, quote_loader, bar_loader,
            *, real_time=False):
    """Called under the isolated Swing ledger lock, after protective exits."""
    from .strategy_controls import apply as apply_controls
    try:
        if apply_controls(state,"swing",_application_root(root),now):_save(root,state)
    except (ValueError,OSError):
        return [{"status":"STRATEGY_CONTROLS_UNAVAILABLE_NO_BUYS"}]
    batch = _pending_batch(state)
    if batch is not None:
        from .strategy_contracts import PARTICIPATION
        if batch.get("strategy_version") == PARTICIPATION:
            from .participation_swing_runtime import process as process_participation
            return process_participation(root,state,broker,manager,now,real_clock,quote_loader,bar_loader,real_time=real_time)
    if batch is None:
        return []
    from .strategy_contracts import CANDIDATES
    donchian = batch.get("strategy_version") == CANDIDATES["swing"]
    if expire_if_due(root, state, broker, now):
        return [{"batch_id": batch["id"], "status": "EXPIRED_OR_SETTLED"}]
    account_root = _application_root(root)
    eligible = first_session(_date(batch["source_date"]),
                             now=now, root=account_root)
    bounds = nse_session(eligible, now=now, root=account_root)
    if now.date() < eligible:
        return [{"batch_id": batch["id"], "status": "WAIT_NEXT_SESSION"}]
    if now.date() != eligible:
        return [{"batch_id": batch["id"], "status": "NOT_ELIGIBLE_SESSION"}]
    if _stamp(batch["source_generated_at"]) >= datetime.combine(
            eligible, datetime.min.time(), IST).replace(hour=9, minute=15):
        return [{"batch_id": batch["id"], "status": "SOURCE_GENERATED_TOO_LATE"}]
    outcomes = []
    # The new swing profile is not a buy-stop that waits all day. Only
    # completed 09:20-09:25 regular-session evidence can authorize a BUY.
    if donchian:
        # Reuse at most a 5-minute verified proof across the 15-second
        # protection-worker iterations. Its as-of, session and timestamp
        # are independently revalidated before every BUY and partial fill.
        # An expired/unknown record never becomes authorization.
        from .swing_donchian_entry import window_ok
        if not window_ok(now, bounds):
            return [{"batch_id": batch["id"], "status":
                     "WAIT_DONCHIAN_09_20" if now.time().hour == 9 and
                     now.time().minute < 20 else
                     "DONCHIAN_ENTRY_WINDOW_CLOSED"}]
        fresh_flags, failure = _donchian_prerequisites(
            account_root, state, batch, manager, now)
        if failure is not None:
            for item in batch["actions"]:
                outcome = {"batch_id": batch["id"], "ticker": item["ticker"], **failure}
                _record_entry_validation(batch, outcome, now)
                outcomes.append(outcome)
            # No stale cached event proof may mask an earlier source failure.
            return outcomes
        _record_entry_validation(batch, {
            "status": "DONCHIAN_ENTRY_PREREQUISITES_VERIFIED", "verified": True}, now)
    for item in batch["actions"]:
        ticker = item["ticker"]
        identifier = "SWINGE|" + batch["id"] + "|" + ticker
        if donchian:
            audit = (fresh_flags or {}).get(ticker)
            from .swing_nse_events import check as check_scheduled
            try:
                event_clear, event_blackout = check_scheduled(
                    state.get("swing_event_proof"), ticker, now.date(),
                    max_age_seconds=300, now=now)
            except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
                outcome = {"ticker": ticker, **_prerequisite_failure("STOCK_EVENT_PROOF", exc)}
                outcome["status"] = "DONCHIAN_EVENT_EVIDENCE_UNAVAILABLE"
                _record_entry_validation(batch, outcome, now)
                outcomes.append(outcome)
                continue
            if not event_clear:
                outstanding = next((
                    p for p in broker.pending(ticker, "BUY")
                    if p.get("id") == identifier), None)
                if outstanding is not None:
                    broker.cancel(
                        outstanding, real_clock().astimezone(IST),
                        "NSE_EARNINGS_OR_EX_ACTION_ENTRY_BLACKOUT")
                    _save(root, state)
                outcome = {"ticker": ticker,
                           "status": "NSE_EARNINGS_OR_EX_ACTION_BLOCKS_BUY",
                           "failure_stage": "STOCK_EVENT_PROOF",
                           "reason": "VERIFIED_NSE_EVENT_BLACKOUT", "verified": True}
                _record_entry_validation(batch, outcome, now)
                outcomes.append(outcome)
                continue
            if (not isinstance(audit, dict) or
                    audit.get("surveillance_verified") is not True or
                    audit.get("circuit_history_verified") is not True or
                    audit.get("adjusted_prices_verified") is not True or
                    audit.get("asm_stage") != 0 or
                    audit.get("gsm_stage") != 0 or audit.get("t2t") is not False or
                    type(audit.get("circuit_hits_120")) is not int or
                    not 0 <= audit["circuit_hits_120"] < 6 or
                    audit.get("sector") != item.get("sector")):
                outcomes.append({"ticker": ticker,
                                 "status": "DONCHIAN_FRESH_EOD_ELIGIBILITY_REQUIRED"})
                continue
            try:
                future_actions = audit.get("future_price_actions", ())
                if not isinstance(future_actions, (list, tuple)) or any(
                        now.date() <= _date(event["ex_date"]) <=
                        now.date() + timedelta(days=3)
                        for event in future_actions):
                    raise ValueError("CORPORATE_ACTION_BLACKOUT")
            except (ValueError, TypeError, KeyError):
                outcomes.append({"ticker": ticker,
                                 "status": "CORPORATE_ACTION_BLACKOUT"})
                continue
        order = next((o for o in state["orders"] if o.get("id") == identifier), None)
        if item["side"] != "BUY":
            outcomes.append({"ticker": ticker, "status": "ONLY_RESEARCH_BUYS_SUPPORTED"})
            continue
        if order is not None and order["status"] in ("FILLED", "REJECTED", "CANCELLED"):
            outcome = {"ticker": ticker, "status": order["status"]}
            if order["status"] == "CANCELLED":
                reason = next((event.get("reason") for event in reversed(state["events"])
                               if event.get("kind") == "CANCELLED" and
                               event.get("order_id") == identifier), None)
                if isinstance(reason, str):
                    outcome["reason"] = reason
            outcomes.append(outcome)
            continue
        from .nifty500_universe import current_nifty500_master
        try:
            approved = current_nifty500_master(
                _application_root(root), now=real_clock().astimezone(IST))
            eligible_member = ticker in approved
        except (OSError, TypeError, ValueError):
            eligible_member = False
        if not eligible_member:
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, real_clock().astimezone(IST),
                              "NIFTY500_MEMBERSHIP_REQUIRED")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "NIFTY500_MEMBERSHIP_REQUIRED"})
            continue
        from .overnight_eod_guard import blocks_new_buy
        if blocks_new_buy(state, ticker):
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, real_clock().astimezone(IST),
                              "UNRESOLVED_EOD_RISK_BLOCKS_ENTRY")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "EOD_RISK_UNRESOLVED_ENTRY_BLOCKED"})
            continue
        if broker.entry_invalidated(
                order["signal_id"] if order is not None else identifier, identifier):
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, real_clock().astimezone(IST),
                              "TERMINAL_EXIT_BLOCKS_REENTRY")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "TERMINAL_EXIT_BLOCKS_REENTRY"})
            continue
        current = real_clock().astimezone(IST)
        if donchian:
            from .swing_donchian_entry import window_ok
            # A sequential Nifty 500 execution pass may span 09:25. A
            # pre-loop clock check does not authorize a late submitted BUY.
            live_bounds = nse_session(
                current.date(), now=current, root=account_root)
            if not window_ok(current, live_bounds):
                outcomes.append({"ticker": ticker, "status":
                                 "DONCHIAN_PER_ACTION_WINDOW_CLOSED"})
                continue
            from .market_session_runtime import current_window
            proof = current_window(
                current.date(), root=account_root, now=current)
            if not isinstance(proof, dict) or proof.get("kind") != "NORMAL":
                outcomes.append({"ticker": ticker, "status":
                                 "DONCHIAN_NORMAL_NSE_SESSION_NOT_VERIFIED"})
                continue
        if read_control(control_path(root.parents[2] / "paper-lifecycle.json"))["halted"]:
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, current, "GLOBAL_ENTRY_HALT")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "ENTRY_HALT"})
            continue
        try:
            quote, qt = quote_loader(manager, ticker, current, real_time=real_time)
        except (ValueError, TypeError, KeyError, OSError):
            outcomes.append({"ticker": ticker, "status": "DATA_UNAVAILABLE"})
            continue
        if (broker.position(ticker) is not None and order is None) or (
                broker.pending(ticker, "SELL")):
            outcomes.append({"ticker": ticker, "status": "HOLDING_OR_EXIT_CONFLICT"})
            continue
        if order is None:
            if donchian:
                from .swing_donchian_entry import sizing as donchian_sizing
                try:
                    qty, sizing, reason = donchian_sizing(
                        state, broker, item, quote)
                except (ValueError, TypeError, KeyError) as exc:
                    qty, sizing, reason = 0, None, str(exc)
            else:
                qty, sizing, reason = _budget(state, broker, item, quote)
            if reason != "READY":
                outcomes.append({"ticker": ticker, "status": reason})
                continue
            if donchian:
                reserve_unit = sizing["reserve_unit"]
                reserve = sizing["reserve_total"]
                risk = sizing["risk_cap"]
                expected = sizing["max_fill_price"]
            else:
                reserve_unit, reserve, risk, expected = sizing
            order = broker.submit({
                "id": identifier, "ticker": ticker, "side": "BUY",
                "instrument_id": "NSE:" + ticker[:-3] + "-EQ",
                "signal_id": identifier, "source_strategy": "swing",
                **{key: item[key] for key in (
                    "strategy_id", "strategy_version", "risk_policy_version",
                    "cost_policy_version", "exit_policy_version") if key in item},
                "reason": "SWING_NEXT_SESSION_INTRADAY_PAPER",
                "quantity": qty, "reserved_inr": float(reserve),
                "reserve_per_share_inr": float(reserve_unit),
                "max_fill_price_inr": float(expected),
                "stop_inr": float(dec(item["stop"])),
                "target_inr": None if donchian else float(dec(item["target"])),
                **({"sector": item["sector"],
                    "source_date": batch["source_date"],
                    "initial_atr14": item["atr14"],
                    "initial_risk_per_share_inr": sizing["initial_risk_per_share"],
                    "catastrophe_risk_estimate_inr":
                        sizing["catastrophe_risk_estimate"],
                    "source_close_inr": item["reference_close"]}
                   if donchian else {}),
                **({"t1_inr": float(item["t1"])}
                   if item.get("t1") is not None else {}),
                "risk_cap_inr": float(risk),
                "risk_fingerprint": identifier,
                "execution_model": MODEL,
                "expires_at": datetime.combine(
                    eligible,
                    datetime.strptime("09:25", "%H:%M").time() if donchian else
                    bounds[1] if bounds else
                    datetime.strptime(END_OF_SESSION, "%H:%M").time(),
                    IST).isoformat()}, current)
            _save(root, state)
        else:
            if donchian:
                reference = dec(item["reference_close"])
                ask = dec(quote["ask"])
                if not reference * Decimal(".99") <= ask <= reference * Decimal("1.015"):
                    broker.cancel(order, current, "DONCHIAN_ENTRY_GAP_CHANGED")
                    _save(root, state)
                    outcomes.append({"ticker": ticker,
                                     "status": "DONCHIAN_ENTRY_GAP_CHANGED"})
                    continue
            if not _entry_spread_ok(quote):
                outcomes.append({"ticker": ticker, "status": "SWING_ENTRY_SPREAD_TOO_WIDE"})
                continue
            # A pending order is NOT a permanent authority to buy at any
            # later quote. The source buy-stop and gap cap must still hold.
            if donchian:
                # Marketable ask inside the source close +/- entry gap band;
                # never reuse a previous Clenow buy-stop threshold.
                pass
            else:
                policy = _policy(state)
                entry = money(item["reference_close"])
                stop = money(item["stop"])
                ask = money(quote["ask"])
                gap_cap = min(entry * (1 + dec(policy["max_gap_pct"]) / 100),
                              entry + (entry - stop) / 2)
                if ask > gap_cap:
                    broker.cancel(order, current, "SWING_ENTRY_GAP_EXCEEDED")
                    _save(root, state)
                    outcomes.append({"ticker": ticker, "status": "SWING_ENTRY_GAP_EXCEEDED"})
                    continue
                if ask < entry:
                    outcomes.append({"ticker": ticker, "status": "AWAITING_SWING_BUY_STOP_TRIGGER"})
                    continue
        try:
            volume, bar_start = bar_loader(
                manager, ticker, real_clock().astimezone(IST), qt, real_time=real_time)
            fill = broker.fill(order, real_clock().astimezone(IST), quote,
                               volume, bar_start)
            if fill is not None:
                _save(root, state)
                outcomes.append({"ticker": ticker, "status": "BUY_FILLED",
                                 "quantity": fill["quantity"]})
            elif order["status"] in ("PENDING", "PARTIAL"):
                _save(root, state)
                outcomes.append({"ticker": ticker, "status":
                                 order.get("pending_reason", "ENTRY_LIQUIDITY_PENDING")})
        except (ValueError, TypeError, KeyError, OSError):
            order["pending_reason"] = "EXECUTABLE_EVIDENCE_UNAVAILABLE"
            _save(root, state)
            outcomes.append({"ticker": ticker, "status": "DATA_UNAVAILABLE"})
    return outcomes
