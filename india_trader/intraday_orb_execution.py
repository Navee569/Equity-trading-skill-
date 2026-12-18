"""Stage 4 Gemini ORB: version-gated local paper entry and independent exit.

This module supplements PaperLifecycle; it does not modify historical Clenow,
swing, positional or legacy intraday holdings. Existing SELLs always take
priority, including during index/surveillance/news outages. No live broker.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_FLOOR
import math

from .auto_paper_broker import money, dec
from .core import IST, DataError
from .failure_diagnostics import exception_details
from .entry_control import read_control, control_path
from .orb_gemini import (
    PROFILE, ORBGeminiError, first_signal, entry_quote,
    actual_bracket, risk_room, trailing, FLAT, SPREAD_PCT, MAX_TRADE_RISK)
from .stage5_paper_fee_bridge import anticipated_fees
from .paper_lifecycle import _verified_snapshot, _stamp, _save
from .intraday_orb_universe import load as load_watch
from .market_session_runtime import current_window
from .nifty500_universe import current_nifty500_master


def _root(lifecycle):
    return lifecycle.state_path.parents[2]


def _approved_quote(lifecycle, now, clean, quote):
    root = _root(lifecycle)
    witness = current_window(now.date(), root=root, now=now)
    verified = isinstance(witness, dict) and witness.get("kind") == "NORMAL"
    return entry_quote(quote, now=now, expected=clean["ticker"],
                       previous_close=clean["prior_close"],
                       opening_price=clean["session_open_price"],
                       verified_normal=verified)


def _market_index(lifecycle, now, official_close):
    """Intraday -1.5% Nifty 500 new-entry halt with fresh quote provenance."""
    from .intraday_sources import upstox_nifty500_index_quote
    index = upstox_nifty500_index_quote(now=now)
    if (not isinstance(index, dict) or
            index.get("provider") != "UPSTOX" or
            index.get("entry_ready") is not True):
        raise ORBGeminiError("ORB_LIVE_NIFTY500_INDEX_UNVERIFIED")
    stamp = _stamp(index["time"])
    if stamp.date() != now.date() or not 0 <= (now-stamp).total_seconds() <= 10:
        raise ORBGeminiError("ORB_LIVE_NIFTY500_INDEX_STALE")
    current = dec(index["price"])
    if current <= 0 or dec(official_close) <= 0:
        raise ORBGeminiError("ORB_LIVE_NIFTY500_INDEX_INVALID")
    # The prior completed benchmark close and broker's prev-close quote
    # must be the same index and session, not merely a symbol label.
    broker_previous = dec(index.get("prev_close"))
    if (broker_previous <= 0 or
            abs(broker_previous/dec(official_close)-1) > Decimal(".001")):
        raise ORBGeminiError("ORB_NIFTY500_PREVIOUS_CLOSE_DISAGREES")
    if current/dec(official_close)-1 <= Decimal("-.015"):
        raise ORBGeminiError("ORB_INDEX_FELL_MORE_THAN_1_5PCT")
    return {"at": stamp.isoformat(), "price": float(current),
            "official_previous_close": float(dec(official_close)),
            "provider": "UPSTOX", "paper_only": True}


def _selected(lifecycle, now, clean, raw):
    root = _root(lifecycle)
    watch = load_watch(root, now, current_nifty500_master(root, now=now))
    if (raw.get("strategy_version") != PROFILE or
            clean.get("strategy_version") != PROFILE or
            raw.get("entry_research_date") != watch["research_date"] or
            raw.get("entry_research_sha256") != watch["index_sha256"]):
        raise ORBGeminiError("ORB_VERSIONED_RESEARCH_HANDOFF_MISMATCH")
    selection = next((r for r in watch["watchlist"]
                      if r["ticker"] == clean["ticker"]), None)
    if (selection is None or selection["sector"] != clean["sector"] or
            dec(selection["prev_close"]) != dec(clean["prior_close"])):
        raise ORBGeminiError("ORB_NOT_VERIFIED_IN_TOP25")
    from .orb_gemini import validate_nightly
    validate_nightly(watch["market"], selection)
    return watch, selection


def entry_one(lifecycle, state, clean, raw, now, report, *, clock_fn=None):
    """Called under the existing shared paper ledger lock."""
    ticker = clean["ticker"]
    broker = lifecycle._broker(state)
    root = _root(lifecycle)
    audit_context = {}
    current = now
    try:
        if state.get("active_strategy_version") != PROFILE:
            raise ORBGeminiError("ORB_GEMINI_PROFILE_NOT_ACTIVE")
        if read_control(control_path(lifecycle.state_path))["halted"]:
            raise ORBGeminiError("ORB_NEW_ENTRIES_HALTED")
        today = now.date().isoformat()
        if any(o.get("ticker") == ticker and o.get("side") == "BUY" and
               o.get("submitted_at", "")[:10] == today
               for o in state["orders"]):
            raise ORBGeminiError("ORB_ONE_ENTRY_PER_STOCK_PER_DAY")
        if broker.position(ticker) or broker.pending(ticker, "BUY"):
            raise ORBGeminiError("ORB_ALREADY_HELD_OR_PENDING")
        # Keep pre-existing hard limits on daily orders/trades even if new
        # strategy-specific dynamic risk would otherwise authorize more.
        submitted_today = [
            o for o in state["orders"]
            if o.get("submitted_at", "")[:10] == today]
        if (sum(o.get("side") == "BUY" for o in submitted_today) >=
                lifecycle.cfg["_risk"]["max_trades_per_day"]):
            raise ORBGeminiError("ORB_DAILY_ENTRY_COUNT_LIMIT")
        if (len(submitted_today) >=
                lifecycle.cfg["_risk"]["max_orders_per_day"]):
            raise ORBGeminiError("ORB_DAILY_ORDER_COUNT_LIMIT")
        watch, selected = _selected(lifecycle, now, clean, raw)
        from .orb_signal_evidence import (
            verify_scanner, differences, snapshot as evidence_snapshot,
            save as save_evidence, fresh_source)
        original = verify_scanner(root, raw)
        if original is not None:
            audit_context["orb_scanner_evidence_sha256"] = raw["orb_scanner_evidence_sha256"]
        from .swing_nse_events import (
            collect as collect_events, check as check_events)
        members = current_nifty500_master(root, now=now)
        cached = state.get("orb_gemini_events")
        try:
            if (not isinstance(cached, dict) or
                    cached.get("as_of") != watch["research_date"] or
                    set(cached.get("stocks", {})) != set(members)):
                raise ValueError("ORB_EVENT_MEMBERSHIP_OR_SOURCE_MISMATCH")
            check_events(cached, ticker, now.date(),
                         max_age_seconds=300, now=now)
            fresh_events = cached
        except ValueError:
            # The 09:35 live announcement state is never assumed identical
            # to yesterday's EOD board/earnings/corporate-action records.
            from datetime import date
            research_day = date.fromisoformat(watch["research_date"])
            fresh_events = collect_events(
                root, research_day, sorted(members),
                entry_day=now.date(), now=now)
            if fresh_events.get("as_of") != watch["research_date"]:
                raise ORBGeminiError("ORB_EVENT_EOD_SOURCE_DATE_MISMATCH")
        clear, _ = check_events(fresh_events, ticker, now.date(),
                                max_age_seconds=300, now=now)
        if not clear:
            raise ORBGeminiError("ORB_NEWLY_REPORTED_EARNINGS_OR_EX_DATE")
        state["orb_gemini_events"] = fresh_events
        from .orb_macro_blackout import entry_clear
        macro = entry_clear(now.date(), root=root, now=now)
        # The risk-permission is held in the candidate paper ledger for
        # final atomic fill revalidation. Blackout failures block BUY only.
        state["orb_gemini_macro_proof"] = macro
        # Fetch the longer history before obtaining the final fresh quote.
        # Holding an approved quote across another historical request can age
        # it out even when the stream itself is healthy.
        lifecycle.manager.now = None if clock_fn is not None else now
        five = lifecycle.manager.fetch_candles(
            ticker, "5d", interval=5,
            require_entry_ready=True, allow_yahoo=False)
        if five.get("provider") not in ("UPSTOX", "FYERS") or (
                five.get("entry_ready") is not True):
            raise ORBGeminiError("ORB_ATR_PROVIDER_NOT_VERIFIED")
        snap = _verified_snapshot(
            lifecycle.manager, ticker, now,
            max_quote_age=min(10, lifecycle.cfg["max_quote_age_seconds"]),
            need_five=True, clock_fn=clock_fn)
        current = snap["verified_at"]
        _approved_quote(lifecycle, current, clean, snap["quote"])
        if current >= _stamp(raw["expires_at"]):
            raise ORBGeminiError("ORB_SIGNAL_NEXT_BAR_EXPIRED")
        # All data/context requests must finish before the decision clock is
        # fixed. Replay calls retain their explicit point-in-time clock.
        after_history = (clock_fn() if clock_fn is not None else current).astimezone(IST)
        if after_history < current:
            raise ORBGeminiError("ORB_EVIDENCE_CLOCK_MOVED_BACKWARDS")
        current = after_history
        if current >= _stamp(raw["expires_at"]):
            raise ORBGeminiError("ORB_SIGNAL_NEXT_BAR_EXPIRED")
        _approved_quote(lifecycle, current, clean, snap["quote"])
        proof = current_window(current.date(), root=root, now=current)
        try:
            fresh_source(five, current)
            expected = first_signal(
                five["bars"], current,
                session_normal=isinstance(proof, dict) and proof.get("kind") == "NORMAL")
        except ORBGeminiError:
            audit_context["orb_execution_evidence_sha256"] = save_evidence(
                root, evidence_snapshot(ticker, five, current,
                                        error_code="ORB_FINAL_SOURCE_REJECTED"))
            raise
        audit_context["orb_execution_evidence_sha256"] = save_evidence(
            root, evidence_snapshot(ticker, five, current, signal=expected))
        changed = differences(expected, raw)
        if changed:
            audit_context["orb_mismatch_fields"] = changed
            raise ORBGeminiError("ORB_FINAL_FIRST_QUALIFIED_BAR_CHANGED")
        signal_at = _stamp(raw["trigger_at"])
        if not 0 <= (current-signal_at).total_seconds() < 300:
            raise ORBGeminiError("ORB_EXPIRED_FIRST_SIGNAL")
        if not signal_at.time() <= current.time() <= time(13, 35):
            raise ORBGeminiError("ORB_OUTSIDE_FIRST_BREAKOUT_VALIDITY")
        # The nightly index regime is immutable, but today's live market
        # can invalidate a BUY at any moment (not a protective SELL).
        live_index = _market_index(
            lifecycle, current, watch["market"]["nifty500_close"])
        state["orb_gemini_live_index_proof"] = live_index
        stop = dec(expected["stop_inr"])
        ask = dec(snap["quote"]["ask"])
        worst = money(ask*(1+dec(lifecycle.cfg["slippage_bps_per_side"])/10000))
        _, target, risk = actual_bracket(worst, stop)
        fee_ceiling_price = money(worst * Decimal("1.0025"))
        qty_hint = max(1, int((dec(state["cash_inr"]) /
                                max(worst, Decimal(".01"))).to_integral_value(
                                    rounding=ROUND_FLOOR)))
        # Reserve against full candidate sizing, not just one share:
        # brokerage caps and paise rounding apply to order notional.
        estimated_fee = dec(anticipated_fees(
            state, "intraday", PROFILE, "BUY", ticker,
            qty_hint, fee_ceiling_price, current, lifecycle.cfg["cost_schedule"]
        )["total_inr"])
        order = {
            "id": "BUY|" + clean["candidate_id"],
            "ticker": ticker,
            "instrument_id": clean["instrument_id"], "sector": selected["sector"],
            "signal_id": clean["candidate_id"], "side": "BUY",
            "source_strategy": "intraday",
            "strategy_version": PROFILE,
            "quantity": qty_hint, "filled_quantity": 0, "status": "PENDING",
            "submitted_at": current.isoformat(),
            "stop_inr": float(stop), "target_inr": float(target),
            "initial_atr14_5m": expected["atr14_5m"],
            "source_completed_five_at": expected["at"],
            "source_date": watch["research_date"],
            "event_proof_as_of": fresh_events["as_of"],
            "event_proof_captured_at": fresh_events["captured_at"],
            "prior_close_inr": selected["prev_close"],
            "session_open_price_inr": expected["session_open_price"],
            "verified_index_previous_close_inr": watch["market"]["nifty500_close"],
            "execution_model": "INTRADAY_ORB_GEMINI_PAPER",
            "source_index_sha256": watch["index_sha256"],
            "source_signal_close": expected["signal_close"],
            "max_fill_price_inr": float(fee_ceiling_price),
            "risk_cap_inr": float(
                money(MAX_TRADE_RISK*(dec(state["cash_inr"])+sum(
                    dec(state["last_marks"][p["ticker"]]["price_inr"]) *
                    p["quantity"] for p in state["positions"])))),
            "filled_risk_inr": 0,
            "reserved_inr": 0.0,
            "entry_spread_limit_pct": float(SPREAD_PCT),
            "expires_at": expected["expires_at"], "paper_only": True,
        }
        allowed, reason = risk_room(
            state, order, current, worst, estimated_fee,
            cost_schedule=lifecycle.cfg["cost_schedule"])
        if allowed < 1:
            raise ORBGeminiError(reason)
        qty = min(qty_hint, allowed)
        estimated_fee = dec(anticipated_fees(
            state, "intraday", PROFILE, "BUY", ticker,
            qty, fee_ceiling_price, current, lifecycle.cfg["cost_schedule"]
        )["total_inr"])
        exact_room, exact_reason = risk_room(
            state, order, current, worst, estimated_fee,
            cost_schedule=lifecycle.cfg["cost_schedule"])
        if exact_room < qty:
            raise ORBGeminiError(
                exact_reason if exact_room < 1 else
                "ORB_STAGE5_FEE_ADJUSTED_RISK_RECHECK_REQUIRED")
        order["quantity"] = qty
        # Allocate cash for the modeled worst fill AND sufficient configured
        # round-trip fee buffer before a single paper order can be submitted.
        fee_allowance = max(
            dec(lifecycle.cfg["risk_fee_buffer_inr"]),
            estimated_fee)
        per_share = money(dec(order["max_fill_price_inr"]) + fee_allowance/qty)
        order["reserve_per_share_inr"] = float(per_share)
        order["reserved_inr"] = float(money(per_share*qty))
        if order["reserved_inr"] > float(broker.available_cash()):
            raise ORBGeminiError("ORB_CASH_RESERVATION_TOO_HIGH")
        if read_control(control_path(lifecycle.state_path))["halted"]:
            raise ORBGeminiError("ORB_OPERATOR_HALTED_BEFORE_SUBMIT")
        final_clock = (clock_fn() if clock_fn is not None else current).astimezone(IST)
        if final_clock >= _stamp(order["expires_at"]):
            raise ORBGeminiError("ORB_ORDER_EXPIRED_BEFORE_SUBMISSION")
        approved = _approved_quote(lifecycle, final_clock, clean, snap["quote"])
        # LocalPaperBroker.submit makes a new canonical ledger record.
        # Every subsequent simulated fill MUST mutate that stored instance.
        order = broker.submit(order, final_clock)
        state["seen_signals"].append(clean["candidate_id"])
        state["last_marks"][ticker] = {
            "price_inr": snap["quote"]["price"],
            "at": snap["quote"]["time"],
            "provider": snap["quote"]["provider"],
            "mark_kind": "LIVE_INTRADAY_BROKER"}
        _save(lifecycle.state_path, state)
        fill_at = (clock_fn() if clock_fn is not None else current).astimezone(IST)
        simulated = broker.fill(
            order, fill_at, snap["quote"],
            snap["bar"]["volume"], snap["bar_start"])
        if simulated:
            report["fills"].append(simulated)
            decision_status, decision_reason = (
                "BUY_FILLED", "SIMULATED_EXECUTION_RECORDED")
        elif order["status"] == "CANCELLED":
            cancellation = next((
                e.get("reason", "PAPER_BUY_CANCELLED")
                for e in reversed(state["events"])
                if e.get("order_id") == order["id"] and
                e.get("kind") == "CANCELLED"),
                "PAPER_BUY_CANCELLED")
            report["entry_blocked"].append({
                "ticker": ticker, "reason": cancellation})
            decision_status, decision_reason = (
                "BUY_CANCELLED", cancellation)
        else:
            pending = order.get(
                "pending_reason", "AWAITING_EXECUTABLE_BROKER_LIQUIDITY")
            report["entry_wait"].append({
                "ticker": ticker, "reason": pending})
            decision_status, decision_reason = (
                "BUY_PENDING", pending)
        _save(lifecycle.state_path, state)
        lifecycle._record_decision(
            raw, fill_at, "GEMINI_ORB", decision_status, decision_reason,
            # The existing journal/dashboard contract uses fill_quantity.
            # Detailed order status, risk cap and source date remain on the
            # authoritative order referenced by order_id, not extra fields
            # rejected by the bounded decision-history reader.
            order_id=order["id"], **audit_context,
            **({"fill_quantity": simulated["quantity"]} if simulated else {}))
    except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        safe_data_codes = {
            "UPSTOX_NIFTY500_INDEX_TOKEN_UNAVAILABLE",
            "UPSTOX_NIFTY500_LIVE_INDEX_UNAVAILABLE",
            "UPSTOX_NIFTY500_LIVE_INDEX_INVALID_RESPONSE",
            "UPSTOX_NIFTY500_LIVE_INDEX_NOT_VERIFIED",
        }
        reason = (str(exc) if isinstance(exc, ORBGeminiError) or
                  isinstance(exc, DataError) and str(exc) in safe_data_codes
                  else type(exc).__name__)
        if reason == "ORB_FINAL_FIRST_QUALIFIED_BAR_CHANGED" and audit_context.get("orb_mismatch_fields"):
            reason += ": " + audit_context["orb_mismatch_fields"][0].upper()
        report["entry_wait"].append({"ticker": ticker, "reason": reason, **audit_context,
            "failure": exception_details(exc, "ORB_SOURCE_REVALIDATION")})
        if audit_context:
            report.setdefault("orb_revalidation", []).append({
                "ticker": ticker, **audit_context,
                "failure": exception_details(exc, "ORB_SOURCE_REVALIDATION")})
        processed_at = (clock_fn() if clock_fn is not None else current).astimezone(IST)
        lifecycle._record_decision(
            raw, processed_at, "GEMINI_ORB", "ENTRY_BLOCKED", reason[:120], **audit_context)


def _observed_cash_window(now, lifecycle):
    """Use original verified NSE cash timings, including ended special days.

    current_window() intentionally goes stale after the continuous session
    ends. A time-exit SELL intent must remain recoverable after that point,
    so the day's original observed OPEN_VERIFIED window is also accepted.
    Neither path invents a broker fill or reauthorizes a new BUY.
    """
    current = current_window(now.date(), root=_root(lifecycle), now=now)
    if isinstance(current, dict) and current.get("kind") in ("NORMAL", "SPECIAL"):
        return current
    from .market_session_runtime import STATE, _read as read_session
    record = read_session(_root(lifecycle) / STATE)
    if (not isinstance(record, dict) or
            record.get("date") != now.date().isoformat() or
            record.get("paper_only") is not True or
            record.get("orders_possible") is not False):
        return None
    seen = record.get("observed_session")
    if (not isinstance(seen, dict) or
            seen.get("date") != now.date().isoformat() or
            seen.get("kind") not in ("NORMAL", "SPECIAL") or
            not isinstance(seen.get("source"), str) or
            not seen["source"].strip()):
        return None
    try:
        started = _stamp(seen["start_at"])
        ended = _stamp(seen["end_at"])
        witnessed_at = _stamp(record["at"])
        if (started.date() != now.date() or
                ended.date() != now.date() or
                not started < ended or
                witnessed_at < started or witnessed_at > now):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    return seen


def _flat_policy(now, lifecycle):
    """Return (deadline, reason); no fabricated ordinary clock on specials.

    NORMAL -> standard 15:05 or five minutes before verified earlier close.
    SPECIAL -> ONLY actual verified continuous-session end minus five min.
    No usable special witness -> expose uncertainty and retain existing
    stop/target protection instead of staging a premature 15:05 exit.
    """
    now = now.astimezone(IST)
    witness = _observed_cash_window(now, lifecycle)
    if witness is not None:
        try:
            begin = _stamp(witness["start_at"])
            end = _stamp(witness["end_at"])
        except (KeyError, TypeError, ValueError):
            return None, "ORB_TIME_EXIT_SESSION_PROOF_CORRUPT"
        cutoff = end - timedelta(minutes=5)
        if (cutoff <= begin or end.date() != now.date() or
                begin.date() != now.date()):
            return None, "ORB_TIME_EXIT_SESSION_WINDOW_UNVERIFIED"
        if witness["kind"] == "SPECIAL":
            return cutoff.time(), "ORB_GEMINI_TIME_VERIFIED_SPECIAL"
        return min(FLAT, cutoff.time()), (
            "ORB_GEMINI_TIME_1505" if cutoff.time() >= FLAT else
            "ORB_GEMINI_TIME_VERIFIED_EARLY_CLOSE")
    # Backward-compatible verified ordinary/early-close broker policy.
    # A calendar-only late special session is NOT authoritative enough to
    # infer which minutes are continuous non-auction trading.
    try:
        bound = lifecycle._session_bounds(now)
    except (ValueError, TypeError, KeyError, OSError):
        bound = None
    if (isinstance(bound, (tuple, list)) and len(bound) == 2 and
            isinstance(bound[0], time) and isinstance(bound[1], time) and
            bound[0] < bound[1] <= time(15, 15)):
        cutoff = (datetime.combine(now.date(), bound[1], IST) -
                  timedelta(minutes=5)).time()
        if cutoff <= bound[0]:
            return None, "ORB_TIME_EXIT_TOO_SHORT_FOR_VERIFIED_WINDOW"
        return min(FLAT, cutoff), (
            "ORB_GEMINI_TIME_1505" if cutoff >= FLAT else
            "ORB_GEMINI_TIME_VERIFIED_EARLY_CLOSE")
    return None, "ORB_TIME_EXIT_SPECIAL_SESSION_NOT_INDEPENDENTLY_VERIFIED"


def _flat(now, lifecycle):
    """Compatibility helper; None means no verified timed SELL deadline."""
    return _flat_policy(now, lifecycle)[0]


def exit_one(lifecycle, state, position, now, report, *, clock_fn=None):
    """Protect existing Gemini positions, without ANY new-entry dependency."""
    broker = lifecycle._broker(state)
    ticker = position["ticker"]
    observed = (clock_fn() if clock_fn is not None else now).astimezone(IST)
    quote, bar, bar_start = None, None, None
    five = []
    snapshot_failure, fallback_failure = None, None
    try:
        snap = _verified_snapshot(
            lifecycle.manager, ticker, observed,
            lifecycle.cfg["max_quote_age_seconds"], clock_fn=clock_fn)
        quote, bar, bar_start = snap["quote"], snap["bar"], snap["bar_start"]
        observed = snap["verified_at"]
    except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        snapshot_failure = exception_details(exc, "PROTECTIVE_SNAPSHOT")
        try:
            lifecycle.manager.now = None if clock_fn else now
            quote = lifecycle.manager.fetch_quote(
                ticker, require_fresh=True,
                max_age_seconds=lifecycle.cfg["max_quote_age_seconds"])
            when = _stamp(quote["time"])
            if (quote.get("ticker") != ticker or
                    quote.get("provider") not in ("UPSTOX", "FYERS") or
                    quote.get("entry_ready") is not True or
                    not 0 <= (observed-when).total_seconds() <=
                        lifecycle.cfg["max_quote_age_seconds"]):
                fallback_failure = {"stage": "PROTECTIVE_QUOTE_FALLBACK",
                                    "reason": "PROTECTIVE_QUOTE_UNVERIFIED"}
                quote = None
        except (ValueError, TypeError, KeyError, OSError) as exc:
            fallback_failure = exception_details(exc, "PROTECTIVE_QUOTE_FALLBACK")
            quote = None
    if quote is not None:
        state["last_marks"][ticker] = {
            "price_inr": quote["price"], "at": quote["time"],
            "provider": quote["provider"],
            "mark_kind": "LIVE_INTRADAY_BROKER"}
        # A missing 5m feed never licenses fabricated intrabar trail values.
        try:
            record = lifecycle.manager.fetch_candles(
                ticker, "1d", interval=5,
                require_entry_ready=True, allow_yahoo=False)
            from .orb_gemini import _minutes
            five = [r for r in _minutes(record["bars"], observed)
                    if r["at"].date() == observed.date() and
                    r["at"] >= _stamp(position["opened_at"])]
        except (ValueError, TypeError, KeyError, OSError) as exc:
            five = []
            report.setdefault("protection_data_gaps", []).append({
                "ticker": ticker,
                "failure": exception_details(exc, "PROTECTIVE_FIVE_MINUTE_BARS")})
        try:
            pending_fee_order = broker.pending(ticker, "SELL")
            theoretical_exit_fee = dec(anticipated_fees(
                state, "intraday", position["strategy_version"], "SELL",
                ticker, position["quantity"], dec(quote["price"]),
                observed, lifecycle.cfg["cost_schedule"],
                existing_order=(pending_fee_order[0]
                                if pending_fee_order else None))["total_inr"])
            qty = position["quantity"]
            # Apply the 1.2R cost-aware breakeven independently of the
            # 1.5R completed-low proof. Never skip an already-earned
            # protective improvement due to a temporary 5m outage.
            trail = trailing(
                position, quote, five,
                exit_fee_per_share=theoretical_exit_fee/qty)
            position["high_water_inr"] = trail["high_water_inr"]
            position["trailing_stop_inr"] = trail["trailing_stop_inr"]
            position["last_orb_r_multiple"] = trail["r_multiple"]
            position["orb_completed_low_proof_missing"] = (
                trail["two_completed_five_min_lows_missing"])
        except (ValueError, TypeError, KeyError) as exc:
            report.setdefault("protection_data_gaps", []).append({
                "ticker": ticker,
                "failure": exception_details(exc, "PROTECTIVE_TRAILING")})
            # Even without a current completed 5m low, the previously
            # persisted stop and time-exit intent remain fully active.
            pass
        _save(lifecycle.state_path, state)
    pending = broker.pending(ticker, "SELL")
    if pending and pending[0]["quantity"]-pending[0]["filled_quantity"] > position["quantity"]:
        broker.cancel(pending[0], observed, "ORB_GEMINI_HOLDING_CHANGED")
        pending = []
        _save(lifecycle.state_path, state)
    if pending:
        order = pending[0]
    else:
        flat_at, timed_reason = _flat_policy(observed, lifecycle)
        reason = (timed_reason if flat_at is not None and
                  observed.time() >= flat_at
                  else "ORB_GEMINI_STOP_TRAIL" if quote is not None and
                       dec(quote["bid"]) <= dec(position["trailing_stop_inr"])
                  else "ORB_GEMINI_TARGET_2R" if quote is not None and
                       dec(quote["bid"]) >= dec(position["target_inr"])
                  else None)
        if reason is None:
            if flat_at is None:
                report["exit_data_unavailable"].append({
                    "ticker": ticker,
                    "reason": timed_reason,
                    "time_exit_session_proof_missing": True})
            if quote is None:
                report["exit_data_unavailable"].append({
                    "ticker": ticker, "reason": "ORB_PROTECTIVE_QUOTE_UNAVAILABLE",
                    "failure": snapshot_failure, "fallback_failure": fallback_failure})
            return
        for buy in broker.pending(ticker, "BUY"):
            broker.cancel(buy, observed, "ORB_GEMINI_PROTECTIVE_SELL_PRIORITY")
        order = broker.submit({
            "id": "EXIT|" + position["signal_id"] + "|" +
                  observed.isoformat(), "ticker": ticker,
            "instrument_id": position["instrument_id"],
            "signal_id": position["signal_id"], "side": "SELL",
            "quantity": position["quantity"], "reserved_inr": 0,
            "reason": reason, "source_strategy": "intraday",
            "risk_fingerprint": position["signal_id"],
        }, observed)
        _save(lifecycle.state_path, state)
    if quote is None or bar is None:
        report["exit_unfilled"].append({
            "ticker": ticker,
            "reason": "PROTECTIVE_EXIT_PERSISTED_CANDLE_UNAVAILABLE",
            "failure": snapshot_failure, "fallback_failure": fallback_failure})
        return
    try:
        filled = broker.fill(
            order, (clock_fn() if clock_fn else observed).astimezone(IST),
            quote, bar["volume"], bar_start)
        if filled:
            report["fills"].append(filled)
        else:
            report["exit_unfilled"].append({
                "ticker": ticker,
                "reason": order.get("pending_reason", "INSUFFICIENT_PAPER_DEPTH")})
        _save(lifecycle.state_path, state)
    except ValueError as exc:
        report["exit_data_unavailable"].append({
            "ticker": ticker, "reason": "FILL_EVIDENCE_INVALID",
            "failure": exception_details(exc, "PROTECTIVE_FILL"),
            "exit_intent_persisted": True})
