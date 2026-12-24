"""Local, paper-only order ledger used by the autonomous lifecycle.

All cash, orders, fills and positions live in one atomically replaced JSON state.
This module has no network client or live broker adapter.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from datetime import datetime, time


CENT = Decimal("0.01")


def dec(value):
    # Decimal('bad') raises InvalidOperation, not ValueError. Convert it so
    # corrupt broker/state input cannot escape the paper worker's fail-closed
    # data-validation handlers.
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid decimal money value") from exc
    if not result.is_finite():
        raise ValueError("nonfinite money value")
    return result


def money(value):
    return dec(value).quantize(CENT, rounding=ROUND_HALF_UP)


def whole(value):
    return int(dec(value).to_integral_value(rounding=ROUND_FLOOR))


class LocalPaperBroker:
    """Deterministic simulated fills, never an exchange or brokerage connection."""

    def __init__(self, state, settings):
        self.state, self.settings = state, settings

    def _event(self, at, order, kind, **fields):
        from .strategy_contracts import horizon_for_ledger, stamp
        row = {"at": at.isoformat(), "order_id": order["id"],
               "ticker": order["ticker"], "kind": kind, "paper_only": True,
               **fields}
        stamp(row, horizon_for_ledger(self.state), source=order)
        self.state["events"].append(row)
        return row

    @staticmethod
    def _proof_sha256(value):
        """Local mutation-proof SHA for additive source observations.

        This is NOT a broker signature or independent historical attestation.
        External F10 reviewer must verify and sign the original journal.
        """
        import hashlib
        import json
        return hashlib.sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode("utf8")).hexdigest()

    def position(self, ticker):
        return next((p for p in self.state["positions"] if p["ticker"] == ticker), None)

    def pending(self, ticker=None, side=None):
        return [o for o in self.state["orders"] if o["status"] in ("PENDING", "PARTIAL")
                and (ticker is None or o["ticker"] == ticker)
                and (side is None or o["side"] == side)]

    def available_cash(self):
        reserved = sum((dec(o["reserved_inr"]) for o in self.pending(side="BUY")), Decimal(0))
        return money(dec(self.state["cash_inr"]) - reserved)

    _DONCHIAN_TERMINALS = frozenset((
        "SWING_CATASTROPHE", "EOD_SWING_ATR_TRAIL_EXIT",
        "EOD_SWING_10DAY_LOW_EXIT", "EOD_SWING_TIME_15_EXIT",
        "EOD_SWING_MEMBERSHIP_EXIT", "EOD_SWING_SURVEILLANCE_EXIT",
    ))

    @staticmethod
    def _is_terminal_exit(order):
        from .strategy_contracts import CANDIDATES
        original = {
            "STOP_OR_TRAIL", "TARGET", "EOD_STRUCTURAL_STOP",
            "EOD_MEMBERSHIP_EXIT", "EOD_SURVEILLANCE_EXIT",
        }
        reason = order.get("reason")
        if reason in original:
            return True
        return bool(
            reason in LocalPaperBroker._DONCHIAN_TERMINALS and
            order.get("source_strategy") == "swing" and
            order.get("strategy_version") == CANDIDATES["swing"])

    def entry_invalidated(self, signal_id, order_id=None):
        """Persistent overnight entry tombstone, isolated from Intraday paper.

        Reuses the existing ledger blocked_signal_ids. Historic terminal
        paper exits also invalidate the signal for pre-upgrade portfolios.
        """
        if self.state.get("account_kind") != "OVERNIGHT_PAPER":
            return False
        blocked = self.state.get("blocked_signal_ids", ())
        if signal_id in blocked or (order_id is not None and order_id in blocked):
            return True
        return any(
            prior.get("side") == "SELL" and
            self._is_terminal_exit(prior) and
            prior.get("id", "").startswith(("SWINGM|", "POSITIONALM|")) and
            prior.get("signal_id") == signal_id
            for prior in self.state["orders"])

    def invalidate_overnight_entry(self, ticker, signal_id, now, exit_order):
        """Cancel current batch's pending/prospective BUY after terminal exit.

        Called under the strategy ledger lock; caller persists the terminal
        SELL intent, BUY cancellation, and tombstones in one atomic _save.
        """
        strategy = self.state.get("overnight_strategy")
        if (self.state.get("account_kind") != "OVERNIGHT_PAPER" or
                strategy not in ("swing", "positional") or
                self.state.get("portfolio_id") != "overnight-" + strategy or
                exit_order.get("side") != "SELL" or
                exit_order.get("ticker") != ticker or
                exit_order.get("signal_id") != signal_id or
                exit_order.get("source_strategy") != strategy or
                not self._is_terminal_exit(exit_order)):
            raise ValueError("invalid terminal paper exit invalidation")
        blocked = self.state["blocked_signal_ids"]
        to_block = {signal_id}
        # Staged-but-not-submitted BUYs must not be created after a stop-out.
        for batch in self.state.get("overnight_batches", ()):
            if batch.get("status") != "STAGED":
                continue
            for action in batch.get("actions", ()):
                if action.get("ticker") != ticker or action.get("side") != "BUY":
                    continue
                if batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER":
                    identifier = (
                        "SWINGE|" + batch["id"] + "|" + ticker if strategy == "swing"
                        else "POSITIONALE|" + batch["id"] + "|BUY|" + ticker)
                else:
                    # Legacy next-close orders are staged but not submitted.
                    # Their eventual OV8 identifier must be blocked too.
                    identifier = "OV8|" + batch["id"] + "|BUY|" + ticker
                to_block.add(identifier)
        cancelled = []
        for entry in list(self.pending(ticker, "BUY")):
            to_block.add(entry["id"])
            to_block.add(entry["signal_id"])
            self.cancel(entry, now, "TERMINAL_PROTECTIVE_EXIT_CANCELS_ENTRY_REMAINDER")
            cancelled.append(entry["id"])
        new_ids = sorted(to_block - set(blocked))
        if new_ids:
            if any(not isinstance(x, str) or not x or len(x) > 150 for x in new_ids):
                raise ValueError("invalid overnight entry signal identity")
            blocked.extend(new_ids)
        if not any(e.get("kind") == "ENTRY_INVALIDATED" and
                   e.get("order_id") == exit_order["id"] for e in self.state["events"]):
            self._event(now, exit_order, "ENTRY_INVALIDATED",
                        reason="TERMINAL_PROTECTIVE_EXIT",
                        blocked_entry_ids=sorted(to_block), cancelled_order_ids=cancelled)
        return cancelled

    def _strategy_buy_allowed(self, order):
        from .strategy_controls import allows_buy
        from .strategy_contracts import horizon_for_ledger, LEGACY
        root = self.settings.get("session_root")
        horizon = horizon_for_ledger(self.state)
        version = order.get("strategy_version", LEGACY[horizon])
        return root is None or (version == self.state.get("active_strategy_version",LEGACY[horizon]) and allows_buy(root,horizon,version))

    def submit(self, order, now):
        if order.get("side") == "BUY" and not self._strategy_buy_allowed(order):
            raise ValueError("STRATEGY_DISABLED_OR_CHANGED")
        # Local paper orders always use whole shares and finite,
        # non-negative reservations. Never let a malformed BUY reservation
        # inflate available cash for a later independent entry.
        if (order.get("side") not in ("BUY", "SELL") or
                type(order.get("quantity")) is not int or order["quantity"] < 1):
            raise ValueError("unsupported paper order")
        try:
            reservation = dec(order["reserved_inr"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError("invalid paper order reservation") from exc
        if reservation < 0:
            raise ValueError("negative paper order reservation")
        if order["side"] == "BUY" and self.state.get("account_kind") == "OVERNIGHT_PAPER":
            from .overnight_eod_guard import blocks_new_buy
            if blocks_new_buy(self.state, order.get("ticker")):
                raise ValueError("unresolved EOD protection blocks new overnight BUY")
        if order["side"] == "BUY" and self.entry_invalidated(
                order.get("signal_id"), order.get("id")):
            raise ValueError("overnight entry invalidated by terminal protective exit")
        if order["id"] in {o["id"] for o in self.state["orders"]}:
            raise ValueError("duplicate paper order ID")
        from .strategy_contracts import LEGACY, horizon_for_ledger
        horizon = horizon_for_ledger(self.state)
        # Stage 1 registers proposed Gemini profiles but cannot activate them:
        # every legacy execution/exit worker still uses legacy policy rules.
        if order["side"] == "BUY" and (
                order.get("strategy_version", LEGACY[horizon]) != LEGACY[horizon]):
            from .strategy_contracts import CANDIDATES
            from .strategy_contracts import PARTICIPATION
            candidate = (PARTICIPATION if horizon == "swing" and order.get("strategy_version") == PARTICIPATION else CANDIDATES.get(horizon))
            overnight = (
                horizon in ("swing", "positional") and
                self.state.get("account_kind") == "OVERNIGHT_PAPER" and
                order.get("source_strategy") == horizon and
                order.get("execution_model") in ("NEXT_SESSION_INTRADAY_PAPER", "PARTICIPATION_WEEKLY_OPEN_PAPER"))
            intraday = (
                horizon == "intraday" and
                self.state.get("account_kind") != "OVERNIGHT_PAPER" and
                order.get("source_strategy") == "intraday" and
                order.get("execution_model") == "INTRADAY_ORB_GEMINI_PAPER")
            if not (
                    (overnight or intraday) and
                    order.get("strategy_version") == candidate and
                    self.state.get("active_strategy_version") == candidate and
                    self.state.get("mode") == "PAPER_ONLY" and
                    self.state.get("orders_possible") is False):
                raise ValueError("CANDIDATE_STRATEGY_NOT_YET_ACTIVATED")
        if order["side"] == "BUY" and reservation > self.available_cash():
            raise ValueError("insufficient available paper cash")
        if order["side"] == "SELL" and (not self.position(order["ticker"]) or
                                        self.position(order["ticker"])["quantity"] < order["quantity"]):
            raise ValueError("paper exit exceeds holding")
        if order["side"] == "SELL":
            # Preserve the strict intraday "one protective SELL at a time"
            # contract. Overnight additionally enforces aggregate pending
            # remainders <= held quantity.
            if (self.settings.get("intraday_book_required",
                                 self.settings.get("flat_by_ist") != "OVERNIGHT_HOLD") and
                    self.pending(order["ticker"], "SELL")):
                raise ValueError("another protective paper SELL is already pending")
            held = self.position(order["ticker"])["quantity"]
            pending_exit = sum(
                existing["quantity"] - existing["filled_quantity"]
                for existing in self.pending(order["ticker"], "SELL"))
            if pending_exit + order["quantity"] > held:
                raise ValueError("pending paper SELL quantity exceeds available holding")
        from .strategy_contracts import horizon_for_ledger, stamp
        order = {**order, "filled_quantity": 0, "status": "PENDING",
                 "submitted_at": now.isoformat(), "paper_only": True}
        position = self.position(order["ticker"]) if order["side"] == "SELL" else None
        horizon = horizon_for_ledger(self.state)
        from .strategy_contracts import align_uncommitted_exit_plan
        align_uncommitted_exit_plan(order, position, horizon)
        stamp(order, horizon, source=position)
        # F01: pin new effective execution fees only for NEW Gemini orders.
        # Pre-upgrade pending and legacy orders retain the old paper tariff.
        from .stage5_paper_fee_bridge import mark_new_order
        from .strategy_contracts import promote_new_order_cost_identity
        mark_new_order(self.state, order, now)
        # F02 promotes only THIS newly created, still-uncommitted order.
        # An existing candidate position's prior cost label is untouched.
        promote_new_order_cost_identity(order, horizon)
        if isinstance(order.get("exit_plan"), dict):
            stamp(order["exit_plan"], horizon, source=order)
        self.state["orders"].append(order)
        # F04/Point6: freeze the ORIGINAL reservation at submission before
        # any subsequent partial fill/cancellation mutates the order object.
        # This is additive telemetry; existing admission logic is untouched.
        admission = {
            "at": now.isoformat(), "order_id": order["id"],
            "ticker": order["ticker"], "side": order["side"],
            "horizon": horizon, "sector": order.get("sector"),
            "quantity_remaining": order["quantity"],
            "reserved_inr": order["reserved_inr"],
            "reserve_per_share_inr": order.get("reserve_per_share_inr"),
            "max_fill_price_inr": order.get("max_fill_price_inr"),
            "strategy_version": order.get("strategy_version"),
        }
        self._event(
            now, order, "SUBMITTED", quantity=order["quantity"],
            stage5_original_order_reservation=admission,
            stage5_original_order_reservation_sha256=self._proof_sha256(
                admission))
        return order

    def cancel(self, order, now, reason):
        if order["status"] not in ("PENDING", "PARTIAL"):
            return
        released = {
            "at": now.isoformat(), "order_id": order["id"],
            "ticker": order["ticker"], "side": order["side"],
            "remaining_quantity": order["quantity"] - order["filled_quantity"],
            "released_inr": order.get("reserved_inr", 0),
            "reason": reason,
        }
        order["status"] = "CANCELLED"
        order["reserved_inr"] = 0.0
        self._event(
            now, order, "CANCELLED",
            remaining=order["quantity"] - order["filled_quantity"],
            reason=reason, stage5_original_cancelled_reservation=released,
            stage5_original_cancelled_reservation_sha256=self._proof_sha256(
                released))

    def reject(self, proposal, now, reasons, signal_id):
        """Persist a risk-rejected paper proposal with no cash reservation."""
        identifier = "REJECT|" + signal_id
        if identifier in {o["id"] for o in self.state["orders"]}:
            return None
        order = {"id": identifier, "ticker": proposal["ticker"],
                 "signal_id": signal_id, "side": "BUY", "quantity": proposal["quantity"],
                 "filled_quantity": 0, "reserved_inr": 0.0, "status": "REJECTED",
                 "submitted_at": now.isoformat(), "risk_fingerprint": proposal["fingerprint"],
                 "reasons": list(reasons), "paper_only": True}
        from .strategy_contracts import horizon_for_ledger, stamp
        stamp(order, horizon_for_ledger(self.state))
        self.state["orders"].append(order)
        self._event(now, order, "REJECTED", reasons=list(reasons))
        return order

    def fill(self, order, now, quote, bar_volume, bar_start):
        if order.get("side") == "BUY" and not self._strategy_buy_allowed(order):
            self.cancel(order, now, "STRATEGY_DISABLED_OR_CHANGED")
            return None
        if order["status"] not in ("PENDING", "PARTIAL"):
            raise ValueError("paper order is not pending")
        from .strategy_contracts import CANDIDATES
        if (order["side"] == "BUY" and
                order.get("strategy_version") == CANDIDATES["intraday"]):
            # An expired signal is terminal even when the supplied quote is
            # stale or absent. Resolve order validity before requiring market
            # data so an old BUY is cancelled instead of left pending or
            # failing the worker's cycle.
            from .core import IST
            # Validate before conversion or expiry cancellation: astimezone
            # would silently interpret a naive datetime in the host timezone.
            if (not isinstance(now, datetime) or now.tzinfo is None or
                    now.utcoffset() is None):
                raise ValueError("ORB_FILL_CLOCK_UNVERIFIED")
            now_local = now.astimezone(IST)
            try:
                expires_at = datetime.fromisoformat(order["expires_at"])
                submitted_at = datetime.fromisoformat(order["submitted_at"])
                if (expires_at.tzinfo is None or
                        submitted_at.tzinfo is None or
                        expires_at.astimezone(IST).date() != now_local.date() or
                        submitted_at.astimezone(IST).date() != now_local.date() or
                        submitted_at.astimezone(IST) > now_local or
                        now_local >= expires_at.astimezone(IST)):
                    raise ValueError("ORB_PAPER_SIGNAL_EXPIRED_OR_CLOCK_MISMATCH")
            except (ValueError, TypeError, KeyError):
                self.cancel(order, now_local, "ORB_SIGNAL_EXPIRED_BEFORE_FILL")
                return None
        if order["side"] == "BUY" and self.entry_invalidated(
                order.get("signal_id"), order.get("id")):
            self.cancel(order, now, "INVALIDATED_OVERNIGHT_ENTRY_REJECTED")
            return None
        if order["side"] == "BUY" and self.state.get("account_kind") == "OVERNIGHT_PAPER":
            from .overnight_eod_guard import blocks_new_buy
            if blocks_new_buy(self.state, order.get("ticker")):
                self.cancel(order, now, "UNRESOLVED_EOD_RISK_BLOCKS_BUY_FILL")
                return None
        from .strategy_contracts import CANDIDATES
        gemini_orb = (
            order["side"] == "BUY" and
            self.state.get("account_kind") != "OVERNIGHT_PAPER" and
            order.get("strategy_version") == CANDIDATES["intraday"])
        if gemini_orb:
            # Expiry is a property of the authorized signal, so enforce it
            # before validating the quote. A stale quote after the five-minute
            # window must cancel the order cleanly rather than raising a quote
            # freshness error and leaving an expired BUY pending.
            from .core import IST
            if (not isinstance(now, datetime) or now.tzinfo is None or
                    now.utcoffset() is None):
                raise ValueError("ORB_FILL_CLOCK_UNVERIFIED")
            try:
                expires_at = datetime.fromisoformat(order["expires_at"])
                submitted_at = datetime.fromisoformat(order["submitted_at"])
                if (expires_at.tzinfo is None or
                        submitted_at.tzinfo is None):
                    raise ValueError("ORB_PAPER_SIGNAL_CLOCK_UNVERIFIED")
                now_local = now.astimezone(IST)
                if (expires_at.astimezone(IST).date() != now_local.date() or
                        submitted_at.astimezone(IST).date() != now_local.date() or
                        submitted_at.astimezone(IST) > now_local or
                        now_local >= expires_at.astimezone(IST)):
                    raise ValueError("ORB_PAPER_SIGNAL_EXPIRED_OR_CLOCK_MISMATCH")
            except (ValueError, TypeError, KeyError):
                self.cancel(order, now, "ORB_SIGNAL_EXPIRED_BEFORE_FILL")
                return None
        if quote.get("fresh_book_observation") is True:
            raise ValueError("OBSERVATION_ONLY_BOOK_CANNOT_AUTHORIZE_FILL")
        strict_intraday = self.settings.get("intraday_book_required", self.settings.get("flat_by_ist") != "OVERNIGHT_HOLD")
        if strict_intraday:
            if quote.get("ticker") != order["ticker"] or quote.get("provider") not in ("UPSTOX", "FYERS"):
                raise ValueError("unverified paper fill quote identity or provider")
            try:
                quote_time = datetime.fromisoformat(quote["time"])
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError("invalid paper fill quote timestamp") from exc
            if quote_time.tzinfo is None or now.tzinfo is None:
                raise ValueError("paper fill quote requires timezone-aware timestamps")
            from .core import IST
            from .market_scanner import session as nse_session
            local_now = now.astimezone(IST)
            bounds = nse_session(
                local_now.date(), now=local_now,
                root=self.settings.get("session_root", "."))
            if not bounds or not bounds[0] <= local_now.time() < bounds[1]:
                raise ValueError("paper fill outside supported NSE continuous cash session (unverified or closed)")
            local_quote_time = quote_time.astimezone(IST)
            if not bounds[0] <= local_quote_time.time() < bounds[1]:
                raise ValueError("paper fill quote originated outside continuous cash session")
            age = (now - quote_time).total_seconds()
            if (quote_time.astimezone(IST).date() != local_now.date() or
                    not 0 <= age <= self.settings.get("max_quote_age_seconds", 30)):
                raise ValueError("stale or future-dated quote cannot be filled")
        if strict_intraday and order["side"] == "BUY" and self.pending(order["ticker"], "SELL"):
            self.cancel(order, now, "PROTECTIVE_SELL_HAS_PRIORITY")
            return None
        remaining = order["quantity"] - order["filled_quantity"]
        max_slice = whole(dec(bar_volume) * dec(self.settings["max_volume_participation_pct"]) / 100)
        used = sum(row["quantity"] for row in self.state["events"]
                   if row["kind"] == "SIMULATED_FILL" and row["ticker"] == order["ticker"]
                   and row.get("bar_start") == bar_start)
        qty = min(remaining, max(0, max_slice - used))
        if strict_intraday:
            book_quantity = quote.get("ask_quantity" if order["side"] == "BUY"
                                      else "bid_quantity")
            if book_quantity is None:
                order["pending_reason"] = "TOP_OF_BOOK_QUANTITY_UNAVAILABLE"
                return None
            if type(book_quantity) is not int or book_quantity < 0:
                raise ValueError("invalid top-of-book quantity")
            orders_by_id = {item["id"]: item["side"] for item in self.state["orders"]}
            already_used_depth = sum(event["quantity"] for event in self.state["events"]
                if event.get("kind") == "SIMULATED_FILL" and
                   event.get("ticker") == order["ticker"] and
                   event.get("quote_at") == quote["time"] and
                   event.get("quote_provider") == quote["provider"] and
                   orders_by_id.get(event.get("order_id")) == order["side"] and
                   event.get("liquidity_model") == "TOP_OF_BOOK_CAPPED")
            qty = min(qty, max(0, book_quantity - already_used_depth))
            if qty < 1:
                order["pending_reason"] = "SIMULATED_LIQUIDITY_UNAVAILABLE"
                return None
            bid, ask, last = dec(quote["bid"]), dec(quote["ask"]), dec(quote["price"])
            if bid <= 0 or ask < bid or last <= 0 or abs(last / ((bid + ask) / 2) - 1) > dec("0.02"):
                raise ValueError("invalid or inconsistent bid-ask book")
            reference = ask if order["side"] == "BUY" else bid
        else:
            if qty < 1:
                return None
            reference = dec(quote["price"])
        slip = dec(self.settings["slippage_bps_per_side"]) / 10000
        px = money(reference * (1 + slip if order["side"] == "BUY" else 1 - slip))
        if px <= 0:
            raise ValueError("invalid simulated fill price")
        if order["side"] == "BUY" and px > dec(order["max_fill_price_inr"]):
            self.cancel(order, now, "ENTRY_PRICE_CAP_EXCEEDED")
            return None
        # Stage 4: candidate intraday ORB needs fresh session, current quote,
        # Nifty 500 -1.5% guard, per-ticker/day proof and marked risk caps.
        gemini_orb = (
            order["side"] == "BUY" and
            self.state.get("account_kind") != "OVERNIGHT_PAPER" and
            order.get("strategy_version") == CANDIDATES["intraday"])
        if gemini_orb:
            from .orb_gemini import (
                entry_quote as orb_quote, risk_room as orb_room)
            from .market_session_runtime import current_window
            root = self.settings.get("session_root", ".")
            now_local = now.astimezone(IST)
            proof = current_window(now_local.date(), root=root, now=now_local)
            if not isinstance(proof, dict) or proof.get("kind") != "NORMAL":
                order["pending_reason"] = "ORB_NORMAL_NSE_PROOF_REQUIRED"
                return None
            try:
                from .orb_macro_blackout import entry_clear
                from .swing_nse_events import check as check_events
                from .intraday_orb_universe import load as orb_watch
                from .nifty500_universe import current_nifty500_master
                from .orb_gemini import validate_nightly
                approved = current_nifty500_master(root, now=now_local)
                watch = orb_watch(root, now_local, approved)
                selected = next((stock for stock in watch["watchlist"]
                                 if stock["ticker"] == order["ticker"]), None)
                if (selected is None or
                        order.get("source_index_sha256") != watch["index_sha256"] or
                        order.get("source_date") != watch["research_date"] or
                        order.get("sector") != selected.get("sector") or
                        dec(order.get("prior_close_inr")) !=
                        dec(selected.get("prev_close")) or
                        dec(order.get("verified_index_previous_close_inr")) !=
                        dec(watch["market"]["nifty500_close"])):
                    raise ValueError("ORB_RESTART_WATCHLIST_VERSION_OR_MEMBERSHIP_CHANGED")
                validate_nightly(watch["market"], selected)
                macro = entry_clear(now_local.date(), root=root, now=now_local)
                if (macro.get("status") != "CLEAR_FOR_ENTRY_RESEARCH" or
                        self.state.get("orb_gemini_macro_proof", {}).get(
                            "date") != now_local.date().isoformat()):
                    raise ValueError("ORB_MACRO_OR_SESSION_PROOF_UNVERIFIED")
                report = self.state.get("orb_gemini_events")
                if (not isinstance(report, dict) or
                        report.get("as_of") != order.get("source_date")):
                    raise ValueError("ORB_FRESH_EARNINGS_SOURCE_MISMATCH")
                event_clear, _ = check_events(
                    report, order["ticker"], now_local.date(),
                    max_age_seconds=300, now=now_local)
                if not event_clear:
                    raise ValueError("ORB_EARNINGS_OR_EX_DATE_FILL_BLACKOUT")
                orb_quote(
                    quote, now=now_local, expected=order["ticker"],
                    previous_close=order["prior_close_inr"],
                    opening_price=order["session_open_price_inr"],
                    verified_normal=True)
                marker = self.state["orb_gemini_live_index_proof"]
                observed = datetime.fromisoformat(marker["at"])
                if (observed.tzinfo is None or
                        observed.utcoffset() is None or
                        not 0 <= (now_local-observed.astimezone(IST)).total_seconds() <= 10 or
                        marker.get("provider") != "UPSTOX" or
                        marker.get("official_previous_close") !=
                        order["verified_index_previous_close_inr"] or
                        dec(marker["price"]) / dec(
                            marker["official_previous_close"]) - 1 <= dec("-.015")):
                    raise ValueError("ORB_LIVE_INDEX_PROOF_STALE_OR_NEGATIVE")
                allowed, reason = orb_room(
                    self.state, order, now_local, px,
                    cost_schedule=self.settings.get("cost_schedule"))
            except (ValueError, KeyError, TypeError) as exc:
                order["pending_reason"] = (
                    str(exc)[:100] or "ORB_FILL_PROOF_UNVERIFIED")
                return None
            if allowed < 1:
                order["pending_reason"] = reason
                return None
            qty = min(qty, allowed)
        # Stage 2: a previously approved order is not permanent sector/slot
        # permission. Recheck every partial fill atomically at the final
        # simulated execution price, before touching cash or holdings.
        if (order["side"] == "BUY" and
                self.state.get("account_kind") == "OVERNIGHT_PAPER"):
            from .strategy_contracts import CANDIDATES
            if order.get("strategy_version") == CANDIDATES["positional"]:
                from .positional_momentum_entry import fill_room
                try:
                    permitted, reason = fill_room(
                        self.state, self, order, now, quote, px, qty,
                        session_root=self.settings.get("session_root", "."))
                except ValueError as exc:
                    # All raised reasons are static, credential-free local
                    # safety categories. Keep the remainder pending until a
                    # genuinely fresh risk proof succeeds or the batch ends.
                    order["pending_reason"] = str(exc)
                    return None
                if permitted < 1:
                    order["pending_reason"] = reason
                    return None
                qty = min(qty, permitted)
        if (order["side"] == "BUY" and
                self.state.get("account_kind") == "OVERNIGHT_PAPER"):
            from .strategy_contracts import CANDIDATES
            if order.get("strategy_version") == CANDIDATES["swing"]:
                from .swing_donchian_entry import fill_room as swing_room
                try:
                    allowed, reason = swing_room(
                        self.state, self, order, now, quote, px, qty,
                        session_root=self.settings.get("session_root", "."))
                except ValueError as exc:
                    order["pending_reason"] = str(exc)
                    return None
                if allowed < 1:
                    order["pending_reason"] = reason
                    return None
                qty = min(qty, allowed)
        from .stage5_paper_fee_bridge import executed_order_fees
        # Preserve original per-order brokerage for unmarked legacy orders;
        # new Gemini orders use the exact Stage5 replay cost calculator.
        prior_brokerage = sum(
            dec(event.get("charges", {}).get("brokerage_inr", 0))
            for event in self.state["events"]
            if event.get("kind") == "SIMULATED_FILL"
            and event.get("order_id") == order["id"])
        prior_notional = sum(
            dec(event["notional_inr"]) for event in self.state["events"]
            if event.get("kind") == "SIMULATED_FILL"
            and event.get("order_id") == order["id"])

        def _fees_for(approved_qty):
            calculated = executed_order_fees(
                self.state, order, approved_qty, px, now,
                self.settings.get("cost_schedule"),
                prior_brokerage=prior_brokerage,
                prior_notional=prior_notional,
                first_fill=order["filled_quantity"] == 0,
                fallback_bps=self.settings.get("modeled_cost_bps_per_side"),
                fallback_fixed=self.settings.get("fixed_fee_inr_per_fill"))
            return calculated, dec(calculated["total_inr"])

        gross = money(px * qty)
        charges, fee = _fees_for(qty)
        if order["side"] == "BUY" and self.state.get(
                "account_kind") == "OVERNIGHT_PAPER":
            from .strategy_contracts import CANDIDATES
            if order.get("strategy_version") == CANDIDATES["positional"]:
                # Stage 2 hard caps use POST-FEE portfolio equity. A smaller
                # permissible fill must have charges recomputed from its
                # actual new notional before any state mutation.
                from .positional_momentum_entry import fill_room
                try:
                    permitted, reason = fill_room(
                        self.state, self, order, now, quote, px, qty,
                        session_root=self.settings.get("session_root", "."),
                        fee_budget=fee)
                    if permitted < 1:
                        order["pending_reason"] = reason
                        return None
                    if permitted < qty:
                        qty = permitted
                        gross = money(px * qty)
                        charges, fee = _fees_for(qty)
                        second, reason = fill_room(
                            self.state, self, order, now, quote, px, qty,
                            session_root=self.settings.get("session_root", "."),
                            fee_budget=fee)
                        if second < qty:
                            order["pending_reason"] = (
                                reason if second == 0 else
                                "FEE_ADJUSTED_CONCENTRATION_RECHECK_REQUIRED")
                            return None
                except ValueError as exc:
                    order["pending_reason"] = str(exc)
                    return None
        if (order["side"] == "BUY" and
                self.state.get("account_kind") == "OVERNIGHT_PAPER"):
            from .strategy_contracts import CANDIDATES
            if order.get("strategy_version") == CANDIDATES["swing"]:
                from .swing_donchian_entry import fill_room as swing_room
                try:
                    allowed, reason = swing_room(
                        self.state, self, order, now, quote, px, qty,
                        session_root=self.settings.get("session_root", "."),
                        fee_budget=fee)
                    if allowed < 1:
                        order["pending_reason"] = reason
                        return None
                    if allowed < qty:
                        qty = allowed
                        gross = money(px * qty)
                        charges, fee = _fees_for(qty)
                        second, reason = swing_room(
                            self.state, self, order, now, quote, px, qty,
                            session_root=self.settings.get("session_root", "."),
                            fee_budget=fee)
                        if second < qty:
                            order["pending_reason"] = (reason if second == 0
                                else "SWING_FEE_ADJUSTED_RECHECK_REQUIRED")
                            return None
                except ValueError as exc:
                    order["pending_reason"] = str(exc)
                    return None
        from .strategy_contracts import PARTICIPATION
        if order["side"] == "BUY" and order.get("strategy_version") == PARTICIPATION:
            from .participation_swing_runtime import fill_room
            allowed, reason = fill_room(self.state, self, order, now, quote, px, qty, fee)
            if allowed < qty:
                order["pending_reason"] = reason
                return None  # never resize without recomputing the exact incremental fee
        if gemini_orb:
            from .orb_gemini import risk_room as orb_room
            try:
                admitted, reason = orb_room(
                    self.state, order, now, px, fee,
                    cost_schedule=self.settings.get("cost_schedule"))
                if admitted < 1:
                    order["pending_reason"] = reason
                    return None
                if admitted < qty:
                    qty = admitted
                    gross = money(px * qty)
                    charges, fee = _fees_for(qty)
                    second, reason = orb_room(
                        self.state, order, now, px, fee,
                        cost_schedule=self.settings.get("cost_schedule"))
                    if second < qty:
                        order["pending_reason"] = (
                            reason if second < 1 else
                            "ORB_FEE_ADJUSTED_RECHECK_REQUIRED")
                        return None
            except (ValueError, KeyError, TypeError) as exc:
                order["pending_reason"] = str(exc)[:100]
                return None
        # F04: freeze the actual PRE-FILL cash reservation facts; do not
        # replay a single end-of-day reservation against earlier fills.
        # All values below are from this locked PAPER ledger and are written
        # in the same atomic journal update as the simulated fill.
        stage5_reservation_record = {}
        stage5_original_sell_context = {}
        if order["side"] == "BUY":
            position = self.position(order["ticker"])
            if position is not None and position["signal_id"] != order["signal_id"]:
                self.cancel(order, now, "DUPLICATE_POSITION")
                return None
            if position is not None and (
                    position.get("strategy_version") != order.get("strategy_version")):
                self.cancel(order, now, "MIXED_STRATEGY_VERSION_FOR_POSITION")
                return None
            other_reservations = sum((dec(o["reserved_inr"]) for o in self.pending(side="BUY")
                                      if o["id"] != order["id"]), Decimal(0))
            reserve_per_share = dec(order["reserve_per_share_inr"])
            remaining_reservation = money(reserve_per_share * (remaining - qty))
            if gross + fee + other_reservations + remaining_reservation > \
                    dec(self.state["cash_inr"]):
                self.cancel(order, now, "PAPER_CASH_CHANGED")
                return None
            from hashlib import sha256 as _res_sha256
            import json as _res_json
            # F05: freeze the *identities* of other pending BUYs too, so
            # replay enforces portfolio/sector slot limits and reservations
            # rather than checking only existing filled positions.
            pending_buy_rows = []
            for other in sorted(self.pending(side="BUY"),
                                key=lambda item: item["id"]):
                if other["id"] == order["id"]:
                    continue
                remaining_other = (
                    other["quantity"] - other["filled_quantity"])
                if remaining_other < 1:
                    raise ValueError("CORRUPT_PENDING_BUY_QUANTITY")
                pending_buy_rows.append({
                    "order_id": other["id"],
                    "ticker": other["ticker"],
                    "sector": other.get("sector"),
                    "remaining_quantity": remaining_other,
                    "reserved_inr": float(money(other["reserved_inr"])),
                    "max_fill_price_inr": other.get("max_fill_price_inr"),
                })
            res_snapshot = {
                "as_of": now.isoformat(),
                "order_id": order["id"],
                "source": "PAPER_LEDGER_ATOMIC_PRE_FILL",
                "cash_before_inr": float(money(self.state["cash_inr"])),
                "own_reserved_before_fill_inr": float(money(order["reserved_inr"])),
                "own_remaining_after_fill_inr": float(remaining_reservation),
                "other_orders_reserved_inr": float(money(other_reservations)),
                "other_pending_buys": pending_buy_rows,
            }
            stage5_reservation_record = {
                "stage5_reservation_snapshot": res_snapshot,
                "stage5_reservation_snapshot_sha256": _res_sha256(
                    _res_json.dumps(
                        res_snapshot, sort_keys=True, separators=(",", ":"),
                        allow_nan=False).encode("utf8")).hexdigest(),
            }
            from .strategy_contracts import CANDIDATES
            positional_momentum = (
                self.state.get("account_kind") == "OVERNIGHT_PAPER"
                and order.get("strategy_version") == CANDIDATES["positional"])
            swing_donchian = (
                self.state.get("account_kind") == "OVERNIGHT_PAPER"
                and order.get("strategy_version") == CANDIDATES["swing"])
            if gemini_orb:
                from .orb_gemini import actual_bracket
                try:
                    candidate_stop, candidate_target, first_r = actual_bracket(
                        px, order["stop_inr"])
                except ValueError:
                    self.cancel(order, now, "ORB_ACTUAL_FILL_STOP_OUTSIDE_0_6_2PCT")
                    return None
            if swing_donchian:
                atr = dec(order["initial_atr14"])
                if atr <= 0:
                    raise ValueError("SWING_ATR_MISSING")
                stop = money(px - 2 * atr)
                if stop <= 0 or (px - stop) / px > dec(".10"):
                    self.cancel(order, now, "SWING_ACTUAL_FILL_ATR_STOP_GT_10_PCT")
                    return None
            else:
                stop = (money(px * dec("0.80")) if positional_momentum
                        else dec(order["stop_inr"]))
            if gemini_orb:
                stop = candidate_stop
            from .strategy_contracts import PARTICIPATION
            participation = order.get("strategy_version") == PARTICIPATION
            target = (None if positional_momentum or swing_donchian or participation
                      else candidate_target if gemini_orb else
                      dec(order["target_inr"]))
            if not stop < px or (target is not None and px >= target):
                self.cancel(order, now, "ENTRY_BRACKET_INVALIDATED")
                return None
            risk_increment = money(qty * (px - stop) + fee)
            cumulative_risk = dec(order.get("filled_risk_inr", 0)) + risk_increment
            if cumulative_risk > dec(order["risk_cap_inr"]):
                self.cancel(order, now, "ENTRY_RISK_INCREASED")
                return None
            # Source-T1 must be valid BEFORE mutating cash, positions or
            # risk fields; otherwise a malformed plan could leave an
            # unjournaled partial fill on exception.
            swing_t1 = None
            if order.get("source_strategy") == "swing" and order.get("t1_inr") is not None:
                swing_t1 = dec(order["t1_inr"])
                if target is None or not stop < swing_t1 < target:
                    raise ValueError("invalid source Swing T1")
            self.state["cash_inr"] = float(money(dec(self.state["cash_inr"]) - gross - fee))
            if position is None:
                position = {"ticker": order["ticker"], "instrument_id": order["instrument_id"],
                            "sector": order.get("sector"),
                            "signal_id": order["signal_id"], "quantity": 0,
                            "average_cost_inr": 0.0, "cost_basis_inr": 0.0,
                            "entry_fees_inr": 0.0,
                            "stop_inr": float(stop),
                            "target_inr": float(target) if target is not None else None,
                            "trailing_stop_inr": float(stop), "high_water_inr": float(px),
                            "opened_at": now.isoformat(), "flat_by_ist": self.settings["flat_by_ist"]}
                from .strategy_contracts import horizon_for_ledger, stamp
                stamp(position, horizon_for_ledger(self.state), source=order)
                self.state["positions"].append(position)
            from .strategy_contracts import PARTICIPATION
            if order.get("strategy_version") == PARTICIPATION:
                position.setdefault("participation_source_date", order["source_date"])
                position.setdefault("participation_entry_session", now.date().isoformat())
                position.setdefault("participation_close_high_inr", float(px))
                position["exit_mode"] = "PARTICIPATION_COMPLETED_CLOSE_TRAIL"
            previous = position["quantity"]
            position["cost_basis_inr"] = float(money(
                dec(position.get("cost_basis_inr", dec(position["average_cost_inr"]) * previous)) +
                gross))
            position["average_cost_inr"] = float(money(
                dec(position["cost_basis_inr"]) / (previous + qty)))
            position["entry_fees_inr"] = float(money(dec(position["entry_fees_inr"]) + fee))
            position["quantity"] += qty
            if gemini_orb:
                # Preserve 2R from the FIRST ACTUAL broker-simulated fill;
                # partial additions retain the initial risk anchor.
                if previous == 0:
                    position["target_inr"] = float(candidate_target)
                    position["stop_inr"] = float(candidate_stop)
                    position["trailing_stop_inr"] = float(candidate_stop)
                    position["initial_fill_inr"] = float(px)
                    position["initial_risk_inr"] = float(first_r)
                    position["exit_mode"] = "ORB_GEMINI_R_MILESTONES"
                    position["flat_by_ist"] = "15:05"
                    position["time_exit_calendar_aware"] = True
                    position["source_date"] = order["source_date"]
                    position["initial_atr14_5m"] = order["initial_atr14_5m"]
                    position["r_1_2_activated"] = False
                    position["r_1_5_activated"] = False
                # There is no legacy percent-trail on a versioned Gemini
                # position. Older fills and exits are never relabelled.
            if swing_donchian:
                # Freeze the signal ATR and derive the initial stop from the
                # ACTUAL modeled fill, never from yesterday's signal close.
                # No target or legacy continuous 8% trailing sell.
                position.setdefault("initial_fill_inr", float(px))
                position.setdefault("initial_atr14", float(atr))
                position.setdefault("initial_risk_inr", float(money(2 * atr)))
                position.setdefault("initial_stop_inr", float(stop))
                position.setdefault("catastrophe_stop_inr",
                                    float(money(px - 5 * atr)))
                position.setdefault("highest_completed_close_inr", None)
                position.setdefault("holding_sessions", 0)
                position["target_inr"] = None
                position["t1_inr"] = None
                position["exit_mode"] = "DAILY_ATR10_TIME_WITH_LIVE_CATASTROPHE"
                position["nominal_stop_is_not_max_gap_loss"] = True
            if positional_momentum:
                # Keep cost-basis initial stop at the ACTUAL first paper fill.
                # Future additions to a held position retain its frozen first
                # entry cost/structural guard; daily closes own final decisions.
                position.setdefault("initial_fill_inr", float(px))
                position["target_inr"] = None
                position["exit_mode"] = "EOD_STRUCTURAL_ONLY"
                position.setdefault("below_sma200_consecutive", 0)
            if swing_t1 is not None:
                position["t1_inr"] = float(swing_t1)
                position["swing_entry_total_quantity"] = (
                    position.get("swing_entry_total_quantity", 0) + qty)
                position["t1_plan_quantity"] = (
                    position["swing_entry_total_quantity"] // 2)
                position.setdefault("t1_filled_quantity", 0)
            order["filled_risk_inr"] = float(cumulative_risk)
            order["reserved_inr"] = float(remaining_reservation)
        else:
            position = self.position(order["ticker"])
            if position is None or position["quantity"] < qty:
                self.cancel(order, now, "HOLDING_UNAVAILABLE")
                return None
            # Capture the original exit plan and pre-SELL position BEFORE
            # any quantity/basis/trailing mutation. A historical verifier
            # must not infer this policy state from an end-of-day holding.
            exit_before = {
                "at": now.isoformat(),
                "order_id": order["id"],
                "ticker": order["ticker"],
                "reason": order.get("reason"),
                "submitted_at": order.get("submitted_at"),
                "strategy_version": order.get("strategy_version"),
                "exit_plan": order.get("exit_plan"),
                "position_opened_at": position.get("opened_at"),
                "position_quantity_before": position["quantity"],
                "position_strategy_version": position.get("strategy_version"),
                "position_exit_mode": position.get("exit_mode"),
                "position_stop_inr": position.get("stop_inr"),
                "position_trailing_stop_inr": position.get("trailing_stop_inr"),
                "position_catastrophe_stop_inr": position.get(
                    "catastrophe_stop_inr"),
                "position_target_inr": position.get("target_inr"),
                "position_high_water_inr": position.get("high_water_inr"),
                "position_initial_fill_inr": position.get("initial_fill_inr"),
                "position_entry_fees_inr": position.get("entry_fees_inr"),
                "position_average_cost_inr": position.get("average_cost_inr"),
            }
            stage5_original_sell_context = {
                "stage5_original_pre_sell_policy": exit_before,
                "stage5_original_pre_sell_policy_sha256":
                    self._proof_sha256(exit_before),
            }
            # Validate historical entry provenance BEFORE financial
            # accounting changes. A malformed opening clock cannot leave
            # a partially mutated paper ledger behind.
            from .strategy_contracts import horizon_for_ledger, stamp
            original_open = position.get("opened_at")
            duration = None
            if original_open is not None:
                try:
                    opened = datetime.fromisoformat(original_open)
                    if (opened.tzinfo is None or
                            opened.utcoffset() is None or
                            now.tzinfo is None or now.utcoffset() is None):
                        raise ValueError("missing timezone")
                    duration = (now - opened).total_seconds()
                    if duration < 0:
                        raise ValueError("trade exit before original entry")
                except (ValueError, TypeError) as exc:
                    raise ValueError("CORRUPT_OR_FUTURE_HOLDING_OPENED_AT") from exc
            source_horizon = horizon_for_ledger(self.state)
            basis_total = dec(position.get("cost_basis_inr",
                                           dec(position["average_cost_inr"]) *
                                           position["quantity"]))
            allocated_basis = money(basis_total * qty / position["quantity"])
            basis = money(allocated_basis / qty)
            allocated_entry_fee = money(dec(position["entry_fees_inr"]) * qty /
                                        position["quantity"])
            pnl = money(gross - allocated_basis - allocated_entry_fee - fee)
            position["entry_fees_inr"] = float(money(dec(position["entry_fees_inr"]) -
                                                       allocated_entry_fee))
            position["quantity"] -= qty
            if order.get("reason") == "TARGET_T1":
                position["t1_filled_quantity"] = (
                    position.get("t1_filled_quantity", 0) + qty)
                if position["t1_filled_quantity"] >= position.get("t1_plan_quantity", 0):
                    # Source Swing rule: remaining shares are protected at
                    # breakeven after the first-half target is completed.
                    position["trailing_stop_inr"] = float(max(
                        dec(position["stop_inr"]),
                        dec(position.get("trailing_stop_inr", position["stop_inr"])),
                        dec(position["average_cost_inr"])))
            position["cost_basis_inr"] = float(money(basis_total - allocated_basis))
            if position["quantity"]:
                position["average_cost_inr"] = float(money(
                    dec(position["cost_basis_inr"]) / position["quantity"]))
            self.state["cash_inr"] = float(money(dec(self.state["cash_inr"]) + gross - fee))
            self.state["realized_pnl_inr"] = float(money(
                dec(self.state["realized_pnl_inr"]) + pnl))
            trade = {"ticker": order["ticker"], "signal_id":
                                          position["signal_id"], "quantity": qty,
                                          "entry_price_inr": float(basis),
                                          "entry_cost_basis_inr": float(allocated_basis),
                                          "exit_price_inr": float(px), "entry_fee_inr":
                                          float(allocated_entry_fee), "exit_fee_inr": float(fee),
                                          "net_pnl_inr": float(pnl), "reason": order["reason"],
                                          "closed_at": now.isoformat(), "paper_only": True,
                                          # F08: original position identity is
                                          # frozen before a flat holding is
                                          # removed. Also applies to partials.
                                          "opened_at": original_open,
                                          "source_strategy": source_horizon,
                                          "exit_order_id": order["id"],
                                          "holding_duration_seconds": duration,
                                          "holding_duration_verified":
                                              duration is not None,
                                          "remaining_shares_after_exit":
                                              position["quantity"]}
            stamp(trade, source_horizon, source=position)
            # Keep the trade's cost_policy_version as its historical BUY
            # acquisition contract. The effective SELL fee identity is a
            # separate field, because a new protective order may close an
            # older, differently charged position without repricing it.
            trade["exit_execution_fee_policy"] = (
                order.get("stage5_execution_fee_policy") or
                order.get("cost_policy_version"))
            self.state["trades"].append(trade)
            if position["quantity"] == 0:
                self.state["positions"].remove(position)
        order.pop("pending_reason", None)
        order["filled_quantity"] += qty
        order["status"] = "FILLED" if order["filled_quantity"] == order["quantity"] else "PARTIAL"
        # Stage 5 source evidence: do not claim a 09:20 executable
        # bid/ask when the historical model only has an EOD candle.
        # This is ADDITIVE event provenance, not a change to broker fills
        # or the saved old strategy/cost policy. Legacy events remain valid.
        from hashlib import sha256
        import json as _json
        book_record = {}
        if quote.get("bid") is not None and quote.get("ask") is not None:
            try:
                bid, ask = dec(quote["bid"]), dec(quote["ask"])
                stamp = datetime.fromisoformat(quote["time"])
                if (bid > 0 and ask >= bid and
                        stamp.tzinfo is not None and
                        0 <= (now - stamp).total_seconds() <= 15):
                    snapshot = {
                        "ticker": order["ticker"],
                        "provider": quote["provider"],
                        "time": quote["time"],
                        "bid_inr": float(bid), "ask_inr": float(ask),
                        "bid_quantity": quote.get("bid_quantity"),
                        "ask_quantity": quote.get("ask_quantity"),
                    }
                    book_record = {
                        "stage5_quote_observation": snapshot,
                        # Local content integrity only. A separate external
                        # provider archive is required for PIT certification.
                        "stage5_quote_observation_sha256": sha256(
                            _json.dumps(snapshot, sort_keys=True,
                                        separators=(",", ":")).encode(
                                            "utf8")).hexdigest(),
                        "stage5_quote_origin": "PAPER_QUOTE_OBSERVATION_UNAUDITED",
                    }
            except (ValueError, TypeError, ArithmeticError, KeyError):
                book_record = {}
        self._event(now, order, "SIMULATED_FILL", quantity=qty, fill_price_inr=float(px),
                    reference_quote_inr=float(reference), fee_inr=float(fee),
                    notional_inr=float(gross), charges=charges,
                    slippage_inr=float(money(abs(px - reference) * qty)),
                    bar_start=bar_start,
                    max_loss_inr=float(risk_increment) if order["side"] == "BUY" else 0.0,
                    quote_provider=quote["provider"], quote_at=quote["time"],
                    **book_record,
                    **stage5_reservation_record,
                    **stage5_original_sell_context,
                    **({"stage5_execution_fee_policy": order[
                        "stage5_execution_fee_policy"]} if order.get(
                            "stage5_execution_fee_policy") else {}),
                    **({"liquidity_model": "TOP_OF_BOOK_CAPPED"} if strict_intraday else {}),
                    remaining=order["quantity"] - order["filled_quantity"])
        return {"order_id": order["id"], "ticker": order["ticker"], "side": order["side"],
                "quantity": qty, "price_inr": float(px), "fee_inr": float(fee),
                "charges": charges,
                "status": order["status"], "confirmed": True, "paper_only": True}
