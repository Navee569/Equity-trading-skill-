"""F-04: independent, durable EOD protection for staged overnight batches.

A staged next-session entry/rebalance must NEVER suppress the inspection of
existing Swing/Positional holdings. EOD evidence may submit a *pending* paper
SELL intent only; it cannot simulate an intraday fill or mutate the batch.
No live broker APIs, AI, real orders, or special-session authorizations.
"""
from __future__ import annotations

from datetime import time

from .auto_paper_broker import LocalPaperBroker, dec, money
from .market_data_manager import MarketDataManager
from .market_scanner import trading_day
from .paper_lifecycle import _save, _state_lock
from . import swing_scan


TRIGGER_ACTIONS = frozenset((
    "EOD_GAP_STOP_BREACH", "EOD_INTRADAY_STOP_BREACH", "EOD_STOP_MONITOR"))


def blocks_new_buy(state, ticker):
    """Prevent new paper exposure to holdings with unresolved EOD risk.

    A failed daily-data check is NOT evidence that the stock was safe. This
    gate is deliberately restricted to existing overnight holdings; normal
    Intraday paper research and unrelated symbols remain untouched.
    """
    if state.get("account_kind") != "OVERNIGHT_PAPER":
        return False
    guard = state.get("eod_risk_guard") or {}
    if guard.get("status") not in (
            "EOD_PROTECTIVE_RISK_DETECTED", "EOD_RISK_EVIDENCE_UNAVAILABLE"):
        return False
    holdings = {p.get("ticker") for p in state.get("positions", ())
                if isinstance(p, dict)}
    if ticker not in holdings:
        return False
    observed = ({row.get("ticker") for row in guard.get("confirmed_stops", ())
                 if isinstance(row, dict)} |
                set(guard.get("missing_evidence_tickers", ())) |
                set(guard.get("conflicting_order_tickers", ())) |
                set(guard.get("pending_protective_tickers", ())))
    return ticker in observed


