"""Opt-in next-session Clenow positional paper execution adapter.

Reuses shared Swing batch calendar/expiry, the established overnight ledger,
LocalPaperBroker, fee schedule, market-data quote/candle validation and locks.
It never computes Clenow rankings or changes weekly rebalance rules.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from .auto_paper_broker import dec, money
from .core import IST
from .entry_control import control_path, read_control
from .overnight_paper import _policy, _date, _stamp, _pct_floor, OvernightError
from .paper_costs import fill_charges
from .paper_lifecycle import _save
from .market_scanner import session as nse_session
from .swing_entry_session import (_pending_batch, first_session, _application_root,
                                   expire_if_due as _shared_expire,
                                   _entry_spread_ok)

MODEL = "NEXT_SESSION_INTRADAY_PAPER"
PREFIX = "POSITIONALE|"


def _momentum_retry_days(source_day, now, root):
    """Retry for at most three verified market sessions of the new month."""
    from .market_scanner import trading_day
    first = first_session(source_day, now=now, root=root)
    days = [first]
    cursor = first + timedelta(days=1)
    while len(days) < 3 and cursor.month == first.month:
        if trading_day(cursor, now=now, root=root)[0]:
            days.append(cursor)
        cursor += timedelta(days=1)
        if (cursor - first).days > 15:
            raise OvernightError("MONTHLY_RETRY_CALENDAR_UNVERIFIED")
    return tuple(days)


def expire_if_due(root, state, broker, now):
    """Carry new monthly batch through restart until final retry closes."""
    if state.get("portfolio_id") != "overnight-positional":
        raise OvernightError("POSITIONAL_PORTFOLIO_ID_MISMATCH")
    batch = _pending_batch(state)
    from .positional_momentum import PROFILE
    if batch and batch.get("strategy_version") == PROFILE:
        from .swing_entry_session import _finish
        account_root = _application_root(root)
        dates = _momentum_retry_days(
            _date(batch["source_date"]), now, account_root)
        last = dates[-1]
        bounds = nse_session(last, now=now, root=account_root)
        close = bounds[1] if bounds else time(15, 30)
        if now.date() > last or (now.date() == last and now.time() >= close):
            _finish(state, broker, batch, now, order_prefix=PREFIX,
                    strategy="positional")
            batch["retry_exhausted"] = True
            _save(root, state)
            return {"status": batch["status"],
                    "reason": "MONTHLY_REBALANCE_RETRY_WINDOW_EXHAUSTED",
                    "batch_id": batch["id"], "execution_model": MODEL}
        return None
    return _shared_expire(root, state, broker, now, strategy="positional",
                          order_prefix=PREFIX)


def _protected_delta(state, plan, held):
    """Reject altered research except verified protective SELL reductions.

    Positional exits and downward resizes never recreate positions after an
    intraday stop. To honor source target_shares following a stop, reduce
    only the remaining amount above that source target.
    """
    previous = plan["expected_held_shares"]
    target = plan.get("target_held_shares")
    if type(previous) is not int or type(target) is not int or (
            previous < 0 or target < 0):
        raise OvernightError("INVALID_POSITIONAL_STAGED_QUANTITY")
    is_buy = plan["side"] == "BUY"
    if previous == held:
        return plan["quantity"], "UNCHANGED"
    if is_buy or held > previous:
        return 0, "HOLDINGS_CHANGED_SINCE_WEEKLY_REVIEW"
    exits = [o for o in state["orders"]
             if o.get("id", "").startswith("POSITIONALM|") and
                o.get("ticker") == plan["ticker"] and
                o.get("side") == "SELL" and
                o.get("filled_quantity", 0) > 0]
    if not exits:
        return 0, "HOLDINGS_CHANGED_WITHOUT_PROTECTION_PROOF"
    return max(0, held - target), "PROTECTIVE_EXIT_RECONCILED"


def _new_buy_budget(state, broker, plan, quote, currently):
    policy = _policy(state)
    bid, ask = dec(quote["bid"]), dec(quote["ask"])
    source = dec(plan["reference_close"])
    stop, target = dec(plan["stop"]), dec(plan["target"])
    if not _entry_spread_ok(quote):
        return 0, None, "POSITIONAL_ENTRY_SPREAD_TOO_WIDE"
    if abs(ask / source - 1) * 100 > dec(policy["max_gap_pct"]):
        return 0, None, "POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE"
    expected = money(ask * (1 + dec(policy["slippage_bps_per_side"]) / 10000))
    if not stop < expected < target:
        return 0, None, "POSITIONAL_BRACKET_INVALIDATED"
    if currently is None and len(state["positions"]) >= policy["max_positions"]:
        return 0, None, "POSITIONAL_MAX_POSITIONS"
    cash = dec(broker.available_cash())
    invested = sum(dec(p["average_cost_inr"]) * p["quantity"]
                   for p in state["positions"])
    equity = dec(state["cash_inr"]) + invested
    own = dec(currently["average_cost_inr"]) * currently["quantity"] if currently else Decimal(0)
    position_room = equity * dec(policy["max_position_pct"]) / 100 - own
    exposure_room = equity * dec(policy["max_portfolio_exposure_pct"]) / 100 - invested
    cash_room = cash - equity * dec(policy["cash_buffer_pct"]) / 100
    risk_room = equity * dec(policy["max_loss_per_buy_pct"]) / 100
    if expected <= stop:
        return 0, None, "POSITIONAL_ENTRY_RISK_INVALID"
    qty = min(
        plan["quantity"],
        _pct_floor(position_room, expected),
        _pct_floor(exposure_room, expected),
        _pct_floor(cash_room, expected * Decimal("1.02")),
        _pct_floor(risk_room - Decimal("2"), expected - stop))
    while qty > 0:
        fee = dec(fill_charges(state["overnight_cost_schedule"],
                               "BUY", money(expected * qty))["total_inr"])
        reserve_unit = money(expected + (fee + Decimal("2")) / qty + Decimal("0.01"))
        reserve = money(reserve_unit * qty)
        risk = money(qty * (expected - stop) + fee + Decimal("1"))
        if reserve <= cash and reserve <= cash_room and risk <= risk_room:
            return qty, (reserve_unit, reserve, risk, expected), "READY"
        qty -= 1
    return 0, None, "POSITIONAL_RISK_OR_CASH_LIMIT"


def _pending_entry_valid(plan, quote, state):
    policy = _policy(state)
    source = dec(plan["reference_close"])
    ask = dec(quote["ask"])
    if not _entry_spread_ok(quote):
        return "POSITIONAL_ENTRY_SPREAD_TOO_WIDE"
    if abs(ask / source - 1) * 100 > dec(policy["max_gap_pct"]):
        return "POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE"
    return None


def _fresh_flags_match(plan, audited):
    """The research-time sector is not permission to buy after reclassification."""
    return bool(
        isinstance(audited, dict) and
        audited.get("adjusted_prices_verified") is True and
        audited.get("surveillance_verified") is True and
        audited.get("circuit_history_verified") is True and
        isinstance(audited.get("sector"), str) and
        audited.get("sector") == plan.get("sector") and
        audited.get("asm_stage") == 0 and
        audited.get("gsm_stage") == 0 and
        audited.get("t2t") is False)


def process(root, state, broker, manager, now, real_clock, quote_loader,
            bar_loader, *, real_time=False):
    """Apply staged weekly Clenow deltas on the next *eligible* NSE session.

    SELL and downward-resize actions are considered before any BUY; stop
    orders have priority outside this adapter. No AI calls or broker orders.
    """
    if state.get("portfolio_id") != "overnight-positional" or (
            state.get("overnight_strategy") != "positional") or (
            state.get("mode") != "PAPER_ONLY") or (
            state.get("orders_possible") is not False):
        raise OvernightError("POSITIONAL_ACCOUNT_ISOLATION_VIOLATION")
    from .strategy_controls import apply as apply_controls
    try:
        if apply_controls(state,"positional",_application_root(root),now):_save(root,state)
    except (ValueError,OSError):
        return [{"status":"STRATEGY_CONTROLS_UNAVAILABLE_NO_BUYS"}]
    batch = _pending_batch(state)
    if batch is None:
        return []
    from .positional_momentum import PROFILE
    momentum = batch.get("strategy_version") == PROFILE
    closed = expire_if_due(root, state, broker, now)
    if closed:
        return [closed]
    account_root = _application_root(root)
    eligible = first_session(_date(batch["source_date"]),
                             now=now, root=account_root)
    valid_days = (_momentum_retry_days(
        _date(batch["source_date"]), now, account_root) if momentum
        else (eligible,))
    bounds = nse_session(now.date(), now=now, root=account_root)
    if now.date() < eligible:
        return [{"status": "WAIT_NEXT_ELIGIBLE_SESSION", "batch_id": batch["id"]}]
    if now.date() not in valid_days:
        return [{"status": ("NOT_ELIGIBLE_MONTHLY_RETRY_SESSION" if momentum
                            else "NOT_ELIGIBLE_NEXT_SESSION"),
                 "batch_id": batch["id"]}]
    # Research staged after a session opened cannot enter that session;
    # it may still recover on a later verified session of the same month.
    if _stamp(batch["source_generated_at"]) >= datetime.combine(
            now.date(), bounds[0] if bounds else time(9, 15), IST):
        return [{"status": "POSITIONAL_RETRY_SOURCE_CREATED_AFTER_SESSION_OPEN",
                 "batch_id": batch["id"]}]

    outcomes = []
    fresh_flags = None
    # The opening monthly session needs the SAME fresh previous-session
    # Nifty 500 regime and surveillance proof as later retries. The staged
    # month-end research is not perpetual permission to BUY.
    if momentum:
        try:
            from .swing_official_prevclose import previous_completed_session
            from .positional_momentum import index_regime
            from .positional_eligibility import load as load_eligibility
            from .nifty500_universe import current_nifty500_master
            # The latest calendar date may be a Sunday or exchange holiday.
            # Every initial/retry BUY needs the latest completed NSE session,
            # not a nonexistent audit and not the old month-end snapshot.
            prior_day = previous_completed_session(
                now.date(), root=account_root, now=now)
            index_doc = manager.fetch_daily_history("^NIFTY500", prior_day)
            if (index_doc.get("provider") != "UPSTOX" or
                    index_regime(index_doc["bars"], prior_day)["state"] != "RISK-ON"):
                raise OvernightError("MONTHLY_RETRY_INDEX_REGIME_BLOCKS_BUYS")
            members = current_nifty500_master(account_root, now=now)
            fresh_flags = load_eligibility(
                account_root, prior_day, members, now=now)
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            fresh_flags = {}
    # New positions only execute within the specified 10:00-11:00 regular
    # continuous session. Existing protective SELL intents are monitored
    # independently and are never disabled by this BUY window.
    if momentum:
        from .positional_momentum_entry import window_ok
    # The original staged order is SELL-before-BUY; never recalculate
    # the weekly momentum ranking or resize proposal during this session.
    for plan in batch["actions"]:
        ticker, side = plan["ticker"], plan["side"]
        if momentum and not window_ok(now, bounds, side):
            outcomes.append({"ticker": ticker, "side": side,
                "status": ("WAIT_MOMENTUM_10_11_WINDOW" if
                           now.time() < time(10, 0) else
                           "MOMENTUM_ENTRY_WINDOW_CLOSED"),
                "batch_id": batch["id"]})
            continue
        if momentum and side == "BUY":
            from .market_session_runtime import current_window
            proof = current_window(now.date(), root=account_root, now=now)
            if not isinstance(proof, dict) or proof.get("kind") != "NORMAL":
                outcomes.append({"ticker": ticker, "side": side,
                                 "status": "FRESH_NORMAL_NSE_SESSION_REQUIRED",
                                 "batch_id": batch["id"]})
                continue
        identifier = PREFIX + batch["id"] + "|" + side + "|" + ticker
        order = next((o for o in state["orders"] if o.get("id") == identifier), None)
        if order is not None and order["status"] in ("CANCELLED", "REJECTED", "FILLED"):
            outcomes.append({"ticker": ticker, "status": order["status"]})
            continue
        if side == "BUY" and momentum:
            audited = (fresh_flags or {}).get(ticker)
            if not _fresh_flags_match(plan, audited):
                if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                    broker.cancel(order, real_clock().astimezone(IST),
                                  "FRESH_EOD_ELIGIBILITY_UNAVAILABLE")
                    _save(root, state)
                outcomes.append({"ticker": ticker,
                                 "status": "FRESH_PREVIOUS_SESSION_ELIGIBILITY_REQUIRED"})
                continue
            # A known ex-date immediately around this entry is not ordinary
            # market slippage. Abort until a fresh price-adjusted signal
            # history has been recomputed; no guessed ex-date gap fills.
            next_events = audited.get("future_price_actions", ())
            try:
                if not isinstance(next_events, (list, tuple)) or any(
                        not isinstance(event, dict) or
                        not isinstance(event.get("ex_date"), str)
                        for event in next_events):
                    raise ValueError("UNKNOWN_CORPORATE_ACTION_EVIDENCE")
                near_event = any(
                    now.date() <= _date(event["ex_date"]) <=
                    now.date() + timedelta(days=3)
                    for event in next_events)
            except (ValueError, TypeError, KeyError):
                near_event = True  # do not treat a malformed ex-date as safe
            if near_event:
                if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                    broker.cancel(order, real_clock().astimezone(IST),
                                  "CORPORATE_ACTION_EVENT_OR_PROOF_BLOCKS_BUY")
                    _save(root, state)
                outcomes.append({"ticker": ticker,
                                 "status": "UPCOMING_OR_UNVERIFIED_CORPORATE_ACTION"})
                continue
        if side == "BUY":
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
        if side == "BUY" and broker.entry_invalidated(
                order["signal_id"] if order is not None else identifier, identifier):
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, real_clock().astimezone(IST),
                              "TERMINAL_EXIT_BLOCKS_REENTRY")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "TERMINAL_EXIT_BLOCKS_REENTRY"})
            continue
        current = real_clock().astimezone(IST)
        if (current.date() not in valid_days or not bounds or
                not bounds[0] <= current.time() < bounds[1]):
            outcomes.append({"ticker": ticker, "status": "ENTRY_SESSION_CLOSED"})
            continue
        if momentum:
            # A 500-stock pass may cross 11:00 between symbols. Check the
            # action's actual clock, not only the snapshot taken at start.
            instant_bounds = nse_session(
                current.date(), now=current, root=account_root)
            if not window_ok(current, instant_bounds, side):
                outcomes.append({"ticker": ticker, "side": side,
                                 "status": "MOMENTUM_EXECUTION_WINDOW_CLOSED"})
                continue
            if side == "BUY":
                from .market_session_runtime import current_window
                instant_proof = current_window(
                    current.date(), root=account_root, now=current)
                if (not isinstance(instant_proof, dict) or
                        instant_proof.get("kind") != "NORMAL"):
                    outcomes.append({"ticker": ticker, "side": side,
                                     "status": "FRESH_NORMAL_NSE_SESSION_REQUIRED"})
                    continue
        halted = read_control(control_path(root.parents[2] / "paper-lifecycle.json"))["halted"]
        if side == "BUY" and halted:
            if order is not None and order["status"] in ("PENDING", "PARTIAL"):
                broker.cancel(order, current, "GLOBAL_ENTRY_HALT")
                _save(root, state)
            outcomes.append({"ticker": ticker, "status": "ENTRY_HALT"})
            continue
        position = broker.position(ticker)
        held = position["quantity"] if position else 0
        if side == "BUY" and broker.pending(ticker, "SELL"):
            outcomes.append({"ticker": ticker, "status": "PROTECTIVE_SELL_PRIORITY"})
            continue
        if side == "SELL":
            # A pending protective exit must finish first. A pending *rebalance*
            # exit is handled below without creating an incompatible duplicate.
            other_sells = [o for o in broker.pending(ticker, "SELL")
                           if o is not order]
            if other_sells:
                outcomes.append({"ticker": ticker,
                                 "status": "PROTECTIVE_SELL_PRIORITY"})
                continue
        if order is None:
            qty, guard = _protected_delta(state, plan, held)
            if guard not in ("UNCHANGED", "PROTECTIVE_EXIT_RECONCILED"):
                outcomes.append({"ticker": ticker, "status": guard})
                continue
            if qty == 0:
                outcomes.append({"ticker": ticker, "status": "NO_REBALANCE_REMAINDER"})
                continue
        else:
            qty = order["quantity"] - order["filled_quantity"]
            if side == "SELL" and qty > held:
                # Staged reductions cannot consume shares already sold.
                broker.cancel(order, current, "HOLDING_CHANGED_DURING_WEEKLY_REBALANCE")
                _save(root, state)
                outcomes.append({"ticker": ticker, "status": "REBALANCE_REMAINDER_INVALID"})
                continue

        try:
            quote, qt = quote_loader(manager, ticker, current, real_time=real_time)
        except (OvernightError, ValueError, TypeError, KeyError, IndexError, OSError):
            outcomes.append({"ticker": ticker, "status": "DATA_UNAVAILABLE"})
            continue
        if side == "BUY":
            reason = (None if momentum else _pending_entry_valid(plan, quote, state))
            if momentum:
                # A partially filled month-end order is never exempt from
                # the gap/spread recheck just because it was once approved.
                # The originally staged signal close is the immutable anchor.
                try:
                    reference = dec(plan["reference_close"])
                    observed = dec(quote["price"])
                    maximum_gap = dec(_policy(state)["max_gap_pct"])
                    if reference <= 0 or observed <= 0 or (
                            abs(observed / reference - 1) * 100 > maximum_gap):
                        reason = "POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE"
                    elif not _entry_spread_ok(quote):
                        reason = "POSITIONAL_ENTRY_SPREAD_TOO_WIDE"
                except (ValueError, KeyError, TypeError):
                    reason = "POSITIONAL_GAP_OR_SPREAD_EVIDENCE_UNAVAILABLE"
            if reason:
                if momentum and order is not None and order["status"] in (
                        "PENDING", "PARTIAL") and reason in (
                        "POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE",
                        "POSITIONAL_GAP_OR_SPREAD_EVIDENCE_UNAVAILABLE",
                        "POSITIONAL_ENTRY_SPREAD_TOO_WIDE"):
                    # A new later-session quote may be safe again, but this
                    # old submitted order has now lost its entry authorization.
                    # Do not revive cancelled shares without a new review.
                    broker.cancel(order, current, reason)
                    _save(root, state)
                elif order is not None and reason == "POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE":
                    broker.cancel(order, current, reason)
                    _save(root, state)
                outcomes.append({"ticker": ticker, "status": reason})
                continue
            if order is None:
                if momentum:
                    from .positional_momentum_entry import sizing as new_budget
                    try:
                        size, sizing, reason = new_budget(
                            state, broker, plan, quote, position)
                    except ValueError as exc:
                        size, sizing, reason = 0, None, str(exc)
                else:
                    size, sizing, reason = _new_buy_budget(
                        state, broker, plan, quote, position)
                if reason != "READY":
                    outcomes.append({"ticker": ticker, "status": reason})
                    continue
                reserve_unit, reserve, risk, expected = sizing
                if not momentum and (
                        plan.get("target") is None or plan.get("stop") is None):
                    outcomes.append({"ticker": ticker,
                                     "status": "POSITIONAL_BRACKET_MISSING"})
                    continue
                if momentum and plan.get("target") is not None:
                    outcomes.append({"ticker": ticker,
                                     "status": "MOMENTUM_TARGET_MUST_BE_NULL"})
                    continue
                order = broker.submit({
                    "id": identifier, "ticker": ticker, "side": "BUY",
                    "instrument_id": "NSE:" + ticker[:-3] + "-EQ",
                    "signal_id": position["signal_id"] if position else identifier,
                    "source_strategy": "positional",
                    **{key: plan[key] for key in (
                        "strategy_id", "strategy_version", "risk_policy_version",
                        "cost_policy_version", "exit_policy_version") if key in plan},
                    "quantity": size, "reserved_inr": float(reserve),
                    "reserve_per_share_inr": float(reserve_unit),
                    "max_fill_price_inr": float(
                        expected if momentum else expected + Decimal("0.01")),
                    "sector": plan.get("sector") if momentum else None,
                    "stop_inr": float(dec(plan["stop"])),
                    "target_inr": (None if momentum else float(dec(plan["target"]))),
                    "risk_cap_inr": float(risk),
                    "risk_fingerprint": batch["id"],
                    "reason": ("POSITIONAL_MONTHLY_" if momentum else
                               "POSITIONAL_WEEKLY_") + plan["source_action"],
                    "execution_model": MODEL,
                    "expires_at": datetime.combine(
                        valid_days[-1] if momentum else eligible,
                        bounds[1] if bounds else time(15, 30),
                        IST).isoformat(),
                    "target_is_research_only": not momentum}, current)
                _save(root, state)
        elif order is None:
            order = broker.submit({
                "id": identifier, "ticker": ticker, "side": "SELL",
                "signal_id": position["signal_id"] if position else identifier,
                "instrument_id": position["instrument_id"] if position else None,
                "source_strategy": "positional",
                "quantity": qty, "reserved_inr": 0.0,
                "risk_fingerprint": batch["id"],
                "reason": ("POSITIONAL_MONTHLY_" if momentum else
                           "POSITIONAL_WEEKLY_") + plan["source_action"],
                "execution_model": MODEL}, current)
            _save(root, state)
        try:
            volume, bar_start = bar_loader(
                manager, ticker, real_clock().astimezone(IST), qt,
                real_time=real_time)
            filled = broker.fill(order, real_clock().astimezone(IST),
                                 quote, volume, bar_start)
            if filled is not None:
                _save(root, state)
                outcomes.append({"ticker": ticker, "status": "PAPER_FILL_RECORDED",
                                 "side": side, "quantity": filled["quantity"]})
            elif order["status"] in ("PENDING", "PARTIAL"):
                _save(root, state)
                outcomes.append({"ticker": ticker, "status": order.get(
                    "pending_reason", "LIQUIDITY_PENDING")})
        except (OvernightError, ValueError, TypeError, KeyError,
                IndexError, OSError):
            order["pending_reason"] = "EXECUTABLE_EVIDENCE_UNAVAILABLE"
            _save(root, state)
            outcomes.append({"ticker": ticker, "status": "DATA_UNAVAILABLE"})
    return outcomes
