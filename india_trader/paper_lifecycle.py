"""Stage 5 autonomous, local paper-entry and independent exit monitoring.

This foreground controller has no live order path. It consumes Stage 4 decisions,
rechecks Stage 3 signals and broker market data, then uses the independent risk
manager and a local simulated broker. Exits never call AI.
"""
from __future__ import annotations

from .failure_diagnostics import exception_details

import argparse
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import sys
import time as clock_time
from uuid import uuid4

from .ai_committee import _signal, CommitteeError
from .auto_paper_broker import LocalPaperBroker, dec, money, whole
from .budget_manager import money_up, worst_case_legs, size_trade, BudgetError
from .paper_costs import estimated_roundtrip, fill_charges, validate_schedule
from .paper_execution import PaperExecution
from .paper_accounting import AccountingError, reconcile, report as ledger_report
from .core import IST, completed_bar_age_limit
from .market_data_manager import FeedUnavailable, MarketDataManager
from .market_scanner import trading_day, session as nse_session
from .paper_broker import flatten_ticket
from .paper_orders import _fingerprint
from .risk_manager import limits, review as risk_review, RiskError
from .entry_control import control_path, read_control, set_control
from .exit_planner import calculate as calculate_exit_plan, ExitError
from .sector_risk import SectorResolver, SectorError
from .time_machine import fetch_chart, normalize_plan, run_machine, MachineError
from .intraday_decisions import append as append_decision, path_for as decision_path
from .nifty500_universe import current_nifty500_master


DEFAULT_CONFIG = Path("examples/paper_lifecycle_config.json")
USER_CONFIG = Path("trader/settings/paper_lifecycle.json")
DEFAULT_STATE = Path("trader/state/paper-lifecycle.json")
DEFAULT_ENGINE = Path("trader/state/market-engine.json")
DEFAULT_COMMITTEE = Path("trader/state/ai-committee.json")


class LifecycleError(ValueError):
    pass