def observe_staged_eod_risk(root, strategy, *, manager=None, now=None,
                            trailing_pct=8):
    """Risk-only EOD observation while an incompatible paper batch is STAGED.

    Uses the same verified exact-date OHLC source and original-stop semantics
    as overnight_paper.monitor_eod. The active staged batch is left untouched;
    an evidence-backed stop is escalated into an *unfilled* market-hours paper
    SELL intent for the already-owned quantity, never a synthetic historical
    fill. Current market quote/book/candle is still mandatory for eventual
    fill by the existing Swing/Positional market-hours monitor.

    All journal, order and state changes are saved atomically under the
    strategy-specific ledger lock; never changes the other portfolio.
    """
    from .overnight_paper import (
        STRATEGIES, OvernightError, _path, _clock, _load, _num, _verified_daily,
        _broker_settings,
    )
    if strategy not in STRATEGIES:
        raise OvernightError("UNSUPPORTED_OVERNIGHT_STRATEGY")
    clock = _clock(now)
    if (type(trailing_pct) not in (int, float) or
            not 0 <= trailing_pct <= 20):
        raise OvernightError("INVALID_TRAILING_STOP_SETTING")
    if not trading_day(clock.date(), now=clock, root=root)[0] or clock.time() < time(18, 0):
        return {"status": "NOT_FINAL_EOD", "strategy": strategy,
                "paper_only": True, "orders_possible": False}
    cutoff = swing_scan._cutoff(clock)
    path = _path(root, strategy)
    with _state_lock(path):
        state = _load(path, strategy)
        staged = [b for b in state["overnight_batches"] if b["status"] == "STAGED"]
        if not staged:
            return {"status": "NO_STAGED_BATCH", "strategy": strategy,
                    "paper_only": True, "orders_possible": False}
        if len(staged) != 1:
            raise OvernightError("MULTIPLE_STAGED_BATCHES_DURING_EOD_RISK_CHECK")
        if not state["positions"]:
            return {"status": "NO_OPEN_OVERNIGHT_POSITIONS", "strategy": strategy,
                    "paper_only": True, "orders_possible": False}
        # Check every held symbol independently. A source outage on one symbol
        # never suppresses confirmed risk on another symbol.
        feed = manager if manager is not None else MarketDataManager(now=clock, root=root)
        confirmed = []
        unavailable = []
        from .strategy_contracts import CANDIDATES
        momentum_plan = None
        swing_daily = None
        if strategy == "swing" and any(
                p.get("strategy_version") == CANDIDATES["swing"]
                for p in state["positions"]):
            from .swing_donchian_eod import inspect_and_queue
            fresh_broker = LocalPaperBroker(state, {
                **_broker_settings(state), "intraday_book_required": True,
                "max_quote_age_seconds": 30})
            swing_daily = inspect_and_queue(
                root, state, fresh_broker, feed, cutoff, clock)
            unavailable.extend(swing_daily["missing_daily_tickers"])
            unavailable.extend(swing_daily["eligibility_missing_tickers"])
            if swing_daily["membership_unavailable"]:
                unavailable.extend(p["ticker"] for p in state["positions"]
                                   if p.get("strategy_version") ==
                                      CANDIDATES["swing"])
            if swing_daily["drawdown_audit_blocked"]:
                unavailable.extend(p["ticker"] for p in state["positions"])
            unavailable.extend(r["ticker"] for r in swing_daily["blocked"])
            for confirmed_exit in swing_daily["confirmed"]:
                confirmed.append({
                    "ticker": confirmed_exit["ticker"],
                    "signal_id": next(p["signal_id"] for p in state["positions"]
                                      if p["ticker"] == confirmed_exit["ticker"]),
                    "opened_at": next(p["opened_at"] for p in state["positions"]
                                      if p["ticker"] == confirmed_exit["ticker"]),
                    "reason": confirmed_exit["reason"],
                    "quantity": confirmed_exit["quantity"],
                    "stop_inr": None, "reference_close_inr": None,
                    "provider": "VERIFIED_DAILY_STOCK_HISTORY",
                    "source_date": cutoff.isoformat(),
                    "evidence_kind": "COMPLETED_EOD_ONLY",
                })
        independent = {"exits": [], "missing_daily_tickers": [],
                       "missing_eligibility_tickers": [],
                       "membership_unavailable": False}
        if strategy == "positional" and any(
                p.get("strategy_version") == CANDIDATES["positional"]
                for p in state["positions"]):
            from .positional_momentum_eod import (
                verified_daily_decisions,
                independently_verified_structural_exits)
            independent = independently_verified_structural_exits(
                root, state, feed, cutoff, clock)
            unavailable.extend(independent["missing_daily_tickers"])
            unavailable.extend(independent["missing_eligibility_tickers"])
            if independent["membership_unavailable"]:
                unavailable.extend(p["ticker"] for p in state["positions"]
                                   if p.get("strategy_version") ==
                                      CANDIDATES["positional"])
            try:
                momentum_plan = verified_daily_decisions(
                    root, state, feed, cutoff, clock)
            except (ValueError, TypeError, OSError, KeyError):
                # No benchmark proof: risk-off trim is unknown, but already
                # verified held-stock structural exits MUST still be queued.
                unavailable.extend(p["ticker"] for p in state["positions"]
                                   if p.get("strategy_version") ==
                                      CANDIDATES["positional"])
        for position in state["positions"]:
            if ((strategy == "positional" and
                    position.get("strategy_version") ==
                    CANDIDATES["positional"]) or
                (strategy == "swing" and
                    position.get("strategy_version") ==
                    CANDIDATES["swing"])):
                continue  # new daily-close policies never use EOD low breach.
            ticker = position["ticker"]
            try:
                verified = _verified_daily(feed, ticker, cutoff)
                if verified["session"] != cutoff:
                    raise OvernightError("EOD_RISK_REQUIRES_EXACT_SESSION")
                from .strategy_contracts import PARTICIPATION
                participation = position.get("strategy_version") == PARTICIPATION
                previous_high = _num(position.get("participation_close_high_inr",position["high_water_inr"]) if participation else position["high_water_inr"], "high_water")
                base = _num(position["stop_inr"], "stop")
                prior_stop = max(
                    base, _num(position.get("trailing_stop_inr", base), "trail"),
                    money(previous_high * (1 - dec(10 if participation else trailing_pct) / 100)),
                )
                close = verified["close"]
                new_high = max(previous_high, close)
                prospective_stop = max(
                    prior_stop, money(new_high * (1 - dec(10 if participation else trailing_pct) / 100)),
                )
                reason = ("EOD_GAP_STOP_BREACH" if verified["open"] <= prior_stop else
                          "EOD_INTRADAY_STOP_BREACH" if verified["low"] <= prior_stop else
                          "EOD_STOP_MONITOR" if close <= prospective_stop else None)
                if reason:
                    confirmed.append({
                        "ticker": ticker,
                        "signal_id": position["signal_id"],
                        "opened_at": position["opened_at"],
                        "reason": reason, "quantity": position["quantity"],
                        "stop_inr": float(prior_stop),
                        "reference_close_inr": float(close),
                        "provider": verified["provider"],
                        "source_date": cutoff.isoformat(),
                        "evidence_kind": "COMPLETED_EOD_BROKER_DAILY",
                    })
            except (OvernightError, ValueError, TypeError, KeyError, OSError):
                unavailable.append(ticker)
        if momentum_plan is not None:
            unavailable.extend(momentum_plan.get("surveillance_missing_tickers", []))
        # Structural evidence takes precedence over any regime trim for
        # the same ticker; do not submit conflicting SELL intents.
        selected = {a["ticker"]: a for a in (
            momentum_plan["exits"] if momentum_plan else [])}
        selected.update({a["ticker"]: a for a in independent["exits"]})
        for action in selected.values():
            position = next((p for p in state["positions"]
                             if p["ticker"] == action["ticker"]), None)
            if position is not None:
                confirmed.append({
                    "ticker": position["ticker"],
                    "signal_id": position["signal_id"],
                    "opened_at": position["opened_at"],
                    "reason": action["source_action"],
                    "quantity": action["quantity"],
                    "stop_inr": position.get("stop_inr"),
                    "reference_close_inr": None,
                    "provider": action.get("provider", "COMPLETED_UPSTOX_EOD"),
                    "source_date": cutoff.isoformat(),
                    "evidence_kind": "COMPLETED_EOD_ONLY",
                })
        broker = LocalPaperBroker(state, {
            **_broker_settings(state), "intraday_book_required": True,
            "max_quote_age_seconds": 30,
        })
        protected_ids = []
        conflicting_ids = []
        for item in confirmed:
            ticker = item["ticker"]
            position = broker.position(ticker)
            if (position is not None and strategy == "swing" and
                    position.get("strategy_version") ==
                    CANDIDATES["swing"]):
                # inspect_and_queue already persisted this verified order in
                # the same locked ledger. Do not submit a legacy duplicate.
                protected_ids.extend(o["id"] for o in broker.pending(
                    ticker, "SELL") if o.get("reason", "").startswith("EOD_SWING_"))
                continue
            if position is None or position["signal_id"] != item["signal_id"]:
                # Fail closed rather than placing a SELL for a replaced holding.
                conflicting_ids.append(ticker)
                continue
            if (strategy == "positional" and
                    position.get("strategy_version") ==
                        CANDIDATES["positional"]):
                from .positional_momentum_entry import terminal_exit
                try:
                    submitted = terminal_exit(
                        state, position, clock, broker, item["reason"],
                        quantity=item["quantity"],
                        evidence_date=cutoff.isoformat())
                    if (item["reason"] in (
                            "EOD_STRUCTURAL_STOP", "EOD_MEMBERSHIP_EXIT",
                            "EOD_SURVEILLANCE_EXIT") and
                            item["quantity"] == position["quantity"]):
                        broker.invalidate_overnight_entry(
                            ticker, item["signal_id"], clock, submitted)
                    protected_ids.append(submitted["id"])
                except (ValueError, TypeError, KeyError):
                    conflicting_ids.append(ticker)
                continue
            existing = broker.pending(ticker, "SELL")
            for old in list(existing):
                if old.get("reason") in ("TARGET", "TARGET_T1") and (
                        old.get("id", "").startswith("SWINGM|")):
                    broker.cancel(old, clock, "EOD_STOP_SUPERSEDES_TARGET")
            existing = broker.pending(ticker, "SELL")
            if existing:
                old = existing[0]
                if old.get("reason") == "STOP_OR_TRAIL" and (
                        old.get("signal_id") == item["signal_id"] and
                        old.get("id", "").startswith(("SWINGM|", "POSITIONALM|"))):
                    broker.invalidate_overnight_entry(
                        ticker, item["signal_id"], clock, old)
                    protected_ids.append(old["id"])
                else:
                    conflicting_ids.append(ticker)
                continue
            prefix = "SWINGM|" if strategy == "swing" else "POSITIONALM|"
            order_id = (prefix + item["signal_id"] + "|STOP_OR_TRAIL|" +
                        item["opened_at"])
            old = next((row for row in state["orders"]
                        if row["id"] == order_id), None)
            if old is not None:
                # Prevent duplicate orders after restart/cancellation. A
                # prior terminal intent that is not pending requires review.
                conflicting_ids.append(ticker)
                continue
            submitted = broker.submit({
                "id": order_id, "ticker": ticker,
                "instrument_id": position["instrument_id"],
                "signal_id": item["signal_id"], "side": "SELL",
                "quantity": position["quantity"], "reserved_inr": 0.0,
                "source_strategy": strategy,
                "reason": "STOP_OR_TRAIL",
                "risk_fingerprint": order_id,
                "execution_model": "MARKET_HOURS_PAPER_DEPTH",
                "trigger_evidence_kind": "COMPLETED_EOD_BROKER_DAILY",
                "trigger_evidence_at": cutoff.isoformat(),
                "trigger_source_action": item["reason"],
            }, clock)
            broker.invalidate_overnight_entry(
                ticker, item["signal_id"], clock, submitted)
            protected_ids.append(order_id)
        own_prefix = "SWINGM|" if strategy == "swing" else "POSITIONALM|"
        unresolved_pending = sorted({
            order["ticker"] for order in state["orders"]
            if order.get("side") == "SELL" and
               order.get("id", "").startswith(own_prefix) and
               order.get("status") in ("PENDING", "PARTIAL")
        })
        hard_cap_audit = (momentum_plan or {}).get("sector_audit") or {}
        hard_caps_unresolved = bool(momentum_plan and (
            momentum_plan.get("riskoff_cap_unachievable_with_legacy_exits_frozen")
            or hard_cap_audit.get("unresolved_sector_caps")))
        if swing_daily is not None and swing_daily["blocked"]:
            conflicting_ids.extend(r["ticker"] for r in swing_daily["blocked"])
        if unavailable or conflicting_ids:
            status = "EOD_RISK_EVIDENCE_UNAVAILABLE"
        elif confirmed or unresolved_pending or hard_caps_unresolved:
            status = "EOD_PROTECTIVE_RISK_DETECTED"
        else:
            status = "EOD_STAGED_RISK_CLEARED"
        result = {
            "status": status, "strategy": strategy,
            "source_date": cutoff.isoformat(), "at": clock.isoformat(),
            "staged_batch_id": staged[0]["id"],
            "confirmed_stops": confirmed[:50],
            "missing_evidence_tickers": sorted(set(unavailable)),
            "conflicting_order_tickers": sorted(set(conflicting_ids)),
            "pending_protective_tickers": unresolved_pending,
            "protected_sell_intents": protected_ids,
            "swing_donchian_daily": swing_daily,
            "hard_caps_unresolved_without_legacy_mutation": hard_caps_unresolved,
            "sector_audit": hard_cap_audit,
            "risk_off_cap_unachievable":
                bool(momentum_plan and momentum_plan.get(
                    "riskoff_cap_unachievable_with_legacy_exits_frozen")),
            "paper_only": True, "orders_possible": False,
            "historical_eod_fill_performed": False,
            "staged_batch_mutated": False,
        }
        state["eod_risk_guard"] = result
        _save(path, state)
        return result
