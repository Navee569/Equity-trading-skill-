"""Isolated overnight cash-equity PAPER accounts using the existing ledger.

Stages read-only swing/Clenow research, then models fills ONLY after the next
session's completed broker/NSE daily bar exists. This is a retrospective
NEXT_SESSION_CLOSE paper model, not a live close auction or broker order.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json
import math
from pathlib import Path

from . import swing_scan
from .auto_paper_broker import LocalPaperBroker, dec, money
from .core import IST, symbol
from .market_data_manager import MarketDataManager
from .paper_accounting import reconcile, report as accounting_report
from .paper_costs import fill_charges, validate_schedule
from .paper_lifecycle import _blank, _read, _save, _state, _state_lock
from .strategy_contracts import CANDIDATES


STRATEGIES = {"swing": "MOMENTUM_SWING_INDIA",
              "positional": "CLENOW_POSITIONAL_NSE"}
PINS = {"swing": "7e3443bc00fb8f0639406dcfcf4e4e39a08968bb",
        "positional": "c3f9e226abe8ef868f12cb70e1ab737df58d7aac"}
DELIVERY_SCHEDULE = {
    "market": "NSE_CASH_DELIVERY_ILLUSTRATIVE",
    "brokerage_bps": 0, "brokerage_cap_inr": 0,
    "stt_buy_bps": 10, "stt_sell_bps": 10,
    "exchange_txn_bps": 0.30, "sebi_turnover_bps": 0.01,
    "gst_pct": 18, "stamp_buy_bps": 1.5,
    "dp_sell_inr": 15.93, "other_buy_inr": 0, "other_sell_inr": 0,
}
RISK_POLICY = {
    "max_positions": 10, "max_position_pct": 20,
    "max_portfolio_exposure_pct": 60, "cash_buffer_pct": 10,
    "max_loss_per_buy_pct": 1, "max_gap_pct": 5,
    "max_volume_participation_pct": 5, "slippage_bps_per_side": 10,
}
MAX_BATCHES = 365
MAX_ACTIONS = 30
MIN_SWING_COVERAGE_PCT = 95


class OvernightError(ValueError):
    """Unverifiable research or unsafe cash-equity paper operation."""


def _path(root, strategy):
    if strategy not in STRATEGIES:
        raise OvernightError("UNSUPPORTED_OVERNIGHT_STRATEGY")
    return Path(root).resolve() / "trader" / "state" / "overnight" / strategy / "ledger.json"


def _clock(now=None):
    try:
        return swing_scan._clock(now)
    except (ValueError, TypeError) as exc:
        raise OvernightError("TIMEZONE_AWARE_CLOCK_REQUIRED") from exc


def _date(text):
    if not isinstance(text, str):
        raise OvernightError("INVALID_RESEARCH_SESSION")
    try:
        day = date.fromisoformat(text)
    except ValueError as exc:
        raise OvernightError("INVALID_RESEARCH_SESSION") from exc
    if day.isoformat() != text:
        raise OvernightError("INVALID_RESEARCH_SESSION")
    return day


def _stamp(raw):
    if not isinstance(raw, str):
        raise OvernightError("INVALID_RESEARCH_CAPTURE_TIME")
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise OvernightError("INVALID_RESEARCH_CAPTURE_TIME") from exc
    if value.tzinfo is None or value.utcoffset() is None:
        raise OvernightError("INVALID_RESEARCH_CAPTURE_TIME")
    return value.astimezone(IST)


def _num(value, name, *, zero=False):
    if isinstance(value, bool):
        raise OvernightError("INVALID_" + name.upper())
    try:
        n = dec(value)
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise OvernightError("INVALID_" + name.upper()) from exc
    if n < 0 or (not zero and n == 0):
        raise OvernightError("INVALID_" + name.upper())
    return n


def _qty(value):
    if type(value) is not int or value < 0:
        raise OvernightError("INVALID_WHOLE_SHARE_QUANTITY")
    return value


def _pct_floor(numerator, denominator):
    if denominator <= 0 or numerator <= 0:
        return 0
    return max(0, int((numerator / denominator).to_integral_value(rounding=ROUND_FLOOR)))


def _policy(state):
    # Do NOT replace legacy constants with the new Upstox tariff: saved
    # ledgers would become unreadable and historical fills falsely repriced.
    # F02 instead pins a separate schema-2 execution-cost registry, while
    # these original risk/cost assumptions remain immutable.
    if state.get("overnight_cost_schedule") != DELIVERY_SCHEDULE or (
            state.get("overnight_risk_policy") != RISK_POLICY):
        raise OvernightError("OVERNIGHT_ASSUMPTIONS_CHANGED")
    validate_schedule(state["overnight_cost_schedule"])
    from .policy_migration_f02 import validate_registry
    validate_registry(state, state.get("overnight_strategy"))
    return state["overnight_risk_policy"]


def _load(path, strategy):
    if not path.is_file() or path.is_symlink():
        raise OvernightError("OVERNIGHT_PORTFOLIO_NOT_INITIALIZED")
    try:
        raw_state = _read(path, "overnight paper portfolio")
        # Check the immutable overnight assumptions before generic contract
        # migration. Otherwise a changed risk/cost schedule is reported as a
        # malformed ledger, hiding the actionable policy-pin violation.
        _policy(raw_state)
        initial = raw_state["initial_capital_inr"]
        state = _state(path, {"initial_capital_inr": initial})
    except OvernightError:
        raise
    except (KeyError, ValueError, TypeError, OSError) as exc:
        # Contract migration detects a changed legacy policy snapshot before
        # _policy() runs. Preserve the established operator-facing reason
        # rather than obscuring an immutable-assumption violation as corrupt
        # ledger data.
        if str(exc) == "OVERNIGHT_POLICY_SNAPSHOT_MISMATCH":
            raise OvernightError("OVERNIGHT_ASSUMPTIONS_CHANGED") from exc
        raise OvernightError("INVALID_OVERNIGHT_LEDGER") from exc
    if state.get("overnight_strategy") != strategy or (
            state.get("account_kind") != "OVERNIGHT_PAPER") or (
            state.get("portfolio_id") != f"overnight-{strategy}") or (
            state.get("mode") != "PAPER_ONLY") or state.get("orders_possible") is not False:
        raise OvernightError("OVERNIGHT_ACCOUNT_ISOLATION_VIOLATION")
    if not isinstance(state.get("overnight_batches"), list) or (
            len(state["overnight_batches"]) > MAX_BATCHES) or (
            type(state.get("weekly_reviews")) is not int or
            state["weekly_reviews"] < 0):
        raise OvernightError("INVALID_OVERNIGHT_BATCH_HISTORY")
    if not 1000 <= dec(state["initial_capital_inr"]) <= 100_000_000:
        raise OvernightError("INVALID_OVERNIGHT_CAPITAL")
    _policy(state)
    # Additive, backward-compatible schema for intentional paper-BUY
    # cancellation. Never place a free-standing audit event in the fill
    # event stream, which requires a matching submitted order ID.
    history = state.setdefault("entry_cancel_audit", [])
    if (not isinstance(history, list) or len(history) > 100 or
            any(not isinstance(row, dict) or
                row.get("strategy") != strategy or
                row.get("paper_only") is not True or
                row.get("reason") not in (
                    "USER_WITHDREW_PENDING_BUYS", "GLOBAL_ENTRY_HALT_REVOKES_BUYS",
                    "USER_CANCELLED_STAGED_BATCH") or
                not isinstance(row.get("at"), str) or
                not isinstance(row.get("blocked_order_ids"), list) or
                not isinstance(row.get("cancelled_pending_order_ids"), list)
                for row in history)):
        raise OvernightError("INVALID_ENTRY_CANCEL_AUDIT")
    reconcile(state)
    return state


def initialize(root, strategy, capital, *, now=None):
    """Explicitly create, never reset or replace, one strategy-specific ledger."""
    path = _path(root, strategy)
    amount = _num(capital, "initial_capital")
    if not 1000 <= amount <= 100_000_000 or amount != money(amount):
        raise OvernightError("CAPITAL_OUT_OF_RANGE_OR_MORE_THAN_PAISE")
    clock = _clock(now)
    with _state_lock(path):
        if path.exists() or path.is_symlink():
            state = _load(path, strategy)
            if money(state["initial_capital_inr"]) != amount:
                raise OvernightError("INITIAL_CAPITAL_IS_IMMUTABLE")
            return {"status": "ALREADY_INITIALIZED", "strategy": strategy,
                    "portfolio_id": state["portfolio_id"], "orders_possible": False}
        state = _blank({"initial_capital_inr": float(amount)})
        state.update({
            "account_kind": "OVERNIGHT_PAPER", "overnight_strategy": strategy,
            "portfolio_id": f"overnight-{strategy}", "created_at": clock.isoformat(),
            "overnight_cost_schedule": copy.deepcopy(DELIVERY_SCHEDULE),
            "overnight_risk_policy": copy.deepcopy(RISK_POLICY),
            "overnight_batches": [], "weekly_reviews": 0,
            "last_settlement_session": None,
        })
        _save(path, state)
        return {"status": "INITIALIZED", "strategy": strategy,
                "portfolio_id": state["portfolio_id"], "orders_possible": False}


def _report_actions(report, strategy, state, clock, *, root="."):
    from .strategy_contracts import CANDIDATES, PARTICIPATION
    if strategy == "swing" and isinstance(report,dict) and report.get("strategy_version") == PARTICIPATION:
        from .participation_swing_runtime import admit
        return admit(report,state,clock,root=root)
    if (strategy == "swing" and isinstance(report, dict) and
            report.get("strategy_version") == CANDIDATES["swing"]):
        from .swing_donchian_stage import admit
        return admit(report, state, clock, root=root)
    if (strategy == "positional" and isinstance(report, dict) and
            report.get("strategy_version") == CANDIDATES["positional"]):
        from .positional_momentum_stage import admit
        return admit(report, state, clock, root=root)
    if not isinstance(report, dict) or report.get("strategy") != STRATEGIES[strategy] or (
            report.get("upstream_revision") != PINS[strategy]) or (
            report.get("mode") != "PAPER_RESEARCH_ONLY") or (
            report.get("orders_possible") is not False) or (
            report.get("entry_ready") is not False) or (
            report.get("backtest_ready") is True):
        raise OvernightError("UNTRUSTED_RESEARCH_REPORT")
    status = report.get("status")
    if status not in (("SCANNED",) if strategy == "swing" else ("SCANNED", "RISK_OFF")):
        raise OvernightError("UNUSABLE_RESEARCH_VERDICT")
    coverage = report.get("universe_coverage")
    if strategy == "swing" and coverage is not None:
        if not isinstance(coverage, dict):
            raise OvernightError("INVALID_UNIVERSE_COVERAGE")
        total, valid, excluded = (coverage.get(key) for key in
                                  ("total", "valid", "excluded"))
        if (any(type(value) is not int for value in (total, valid, excluded)) or
                total < 1 or valid < 0 or excluded < 0 or valid + excluded != total or
                coverage.get("complete") is not (excluded == 0)):
            raise OvernightError("INVALID_UNIVERSE_COVERAGE")
        eligible = valid * 100 >= total * MIN_SWING_COVERAGE_PCT
        if coverage.get("paper_staging_eligible", eligible) is not eligible:
            raise OvernightError("INVALID_UNIVERSE_COVERAGE")
        if not eligible:
            raise OvernightError("INSUFFICIENT_SWING_UNIVERSE_COVERAGE")
    session = _date(report.get("as_of"))
    created = _stamp(report.get("generated_at"))
    if created > clock or created < datetime.combine(session, time(18), IST) or (
            clock.date() - session).days > 7 or session > clock.date():
        raise OvernightError("RESEARCH_NOT_FINAL_OR_TOO_OLD")
    regime = report.get("regime")
    if not isinstance(regime, dict) or regime.get("state") not in (
            ("RISK-ON", "CAUTION") if strategy == "swing" else ("RISK-ON", "RISK-OFF")):
        raise OvernightError("INVALID_RESEARCH_REGIME")
    if strategy == "positional" and (status == "RISK_OFF") != (
            regime["state"] == "RISK-OFF"):
        raise OvernightError("INCONSISTENT_RESEARCH_REGIME")
    quality = report.get("source_quality")
    if not isinstance(quality, dict):
        raise OvernightError("MISSING_RESEARCH_PROVENANCE")
    raw_rows = report.get("signals") if strategy == "swing" else report.get("proposals")
    if not isinstance(raw_rows, list) or len(raw_rows) > MAX_ACTIONS:
        raise OvernightError("INVALID_RESEARCH_ACTION_COUNT")
    held = {p["ticker"]: p["quantity"] for p in state["positions"]}
    rank_rows = report.get("ranked", []) if strategy == "positional" else []
    if not isinstance(rank_rows, list):
        raise OvernightError("INVALID_POSITIONAL_RANKINGS")
    ranks = {row.get("ticker"): row for row in rank_rows if isinstance(row, dict)}
    actions, seen = [], set()
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise OvernightError("INVALID_RESEARCH_ACTION")
        if strategy == "positional" and raw.get("action") == "NOTE":
            continue
        try:
            ticker = symbol(raw.get("ticker"), "NSE")
        except (ValueError, TypeError, AttributeError) as exc:
            raise OvernightError("INVALID_NSE_RESEARCH_TICKER") from exc
        if raw.get("ticker") != ticker or ticker in seen:
            raise OvernightError("DUPLICATE_OR_NONNSE_ACTION")
        seen.add(ticker)
        meta = quality.get(ticker)
        if not isinstance(meta, dict) or meta.get("latest_date") != session.isoformat() or (
                meta.get("corporate_actions_verified") is not False):
            raise OvernightError("UNVERIFIED_RESEARCH_SOURCE_QUALITY")
        if raw.get("orders_possible") is not False or raw.get("entry_ready") is not False:
            raise OvernightError("RESEARCH_ACTION_MUST_BE_NONEXECUTABLE")
        if strategy == "swing":
            if ticker in held or raw.get("setup") not in ("BREAKOUT", "PULLBACK") or (
                    raw.get("as_of") != session.isoformat()) or (
                    raw.get("requires_next_session_validation") is not True):
                raise OvernightError("INVALID_SWING_SOURCE_PROPOSAL")
            size = raw.get("sizing")
            if not isinstance(size, dict):
                raise OvernightError("MISSING_SWING_SOURCE_SIZING")
            qty = _qty(size.get("qty"))
            entry = _num(raw.get("entry"), "entry")
            stop = _num(raw.get("stop"), "stop")
            target = _num(raw.get("t2"), "target")
            t1 = _num(raw.get("t1"), "t1") if raw.get("t1") is not None else None
            if not stop < entry < target or (t1 is not None and
                    not entry < t1 < target) or qty < 1:
                raise OvernightError("INVALID_SWING_BRACKET_OR_SIZE")
            action, original = "BUY", "SWING"
        else:
            if raw.get("action") not in ("BUY", "SELL", "RESIZE") or (
                    raw.get("next_session_validation_required") is not True):
                raise OvernightError("INVALID_POSITIONAL_ACTION")
            action = raw["action"]
            previous = _qty(raw.get("held_shares"))
            if previous != held.get(ticker, 0):
                raise OvernightError("STALE_POSITIONAL_HOLDING_QUANTITY")
            target_qty = _qty(raw.get("target_shares"))
            delta = raw.get("change_shares")
            if type(delta) is not int or delta != target_qty - previous or (
                    action == "BUY" and (previous != 0 or delta <= 0)) or (
                    action == "SELL" and (target_qty != 0 or delta >= 0)) or (
                    action == "RESIZE" and (previous == 0 or delta == 0)):
                raise OvernightError("INVALID_POSITIONAL_TARGET_DELTA")
            qty = abs(delta)
            entry = _num(raw.get("reference_close"), "reference_close")
            if action == "BUY" or (action == "RESIZE" and delta > 0):
                rank = ranks.get(ticker)
                if not isinstance(rank, dict) or (
                        _num(rank.get("close"), "rank_close") != entry):
                    raise OvernightError("MISSING_OR_MISMATCHED_TREND")
                sma = _num(rank.get("trend_sma"), "trend_sma")
                if not sma < entry or regime["state"] != "RISK-ON":
                    raise OvernightError("POSITIONAL_BUY_CONTRA_REGIME_OR_TREND")
                stop = money(sma * Decimal("0.99"))
                target = money(entry + 3 * (entry - stop))
            else:
                stop, target = None, None
            original = action
            action = "BUY" if delta > 0 else "SELL"
        if action == "BUY" and regime["state"] == "RISK-OFF":
            raise OvernightError("NO_NEW_BUYS_IN_RISK_OFF")
        planned = {
            "ticker": ticker, "side": action, "quantity": qty,
            "reference_close": float(entry),
            "stop": float(stop) if stop is not None else None,
            "target": float(target) if target is not None else None,
            "source_action": original,
            "expected_held_shares": held.get(ticker, 0),
            "source_date": session.isoformat(),
        }
        if strategy == "swing" and t1 is not None:
            planned["t1"] = float(t1)
        if strategy == "positional":
            # Absolute Clenow target quantity, not a new trading signal.
            # Used to reconcile a protective sale before weekly resizing.
            planned["target_held_shares"] = target_qty
        actions.append(planned)
    # Stable source order, sells before buys at settlement; no action implies
    # no batch and absolutely no portfolio mutation.
    actions.sort(key=lambda x: (x["side"] != "SELL", x["ticker"]))
    return session, created, actions


def _legacy_positional_stage_plan(report, state, clock, *, root="."):
    """Bound a large research universe by existing portfolio/batch limits.

    Every candidate is admitted through the unchanged source validator before
    ranking. All sells/resizes are retained. Deferred BUY candidates stay in
    the original research report; no source signal, quantity or risk cap changes.
    """
    from .strategy_contracts import CANDIDATES
    if (not isinstance(report, dict) or
            report.get("strategy_version") == CANDIDATES["positional"]):
        return report, None
    rows = report.get("proposals")
    if not isinstance(rows, list) or len(rows) <= MAX_ACTIONS:
        return report, None
    if len(rows) > 1000:
        raise OvernightError("INVALID_RESEARCH_ACTION_COUNT")
    seen, validated = set(), {}
    for row in rows:
        if not isinstance(row, dict):
            raise OvernightError("INVALID_RESEARCH_ACTION")
        if row.get("action") != "NOTE":
            ticker = row.get("ticker")
            if not isinstance(ticker, str) or ticker in seen:
                raise OvernightError("DUPLICATE_OR_NONNSE_ACTION")
            seen.add(ticker)
    # The original admission guard still validates <=30 actions at a time.
    # This is source validation only; it creates no batch or order.
    for offset in range(0, len(rows), MAX_ACTIONS):
        fragment = dict(report, proposals=rows[offset:offset+MAX_ACTIONS])
        _, _, actions = _report_actions(fragment, "positional", state, clock, root=root)
        validated.update((action["ticker"], action) for action in actions)
    policy = _policy(state)
    protected = [row for row in rows if row.get("action") in ("SELL", "RESIZE")]
    if len(protected) > MAX_ACTIONS:
        raise OvernightError("INVALID_RESEARCH_ACTION_COUNT")
    ranks, rank_numbers = {}, set()
    for row in report["ranked"]:
        if not isinstance(row, dict):
            raise OvernightError("POSITIONAL_STAGE_RANKING_UNVERIFIED")
        ticker, rank = row.get("ticker"), row.get("rank")
        if (not isinstance(ticker, str) or type(rank) is not int or rank < 1 or
                ticker in ranks or rank in rank_numbers):
            raise OvernightError("POSITIONAL_STAGE_RANKING_UNVERIFIED")
        ranks[ticker] = rank
        rank_numbers.add(rank)
    projected = {position["ticker"] for position in state["positions"]}
    for row in protected:
        if validated[row["ticker"]].get("target_held_shares") == 0:
            projected.discard(row["ticker"])
    pending = {order["ticker"] for order in state.get("orders", ())
               if order.get("side") == "BUY" and order.get("status") in ("PENDING", "PARTIAL")}
    slots = max(0, min(policy["max_positions"]-len(projected | pending),
                       MAX_ACTIONS-len(protected)))
    buys = [row for row in rows if row.get("action") == "BUY"]
    if any(row["ticker"] not in ranks for row in buys):
        raise OvernightError("POSITIONAL_STAGE_RANKING_UNVERIFIED")
    buys.sort(key=lambda row: (ranks[row["ticker"]], row["ticker"]))
    eligible = [row for row in buys if row["ticker"] not in pending]
    selected = protected + eligible[:slots]
    selected_names = {row["ticker"] for row in selected}
    plan = {"kind": "LEGACY_POSITIONAL_RISK_BOUNDED_HANDOFF",
            "source_proposals": len(rows), "selected_actions": len(selected),
            "position_limit": policy["max_positions"], "available_new_slots": slots,
            "source_proposals_sha256": hashlib.sha256(json.dumps(
                rows, sort_keys=True, allow_nan=False).encode()).hexdigest(),
            "deferred_buy_tickers": [row["ticker"] for row in buys
                                      if row["ticker"] not in selected_names]}
    return dict(report, proposals=selected), plan


def stage(root, strategy, report, *, now=None):
    """Admit non-executable research into an isolated paper-only pending batch."""
    path = _path(root, strategy)
    clock = _clock(now)
    with _state_lock(path):
        state = _load(path, strategy)
        from .strategy_controls import apply as apply_controls
        if apply_controls(state,strategy,root,clock):
            _save(path,state)
        admitted, staging_plan = (_legacy_positional_stage_plan(report, state, clock, root=root)
                                  if strategy == "positional" else (report, None))
        session, source_created, actions = _report_actions(
            admitted, strategy, state, clock, root=root)
        from .strategy_controls import allows_buy
        if not allows_buy(root,strategy,report.get("strategy_version")):
            actions=[a for a in actions if a.get("side")!="BUY"]
        from .strategy_contracts import stamp
        stamp(report, strategy)
        if any(item["side"] == "BUY" for item in actions):
            from .nifty500_universe import current_nifty500_master
            try:
                approved = current_nifty500_master(root, now=clock)
            except (ValueError, OSError, TypeError) as exc:
                raise OvernightError("NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE") from exc
            if any(item["ticker"] not in approved for item in actions
                   if item["side"] == "BUY"):
                raise OvernightError("NIFTY500_MEMBERSHIP_REQUIRED")
        review_only = strategy == "positional" and not actions
        if not actions and not review_only:
            return {"status": "NO_ACTIONS", "strategy": strategy, "orders_possible": False}
        canonical = json.dumps(
            {"v": 1, "strategy": strategy, "session": session.isoformat(),
             "source_created": source_created.isoformat(), "actions": actions},
            sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        identifier = hashlib.sha256(canonical).hexdigest()[:32]
        for action in actions:
            stamp(action, strategy, source=report)
        for item in state["overnight_batches"]:
            if (strategy == "positional" and
                    report.get("strategy_version") == CANDIDATES["positional"] and
                    item.get("source_date", "")[:7] == session.isoformat()[:7] and
                    item.get("strategy_version") == CANDIDATES["positional"]):
                return {"status": "ALREADY_MONTHLY_REVIEWED",
                        "batch_id": item["id"], "strategy": strategy,
                        "orders_possible": False}
            if item["id"] == identifier:
                return {"status": "ALREADY_" + item["status"], "batch_id": identifier,
                        "strategy": strategy, "orders_possible": False}
            if item["source_date"] == session.isoformat() or item["status"] == "STAGED":
                raise OvernightError("ANOTHER_OVERNIGHT_BATCH_IS_ALREADY_ACTIVE")
        if len(state["overnight_batches"]) >= MAX_BATCHES:
            raise OvernightError("OVERNIGHT_BATCH_HISTORY_FULL")
        batch = {
            "id": identifier, "status": "REVIEWED" if review_only else "STAGED",
            "source_date": session.isoformat(),
            "source_generated_at": source_created.isoformat(),
            "staged_at": clock.isoformat(), "actions": actions,
            "settlement_session": None,
            "settled_at": clock.isoformat() if review_only else None,
        }
        stamp(batch, strategy, source=report)
        if staging_plan is not None:
            batch["staging_plan"] = staging_plan
        if strategy in ("swing", "positional"):
            # Capture the strategy-specific execution mode at staging.
            # No existing batch is converted when settings change.
            from .overnight_settings import load as load_overnight_settings
            from .strategy_contracts import PARTICIPATION
            batch["execution_model"] = (
                "NEXT_SESSION_INTRADAY_PAPER" if (
                    strategy == "positional" and
                    batch["strategy_version"] == CANDIDATES["positional"]) or (
                    strategy == "swing" and
                    batch["strategy_version"] in (CANDIDATES["swing"],PARTICIPATION))
                else load_overnight_settings(root)[strategy + "_entry_model"])
            if (strategy == "positional" and
                    batch["strategy_version"] == CANDIDATES["positional"]):
                batch["rebalance_month"] = session.isoformat()[:7]
        state["overnight_batches"].append(batch)
        if review_only:
            if (strategy == "positional" and
                    batch.get("strategy_version") ==
                    CANDIDATES["positional"]):
                state["monthly_reviews"] = state.get("monthly_reviews", 0) + 1
                state["last_monthly_review"] = batch["rebalance_month"]
            else:
                # Legacy Clenow review cadence remains unchanged.
                state["weekly_reviews"] += 1
        _save(path, state)
        if review_only:
            return {"status": "REVIEWED_NO_ACTIONS", "strategy": strategy,
                    "batch_id": identifier, "orders_possible": False,
                    "weekly_reviews": state["weekly_reviews"]}
        return {"status": "STAGED", "strategy": strategy, "batch_id": identifier,
                "actions": len(actions),
                "earliest_fill": ("NEXT_ELIGIBLE_NSE_SESSION_INTRADAY"
                    if batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER"
                    else "NEXT_COMPLETED_NSE_SESSION_CLOSE"),
                "execution_model": batch.get("execution_model", "NEXT_COMPLETED_SESSION_CLOSE"),
                "orders_possible": False}


def _verified_daily(manager, ticker, cutoff):
    try:
        doc = manager.fetch_daily(ticker, end_day=cutoff)
        if not isinstance(doc, dict) or doc.get("provider") not in (
                "UPSTOX", "FYERS", "NSE") or doc.get("orders_possible") is not False or (
                doc.get("entry_ready") is not False):
            raise OvernightError("BROKER_OR_NSE_DAILY_VERIFICATION_FAILED")
        frame = swing_scan._validated_rows(doc.get("bars"), cutoff)
        last = frame.iloc[-1]
        if _num(last["volume"], "volume") <= 0:
            raise OvernightError("DAILY_VOLUME_UNAVAILABLE")
        return {"ticker": ticker, "session": frame.index[-1].date(),
                "open": money(last["open"]), "low": money(last["low"]),
                "close": money(last["close"]), "volume": dec(last["volume"]),
                "provider": doc["provider"],
                "dates": [stamp.date() for stamp in frame.index]}
    except OvernightError:
        raise
    except Exception as exc:
        raise OvernightError("BROKER_DAILY_DATA_UNAVAILABLE") from exc


def _broker_settings(state):
    policy = _policy(state)
    return {
        "max_volume_participation_pct": policy["max_volume_participation_pct"],
        "slippage_bps_per_side": policy["slippage_bps_per_side"],
        "cost_schedule": state["overnight_cost_schedule"],
        # Label only: PaperLifecycle is never invoked and never flattens this
        # independent overnight state.
        "flat_by_ist": "OVERNIGHT_HOLD",
    }


def _marked_equity(state, quotes):
    if any(p["ticker"] not in quotes for p in state["positions"]):
        raise OvernightError("OPEN_POSITION_HAS_NO_VERIFIED_DAILY_MARK")
    cash = money(state["cash_inr"])
    exposure = sum((dec(p["quantity"]) * quotes[p["ticker"]]["close"]
                    for p in state["positions"]), Decimal(0))
    return money(cash + exposure), money(exposure)


def _model_one(working, broker, plan, quote, when, session, result):
    policy = _policy(working)
    name, side = plan["ticker"], plan["side"]
    currently = broker.position(name)
    held = currently["quantity"] if currently else 0
    live_swing_exited = (result["strategy"] == "swing" and side == "SELL" and
        plan["source_action"].startswith("EOD_") and
        any(o.get("id", "").startswith("SWINGM|") and
            o.get("ticker") == name and o.get("side") == "SELL" and
            o.get("filled_quantity", 0) > 0 for o in working["orders"]))
    # A weekly positional SELL/reduction can be stale after an actual
    # market-hours protective fill. Require proof from a fill event AFTER
    # the research batch was staged, then honor the source target_shares.
    live_positional_exited = (result["strategy"] == "positional" and side == "SELL" and
        held < plan["expected_held_shares"] and
        any(event.get("kind") == "SIMULATED_FILL" and
            event.get("order_id", "").startswith("POSITIONALM|") and
            event.get("ticker") == name and
            event.get("at", "") >= result["batch_staged_at"]
            for event in working["events"]))
    if held != plan["expected_held_shares"] and not (
            live_swing_exited or live_positional_exited):
        raise OvernightError("HOLDINGS_CHANGED_AFTER_RESEARCH_STAGING")
    source = quote["close"]
    if side == "SELL":
        if live_positional_exited:
            target_held = plan.get("target_held_shares",
                                  max(0, plan["expected_held_shares"] - plan["quantity"]))
            if type(target_held) is not int or target_held < 0:
                raise OvernightError("INVALID_STAGED_POSITIONAL_TARGET")
            qty = max(0, held - target_held)
        else:
            qty = min(plan["quantity"], held) if live_swing_exited else plan["quantity"]
        if (live_swing_exited or live_positional_exited) and qty != plan["quantity"]:
            result["sizing_reductions"].append({
                "ticker": name, "requested_shares": plan["quantity"],
                "approved_shares": qty,
                "reason": ("POSITIONAL_MARKET_HOURS_EXIT_RECONCILED"
                          if live_positional_exited else
                          "SWING_MARKET_HOURS_EXIT_RECONCILED")})
        if qty == 0 and (live_swing_exited or live_positional_exited):
            result["skipped"].append({
                "ticker": name, "reason": "ALREADY_PROTECTED_OR_AT_TARGET_HOLDINGS"})
            return
        if qty > held:
            raise OvernightError("OVERNIGHT_SELL_WOULD_SHORT")
    else:
        reference = dec(plan["reference_close"])
        if abs(source / reference - 1) * 100 > policy["max_gap_pct"]:
            result["skipped"].append({"ticker": name, "reason": "NEXT_SESSION_GAP_TOO_WIDE"})
            return
        slip = dec(policy["slippage_bps_per_side"]) / 10000
        expected = money(source * (1 + slip))
        stop, target = dec(plan["stop"]), dec(plan["target"])
        if not stop < expected < target:
            result["skipped"].append({"ticker": name, "reason": "NEXT_SESSION_BRACKET_INVALID"})
            return
        equity, exposure = _marked_equity(working, result["_quotes"])
        active = len(working["positions"])
        if active >= policy["max_positions"] and not currently:
            result["skipped"].append({"ticker": name, "reason": "MAX_OPEN_POSITIONS"})
            return
        own_exposure = source * held
        position_room = equity * dec(policy["max_position_pct"]) / 100 - own_exposure
        portfolio_room = equity * dec(policy["max_portfolio_exposure_pct"]) / 100 - exposure
        cash_room = money(working["cash_inr"]) - equity * dec(policy["cash_buffer_pct"]) / 100
        risk_room = equity * dec(policy["max_loss_per_buy_pct"]) / 100
        participation = _pct_floor(quote["volume"] * dec(policy["max_volume_participation_pct"]) / 100,
                                   Decimal(1))
        qty = min(
            plan["quantity"], participation,
            _pct_floor(position_room, expected),
            _pct_floor(portfolio_room, expected),
            _pct_floor(cash_room, expected * Decimal("1.02")),
            _pct_floor(risk_room - Decimal("2"), expected - stop),
        )
        schedule = working["overnight_cost_schedule"]
        # Small exact rounding correction; not an independent cost calculator.
        while qty:
            cost = fill_charges(schedule, "BUY", money(expected * qty))["total_inr"]
            fee = money(cost)
            reserve_unit = money(expected + (fee + Decimal("2")) / qty + Decimal("0.01"))
            reserve = money(reserve_unit * qty)
            risk = money(qty * (expected - stop) + fee + Decimal("1"))
            if (reserve <= broker.available_cash() and
                    reserve <= cash_room and risk <= risk_room):
                break
            qty -= 1
        if qty < 1:
            result["skipped"].append({"ticker": name, "reason": "OVERNIGHT_RISK_OR_CASH_LIMIT"})
            return
        if qty < plan["quantity"]:
            result["sizing_reductions"].append({
                "ticker": name, "requested_shares": plan["quantity"],
                "approved_shares": qty,
                "reason": "VOLUME_CASH_CONCENTRATION_OR_RISK_CAP",
            })
        if currently is not None and plan["source_action"] != "RESIZE":
            raise OvernightError("OVERNIGHT_DUPLICATE_POSITION")
    order_id = "OV8|" + result["batch_id"] + "|" + side + "|" + name
    if side == "BUY":
        from .overnight_eod_guard import blocks_new_buy
        if blocks_new_buy(working, name):
            result["skipped"].append({
                "ticker": name, "reason": "UNRESOLVED_EOD_RISK_BLOCKS_EOD_BUY"})
            return
    if side == "BUY" and broker.entry_invalidated(order_id, order_id):
        result["skipped"].append({
            "ticker": name, "reason": "TERMINAL_EXIT_BLOCKS_STAGED_EOD_REENTRY"})
        return
    base = {
        "id": order_id, "ticker": name, "side": side,
        "quantity": qty, "reserved_inr": 0.0 if side == "SELL" else float(reserve),
        "signal_id": currently["signal_id"] if currently is not None else order_id,
        "reason": plan["source_action"] + "_NEXT_SESSION_CLOSE_MODEL",
        "risk_fingerprint": result["batch_id"],
        "source_strategy": result["strategy"], "source_as_of": plan["source_date"],
    }
    if side == "BUY":
        if result["strategy"] == "swing" and plan.get("t1") is not None:
            base["t1_inr"] = plan["t1"]
        base.update({
            "instrument_id": "NSE:" + name[:-3] + "-EQ",
            "sector": None, "reserve_per_share_inr": float(reserve_unit),
            "max_fill_price_inr": float(expected + Decimal("0.01")),
            "stop_inr": float(stop), "target_inr": float(target),
            "risk_cap_inr": float(risk),
        })
    from .strategy_contracts import stamp
    stamp(base, result["strategy"], source=plan)
    order = broker.submit(base, when)
    bar_start = datetime.combine(session, time(15, 15), IST).isoformat()
    filled = broker.fill(order, when, {
        "price": float(source), "provider": quote["provider"],
        "time": datetime.combine(session, time(15, 30), IST).isoformat()
    }, float(quote["volume"]), bar_start)
    if order["status"] in ("PENDING", "PARTIAL"):
        broker.cancel(order, when, "NEXT_SESSION_EOD_VOLUME_OR_CASH_UNFILLED")
    if side == "SELL" and plan["source_action"].startswith("EOD_") and (
            order["filled_quantity"] < qty):
        remainder=qty-order["filled_quantity"]
        result["_protective_remainders"].append({
            "ticker":name,"side":"SELL","quantity":remainder,
            "reference_close":float(source),"stop":None,"target":None,
            "source_action":"EOD_PROTECTIVE_REMAINDER",
            "expected_held_shares":held-order["filled_quantity"],
            "source_date":session.isoformat(),
        })
    if filled is not None:
        result["fills"].append(filled)
    else:
        result["skipped"].append({"ticker": name, "reason": "SIMULATED_FILL_UNAVAILABLE"})
    reconcile(working)


def settle(root, strategy, *, manager=None, now=None, replay_sessions=None):
    """Use *only completed, verified broker/NSE next-session bars* for paper fills.

    Preflight ALL current holdings and staged symbols first. Any unavailable
    required price means no state is changed. One atomic, reconciled save
    persists the entire paper settlement; replay cannot execute it again.
    """
    path = _path(root, strategy)
    clock = _clock(now)
    cutoff = swing_scan._cutoff(clock)
    with _state_lock(path):
        state = _load(path, strategy)
        from .strategy_controls import apply as apply_controls
        if apply_controls(state,strategy,root,clock):_save(path,state)
        staged = [b for b in state["overnight_batches"] if b["status"] == "STAGED"]
        if not staged:
            return {"status": "NO_STAGED_BATCH", "strategy": strategy,
                    "orders_possible": False, "paper_only": True}
        if len(staged) != 1:
            raise OvernightError("MULTIPLE_PENDING_OVERNIGHT_BATCHES")
        batch = staged[0]
        # Recheck membership at settlement. When a previous-day basket
        # contains an ineligible BUY, fail closed for ALL its BUYs but keep
        # independent protective SELL actions executable. Never turn a
        # cancelled new entry into a blocker for an existing paper exit.
        eligible_actions = batch["actions"]
        skipped_buys = []
        if any(item["side"] == "BUY" for item in batch["actions"]):
            from .nifty500_universe import current_nifty500_master
            try:
                approved = current_nifty500_master(root, now=clock)
            except (OSError, ValueError, TypeError):
                approved = {}
            if any(item["ticker"] not in approved for item in batch["actions"]
                   if item["side"] == "BUY"):
                skipped_buys = [
                    {"ticker": item["ticker"], "side": "BUY",
                     "reason": "NIFTY500_MEMBERSHIP_REQUIRED"}
                    for item in batch["actions"] if item["side"] == "BUY"]
                eligible_actions = [
                    item for item in batch["actions"] if item["side"] != "BUY"]
                if not eligible_actions:
                    return {"status": "BLOCKED", "strategy": strategy,
                            "reason": "NIFTY500_MEMBERSHIP_REQUIRED",
                            "batch_id": batch["id"], "orders_possible": False,
                            "paper_only": True}
        if batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER":
            return {"status": ("WAIT_INTRADAY_SWING_ENTRY" if strategy == "swing"
                               else "WAIT_INTRADAY_POSITIONAL_REBALANCE"),
                    "strategy": strategy, "batch_id": batch["id"],
                    "orders_possible": False, "paper_only": True}
        exit_prefix = "SWINGM|" if strategy == "swing" else "POSITIONALM|"
        if any(o.get("id", "").startswith(exit_prefix) and
               o.get("side") == "SELL" and
               o.get("status") in ("PENDING", "PARTIAL")
               for o in state["orders"]):
            return {"status": "WAIT_INTRADAY_PROTECTIVE_EXIT",
                    "strategy": strategy, "batch_id": batch["id"],
                    "orders_possible": False, "paper_only": True}
        signal_session = _date(batch["source_date"])
        tickers = sorted(set(p["ticker"] for p in state["positions"]) |
                         set(a["ticker"] for a in eligible_actions))
        feed = manager if manager is not None else MarketDataManager(now=clock)
        quotes = {}
        try:
            for ticker in tickers:
                quotes[ticker] = _verified_daily(feed, ticker, cutoff)
            sessions = {q["session"] for q in quotes.values()}
            if len(sessions) != 1:
                raise OvernightError("NEXT_SESSION_SOURCE_DATE_MISMATCH")
            session = next(iter(sessions))
            if not signal_session < session <= cutoff or (
                    session - signal_session).days > 7 or (
                    clock.date() - session).days > 3:
                raise OvernightError("NOT_A_FRESH_NEXT_SESSION")
            if _stamp(batch["source_generated_at"]) >= datetime.combine(
                    session, time(9, 15), IST):
                raise OvernightError("SIGNAL_CREATED_AFTER_NEXT_SESSION_OPEN")
            if replay_sessions is not None:
                if signal_session not in replay_sessions or session not in replay_sessions:
                    raise OvernightError("NEXT_SESSION_NOT_IN_REPLAY_CALENDAR")
                intervening=any(signal_session < day < session
                                for day in replay_sessions)
            else:
                from .market_scanner import trading_day
                cursor=signal_session+timedelta(days=1)
                intervening=False
                while cursor < session:
                    if trading_day(cursor)[0]:
                        intervening=True
                        break
                    cursor+=timedelta(days=1)
            if intervening:
                raise OvernightError("SKIPPED_AN_INTERVENING_TRADING_SESSION")
            for action in eligible_actions:
                later = [d for d in quotes[action["ticker"]]["dates"]
                         if d > signal_session]
                if later != [session]:
                    raise OvernightError("SKIPPED_AN_INTERVENING_TRADING_SESSION")
        except OvernightError as exc:
            return {"status": "BLOCKED", "strategy": strategy,
                    "reason": str(exc), "orders_possible": False, "paper_only": True}
        working = copy.deepcopy(state)
        broker = LocalPaperBroker(working, {**_broker_settings(working), "session_root": str(root)})
        result = {"status": "SETTLED", "strategy": strategy, "batch_id": batch["id"],
                  "session": session.isoformat(), "fills": [], "skipped": list(skipped_buys),
                  "sizing_reductions": [], "_protective_remainders": [],
                  "fill_model": "NEXT_COMPLETED_SESSION_CLOSE",
                  "execution_is_real": False, "orders_possible": False,
                  "paper_only": True, "_quotes": quotes,
                  "batch_staged_at": batch["staged_at"]}
        try:
            for action in eligible_actions:
                _model_one(working, broker, action, quotes[action["ticker"]],
                           clock, session, result)
            working["last_marks"] = {
                t: {"price_inr": float(q["close"]), "provider": q["provider"],
                    "as_of": session.isoformat(),
                    "at": datetime.combine(session, time(15, 30), IST).isoformat(),
                    "mark_kind": "COMPLETED_EOD_BROKER_DAILY"}
                for t, q in quotes.items() if broker.position(t) is not None
            }
            completed = next(b for b in working["overnight_batches"] if b["id"] == batch["id"])
            completed.update({"status": "SETTLED", "settlement_session": session.isoformat(),
                              "settled_at": clock.isoformat(),
                              "simulated_fills": len(result["fills"]),
                              "skipped": result["skipped"]})
            remainders=result["_protective_remainders"]
            if remainders:
                if len(working["overnight_batches"])>=MAX_BATCHES:
                    raise OvernightError("OVERNIGHT_BATCH_HISTORY_FULL")
                digest=hashlib.sha256(json.dumps({
                    "strategy":strategy,"source":"EOD_PROTECTIVE_REMAINDER",
                    "as_of":session.isoformat(),"actions":remainders},
                    sort_keys=True,allow_nan=False).encode()).hexdigest()[:32]
                working["overnight_batches"].append({
                    "id":digest,"status":"STAGED",
                    "source_date":session.isoformat(),
                    "source_generated_at":clock.isoformat(),
                    "staged_at":clock.isoformat(),"actions":remainders,
                    "settlement_session":None,"settled_at":None,
                    "source_kind":"EOD_PROTECTIVE_REMAINDER",
                })
            working["last_settlement_session"] = session.isoformat()
            if strategy == "positional":
                working["weekly_reviews"] += 1
            reconcile(working)
            _save(path, working)
        except Exception as exc:
            # Fail closed: original disk ledger remains unchanged even after
            # in-memory partial fills; sanitized reason, never credentials.
            return {"status": "BLOCKED", "strategy": strategy, "reason": type(exc).__name__,
                    "batch_id": batch["id"], "orders_possible": False, "paper_only": True}
        result.pop("_quotes")
        result.pop("batch_staged_at")
        result["protective_remainder_shares"]=sum(
            item["quantity"] for item in result.pop("_protective_remainders"))
        result["balance"] = reconcile(working)
        return result




def monitor_eod(root, strategy, *, manager=None, now=None, trailing_pct=8,
                replay_sessions=None):
    """Monitor persisted positions independently of AI; stage future exit only.

    A completed daily bar's open/low can reveal a prior-stop breach even when
    its close recovers. This only stages a future paper exit; it never claims
    an intraday stop fill. Missing data blocks without modifying cash or marks.
    An exit can settle only on a later completed trading session.
    """
    from .market_scanner import trading_day
    from .strategy_contracts import CANDIDATES
    path=_path(root,strategy)
    clock=_clock(now)
    completed=(trading_day(clock.date(), now=clock, root=root)[0] if replay_sessions is None else
               clock.date() in replay_sessions)
    if not completed or clock.time()<time(18,0):
        return {"status":"NOT_FINAL_EOD","strategy":strategy,
                "orders_possible":False,"paper_only":True}
    if type(trailing_pct) not in (int,float) or not 0<=trailing_pct<=20:
        raise OvernightError("INVALID_TRAILING_STOP_SETTING")
    cutoff=swing_scan._cutoff(clock)
    # A staged batch may suppress normal EOD staging, but must never suppress
    # independent verification of pre-existing stop-loss exposure.
    # Replay fixtures are intentionally delegated to the unchanged replay path.
    if replay_sessions is None:
        from .overnight_eod_guard import observe_staged_eod_risk
        risk = observe_staged_eod_risk(
            root, strategy, manager=manager, now=clock, trailing_pct=trailing_pct)
        if risk["status"] in (
                "EOD_PROTECTIVE_RISK_DETECTED", "EOD_RISK_EVIDENCE_UNAVAILABLE"):
            # A previously submitted protective sell is already pending.
            # Keep the established external status when there was no further
            # confirmed breach or evidence failure; the durable guard remains
            # risk-detected so readiness and BUY gates still fail closed.
            if (risk["status"] == "EOD_PROTECTIVE_RISK_DETECTED" and
                    not risk["confirmed_stops"] and
                    risk["pending_protective_tickers"]):
                return {**risk, "status": "INTRADAY_PROTECTION_PENDING",
                        "risk_guard_status": risk["status"]}
            return risk
    with _state_lock(path):
        state=_load(path,strategy)
        from .strategy_contracts import PARTICIPATION
        if strategy == "swing" and any(p.get("strategy_version")==PARTICIPATION for p in state["positions"]):
            from .participation_swing_runtime import inspect_eod
            audit=inspect_eod(root,state,LocalPaperBroker(state,{**_broker_settings(state),"session_root":str(root)}),manager or MarketDataManager(now=clock,root=root),cutoff,clock)
            _save(path,state)
            if audit["status"].startswith("BLOCKED") or all(p.get("strategy_version")==PARTICIPATION for p in state["positions"]):
                return {**audit,"strategy":strategy,"orders_possible":False,"paper_only":True}
        if strategy == "swing" and (
                state.get("active_strategy_version") == CANDIDATES["swing"] or
                any(p.get("strategy_version") == CANDIDATES["swing"]
                    for p in state["positions"])):
            from .swing_donchian_eod import (
                inspect_and_queue, entry_drawdown_audit, apply_audit)
            if not state["positions"]:
                # For a fully-cash paper sleeve, the verified end-of-day
                # cash balance is the actual exposure. Seed the shadow
                # drawdown high-water before any next-session BUY.
                if state.get("active_strategy_version") == CANDIDATES["swing"]:
                    flat = entry_drawdown_audit(state, {}, cutoff)
                    apply_audit(state, flat)
                    _save(path, state)
                return {"status": "NO_OPEN_OVERNIGHT_POSITIONS",
                        "strategy": strategy, "orders_possible": False,
                        "paper_only": True}
            feed_for_swing = (manager if manager is not None
                              else MarketDataManager(now=clock, root=root))
            swing_broker = LocalPaperBroker(state, {**_broker_settings(state), "session_root": str(root)})
            swing_audit = inspect_and_queue(
                root, state, swing_broker, feed_for_swing, cutoff, clock)
            _save(path, state)  # exits never wait for a later index outage
        if not state["positions"]:
            return {"status":"NO_OPEN_OVERNIGHT_POSITIONS","strategy":strategy,
                    "orders_possible":False,"paper_only":True}
        exit_prefix = "SWINGM|" if strategy == "swing" else "POSITIONALM|"
        if any(o.get("id", "").startswith(exit_prefix) and
               o.get("side") == "SELL" and
               o.get("status") in ("PENDING", "PARTIAL") and
               not (strategy == "positional" and
                   any(p.get("ticker") == o.get("ticker") and
                       p.get("strategy_version") ==
                         CANDIDATES["positional"]
                       for p in state["positions"]))
               for o in state["orders"]):
            return {"status": "INTRADAY_PROTECTION_PENDING", "strategy": strategy,
                    "orders_possible": False, "paper_only": True}
        staged=next((b for b in state["overnight_batches"]
                     if b["status"]=="STAGED"),None)
        if staged:
            return {"status":"STAGED_BATCH_PRIORITY","strategy":strategy,
                    "batch_id":staged["id"],"orders_possible":False}
        if state.get("last_monitor_session")==cutoff.isoformat():
            return {"status":"ALREADY_MONITORED_EOD","strategy":strategy,
                    "orders_possible":False}
        quotes={}
        independent = {"exits": [], "missing_daily_tickers": [],
                       "missing_eligibility_tickers": [],
                       "membership_unavailable": False}
        try:
            feed=manager if manager is not None else MarketDataManager(now=clock)
            if strategy == "positional" and any(
                    p.get("strategy_version") == CANDIDATES["positional"]
                    for p in state["positions"]):
                # Catastrophe/three-close exits do not depend on the Nifty
                # index or the histories of any OTHER held ticker.
                from .positional_momentum_eod import (
                    independently_verified_structural_exits,
                    enqueue_risk_exits)
                independent = independently_verified_structural_exits(
                    root, state, feed, cutoff, clock)
                if independent["exits"]:
                    own_broker = LocalPaperBroker(
                        state, _broker_settings(state))
                    outcome = enqueue_risk_exits(
                        state, own_broker,
                        {"exits": independent["exits"],
                         "as_of": cutoff.isoformat()}, clock)
                    state["positional_momentum_independent_eod"] = {
                        "as_of": cutoff.isoformat(),
                        "queued": outcome["queued"],
                        "blocked": outcome["blocked"],
                        "missing_daily_tickers":
                            independent["missing_daily_tickers"],
                        "missing_eligibility_tickers":
                            independent["missing_eligibility_tickers"],
                        "membership_unavailable":
                            independent["membership_unavailable"],
                        "paper_only": True}
                    _save(path, state)  # persist BEFORE any later index outage
            for pos in state["positions"]:
                item=_verified_daily(feed,pos["ticker"],cutoff)
                if item["session"]!=cutoff:
                    raise OvernightError("MONITOR_NEEDS_EXACT_COMPLETED_SESSION")
                quotes[pos["ticker"]]=item
        except Exception:
            return {"status":"BLOCKED_MISSING_VERIFIED_EOD","strategy":strategy,
                    "orders_possible":False}
        working=copy.deepcopy(state)
        candidate = CANDIDATES["positional"]
        momentum_plan = None
        if strategy == "positional" and any(
                p.get("strategy_version") == candidate
                for p in working["positions"]):
            from .positional_momentum_eod import verified_daily_decisions
            try:
                momentum_plan = verified_daily_decisions(
                    root, working, feed, cutoff, clock)
            except (ValueError, OSError, TypeError, KeyError) as exc:
                return {"status": "BLOCKED_MOMENTUM_EOD_EVIDENCE",
                        "strategy": strategy,
                        "error_category": type(exc).__name__,
                        "orders_possible": False, "paper_only": True}
        triggers=[]
        stop_count=0
        target_count=0
        for pos in working["positions"]:
            quote=quotes[pos["ticker"]]
            last=quote["close"]
            if (strategy == "swing" and
                    pos.get("strategy_version") in (CANDIDATES["swing"],PARTICIPATION)):
                # EOD ATR/10-day-low/time exits were independently and
                # durably handled before staged and pending-order priority.
                continue
            if (strategy == "positional" and
                    pos.get("strategy_version") == candidate):
                # No legacy 8% trailing, intraday low stop or synthetic target.
                pos["high_water_inr"] = float(max(
                    _num(pos["high_water_inr"], "high_water"), last))
                continue
            previous_high=_num(pos["high_water_inr"],"high_water")
            base=_num(pos["stop_inr"],"stop")
            prior_stop=max(base,_num(pos.get("trailing_stop_inr",base),"trail"),
                           money(previous_high*(1-dec(trailing_pct)/100)))
            high=max(previous_high,last)
            trailing=money(high*(1-dec(trailing_pct)/100))
            stop=max(prior_stop,trailing)
            pos["high_water_inr"]=float(high)
            pos["trailing_stop_inr"]=float(money(stop))
            target=_num(pos["target_inr"],"target") if pos.get("target_inr") else None
            reason=None
            if quote["open"]<=prior_stop:
                reason="EOD_GAP_STOP_BREACH"
                stop_count+=1
            elif quote["low"]<=prior_stop:
                reason="EOD_INTRADAY_STOP_BREACH"
                stop_count+=1
            elif last<=stop:
                reason="EOD_STOP_MONITOR"
                stop_count+=1
            elif strategy == "swing" and target is not None and last>=target:
                reason="EOD_TARGET_MONITOR"
                target_count+=1
            # The Positional 3R value is a synthetic paper-broker bracket,
            # not a mandated Clenow strategy exit. Never stage a SELL from it.
            if reason:
                triggers.append({
                    "ticker":pos["ticker"],"side":"SELL",
                    "quantity":pos["quantity"],"reference_close":float(last),
                    "stop":None,"target":None,"source_action":reason,
                    "expected_held_shares":pos["quantity"],
                    "source_date":cutoff.isoformat(),
                })
        momentum_queue = {"queued": [], "pending": [], "blocked": []}
        if momentum_plan is not None:
            # Projected exposure is *not* realized exposure. Keep a durable
            # truthful audit, especially when frozen legacy holdings make the
            # 40-percent risk-off cap mathematically unattainable.
            working["positional_momentum_eod_audit"] = {
                "as_of": cutoff.isoformat(),
                "regime": momentum_plan["regime"]["state"],
                "equity_inr": momentum_plan["equity_inr"],
                "risk_off_cap_inr": momentum_plan["risk_off_exposure_cap_inr"],
                "projected_post_sell_exposure_inr":
                    momentum_plan["projected_post_sell_exposure_inr"],
                "riskoff_cap_unachievable_with_legacy_exits_frozen":
                    momentum_plan["riskoff_cap_unachievable_with_legacy_exits_frozen"],
                "sector_audit": momentum_plan["sector_audit"],
                "planned_exits": len(momentum_plan["exits"]),
                "planned_sells_are_not_fills": True,
                "paper_only": True,
            }
            from .positional_momentum_eod import enqueue_risk_exits
            broker = LocalPaperBroker(working, {**_broker_settings(working), "session_root": str(root)})
            momentum_queue = enqueue_risk_exits(
                working, broker, momentum_plan, clock)
            if momentum_queue["blocked"]:
                working["positional_momentum_eod_alerts"] = (
                    momentum_queue["blocked"][-20:])
        working["last_marks"]={
            **working["last_marks"],
            **{ticker:{"price_inr":float(info["close"]),
                        "provider":info["provider"],
                        "as_of":cutoff.isoformat(),
                        "at":datetime.combine(cutoff,time(15,30),IST).isoformat(),
                        "mark_kind":"COMPLETED_EOD_BROKER_DAILY"}
               for ticker,info in quotes.items()},
        }
        working["last_monitor_session"]=cutoff.isoformat()
        # Clear an old outage warning only after a genuinely verified EOD
        # inspection and only when no new stop is triggered.
        if (not triggers and not independent["exits"] and
                working.get("eod_risk_guard")):
            working["eod_risk_guard"] = {
                "status": "EOD_STAGED_RISK_CLEARED",
                "source_date": cutoff.isoformat(), "at": clock.isoformat(),
                "staged_batch_id": "", "confirmed_stops": [],
                "missing_evidence_tickers": [], "conflicting_order_tickers": [],
                "pending_protective_tickers": [], "protected_sell_intents": [],
                "paper_only": True, "orders_possible": False,
                "historical_eod_fill_performed": False,
                "staged_batch_mutated": False,
            }
        if triggers:
            if len(working["overnight_batches"])>=MAX_BATCHES:
                raise OvernightError("OVERNIGHT_BATCH_HISTORY_FULL")
            digest=hashlib.sha256(json.dumps({
                "strategy":strategy,"source":"EOD_EXIT_MONITOR",
                "as_of":cutoff.isoformat(),"actions":triggers},
                sort_keys=True,allow_nan=False).encode()).hexdigest()[:32]
            working["overnight_batches"].append({
                "id":digest,"status":"STAGED",
                "source_date":cutoff.isoformat(),
                "source_generated_at":clock.isoformat(),
                "staged_at":clock.isoformat(),"actions":triggers,
                "settlement_session":None,"settled_at":None,
                "source_kind":"EOD_PROTECTIVE_OR_TARGET_MONITOR",
            })
        reconcile(working)
        _save(path,working)
        new_exits = len(momentum_queue["queued"])
        status=("BLOCKED_MOMENTUM_SURVEILLANCE_EVIDENCE" if (
                    momentum_plan is not None and
                    momentum_plan.get("surveillance_missing_tickers"))
                else "BLOCKED_MOMENTUM_EXIT_CONFLICT" if momentum_queue["blocked"]
                else "STOP_EXITS_STAGED" if (stop_count or new_exits) and
                     not target_count else
                "TARGET_EXITS_STAGED" if target_count and not (stop_count or new_exits)
                else "MIXED_EOD_EXITS_STAGED" if triggers else "EOD_MONITORED")
        return {"status":status,
                "strategy":strategy,"session":cutoff.isoformat(),
                "triggers":len(triggers) + new_exits,
                "stop_exits":stop_count + new_exits,
                "target_exits":target_count,
                "momentum_eod_exits_queued": new_exits,
                "momentum_exit_conflicts": momentum_queue["blocked"],
                "orders_possible":False,"paper_only":True}


def cancel_staged(root, strategy, batch_id, reason, *, now=None):
    """Explicit, auditable cancellation; never alter a settled fill history."""
    path = _path(root, strategy)
    clock = _clock(now)
    allowed = {"USER_WITHDREW", "MISSED_SETTLEMENT", "SOURCE_REVOKED",
               "BROKER_DATA_UNAVAILABLE"}
    if not isinstance(batch_id, str) or len(batch_id) != 32 or any(
            char not in "0123456789abcdef" for char in batch_id) or reason not in allowed:
        raise OvernightError("INVALID_OVERNIGHT_CANCELLATION_REQUEST")
    with _state_lock(path):
        state = _load(path, strategy)
        rows = [item for item in state["overnight_batches"] if item["id"] == batch_id]
        if len(rows) != 1:
            raise OvernightError("UNKNOWN_OVERNIGHT_BATCH")
        batch = rows[0]
        if batch["status"] == "CANCELLED":
            # Repair pre-F06 cancellations with orphaned partial BUY orders.
            from .overnight_entry_controls import revoke_buy_state
            cleanup = revoke_buy_state(state, strategy, clock, batch_id=batch_id,
                                       reason="USER_CANCELLED_STAGED_BATCH")
            if cleanup["audit_recorded"]:
                _save(path, state)
            return {"status": "ALREADY_CANCELLED", "batch_id": batch_id,
                    "strategy": strategy, "orders_possible": False}
        if batch["status"] != "STAGED":
            raise OvernightError("SETTLED_OVERNIGHT_BATCH_CANNOT_BE_CANCELLED")
        if (batch.get("source_kind") in (
                "EOD_PROTECTIVE_OR_TARGET_MONITOR", "EOD_PROTECTIVE_REMAINDER") or
                any(str(a.get("source_action", "")).startswith("EOD_")
                    for a in batch.get("actions", []))):
            raise OvernightError("PROTECTIVE_EOD_SELL_BATCH_CANNOT_BE_WITHDRAWN")
        from .overnight_entry_controls import revoke_buy_state
        revoke_buy_state(state, strategy, clock, batch_id=batch_id,
                         reason="USER_CANCELLED_STAGED_BATCH")
        batch["status"] = "CANCELLED"
        batch["cancelled_at"] = clock.isoformat()
        batch["cancel_reason"] = reason
        _save(path, state)
        return {"status": "CANCELLED", "batch_id": batch_id,
                "reason": reason, "strategy": strategy, "orders_possible": False}


def activate_positional_momentum(root, *, now=None):
    """Explicit one-way upgrade of NEW positional entry signals only.

    Legacy Clenow holdings and pending SELLs keep original versioned exits.
    No capital reset, no closed-trade rewrite, no changed fee schedule.
    In-flight BUYs must finish or be explicitly cancelled first.
    """
    from .strategy_contracts import CANDIDATES, active_contract_for_ledger
    path = _path(root, "positional")
    with _state_lock(path):
        state = _load(path, "positional")
        version = CANDIDATES["positional"]
        if state["active_strategy_version"] == version:
            return {"status": "ALREADY_ACTIVE", "strategy_version": version,
                    "paper_only": True}
        if any(order.get("side") == "BUY" and
               order.get("status") in ("PENDING", "PARTIAL")
               for order in state["orders"]):
            raise OvernightError("UNSETTLED_LEGACY_BUY_BLOCKS_PROFILE_SWITCH")
        if any(batch.get("status") == "STAGED"
               for batch in state["overnight_batches"]):
            raise OvernightError("PENDING_LEGACY_REBALANCE_BLOCKS_PROFILE_SWITCH")
        state["active_strategy_version"] = version
        state["active_policy_versions"] = active_contract_for_ledger(state, "positional", version)
        state["positional_momentum_activated_at"] = _clock(now).isoformat()
        _save(path, state)
        return {"status": "ACTIVATED_FOR_NEW_ENTRIES",
                "strategy_version": version,
                "legacy_positions": sum(p.get("strategy_version") != version
                                        for p in state["positions"]),
                "paper_only": True}



def activate_swing_donchian(root, *, now=None):
    """Opt in only NEW swing paper BUYs; legacy holdings keep frozen exits."""
    from .strategy_contracts import CANDIDATES, active_contract_for_ledger
    path = _path(root, "swing")
    with _state_lock(path):
        state = _load(path, "swing")
        version = CANDIDATES["swing"]
        if state["active_strategy_version"] == version:
            return {"status": "ALREADY_ACTIVE", "strategy_version": version,
                    "paper_only": True}
        if any(o.get("side") == "BUY" and o.get("status") in ("PENDING", "PARTIAL")
               for o in state["orders"]):
            raise OvernightError("UNSETTLED_LEGACY_SWING_BUY_BLOCKS_UPGRADE")
        if any(b.get("status") == "STAGED" for b in state["overnight_batches"]):
            raise OvernightError("ACTIVE_LEGACY_SWING_RESEARCH_BLOCKS_UPGRADE")
        state["active_strategy_version"] = version
        state["active_policy_versions"] = active_contract_for_ledger(state, "swing", version)
        state["swing_donchian_activated_at"] = _clock(now).isoformat()
        state["swing_drawdown_paused"] = False
        # EOD marks establish an auditable fresh equity high-water baseline.
        # Do not assume old acquisition cost is the current market value.
        state["swing_equity_hwm_inr"] = None
        state["swing_drawdown_last_as_of"] = None
        _save(path, state)
        return {"status": "ACTIVATED_FOR_NEW_SWING_BUYS",
                "strategy_version": version, "paper_only": True,
                "legacy_positions": sum(
                    p.get("strategy_version") != version for p in state["positions"])}


def reset_swing_donchian_drawdown(root, *, now=None, note=None):
    """Explicit operator review/reset; never unpause automatically on flat cash."""
    from .strategy_contracts import CANDIDATES
    if not isinstance(note, str) or not 10 <= len(note.strip()) <= 300:
        raise OvernightError("SWING_DRAWDOWN_RESET_REQUIRES_REVIEW_NOTE")
    path = _path(root, "swing")
    with _state_lock(path):
        state = _load(path, "swing")
        if state.get("active_strategy_version") != CANDIDATES["swing"]:
            raise OvernightError("SWING_DONCHIAN_NOT_ACTIVE")
        if not state.get("swing_drawdown_paused"):
            return {"status": "NOT_PAUSED", "paper_only": True}
        if not isinstance(state.get("swing_drawdown_last_as_of"), str):
            raise OvernightError("SWING_EOD_AUDIT_UNAVAILABLE_FOR_RESET")
        state["swing_drawdown_paused"] = False
        state["swing_equity_hwm_inr"] = None
        state["swing_drawdown_reset_at"] = _clock(now).isoformat()
        state["swing_drawdown_reset_note"] = note.strip()
        _save(path, state)
        return {"status": "RESET_AFTER_OPERATOR_REVIEW", "paper_only": True}


def snapshot(root, strategy):
    """Read-only shared-ledger view with immutable position versions."""
    path = _path(root, strategy)
    with _state_lock(path):
        state = _load(path, strategy)
        return {
            "cash": float(money(state["cash_inr"])),
            "initial_capital_inr": float(money(state["initial_capital_inr"])),
            "positions": {p["ticker"]: {"shares": p["quantity"],
                                         "entry_price": p["average_cost_inr"]}
                          for p in state["positions"]},
            "week_count": state["weekly_reviews"],
            "active_strategy_version": state.get("active_strategy_version"),
            "swing_drawdown_paused": bool(state.get("swing_drawdown_paused", False)),
            "swing_equity_hwm_inr": state.get("swing_equity_hwm_inr"),
            "reserved_cash": float(sum((dec(o.get("reserved_inr", 0))
                for o in state["orders"] if o.get("side") == "BUY" and
                o.get("status") in ("PENDING", "PARTIAL")), Decimal(0))),
            "position_records": [
                {"ticker": p["ticker"], "quantity": p["quantity"],
                 "entry_price": p["average_cost_inr"],
                 "sector": p.get("sector"),
                 "strategy_version": p.get("strategy_version"),
                 "opened_at": p.get("opened_at"),
                 "signal_id": p.get("signal_id")}
                for p in state["positions"]],
        }


def overview(root, strategy, *, now=None, max_mark_age_seconds=30):
    """Read-only reconciled paper view with strict *display* quote freshness.

    Preserve durable last_marks and last completed-EOD equity unchanged; never
    show a stale intraday broker quote or P&L as a currently verified live mark.
    """
    from .overnight_mark_freshness import display_mark
    from .overnight_entry_controls import remaining_staged_buy_actions
    clock = _clock(now)
    path = _path(root, strategy)
    with _state_lock(path):
        state = _load(path, strategy)
        summary = accounting_report(state)
        from .strategy_contracts import summary as contract_summary
        contracts = contract_summary(state)
        last = state.get("last_monitor_session") or state["last_settlement_session"]
        coherent = bool(last and all(
            state["last_marks"].get(p["ticker"], {}).get("as_of") == last and
            state["last_marks"].get(p["ticker"], {}).get("mark_kind") ==
                "COMPLETED_EOD_BROKER_DAILY"
            for p in state["positions"]))
        valuation = None
        if coherent:
            valuation = float(money(dec(state["cash_inr"]) + sum(
                dec(p["quantity"]) * dec(state["last_marks"][p["ticker"]]["price_inr"])
                for p in state["positions"])))
        protect = state.get(strategy + "_protection")
        protected_rows = []
        if strategy in ("swing", "positional") :
            for p in state["positions"]:
                pending = next((o for o in state["orders"]
                                if o["ticker"] == p["ticker"] and o["side"] == "SELL" and
                                o["status"] in ("PENDING", "PARTIAL")), None)
                mark = state["last_marks"].get(p["ticker"], {})
                exit_orders = [o for o in state["orders"]
                               if o.get("ticker") == p["ticker"] and
                               o.get("side") == "SELL"]
                last_exit = max((o.get("submitted_at", "") for o in exit_orders),
                                default=None)
                exit_ids = {o["id"] for o in exit_orders}
                last_fill = max((e.get("at", "") for e in state["events"]
                                 if e.get("kind") == "SIMULATED_FILL" and
                                 e.get("order_id") in exit_ids), default=None)
                # Protect the dashboard from age-invalid, future-dated,
                # fabricated-source and outside-session 'live' quote marks.
                # An old ledger mark remains useful *historical* evidence,
                # but it cannot be presented as a fresh executable quote.
                live = display_mark(mark, p, clock,
                                    max_age_seconds=max_mark_age_seconds, root=root)
                raw_unrealized = (float(money(
                    (dec(live["price"]) - dec(p["average_cost_inr"])) * p["quantity"]))
                    if live["status"] == "FRESH" else None)
                protected_rows.append({
                    "ticker": p["ticker"], "quantity": p["quantity"],
                    "strategy_id": p.get("strategy_id"),
                    "strategy_version": p.get("strategy_version"),
                    "risk_policy_version": p.get("risk_policy_version"),
                    "cost_policy_version": p.get("cost_policy_version"),
                    "exit_policy_version": p.get("exit_policy_version"),
                    "last_exit_trigger_at": last_exit,
                    "last_exit_fill_at": last_fill,
                    "unrealized_mark_pnl_inr": raw_unrealized,
                    "original_stop_inr": p["stop_inr"],
                    "active_stop_inr": p.get("trailing_stop_inr", p["stop_inr"]),
                    "target_inr": p.get("target_inr"),
                    "target_is_research_only": strategy == "positional",
                    "high_water_inr": p.get("high_water_inr"),
                    "pending_exit_quantity": (pending["quantity"] - pending["filled_quantity"]
                                              if pending else 0),
                    "pending_exit_reason": pending.get("reason") if pending else None,
                    "pending_status": pending.get("status") if pending else None,
                    # Last observed quote timestamp/provider remain visible
                    # for provenance, but stale price/P&L MUST be null.
                    "market_price_inr": live["price"],
                    "market_price_at": live["at"],
                    "market_price_provider": live["provider"],
                    "market_mark_status": live["status"],
                    "market_mark_age_seconds": live["age_seconds"],
                    "market_mark_max_age_seconds": live["max_age_seconds"],
                })
        from .gemini_operational_review import cancellations as cancellation_report
        original_cancellation_evidence = cancellation_report(state, strategy)
        return {
            "mode": "PAPER_ONLY", "strategy": strategy, "account_kind": "OVERNIGHT_PAPER",
            "cancellation_diagnostics": original_cancellation_evidence,
            "strategy_contracts": contracts,
            "swing_protection": protect if strategy == "swing" else None,
            "swing_protected_positions": protected_rows if strategy == "swing" else [],
            "positional_protection": protect if strategy == "positional" else None,
            "positional_protected_positions": (protected_rows if
                                               strategy == "positional" else []),
            "live_mark_max_age_seconds": max_mark_age_seconds,
            "live_mark_fresh_positions": sum(
                row["market_mark_status"] == "FRESH" for row in protected_rows),
            "live_mark_unavailable_positions": sum(
                row["market_mark_status"] != "FRESH" for row in protected_rows),
            "live_mark_checked_at": clock.isoformat(),
            "orders_possible": False, "paper_only": True,
            "portfolio_id": state["portfolio_id"], "accounting": summary,
            "eod_marked_equity_inr": valuation,
            "valuation_status": ("LAST_VERIFIED_EOD" if coherent and
                               state.get("last_monitor_session") else
                               "LAST_SETTLEMENT_EOD" if coherent else "NO_VERIFIED_EOD_MARK"),
            "last_settlement_session": state["last_settlement_session"],
            "last_monitor_session": state.get("last_monitor_session"),
            "entry_cancel_audit": state.get("entry_cancel_audit", [])[-5:],
            "pending_buy_orders": sum(1 for o in state["orders"]
                if o["side"] == "BUY" and o["status"] in ("PENDING", "PARTIAL")),
            "pending_buy_remaining_shares": sum(
                o["quantity"] - o["filled_quantity"] for o in state["orders"]
                if o["side"] == "BUY" and o["status"] in ("PENDING", "PARTIAL")),
            "staged_buy_actions": remaining_staged_buy_actions(state, strategy),
            "eod_risk_guard": state.get("eod_risk_guard"),
            "last_mark_session": last,
            "weekly_reviews": state["weekly_reviews"],
            "monthly_reviews": state.get("monthly_reviews", 0),
            "last_monthly_review": state.get("last_monthly_review"),
            "batches": [{key: b.get(key) for key in
                         ("id", "status", "source_date", "settlement_session", "simulated_fills",
                          "cancel_reason", "execution_model", "strategy_version",
                          "rebalance_month", "retry_exhausted")}
                        for b in state["overnight_batches"]],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader overnight-paper",
                                     description="Isolated cash equity overnight PAPER portfolios")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "stage", "settle", "monitor", "cancel", "overview", "snapshot"):
        sub = commands.add_parser(command)
        sub.add_argument("--strategy", choices=sorted(STRATEGIES), required=True)
        sub.add_argument("--root", default=".")
        if command == "init":
            sub.add_argument("--capital", required=True)
        if command == "stage":
            sub.add_argument("--report-file", required=True)
        if command == "cancel":
            sub.add_argument("--batch-id", required=True)
            sub.add_argument("--reason", choices=[
                "USER_WITHDREW", "MISSED_SETTLEMENT", "SOURCE_REVOKED",
                "BROKER_DATA_UNAVAILABLE"], required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            result = initialize(args.root, args.strategy, args.capital)
        elif args.command == "stage":
            source = Path(args.report_file)
            if not source.is_file() or source.is_symlink() or source.stat().st_size > 2_000_000:
                raise OvernightError("INVALID_RESEARCH_REPORT_FILE")
            result = stage(args.root, args.strategy,
                           json.loads(source.read_text(encoding="utf-8")))
        elif args.command == "settle":
            result = settle(args.root, args.strategy)
        elif args.command == "monitor":
            result = monitor_eod(args.root, args.strategy)
        elif args.command == "cancel":
            result = cancel_staged(args.root, args.strategy,
                                   args.batch_id, args.reason)
        elif args.command == "snapshot":
            result = {"status": "PAPER_SNAPSHOT", "strategy": args.strategy,
                      "orders_possible": False, "snapshot": snapshot(args.root, args.strategy)}
        else:
            result = overview(args.root, args.strategy)
        print(json.dumps(result, allow_nan=False, sort_keys=True))
        return 0 if result.get("status") not in ("BLOCKED", "REJECTED") else 2
    except (OvernightError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "REJECTED", "strategy": args.strategy,
                          "orders_possible": False, "reason": type(exc).__name__},
                         allow_nan=False, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