class SnapshotError(LifecycleError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.details = details


def _stamp(value):
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo is None:
            raise ValueError("timezone required")
        return at.astimezone(IST)
    except (TypeError, ValueError) as exc:
        raise LifecycleError("invalid timestamp") from exc


def _read(path, label, maximum=5_000_000):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > maximum:
        raise LifecycleError(label + " missing or too large")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise LifecycleError(label + " invalid JSON") from exc
    if not isinstance(doc, dict):
        raise LifecycleError(label + " must be an object")
    return doc


def load_config(path=None):
    if path is None:
        path = USER_CONFIG if USER_CONFIG.is_file() else DEFAULT_CONFIG
    cfg = _read(path, "lifecycle config", 64000)
    wanted = {"mode", "ai_debate_enabled", "initial_capital_inr", "max_open_positions",
              "max_portfolio_exposure_pct", "max_sector_exposure_pct",
              "max_daily_realized_loss_inr",
              "max_spread_pct", "max_quote_age_seconds", "max_entry_move_pct",
              "max_volume_participation_pct", "slippage_bps_per_side",
              "modeled_cost_bps_per_side", "fixed_fee_inr_per_fill", "risk_fee_buffer_inr",
              "cost_schedule", "reward_risk", "trailing_pct", "flat_by_ist", "poll_seconds",
              "risk_limits", "tick_size_assumed_inr",
              "intraday_strategy_version"}
    if not wanted - {"ai_debate_enabled", "max_sector_exposure_pct",
                     "tick_size_assumed_inr", "intraday_strategy_version"} <= set(cfg) <= wanted or \
            cfg["mode"] != "PAPER_ONLY":
        raise LifecycleError("paper-only lifecycle config schema required")
    cfg.setdefault("ai_debate_enabled", False)
    from .strategy_contracts import CANDIDATES, LEGACY
    cfg.setdefault("intraday_strategy_version", LEGACY["intraday"])
    if cfg["intraday_strategy_version"] not in (
            CANDIDATES["intraday"], LEGACY["intraday"]):
        raise LifecycleError("UNKNOWN_INTRADAY_PROFILE")
    if (cfg["intraday_strategy_version"] == CANDIDATES["intraday"] and
            cfg["ai_debate_enabled"] is True):
        raise LifecycleError("GEMINI_ORB_REQUIRES_DIRECT_RULE_BASED_ENTRY")
    if type(cfg["ai_debate_enabled"]) is not bool:
        raise LifecycleError("ai_debate_enabled must be true or false")
    cfg.setdefault("max_sector_exposure_pct", 30)
    cfg.setdefault("tick_size_assumed_inr", 0.05)
    tick = dec(cfg["tick_size_assumed_inr"])
    if not tick.is_finite() or tick < Decimal("0.01") or tick.as_tuple().exponent < -2:
        raise LifecycleError("tick_size_assumed_inr must be a positive paise increment")
    money_fields = ("initial_capital_inr", "max_daily_realized_loss_inr",
                    "fixed_fee_inr_per_fill", "risk_fee_buffer_inr")
    for key in money_fields:
        value = dec(cfg[key])
        if value < 0 or key == "initial_capital_inr" and \
                (value < 1000 or value > 100_000_000 or value.as_tuple().exponent < -2):
            raise LifecycleError("invalid " + key)
    for key, lo, hi in (("max_portfolio_exposure_pct", 1, 100),
                        ("max_sector_exposure_pct", 1, 100),
                        ("max_spread_pct", 0.01, 1), ("max_entry_move_pct", 0, 1),
                        ("max_volume_participation_pct", 0.01, 25),
                        ("slippage_bps_per_side", 0, 100),
                        ("modeled_cost_bps_per_side", 0, 100),
                        ("reward_risk", 1, 5), ("trailing_pct", 0, 10)):
        value = dec(cfg[key])
        if not lo <= value <= hi:
            raise LifecycleError("invalid " + key)
    for key, lo, hi in (("max_open_positions", 1, 20),
                        ("max_quote_age_seconds", 1, 30), ("poll_seconds", 5, 300)):
        if type(cfg[key]) is not int or not lo <= cfg[key] <= hi:
            raise LifecycleError("invalid " + key)
    try:
        hour, minute = (int(x) for x in cfg["flat_by_ist"].split(":"))
        flat = time(hour, minute)
    except (TypeError, ValueError) as exc:
        raise LifecycleError("flat_by_ist must be HH:MM") from exc
    if not time(9, 30) <= flat <= time(15, 10):
        raise LifecycleError("flat_by_ist outside conservative NSE session")
    if not isinstance(cfg["risk_limits"], dict):
        raise LifecycleError("risk_limits must be an object")
    risk = limits({**cfg["risk_limits"], "paper": True,
                   "budget_inr": cfg["initial_capital_inr"],
                   "slippage_bps_per_side": cfg["slippage_bps_per_side"],
                   "fee_buffer_inr": cfg["risk_fee_buffer_inr"]})
    if not Decimal("1") <= dec(risk["min_reward_risk"]) <= Decimal("5"):
        raise LifecycleError("min_reward_risk must be between 1 and 5")
    if dec(risk["min_reward_risk"]) > dec(cfg["reward_risk"]):
        raise LifecycleError("minimum reward:risk cannot exceed target reward:risk")
    validate_schedule(cfg["cost_schedule"])
    if dec(cfg["risk_fee_buffer_inr"]) < estimated_roundtrip(
            cfg["cost_schedule"], risk["max_order_inr"]):
        raise LifecycleError("risk fee buffer must cover an estimated round trip")
    cfg["_risk"] = risk
    return cfg


def _blank(cfg):
    return {"version": 1, "mode": "PAPER_ONLY", "initial_capital_inr":
            float(money(cfg["initial_capital_inr"])), "cash_inr":
            float(money(cfg["initial_capital_inr"])), "realized_pnl_inr": 0.0,
            "positions": [], "orders": [], "events": [], "trades": [], "last_marks": {},
            "seen_signals": [], "blocked_signal_ids": [],
            "direct_replay_cache": {}, "last_cycle": None,
            "orders_possible": False}


def _state(path, cfg):
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise LifecycleError("paper lifecycle state path is invalid")
    if not path.is_file():
        return _blank(cfg)
    return _validated_state(_read(path, "paper lifecycle state"), cfg)


def _validated_state(doc, cfg):
    """Validate/migrate one captured document without a second disk read."""
    if doc.get("version") != 1 or doc.get("mode") != "PAPER_ONLY" or \
            doc.get("orders_possible") is not False or \
            dec(doc.get("initial_capital_inr", -1)) != money(cfg["initial_capital_inr"]) or \
            not isinstance(doc.get("last_marks"), dict) or \
            any(not isinstance(doc.get(key), list) for key in
                ("positions", "orders", "events", "trades", "seen_signals")):
        raise LifecycleError("invalid paper state or changed starting capital")
    if dec(doc.get("cash_inr", -1)) < 0:
        raise LifecycleError("invalid paper cash")
    doc.setdefault("direct_replay_cache", {})
    if not isinstance(doc["direct_replay_cache"], dict) or len(doc["direct_replay_cache"]) > 100:
        raise LifecycleError("invalid direct replay cache")
    if "created_at" in doc:
        if not isinstance(doc["created_at"], str):
            raise LifecycleError("invalid portfolio creation time")
        _stamp(doc["created_at"])
    if not isinstance(doc.get("blocked_signal_ids", []), list) or \
            any(not isinstance(item, str) or len(item) > 150
                for item in doc.get("blocked_signal_ids", [])):
        raise LifecycleError("invalid prior portfolio signal IDs")
    for position in doc["positions"]:
        if "cost_basis_inr" not in position:
            ticker = position["ticker"]
            bought = sum((money(e.get("notional_inr",
                                      dec(e["fill_price_inr"]) * e["quantity"]))
                          for e in doc["events"] if e.get("kind") == "SIMULATED_FILL" and
                          e.get("ticker") == ticker and any(
                              o["id"] == e["order_id"] and o["side"] == "BUY"
                              for o in doc["orders"])), Decimal(0))
            allocated = sum((dec(t.get("entry_cost_basis_inr",
                                       dec(t["entry_price_inr"]) * t["quantity"]))
                             for t in doc["trades"] if t.get("ticker") == ticker), Decimal(0))
            position["cost_basis_inr"] = float(money(bought - allocated))
    from .strategy_contracts import migrate_ledger
    migrate_ledger(doc)
    reconcile(doc)
    return doc


def _save(path, doc, *, migrate=True):
    if migrate:
        from .strategy_contracts import migrate_ledger
        migrate_ledger(doc)
    reconcile(doc)
    path = Path(path)
    if path.is_symlink():
        raise LifecycleError("paper lifecycle state path is a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(doc, indent=2, sort_keys=True,
                                    allow_nan=False) + "\n")
        if path.is_symlink():
            raise LifecycleError("paper lifecycle state path changed to a symlink")
        from .json_snapshot import replace_snapshot
        replace_snapshot(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _state_lock(path):
    """Serialize independent foreground workers across Windows and Linux."""
    target = Path(str(path) + ".lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LifecycleError("another paper lifecycle cycle holds the state lock") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _prices(quote):
    return {"prices": {quote["ticker"]: quote["price"]},
            "detail": {quote["ticker"]: {"time": quote["time"]}}}


def _risk_state(state, now):
    fills = []
    fingerprints = {order["id"]: order.get("risk_fingerprint") for order in state["orders"]}
    for event in state["events"]:
        if event["kind"] != "SIMULATED_FILL":
            continue
        side = "BUY_LONG_CASH" if next(o for o in state["orders"] if o["id"] == event["order_id"])["side"] == "BUY" else "SELL_LONG_CASH"
        fills.append({"date": event["at"][:10], "status": "simulated_fill",
                      "kind": "entry" if side == "BUY_LONG_CASH" else "exit",
                      "side": side, "ticker": event["ticker"],
                      "fingerprint": fingerprints[event["order_id"]],
                      "max_loss_inr": event.get("max_loss_inr", 0)})
    return {"date": now.date().isoformat(), "orders": fills}


def _verified_snapshot(manager, ticker, now, max_quote_age=30, need_five=False,
                       clock_fn=None):
    manager.now = None if clock_fn is not None else now
    one = manager.fetch_candles(ticker, "1d", interval=1,
                                require_entry_ready=True, allow_yahoo=False)
    five = (manager.fetch_candles(ticker, "1d", interval=5,
                                  require_entry_ready=True, allow_yahoo=False)
            if need_five else None)
    quote = manager.fetch_quote(ticker, require_fresh=True,
                                max_age_seconds=max_quote_age)
    verified_at = (clock_fn() if clock_fn is not None else now).astimezone(IST)
    if not one.get("entry_ready") or five is not None and not five.get("entry_ready") or \
            not quote.get("entry_ready") or quote.get("ticker") != ticker or \
            quote.get("provider") not in ("UPSTOX", "FYERS") or \
            one.get("provider") not in ("UPSTOX", "FYERS") or \
            five is not None and five.get("provider") not in ("UPSTOX", "FYERS"):
        raise SnapshotError("BROKER_SNAPSHOT_NOT_ENTRY_READY",
                            provider_1m=one.get("provider"),
                            provider_5m=five.get("provider") if five else None,
                            quote_provider=quote.get("provider"))
    last = one["bars"][-1]
    at = _stamp(last["timestamp"])
    one_age = (verified_at - at - timedelta(minutes=1)).total_seconds()
    if at.date() != verified_at.date() or not 0 <= one_age <= 120 or last["volume"] <= 0:
        raise SnapshotError("ONE_MINUTE_BAR_STALE_OR_EMPTY", provider_1m=one["provider"],
                            one_bar_start=at.isoformat(), one_bar_age_seconds=round(one_age, 1))
    if five is not None:
        latest_five = five["bars"][-1]
        five_at = _stamp(latest_five["timestamp"])
        five_age = (verified_at - five_at - timedelta(minutes=5)).total_seconds()
        if five_at.date() != verified_at.date() or \
                not 0 <= five_age <= completed_bar_age_limit(5) or \
                latest_five["volume"] <= 0:
            raise SnapshotError("FIVE_MINUTE_BAR_STALE_OR_EMPTY",
                                provider_5m=five["provider"],
                                five_bar_start=five_at.isoformat(),
                                five_bar_age_seconds=round(five_age, 1))
    qt = _stamp(quote["time"])
    quote_age = (verified_at - qt).total_seconds()
    if qt.date() != verified_at.date() or not 0 <= quote_age <= max_quote_age:
        raise SnapshotError("QUOTE_STALE", quote_provider=quote["provider"],
                            quote_age_seconds=round(quote_age, 1))
    bid, ask = quote.get("bid"), quote.get("ask")
    if type(bid) not in (int, float) or type(ask) not in (int, float) or \
            not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid:
        raise SnapshotError("BID_ASK_DEPTH_UNAVAILABLE", quote_provider=quote["provider"],
                            quote_age_seconds=round(quote_age, 1))
    last_price = quote.get("price")
    if type(last_price) not in (int, float) or not math.isfinite(last_price) or \
            last_price <= 0 or abs(last_price / ((ask + bid) / 2) - 1) > 0.02:
        raise SnapshotError("QUOTE_BOOK_PRICE_DISAGREEMENT")
    spread = 100 * (ask - bid) / ((ask + bid) / 2)
    return {"one": one, "five": five, "quote": quote, "bar": last,
            "bar_start": at.isoformat(), "spread_pct": spread,
            "verified_at": verified_at}



def _opening(five, now, root="."):
    bounds = nse_session(now.date(), now=now, root=root)
    if not bounds:
        raise LifecycleError("NSE continuous session is not verified")
    opened = datetime.combine(now.date(), bounds[0], IST)
    expected = [(opened + timedelta(minutes=i * 5)).time()
                for i in range(3)]
    today = [b for b in five["bars"] if _stamp(b["timestamp"]).date() == now.date()]
    if len(today) < 4 or [_stamp(b["timestamp"]).time() for b in today[:3]] != expected:
        raise LifecycleError("opening range not complete")
    return max(b["high"] for b in today[:3]), min(b["low"] for b in today[:3])


class PaperLifecycle:
    def __init__(self, cfg, state_path=DEFAULT_STATE, manager=None, now_fn=None,
                 broker_factory=None, sector_resolver=None):
        self.cfg, self.state_path = cfg, Path(state_path)
        self._configured_ai_debate = cfg["ai_debate_enabled"]
        self.manager = manager or MarketDataManager(
            stream_cache_path=self.state_path.with_name("market-stream-quotes.json"))
        self.now_fn = now_fn or (lambda: datetime.now(IST))
        self.broker_factory = broker_factory or LocalPaperBroker
        self.sectors = sector_resolver or SectorResolver(
            self.state_path.with_name("sector-classification.json"))

    def _sector(self, row, now):
        sector = self.sectors.resolve(row["ticker"], now)
        if not isinstance(sector, str) or not sector:
            raise SectorError("SECTOR_CLASSIFICATION_UNAVAILABLE")
        return sector

    def _record_decision(self, signal, now, stage, status, reason, **details):
        trigger = _stamp(signal["trigger_at"])
        record = {"signal_id": signal["id"], "ticker": signal["ticker"],
                  "trigger_at": trigger.isoformat(),
                  "recorded_at": signal.get("recorded_at"),
                  "processed_at": now.isoformat(),
                  "age_seconds": round((now - trigger).total_seconds()),
                  "stage": stage, "status": status, "reason": reason,
                  **{key: value for key, value in details.items() if value is not None}}
        from .strategy_contracts import stamp
        stamp(record, "intraday", source=signal)
        append_decision(decision_path(self.state_path), record)

    def _record_order_decision(self, order, now, status, reason, **details):
        signal_id = order.get("signal_id")
        if not isinstance(signal_id, str) or not signal_id:
            return
        trigger_at = signal_id.rsplit("|", 1)[-1]
        try:
            _stamp(trigger_at)
        except (ValueError, TypeError):
            return
        self._record_decision({"id": signal_id, "ticker": order["ticker"],
                               "trigger_at": trigger_at}, now, "FILL", status, reason,
                              order_id=order["id"], **details)

    @staticmethod
    def _block_signal(state, signal_id):
        blocked = state.setdefault("blocked_signal_ids", [])
        if signal_id not in blocked:
            blocked.append(signal_id)

    def _sector_exposure(self, state, sector, now):
        total = Decimal(0)
        for position in state["positions"]:
            bucket = self._sector(position, now)
            if bucket != sector:
                continue
            price = dec(position["average_cost_inr"])
            mark = state["last_marks"].get(position["ticker"])
            if isinstance(mark, dict):
                price = max(price, dec(mark["price_inr"]))
            total += price * position["quantity"]
        for order in self._broker(state).pending(side="BUY"):
            if self._sector(order, now) == sector:
                total += dec(order["max_fill_price_inr"]) * (
                    order["quantity"] - order["filled_quantity"])
        return total

    def _sector_equity(self, state):
        # A current loss can lower the denominator; a gain cannot raise it.
        equity = dec(state["cash_inr"])
        for position in state["positions"]:
            cost = dec(position["average_cost_inr"])
            mark = state["last_marks"].get(position["ticker"])
            if isinstance(mark, dict):
                cost = min(cost, dec(mark["price_inr"]))
            equity += cost * position["quantity"]
        return equity

    def _session_bounds(self, now):
        return nse_session(now.date(), now=now,
                           root=self.state_path.parents[2])

    def _flat_by(self, now):
        configured = time.fromisoformat(self.cfg["flat_by_ist"])
        bounds = self._session_bounds(now)
        if not bounds:
            return configured
        end = datetime.combine(now.date(), bounds[1], IST)
        return min(configured, (end - timedelta(minutes=5)).time())

    def _broker(self, state) -> PaperExecution:
        return self.broker_factory(
            state, {**self.cfg, "session_root": str(self.state_path.parents[2])})

    def _gate(self, order, quote, now, state):
        broker = self._broker(state)
        portfolio = {"cash_inr": float(broker.available_cash()),
                     "positions": state["positions"]}
        result = risk_review([order], self.cfg["_risk"], now,
                             portfolio=portfolio, prices=_prices(quote),
                             state={**_risk_state(state, now),
                                    "session_root": str(self.state_path.parents[2])})
        return result["verdicts"][0]

    def _direct_decision(self, clean, state, now):
        """Build a paper entry from a verified scanner handoff, without an AI vote."""
        trigger = _stamp(clean["trigger_at"])
        prices = clean["prices"]
        info = {"ticker": clean["ticker"], "entry": dec(prices["quote_price"]),
                "setup": "orb", "interval": "5m", "date": now.date(),
                "entry_time": trigger.time(), "trigger_at": trigger, "confirmed": True,
                "or_high": dec(prices["opening_range_high"]),
                "or_low": dec(prices["opening_range_low"]), "or_minutes": 15,
                "source": "autonomous verified broker handoff",
                "data_origin": clean["sources"]["source_5m"],
                "entry_bar": None, "volume_quality": "OK"}
        plan = calculate_exit_plan(
            info, "or-mid", f'{self.cfg["reward_risk"]}R',
            self.cfg["tick_size_assumed_inr"],
            self._flat_by(now),
            dec(self.cfg["_risk"]["min_reward_risk"]))
        key = json.dumps([plan["ticker"], plan["date"], plan["entry_time_ist"],
                          plan["entry_reference"], plan["stop"], plan["target"],
                          plan["flat_by_ist"]])
        cache = state["direct_replay_cache"]
        summary = cache.get(key)
        cached = isinstance(summary, dict) and summary.get("checked_at") == now.date().isoformat() and \
                type(summary.get("pool_sessions")) is int and \
                type(summary.get("stop_first_share")) in (int, float) and \
                isinstance(summary.get("source"), str)
        if not cached:
            raw, source = fetch_chart(clean["ticker"])
            replay = run_machine(raw, normalize_plan(plan), now,
                                 replays=10000, source=source)
            mc = replay["mc"]
            sessions, share = mc["pool_sessions"], mc["p_stop"]
            if "stop_first_count" in mc:
                count, replays = mc["stop_first_count"], mc["replays"]
                if type(count) is not int or type(replays) is not int or \
                        replays < 1 or not 0 <= count <= replays:
                    raise LifecycleError("invalid replay count")
                share = count / replays
            summary = {"checked_at": now.date().isoformat(),
                       "pool_sessions": sessions, "stop_first_share": share,
                       "source": replay["source"]}
        sessions, share = summary["pool_sessions"], summary["stop_first_share"]
        if sessions < 0 or not math.isfinite(share) or not 0 <= share <= 1:
            raise LifecycleError("invalid replay summary")
        if not cached:
            if key not in cache and len(cache) >= 100:
                cache.pop(next(iter(cache)))
            cache[key] = summary
        gate = {"status": "PASS" if sessions >= 20 and share <= 0.6 else "BLOCK",
                "plan_key": key, "orders_possible": False}
        return {"signal_id": clean["candidate_id"], "ticker": clean["ticker"],
                "instrument_id": clean["instrument_id"],
                "decided_at": clean["recorded_at"],
                "valid_until": (trigger + timedelta(seconds=300)).isoformat(),
                "exit_plan": plan, "time_machine": gate}

    def _exit_one(self, state, position, now, report, clock_fn=None):
        from .strategy_contracts import CANDIDATES
        if position.get("strategy_version") == CANDIDATES["intraday"]:
            from .intraday_orb_execution import exit_one
            return exit_one(self, state, position, now, report, clock_fn=clock_fn)
        broker = self._broker(state)
        ticker = position["ticker"]
        try:
            snap = _verified_snapshot(self.manager, ticker, now,
                                      self.cfg["max_quote_age_seconds"],
                                      clock_fn=clock_fn)
            quote, bar = snap["quote"], snap["bar"]
            observed_at = snap["verified_at"]
        except (FeedUnavailable, LifecycleError, ValueError, TypeError,
                KeyError, IndexError, OSError) as exc:
            snapshot_failure = exception_details(exc, "PROTECTIVE_SNAPSHOT")
            fallback_failure = None
            # Fresh broker quotes may establish protective intent while candles
            # are missing. Never simulate a fill without completed bar evidence.
            try:
                self.manager.now = None if clock_fn is not None else now
                protection = self.manager.fetch_quote(
                    ticker, require_fresh=True,
                    max_age_seconds=self.cfg["max_quote_age_seconds"])
                observed_at = (clock_fn() if clock_fn is not None else now).astimezone(IST)
                qt = _stamp(protection["time"])
                bid, ask, last = protection.get("bid"), protection.get("ask"), protection.get("price")
                if (protection.get("ticker") != ticker or
                        protection.get("provider") not in ("UPSTOX", "FYERS") or
                        protection.get("entry_ready") is not True or
                        qt.date() != observed_at.date() or
                        not 0 <= (observed_at - qt).total_seconds() <=
                            self.cfg["max_quote_age_seconds"] or
                        not (self._session_bounds(observed_at) and
                             self._session_bounds(observed_at)[0] <= observed_at.time() <
                             self._session_bounds(observed_at)[1]) or
                        any(type(v) not in (int, float) or not math.isfinite(v)
                            for v in (bid, ask, last)) or
                        bid <= 0 or ask < bid or last <= 0 or
                        abs(last / ((bid + ask) / 2) - 1) > 0.02):
                    raise SnapshotError("PROTECTIVE_QUOTE_UNVERIFIED")
                high = dec(position["high_water_inr"])
                if qt >= _stamp(position["opened_at"]):
                    high = max(high, dec(last))
                position["high_water_inr"] = float(money(high))
                position["trailing_stop_inr"] = float(max(
                    dec(position["stop_inr"]), dec(position["trailing_stop_inr"]),
                    money(high * (1 - dec(self.cfg["trailing_pct"]) / 100))))
                state["last_marks"][ticker] = {
                    "price_inr": last, "at": protection["time"], "provider": protection["provider"]}
                _save(self.state_path, state)
                pending = broker.pending(ticker, "SELL")
                reason = ("STOP_OR_TRAIL" if dec(bid) <= dec(position["trailing_stop_inr"])
                          else "TARGET" if dec(bid) >= dec(position["target_inr"])
                          else "TIME_FLAT" if observed_at.time() >=
                               self._flat_by(now) else None)
                if pending or reason:
                    if not pending:
                        for buy in broker.pending(ticker, "BUY"):
                            broker.cancel(buy, observed_at, "PROTECTIVE_SELL_HAS_PRIORITY")
                        _save(self.state_path, state)
                        proposal = flatten_ticket(
                            ticker, None, {"positions": state["positions"]}, observed_at)
                        verdict = self._gate(proposal, protection, observed_at, state)
                        if verdict["status"] != "PASS":
                            report["exit_risk_blocked"].append({
                                "ticker": ticker, "reasons": verdict["reasons"]})
                            return
                        order = broker.submit({
                            "id": f"EXIT|{position['signal_id']}|{observed_at.isoformat()}",
                            "ticker": ticker, "instrument_id": position["instrument_id"],
                            "signal_id": position["signal_id"], "side": "SELL",
                            "quantity": position["quantity"], "reserved_inr": 0.0,
                            "reason": reason, "risk_fingerprint": proposal["fingerprint"]},
                            observed_at)
                    else:
                        order = pending[0]
                    _save(self.state_path, state)
                    report["exit_unfilled"].append({
                        "ticker": ticker,
                        "remaining_quantity": order["quantity"] - order["filled_quantity"],
                        "reason": "CANDLE_DATA_UNAVAILABLE_PROTECTION_PENDING",
                        "failure": snapshot_failure})
                    return
            except (FeedUnavailable, LifecycleError, ValueError, TypeError,
                    KeyError, IndexError, OSError) as fallback:
                fallback_failure = exception_details(fallback, "PROTECTIVE_QUOTE_FALLBACK")
            report["exit_data_unavailable"].append({
                "ticker": ticker, "reason": type(exc).__name__,
                "failure": snapshot_failure, "fallback_failure": fallback_failure})
            pending = broker.pending(ticker, "SELL")
            if pending:
                report["exit_unfilled"].append({
                    "ticker": ticker,
                    "remaining_quantity": pending[0]["quantity"] - pending[0]["filled_quantity"],
                    "reason": "FEED_UNAVAILABLE_PROTECTION_PENDING"})
            return
        high = dec(position["high_water_inr"])
        if (_stamp(bar["timestamp"]) >= _stamp(position["opened_at"]) and
            _stamp(bar["timestamp"]) + timedelta(minutes=1) <= _stamp(quote["time"])):
            high = max(high, dec(bar["high"]))
        if _stamp(quote["time"]) >= _stamp(position["opened_at"]):
            high = max(high, dec(quote["price"]))
        state["last_marks"][ticker] = {"price_inr": quote["price"],
                                       "at": quote["time"], "provider": quote["provider"]}
        position["high_water_inr"] = float(money(high))
        trail = money(high * (1 - dec(self.cfg["trailing_pct"]) / 100))
        position["trailing_stop_inr"] = float(max(dec(position["trailing_stop_inr"]),
                                                  dec(position["stop_inr"]), trail))
        # Persist nondecreasing trailing protection before submitting an exit.
        _save(self.state_path, state)
        pending = broker.pending(ticker, "SELL")
        if pending and pending[0]["quantity"] - pending[0]["filled_quantity"] > position["quantity"]:
            broker.cancel(pending[0], observed_at, "REMAINING_HOLDING_CHANGED")
            _save(self.state_path, state)
            pending = []
        if pending:
            for buy in broker.pending(ticker, "BUY"):
                broker.cancel(buy, observed_at, "PROTECTIVE_SELL_HAS_PRIORITY")
            _save(self.state_path, state)
            order = pending[0]
        else:
            price = dec(quote["bid"])
            stop = dec(position["trailing_stop_inr"])
            reason = ("STOP_OR_TRAIL" if price <= stop else
                      "TARGET" if price >= dec(position["target_inr"]) else
                      "TIME_FLAT" if observed_at.time() >= self._flat_by(now)
                      else None)
            if reason is None:
                return
            if reason == "TARGET" and snap["spread_pct"] > dec(self.cfg["max_spread_pct"]):
                report["exit_data_unavailable"].append({
                    "ticker": ticker, "reason": "TARGET_SPREAD_TOO_WIDE"})
                return
            for buy in broker.pending(ticker, "BUY"):
                broker.cancel(buy, observed_at, "PROTECTIVE_SELL_HAS_PRIORITY")
            _save(self.state_path, state)
            proposal = flatten_ticket(ticker, None,
                                      {"positions": state["positions"]}, observed_at)
            verdict = self._gate(proposal, quote, observed_at, state)
            if verdict["status"] != "PASS":
                report["exit_risk_blocked"].append({"ticker": ticker,
                                                    "reasons": verdict["reasons"]})
                return
            order = broker.submit({"id": f"EXIT|{position['signal_id']}|{observed_at.isoformat()}",
                                   "ticker": ticker, "instrument_id": position["instrument_id"],
                                   "signal_id": position["signal_id"], "side": "SELL",
                                   "quantity": position["quantity"], "reserved_inr": 0.0,
                                   "reason": reason, "risk_fingerprint": proposal["fingerprint"]}, observed_at)
            _save(self.state_path, state)
        fill_at = clock_fn().astimezone(IST) if clock_fn is not None else observed_at
        try:
            filled = broker.fill(order, fill_at, quote, bar["volume"], snap["bar_start"])
        except ValueError as exc:
            report["exit_data_unavailable"].append({
                "ticker": ticker, "reason": "FILL_EVIDENCE_INVALID",
                "failure": exception_details(exc, "PROTECTIVE_FILL")})
            return
        if filled:
            report["fills"].append(filled)
            _save(self.state_path, state)
        elif order["status"] in ("PENDING", "PARTIAL"):
            report["exit_unfilled"].append({
                "ticker": ticker,
                "remaining_quantity": order["quantity"] - order["filled_quantity"],
                "reason": order.get("pending_reason", "AWAITING_NEW_EXECUTABLE_LIQUIDITY")})
            _save(self.state_path, state)

    def _entry_one(self, state, decision, signal, now, report, clock_fn=None):
        broker = self._broker(state)
        ticker = decision["ticker"]
        stage = "REPLAY"
        detail = {}
        try:
            if read_control(control_path(self.state_path))["halted"]:
                raise LifecycleError("new paper entries halted")
            gate = decision.get("time_machine")
            if not isinstance(gate, dict) or gate.get("status") != "PASS":
                self._record_decision(signal, now, stage, "REPLAY_REJECTED",
                                      "REPLAY_GATE_BLOCKED")
                self._block_signal(state, decision["signal_id"])
                report["entry_blocked"].append({"ticker": ticker,
                                                 "reasons": ["REPLAY_GATE_BLOCKED"]})
                return
            summary = state.get("direct_replay_cache", {}).get(gate.get("plan_key"), {})
            self._record_decision(signal, now, stage, "REPLAY_PASSED",
                                  "REPLAY_GATE_PASSED",
                                  replay_sessions=summary.get("pool_sessions"),
                                  replay_stop_share=summary.get("stop_first_share"))
            stage = "FRESH_DATA"
            snap = _verified_snapshot(self.manager, ticker, now,
                                      min(self.cfg["max_quote_age_seconds"], 10), need_five=True,
                                      clock_fn=clock_fn)
            if snap["verified_at"] >= _stamp(decision["valid_until"]) or \
                    snap["verified_at"].time() >= self._flat_by(now):
                raise LifecycleError("decision expired during entry evidence fetch")
            detail = {"provider_1m": snap["one"]["provider"],
                      "provider_5m": snap["five"]["provider"],
                      "quote_provider": snap["quote"]["provider"],
                      "one_bar_start": snap["bar_start"],
                      "five_bar_start": snap["five"]["bars"][-1]["timestamp"],
                      "one_close": snap["bar"]["close"],
                      "five_close": snap["five"]["bars"][-1]["close"],
                      "quote_price": snap["quote"]["price"],
                      "quote_age_seconds": snap["quote"].get("age_seconds"),
                      "spread_pct": snap["spread_pct"],
                      "spread_limit_pct": self.cfg["max_spread_pct"]}
            if snap["spread_pct"] > dec(self.cfg["max_spread_pct"]):
                raise LifecycleError("SPREAD_TOO_WIDE")
            self._record_decision(signal, now, stage, "FRESH_DATA_PASSED",
                                  "BROKER_DATA_VERIFIED", **detail)
            stage = "CONFIRMATION"
            opening_high, opening_low = _opening(
                snap["five"], now, root=self.state_path.parents[2])
            bar, quote = snap["bar"], snap["quote"]
            bar_end = _stamp(bar["timestamp"]) + timedelta(minutes=1)
            if bar_end <= _stamp(decision["decided_at"]) or \
                    bar_end <= _stamp(signal["trigger_at"]):
                self._record_decision(signal, now, stage, "WAITING_FOR_CONFIRMATION",
                                      "NEXT_COMPLETED_ONE_MINUTE_BAR_REQUIRED", **detail)
                report["entry_wait"].append({"ticker": ticker,
                                             "reason": "WAITING_FOR_CONFIRMATION"})
                return
            if bar["close"] <= max(opening_high, signal["opening_range_high"]) or \
                    snap["five"]["bars"][-1]["close"] <= opening_high or \
                    dec(quote["price"]) <= opening_high or \
                    abs(dec(quote["price"]) / dec(bar["close"]) - 1) > Decimal("0.005"):
                self._record_decision(signal, now, stage, "CONFIRMATION_NOT_MET",
                                      "BREAKOUT_OR_QUOTE_NOT_RECONFIRMED",
                                      opening_high=opening_high,
                                      signal_opening_high=signal["opening_range_high"],
                                      **detail)
                report["entry_wait"].append({"ticker": ticker,
                                             "reason": "CONFIRMATION_NOT_MET"})
                return
            self._record_decision(signal, now, stage, "CONFIRMATION_PASSED",
                                  "BREAKOUT_RECONFIRMED",
                                  opening_high=opening_high,
                                  signal_opening_high=signal["opening_range_high"],
                                  **detail)
            stage = "RISK"
            if not self._session_bounds(now) or now.time() >= self._flat_by(now):
                raise LifecycleError("entry session closed")
            active_symbols = {p["ticker"] for p in state["positions"]} | \
                             {o["ticker"] for o in broker.pending(side="BUY")}
            if len(active_symbols) >= self.cfg["max_open_positions"]:
                raise LifecycleError("maximum open paper positions")
            pending_entries = [o for o in state["orders"] if o["side"] == "BUY"
                               and o["submitted_at"][:10] == now.date().isoformat()]
            if len(pending_entries) >= self.cfg["_risk"]["max_trades_per_day"] or \
                    sum(dec(o["risk_cap_inr"]) for o in pending_entries) + \
                    dec(self.cfg["_risk"]["max_loss_per_trade_inr"]) > \
                    dec(self.cfg["_risk"]["max_daily_loss_inr"]):
                raise LifecycleError("paper daily entry risk reserved")
            today_net = sum(dec(t["net_pnl_inr"]) for t in state["trades"]
                            if t["closed_at"][:10] == now.date().isoformat())
            if today_net <= -dec(self.cfg["max_daily_realized_loss_inr"]):
                raise LifecycleError("daily realized loss limit")
            gate = decision.get("time_machine")
            exit_plan = decision.get("exit_plan")
            if not isinstance(gate, dict) or gate.get("status") != "PASS" or \
                    not isinstance(exit_plan, dict) or exit_plan.get("ticker") != ticker or \
                    exit_plan.get("date") != now.date().isoformat() or \
                    exit_plan.get("orders_possible") is not False:
                raise LifecycleError("replay gate or exit plan unavailable")
            plan_key = json.dumps([exit_plan["ticker"], exit_plan["date"],
                                   exit_plan["entry_time_ist"],
                                   exit_plan["entry_reference"], exit_plan["stop"],
                                   exit_plan["target"], exit_plan["flat_by_ist"]])
            if gate.get("plan_key") != plan_key:
                raise LifecycleError("replay plan mismatch")
            reference = money(quote["price"])
            trigger = _stamp(signal["trigger_at"])
            recalculated = calculate_exit_plan(
                {"ticker": ticker, "entry": dec(exit_plan["entry_reference"]),
                 "setup": "orb", "interval": "5m", "date": now.date(),
                 "entry_time": trigger.time(), "trigger_at": trigger, "confirmed": True,
                 "or_high": dec(opening_high), "or_low": dec(opening_low),
                 "or_minutes": 15, "source": "autonomous verified broker handoff",
                 "data_origin": snap["five"]["provider"], "entry_bar": None,
                 "volume_quality": "OK"}, "or-mid", f'{self.cfg["reward_risk"]}R',
                self.cfg["tick_size_assumed_inr"],
                self._flat_by(now),
                dec(self.cfg["_risk"]["min_reward_risk"]))
            if (recalculated["stop"], recalculated["target"]) != \
                    (exit_plan["stop"], exit_plan["target"]):
                raise LifecycleError("exit plan disagrees with current opening range")
            stop, target = dec(exit_plan["stop"]), dec(exit_plan["target"])
            cap_raw, _ = worst_case_legs(
                reference, stop, self.cfg["slippage_bps_per_side"],
                self.cfg["max_entry_move_pct"])
            cap = money_up(cap_raw)
            available = broker.available_cash()
            equity = dec(state["cash_inr"]) + sum(
                dec(p["average_cost_inr"]) * p["quantity"] for p in state["positions"])
            exposure = sum(dec(p["average_cost_inr"]) * p["quantity"]
                           for p in state["positions"])
            max_exposure = equity * dec(self.cfg["max_portfolio_exposure_pct"]) / 100 - exposure
            max_notional = max_exposure
            fee_guard = dec(self.cfg["risk_fee_buffer_inr"])
            risk_cap = dec(self.cfg["_risk"]["max_loss_per_trade_inr"])
            stage = "SECTOR"
            sector = self._sector({"ticker": ticker}, now)
            sector_room = (self._sector_equity(state) *
                           dec(self.cfg["max_sector_exposure_pct"]) / 100 -
                           self._sector_exposure(state, sector, now))
            if whole((sector_room - fee_guard) / cap) < 1:
                self._record_decision(signal, now, stage, "SECTOR_BLOCKED",
                                      "SECTOR_EXPOSURE_LIMIT", sector=sector,
                                      available_cash_inr=float(available), **detail)
                self._block_signal(state, decision["signal_id"])
                report["entry_blocked"].append({"ticker": ticker, "sector": sector,
                                                "reasons": ["SECTOR_EXPOSURE_LIMIT"]})
                return
            self._record_decision(signal, now, stage, "SECTOR_PASSED",
                                  "SECTOR_CLASSIFIED", sector=sector, **detail)
            stage = "RISK"
            max_notional = min(max_notional, sector_room - fee_guard)
            sizing, proposal = size_trade(
                exit_plan, {**self.cfg["_risk"], "blocked": set()}, now, budget=equity,
                price_doc=_prices(quote), portfolio={"cash_inr": float(available)},
                max_loss=risk_cap, max_notional_inr=max_notional,
                extra_entry_pct=self.cfg["max_entry_move_pct"])
            if proposal is None:
                self._record_decision(signal, now, stage, "RISK_REJECTED",
                                      "PAPER_CAPITAL_OR_RISK_INSUFFICIENT",
                                      risk_reasons=[sizing["refusal"]] if sizing.get("refusal") else [],
                                      available_cash_inr=float(available), **detail)
                self._block_signal(state, decision["signal_id"])
                report["entry_blocked"].append({"ticker": ticker,
                                                 "reasons": ["PAPER_CAPITAL_OR_RISK_INSUFFICIENT"]})
                return
            qty = proposal["quantity"]
            proposal["trigger_at"] = bar_end.isoformat()
            proposal["fingerprint"] = _fingerprint(proposal)
            verdict = self._gate(proposal, quote, now, state)
            if verdict["status"] != "PASS":
                self._record_decision(signal, now, stage, "RISK_REJECTED",
                                      "RISK_MANAGER_BLOCKED",
                                      risk_reasons=verdict["reasons"],
                                      available_cash_inr=float(available), **detail)
                report["entry_blocked"].append({"ticker": ticker,
                                                "reasons": verdict["reasons"]})
                broker.reject(proposal, now, verdict["reasons"], decision["signal_id"])
                state["seen_signals"].append(decision["signal_id"])
                _save(self.state_path, state)
                return
            self._record_decision(signal, now, stage, "RISK_PASSED",
                                  "RISK_MANAGER_PASSED",
                                  available_cash_inr=float(available), **detail)
            reserve_per_share = money(cap + fee_guard / qty)
            if read_control(control_path(self.state_path))["halted"]:
                raise LifecycleError("new paper entries halted")
            stage = "ORDER"
            final_entry_at = clock_fn().astimezone(IST) if clock_fn is not None else snap["verified_at"]
            if final_entry_at >= _stamp(decision["valid_until"]) or \
                    final_entry_at.time() >= self._flat_by(now):
                raise LifecycleError("decision expired before order submission")
            order = broker.submit({"id": f"BUY|{decision['signal_id']}",
                                   "ticker": ticker, "instrument_id": decision["instrument_id"],
                                   "sector": sector,
                                   "signal_id": decision["signal_id"], "side": "BUY",
                                   "quantity": qty, "reserved_inr": float(money(reserve_per_share * qty)),
                                   "reserve_per_share_inr": float(reserve_per_share),
                                   "max_fill_price_inr": float(cap), "stop_inr": float(stop),
                                   "target_inr": float(target), "exit_plan": exit_plan,
                                   "risk_cap_inr": float(risk_cap),
                                   "risk_fingerprint": proposal["fingerprint"],
                                   "expires_at": decision["valid_until"]}, now)
            state["seen_signals"].append(decision["signal_id"])
            state["last_marks"][ticker] = {"price_inr": quote["price"],
                                           "at": quote["time"], "provider": quote["provider"]}
            _save(self.state_path, state)
            self._record_decision(signal, now, "ORDER", "PAPER_BUY_SUBMITTED",
                                  "LOCAL_PAPER_ORDER_CREATED", order_id=order["id"],
                                  **detail)
            stage = "FILL"
            if read_control(control_path(self.state_path))["halted"]:
                broker.cancel(order, now, "EMERGENCY_ENTRY_HALT")
                _save(self.state_path, state)
                return
            filled = broker.fill(
                order, clock_fn().astimezone(IST) if clock_fn is not None else snap["verified_at"],
                quote, bar["volume"], snap["bar_start"])
            if filled:
                report["fills"].append(filled)
                self._record_decision(signal, now, "FILL", "BUY_FILLED",
                                      "SIMULATED_FILL_RECORDED", order_id=order["id"],
                                      fill_quantity=filled.get("quantity"), **detail)
            else:
                self._record_decision(signal, now, "FILL", "ORDER_PENDING",
                                      "AWAITING_SIMULATED_FILL", order_id=order["id"],
                                      **detail)
            _save(self.state_path, state)
        except SectorError as exc:
            reason = str(exc) if str(exc) in (
                "SECTOR_NOT_MAPPED", "SECTOR_CLASSIFICATION_UNAVAILABLE") else \
                "SECTOR_CLASSIFICATION_UNAVAILABLE"
            self._record_decision(signal, now, "SECTOR", "SECTOR_BLOCKED", reason,
                                  **detail)
            if reason == "SECTOR_NOT_MAPPED":
                self._block_signal(state, decision["signal_id"])
            report["entry_blocked"].append({"ticker": ticker, "reasons": [reason]})
        except FeedUnavailable as exc:
            attempts = [{key: item[key] for key in ("source", "status", "reason",
                                                   "detail", "quote_at", "age_seconds",
                                                   "allowed_age_seconds")
                         if key in item} for item in exc.attempts
                        if isinstance(item, dict)]
            self._record_decision(signal, now, stage, "DATA_UNAVAILABLE",
                                  "BROKER_DATA_UNAVAILABLE", attempts=attempts, **detail)
            report["entry_wait"].append({"ticker": ticker,
                                         "reason": "BROKER_DATA_UNAVAILABLE"})
        except (LifecycleError, ExitError, RiskError, BudgetError, ValueError, TypeError,
                KeyError, IndexError, OSError) as exc:
            reason = str(exc) if isinstance(exc, LifecycleError) else type(exc).__name__
            status = ("DATA_UNAVAILABLE" if stage == "FRESH_DATA" else
                      "ORDER_REJECTED" if stage == "ORDER" and not isinstance(exc, OSError)
                      else "ENTRY_WAIT")
            evidence = {**detail, **(exc.details if isinstance(exc, SnapshotError) else {})}
            self._record_decision(signal, now, stage, status, reason[:120], **evidence)
            if status == "ORDER_REJECTED":
                self._block_signal(state, decision["signal_id"])
                report["entry_blocked"].append({"ticker": ticker, "reasons": [reason]})
            else:
                report["entry_wait"].append({"ticker": ticker, "reason": reason})

    def cycle(self, now=None, engine_path=DEFAULT_ENGINE, committee_path=DEFAULT_COMMITTEE):
        with _state_lock(self.state_path):
            return self._cycle_locked(now, engine_path, committee_path)

    def _cycle_locked(self, now=None, engine_path=DEFAULT_ENGINE,
                      committee_path=DEFAULT_COMMITTEE):
        clock_fn = self.now_fn if now is None else None
        now = (self.now_fn() if now is None else now).astimezone(IST)
        state = _state(self.state_path, self.cfg)
        from .strategy_contracts import CANDIDATES, LEGACY, active_contract_for_ledger
        from .strategy_controls import explicit, apply as apply_strategy_control
        preferences_error = False
        try:
            preferences = explicit(self.state_path.parents[2])
        except (ValueError,OSError):
            preferences = None
            preferences_error = True
        if preferences is not None:
            self.cfg["intraday_strategy_version"] = preferences["intraday"]["strategy_version"]
            self.cfg["ai_debate_enabled"] = (False if preferences["intraday"]["strategy_version"] == CANDIDATES["intraday"] else self._configured_ai_debate)
            if apply_strategy_control(state, "intraday", self.state_path.parents[2], now):
                _save(self.state_path, state)
        active = self.cfg["intraday_strategy_version"]
        if state.get("active_strategy_version", LEGACY["intraday"]) != active:
            # Explicit configuration is the only new-profile activation.
            # Historical fills/trades retain their own stamped contracts;
            # no capital reset, mark rewrite or old stop conversion.
            state["active_strategy_version"] = active
            state["active_policy_versions"] = active_contract_for_ledger(state, "intraday", active)
            _save(self.state_path, state)
        broker = self._broker(state)
        report = {"at": now.isoformat(), "mode": "PAPER_ONLY", "fills": [],
                  "entry_wait": [], "entry_blocked": [], "exit_data_unavailable": [],
                  "exit_risk_blocked": [], "exit_unfilled": [], "selected": 0, "direct_candidates": 0,
                  "ai_debate_enabled": self.cfg["ai_debate_enabled"],
                  "orders_possible": False}
        # Exit protection is independent of the committee and runs first.
        bounds = self._session_bounds(now)
        if bounds and bounds[0] <= now.time() < bounds[1]:
            for position in list(state["positions"]):
                self._exit_one(state, position, now, report, clock_fn=clock_fn)
        elif state["positions"]:
            # A missing session/market-data feed cannot erase the 15:05
            # time-exit obligation. Persist Gemini SELL intent if needed;
            # local broker must still verify market data before any fill.
            for position in list(state["positions"]):
                if (position.get("strategy_version") == CANDIDATES["intraday"]
                        and now.time() >= time(15, 5)):
                    self._exit_one(state, position, now, report, clock_fn=clock_fn)
            report["exit_data_unavailable"].extend(
                {"ticker": p["ticker"], "reason": "MARKET_CLOSED_POSITION_OPEN"}
                for p in state["positions"])
        # Exit protection above is independent of index membership. Every
        # NEW or pending paper BUY below requires current official NIFTY 500
        # membership; no broad NSE master, stale file or network fallback.
        try:
            approved = current_nifty500_master(
                self.state_path.parent.parent.parent, now=now)
        except (ValueError, TypeError, OSError):
            approved = {}
            report["entry_blocked"].append(
                {"reason": "NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE"})
        control = read_control(control_path(self.state_path))
        if preferences_error or preferences is not None and not preferences["intraday"]["enabled"]:
            control = {**control, "halted": True, "reason": "STRATEGY_CONTROLS_UNAVAILABLE" if preferences_error else "INTRADAY_DISABLED"}
        report["entry_control"] = control
        provider_gate = (self.manager.entry_provider_status(now)
                         if hasattr(self.manager, "entry_provider_status") else None)
        no_provider = provider_gate is not None and not provider_gate["can_probe"]
        if no_provider:
            report["entry_blocked"].append({"reason": "NO_VALID_DATA_PROVIDER"})
            for order in list(broker.pending(side="BUY")):
                broker.cancel(order, now, "NO_VALID_DATA_PROVIDER")
                self._record_order_decision(order, now, "ORDER_CANCELLED", "NO_VALID_DATA_PROVIDER")
            _save(self.state_path, state)
        if control["halted"]:
            for order in list(broker.pending(side="BUY")):
                broker.cancel(order, now, "EMERGENCY_ENTRY_HALT")
                self._record_order_decision(order, now, "ORDER_CANCELLED", "EMERGENCY_ENTRY_HALT")
            _save(self.state_path, state)
        for order in list(broker.pending(side="BUY")):
            if order["ticker"] not in approved:
                broker.cancel(order, now, "NIFTY500_MEMBERSHIP_REQUIRED")
                self._record_order_decision(
                    order, now, "ORDER_CANCELLED", "NIFTY500_MEMBERSHIP_REQUIRED")
                _save(self.state_path, state)
                continue
            if broker.pending(order["ticker"], "SELL"):
                broker.cancel(order, now, "PROTECTIVE_SELL_HAS_PRIORITY")
                _save(self.state_path, state)
                continue
            try:
                sector = self._sector(order, now)
                limit = self._sector_equity(state) * dec(self.cfg["max_sector_exposure_pct"]) / 100
                if self._sector_exposure(state, sector, now) > limit:
                    broker.cancel(order, now, "SECTOR_EXPOSURE_LIMIT")
                    self._record_order_decision(order, now, "ORDER_CANCELLED", "SECTOR_EXPOSURE_LIMIT")
                    _save(self.state_path, state)
                    continue
            except SectorError:
                broker.cancel(order, now, "SECTOR_CLASSIFICATION_UNAVAILABLE")
                self._record_order_decision(order, now, "ORDER_CANCELLED", "SECTOR_CLASSIFICATION_UNAVAILABLE")
                _save(self.state_path, state)
                continue
            if now >= _stamp(order["expires_at"]) or \
                    now.time() >= self._flat_by(now):
                broker.cancel(order, now, "DECISION_EXPIRED_OR_ENTRY_CUTOFF")
                self._record_order_decision(order, now, "ORDER_CANCELLED", "DECISION_EXPIRED_OR_ENTRY_CUTOFF")
                _save(self.state_path, state)
                continue
            try:
                snap = _verified_snapshot(self.manager, order["ticker"], now,
                                          (min(10, self.cfg["max_quote_age_seconds"])
                                           if order.get("strategy_version") ==
                                           CANDIDATES["intraday"]
                                           else self.cfg["max_quote_age_seconds"]),
                                          clock_fn=clock_fn)
                if order.get("strategy_version") == CANDIDATES["intraday"]:
                    from .intraday_orb_execution import _market_index
                    state["orb_gemini_live_index_proof"] = _market_index(
                        self, snap["verified_at"],
                        order["verified_index_previous_close_inr"])
                if snap["verified_at"] >= _stamp(order["expires_at"]) or \
                        snap["verified_at"].time() >= self._flat_by(now):
                    broker.cancel(order, snap["verified_at"], "EXPIRED_DURING_FETCH")
                    _save(self.state_path, state)
                    continue
                if snap["spread_pct"] > (
                        dec(".12") if order.get("strategy_version") ==
                        CANDIDATES["intraday"] else
                        dec(self.cfg["max_spread_pct"])):
                    raise LifecycleError("pending entry spread too wide")
                if read_control(control_path(self.state_path))["halted"]:
                    broker.cancel(order, now, "EMERGENCY_ENTRY_HALT")
                    self._record_order_decision(order, now, "ORDER_CANCELLED", "EMERGENCY_ENTRY_HALT")
                    _save(self.state_path, state)
                    continue
                filled = broker.fill(
                    order, clock_fn().astimezone(IST) if clock_fn is not None else snap["verified_at"],
                    snap["quote"], snap["bar"]["volume"], snap["bar_start"])
                if filled:
                    report["fills"].append(filled)
                    self._record_order_decision(order, now, "BUY_FILLED", "SIMULATED_FILL_RECORDED",
                                                fill_quantity=filled.get("quantity"))
                _save(self.state_path, state)
            except (FeedUnavailable, LifecycleError, ValueError, TypeError,
                    KeyError, IndexError, OSError) as exc:
                report["entry_wait"].append({"ticker": order["ticker"],
                                             "reason": type(exc).__name__})
        if (not no_provider and not control["halted"] and
                not read_control(control_path(self.state_path))["halted"] and
                bounds is not None and
                max(bounds[0], time(9, 30)) <= now.time() < self._flat_by(now)):
            try:
                engine = _read(engine_path, "market engine state")
                if engine.get("day") != now.date().isoformat() or \
                        engine.get("orders_possible") is not False or \
                        not isinstance(engine.get("signals"), list):
                    raise LifecycleError("current verified scanner state unavailable")
                if self.cfg["ai_debate_enabled"]:
                    committee = _read(committee_path, "AI committee state")
                    if committee.get("day") != now.date().isoformat() or \
                            committee.get("orders_possible") is not False or \
                            not isinstance(committee.get("last_run"), dict) or \
                            committee["last_run"].get("status") not in (
                                "DECISIONS_RECORDED", "NO_ELIGIBLE_CANDIDATES"):
                        raise LifecycleError("current AI committee state unavailable")
                    signals = {row.get("id"): row for row in engine["signals"]
                               if isinstance(row, dict)}
                    decisions = sorted((d for d in committee.get("decisions", [])
                                        if isinstance(d, dict) and d.get("outcome") == "SELECT"),
                                       key=lambda d: d.get("rank", 999))
                    for decision in decisions:
                        sid = decision.get("signal_id")
                        if decision.get("ticker") not in approved:
                            report["entry_blocked"].append(
                                {"ticker": decision.get("ticker"),
                                 "reason": "NIFTY500_MEMBERSHIP_REQUIRED"})
                            continue
                        if not isinstance(sid, str) or sid in state["seen_signals"] or \
                                sid in state.get("blocked_signal_ids", []) or \
                                broker.pending(decision.get("ticker"), "BUY") or \
                                broker.position(decision.get("ticker")):
                            continue
                        try:
                            if decision.get("orders_possible") is not False or \
                                    decision.get("final_judge") != "AI4" or \
                                    decision.get("rank", 0) < 1 or \
                                    (state.get("created_at") and
                                     _stamp(decision["decided_at"]) < _stamp(state["created_at"])) or \
                                    not _stamp(decision["decided_at"]) <= now < _stamp(decision["valid_until"]):
                                continue
                            clean = _signal(signals.get(sid), now, 300)
                            if decision.get("ticker") != clean["ticker"] or \
                                    decision.get("instrument_id") != clean["instrument_id"] or \
                                    decision.get("evidence_at") != clean["trigger_at"] or \
                                    _stamp(decision["decided_at"]) < _stamp(clean["trigger_at"]) or \
                                    _stamp(decision["valid_until"]) > \
                                    _stamp(clean["trigger_at"]) + timedelta(seconds=300):
                                continue
                            report["selected"] += 1
                            self._entry_one(state, decision, signals[sid], now, report, clock_fn=clock_fn)
                        except (CommitteeError, LifecycleError, TypeError, KeyError):
                            continue
                else:
                    for raw in engine["signals"][-50:]:
                        if not isinstance(raw, dict):
                            continue
                        sid = raw.get("id")
                        if raw.get("ticker") not in approved:
                            report["entry_blocked"].append(
                                {"ticker": raw.get("ticker"),
                                 "reason": "NIFTY500_MEMBERSHIP_REQUIRED"})
                            continue
                        if not isinstance(sid, str) or sid in state["seen_signals"] or \
                                sid in state.get("blocked_signal_ids", []):
                            continue
                        try:
                            trigger = _stamp(raw["trigger_at"])
                            if now >= trigger + timedelta(seconds=300):
                                self._record_decision(raw, now, "EXPIRY", "EXPIRED",
                                                      "SIGNAL_EXPIRED")
                                self._block_signal(state, sid)
                                report["entry_wait"].append({"ticker": raw.get("ticker", "*"),
                                                             "reason": "SIGNAL_EXPIRED"})
                                continue
                            clean = _signal(raw, now, 300)
                            if clean.get("strategy_version") != active:
                                continue
                            if broker.pending(clean["ticker"], "BUY") or \
                                    broker.position(clean["ticker"]):
                                continue
                            if state.get("created_at") and \
                                    _stamp(clean["recorded_at"]) < _stamp(state["created_at"]):
                                continue
                            if not _stamp(clean["recorded_at"]) <= now < \
                                    _stamp(clean["trigger_at"]) + timedelta(seconds=300):
                                continue
                            report["direct_candidates"] += 1
                            if active == CANDIDATES["intraday"]:
                                from .intraday_orb_execution import entry_one
                                entry_one(self, state, clean, raw, now, report,
                                          clock_fn=clock_fn)
                            else:
                                decision = self._direct_decision(clean, state, now)
                                self._entry_one(state, decision, raw, now, report,
                                                clock_fn=clock_fn)
                        except (CommitteeError, LifecycleError, MachineError, ExitError,
                                OSError, ValueError, TypeError, KeyError, IndexError) as exc:
                            if all(isinstance(raw.get(k), str) and raw[k]
                                   for k in ("id", "ticker", "trigger_at")):
                                try:
                                    self._record_decision(raw, now, "REPLAY", "REPLAY_UNAVAILABLE",
                                                          type(exc).__name__)
                                except (ValueError, TypeError):
                                    pass
                            report["entry_wait"].append({"ticker": raw.get("ticker", "*"),
                                                         "reason": "SIGNAL_EXPIRED" if
                                                         isinstance(exc, CommitteeError) and
                                                         str(exc) == "SIGNAL_STALE_OR_FUTURE" else
                                                         "direct replay or signal unavailable: " +
                                                         type(exc).__name__})
            except LifecycleError as exc:
                report["entry_wait"].append({"ticker": "*", "reason": str(exc)})
        report["open_positions"] = len(state["positions"])
        report["pending_orders"] = len(broker.pending())
        report["cash_inr"] = state["cash_inr"]
        report["available_cash_inr"] = float(broker.available_cash())
        report["realized_pnl_inr"] = state["realized_pnl_inr"]
        marks = state["last_marks"]
        valuation_at = clock_fn().astimezone(IST) if clock_fn is not None else now
        report["completed_at"] = valuation_at.isoformat()
        fresh_marks = all(p["ticker"] in marks and
                          0 <= (valuation_at - _stamp(marks[p["ticker"]]["at"])).total_seconds() <=
                          self.cfg["max_quote_age_seconds"]
                          for p in state["positions"])
        if fresh_marks:
            from .stage5_paper_fee_bridge import anticipated_fees
            # Existing positions keep their own booked entry charges; an
            # estimated future candidate SELL uses the same 2026 tariff as
            # the simulated broker. Legacy exit estimates stay unchanged.
            unrealized = Decimal(0)
            for position in state["positions"]:
                last_mark = dec(marks[position["ticker"]]["price_inr"])
                pending_fee_order = broker.pending(position["ticker"], "SELL")
                exit_charge = dec(anticipated_fees(
                    state, "intraday", position["strategy_version"], "SELL",
                    position["ticker"], position["quantity"], last_mark,
                    valuation_at, self.cfg["cost_schedule"],
                    existing_order=(pending_fee_order[0]
                                    if pending_fee_order else None))["total_inr"])
                unrealized += (
                    money(last_mark * position["quantity"] -
                          dec(position.get(
                              "cost_basis_inr",
                              dec(position["average_cost_inr"]) *
                              position["quantity"])) -
                          dec(position["entry_fees_inr"]) - exit_charge))
            equity = dec(state["cash_inr"]) + sum(
                dec(marks[p["ticker"]]["price_inr"]) * p["quantity"]
                for p in state["positions"])
            report["unrealized_pnl_inr"] = float(money(unrealized))
            report["marked_equity_inr"] = float(money(equity))
            report["valuation_status"] = ("NO_OPEN_POSITIONS" if not state["positions"]
                                          else "FRESH_BROKER_MARK")
        else:
            report["unrealized_pnl_inr"] = None
            report["marked_equity_inr"] = None
            report["valuation_status"] = "FRESH_BROKER_MARK_UNAVAILABLE"
        # This is a NEW cycle under the configured account profile. Stamp it
        # before legacy migration backfills otherwise-unversioned history.
        report.update(active_contract_for_ledger(state, "intraday", active))
        report["contract_schema_version"] = (
            2 if state.get("paper_policy_schema_version", 1) == 2 and
            active == CANDIDATES["intraday"] else 1)
        state["last_cycle"] = report
        _save(self.state_path, state)
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader paper-lifecycle",
                                     description="Autonomous local paper simulation; no real broker orders")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("once", "run", "status", "report", "halt", "resume"):
        p = sub.add_parser(name)
        p.add_argument("--state", default=str(DEFAULT_STATE))
        if name in ("halt", "resume"):
            p.add_argument("--reason", default="CLI emergency control")
        else:
            p.add_argument("--config", default=None)
        if name in ("once", "run"):
            p.add_argument("--engine-state", default=str(DEFAULT_ENGINE))
            p.add_argument("--committee-state", default=str(DEFAULT_COMMITTEE))
        if name == "run":
            p.add_argument("--max-cycles", type=int)
        if name == "report":
            p.add_argument("--date", help="IST YYYY-MM-DD daily activity filter")
    args = parser.parse_args(argv)
    try:
        if Path(args.state).resolve() == DEFAULT_STATE.resolve():
            from .paper_portfolios import recover_transition
            recover_transition(Path.cwd())
        if args.command in ("halt", "resume"):
            target = control_path(args.state)
            set_control(target, args.command == "halt", args.reason)
            with _state_lock(args.state):
                print(json.dumps({"entry_control": read_control(target),
                                  "paper_only": True}, allow_nan=False))
            return 0
        cfg = load_config(args.config)
        if args.command == "status":
            print(json.dumps(_state(args.state, cfg), indent=2, allow_nan=False))
            return 0
        if args.command == "report":
            if args.date:
                try:
                    datetime.strptime(args.date, "%Y-%m-%d")
                except ValueError as exc:
                    raise LifecycleError("--date must be YYYY-MM-DD") from exc
            print(json.dumps(ledger_report(_state(args.state, cfg), args.date,
                                           max_mark_age_seconds=cfg["max_quote_age_seconds"]),
                             indent=2, allow_nan=False))
            return 0
        if args.command == "run" and args.max_cycles is not None and args.max_cycles < 1:
            raise LifecycleError("max-cycles must be positive")
        controller = PaperLifecycle(cfg, args.state)
        cycles = 0
        while True:
            if args.command == "run":
                # The dashboard can switch the AI purchase requirement while
                # this worker is running; other risk settings keep their
                # existing restart boundary.
                controller.cfg["ai_debate_enabled"] = load_config(args.config)["ai_debate_enabled"]
                controller._configured_ai_debate = controller.cfg["ai_debate_enabled"]
            result = controller.cycle(engine_path=args.engine_state,
                                      committee_path=args.committee_state)
            print(json.dumps(result, allow_nan=False), flush=True)
            cycles += 1
            if args.command == "once" or args.max_cycles is not None and cycles >= args.max_cycles:
                return 0
            clock_time.sleep(cfg["poll_seconds"])
    except KeyboardInterrupt:
        return 0
    except (LifecycleError, RiskError, AccountingError, OSError, ValueError,
            TypeError, KeyError) as exc:
        print(json.dumps({"status": "PROCESS_FAILED", "mode": "PAPER_ONLY",
                          "paper_only": True, "orders_possible": False,
                          "failure": exception_details(exc, "PROTECTIVE_EXIT")}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
