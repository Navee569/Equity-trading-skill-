"""Offline-only OHLC execution study for the pinned imported swing signals.

Daily high/low cannot reveal intraday order. Stops win ambiguous bars and
locked one-price bars do not fill. All results remain uncertified research.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time
import argparse
import json
import math
from pathlib import Path
import statistics

from .core import IST
from .overnight_backtest import ReplayTape, OfflineFeed, BacktestError
from .paper_costs import fill_charges
from . import swing_scan


def _schedule(day):
    # Conservative small-member tier in NSE's dated cash-market circulars.
    exchange_bps = 0.345 if day < "2023-04-01" else (
        0.325 if day < "2024-10-01" else 0.297)
    return {"market": "NSE_CASH_DELIVERY_ILLUSTRATIVE",
            "brokerage_bps": 0, "brokerage_cap_inr": 0,
            "stt_buy_bps": 10, "stt_sell_bps": 10,
            "exchange_txn_bps": exchange_bps, "sebi_turnover_bps": 0.01,
            "gst_pct": 18, "stamp_buy_bps": 1.5,
            "dp_sell_inr": 15.93, "other_buy_inr": 0, "other_sell_inr": 0}


def _locked(bar):
    return max(bar[k] for k in ("open", "high", "low", "close")) - min(
        bar[k] for k in ("open", "high", "low", "close")) < 0.005


def _metrics(points, trades, capital, index_start, index_end, charges, slippage):
    if not points:
        raise BacktestError("NO_COMPLETED_SWING_SESSIONS")
    equity = [float(capital)] + [p["equity_inr"] for p in points]
    daily = [equity[i] / equity[i-1] - 1 for i in range(1, len(equity))]
    mean = statistics.mean(daily)
    std = statistics.stdev(daily) if len(daily) > 1 else 0.0
    downside = math.sqrt(sum(min(x, 0) ** 2 for x in daily) / len(daily))
    peak = equity[0]
    drawdown = 0.0
    for value in equity:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    elapsed = (datetime.fromisoformat(points[-1]["session"]) -
               datetime.fromisoformat(points[0]["session"])).days
    net = (equity[-1] / capital - 1) * 100
    gross = ((equity[-1] + charges + slippage) / capital - 1) * 100
    pnl = [t["net_pnl_inr"] for t in trades]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x < 0]
    monthly = defaultdict(list)
    for p in points:
        monthly[p["session"][:7]].append(p["equity_inr"])
    prior = capital
    periods = []
    for month, values in sorted(monthly.items()):
        periods.append({"month": month, "return_pct": round(
            (values[-1] / prior - 1) * 100, 4)})
        prior = values[-1]
    return {"trades": len(trades),
            "win_rate_pct": round(100 * len(wins) / len(pnl), 4) if pnl else None,
            "gross_return_before_costs_pct": round(gross, 4),
            "net_return_pct": round(net, 4),
            "cagr_pct": round(((equity[-1] / capital) ** (365.25 / elapsed) - 1) * 100, 4)
                        if elapsed > 0 else None,
            "max_drawdown_pct": round(drawdown * 100, 4),
            "sharpe": round(mean / std * math.sqrt(252), 4) if std else None,
            "sortino": round(mean / downside * math.sqrt(252), 4) if downside else None,
            "profit_factor": round(sum(wins) / -sum(losses), 4) if losses else None,
            "average_win_inr": round(statistics.mean(wins), 2) if wins else None,
            "average_loss_inr": round(statistics.mean(losses), 2) if losses else None,
            "expectancy_inr": round(statistics.mean(pnl), 2) if pnl else None,
            "average_holding_sessions": round(statistics.mean(
                t["holding_sessions"] for t in trades), 2) if trades else None,
            "modeled_charges_inr": round(charges, 2),
            "modeled_slippage_inr": round(slippage, 2),
            "best_month": max(periods, key=lambda x: x["return_pct"]) if periods else None,
            "worst_month": min(periods, key=lambda x: x["return_pct"]) if periods else None,
            "nifty_return_pct": round((index_end / index_start - 1) * 100, 4),
            "excess_vs_nifty_pct_points": round(net - (index_end / index_start - 1) * 100, 4),
            "final_equity_inr": round(equity[-1], 2)}


def run(record, *, first=260, last=None, capital=500_000, slippage_bps=10,
        max_hold=30, corporate_actions=(), progress=None):
    """Chronological replay. No network, credential, order or ledger access."""
    tape = ReplayTape(record)
    sessions = tape.sessions
    last = len(sessions) - 1 if last is None else last
    if not (260 <= first <= last < len(sessions)) or not (
            1_000 <= capital <= 100_000_000) or not (
            0 <= slippage_bps <= 100) or not (3 <= max_hold <= 30):
        raise BacktestError("INVALID_SWING_REPLAY_SPECIFICATION")
    feed = OfflineFeed(tape)
    day_rows = {ticker: {row["date"]: row for row in rows}
                for ticker, rows in tape.history.items()}
    positions = {}
    cash = float(capital)
    queue = []
    trades = []
    fills = []
    curve = []
    counts = Counter()
    charges = 0.0
    slippage_total = 0.0
    dividend_receivable = 0.0
    unmodeled_exposure = []
    actions_by_day = defaultdict(list)
    discontinuities = defaultdict(list)
    if not isinstance(corporate_actions, (tuple, list)):
        raise BacktestError("INVALID_CORPORATE_ACTION_EVIDENCE")
    for action in corporate_actions:
        if not isinstance(action, dict) or action.get("symbol") not in tape.history or (
                action.get("date") not in tape.session_index) or action.get("kind") not in (
                    "FACTOR", "DIVIDEND", "UNMODELED"):
            raise BacktestError("INVALID_CORPORATE_ACTION_EVIDENCE")
        actions_by_day[action["date"]].append(action)
        if action["kind"] == "FACTOR" or "demerger" in action.get("subject", "").lower():
            discontinuities[action["symbol"]].append(tape.session_index[action["date"]])

    def bar(ticker, stamp):
        row = day_rows[ticker].get(stamp)
        if row is None:
            raise BacktestError("OPEN_POSITION_OR_MEMBER_BAR_MISSING:" + ticker)
        return row

    def sell(position, qty, price, day, reason, idx, reference):
        nonlocal cash, charges, slippage_total
        ticker = position["ticker"]
        cost = fill_charges(_schedule(day), "SELL", price * qty)["total_inr"]
        allocated = position["remaining_entry_fee"] * qty / position["qty"]
        position["remaining_entry_fee"] -= allocated
        position["qty"] -= qty
        dividend = position["dividend_income_remaining"] * qty / (position["qty"] + qty)
        position["dividend_income_remaining"] -= dividend
        gross = qty * (price - position["entry_price"]) + dividend
        net = gross - allocated - cost
        cash += price * qty - cost
        charges += cost
        slippage_total += max(0, reference - price) * qty
        trades.append({"ticker": ticker, "entry_session": position["entry_session"],
                       "exit_session": day, "quantity": qty,
                       "entry_price_inr": position["entry_price"],
                       "exit_price_inr": round(price, 2),
                       "entry_fee_inr": round(allocated, 2), "exit_fee_inr": round(cost, 2),
                       "gross_pnl_inr": round(gross, 2), "net_pnl_inr": round(net, 2),
                       "dividend_income_inr": round(dividend, 2),
                       "holding_sessions": idx - position["entry_index"],
                       "reason": reason})
        fills.append({"session": day, "ticker": ticker, "side": "SELL",
                      "quantity": qty, "price_inr": round(price, 2), "reason": reason})
        counts[reason] += 1
        if position["qty"] == 0:
            del positions[ticker]

    for idx in range(first, last + 1):
        day = sessions[idx]
        stamp = day.isoformat()
        next_day = sessions[idx + 1] if idx + 1 < len(sessions) else None
        is_special = day.weekday() >= 5
        for action in actions_by_day.get(stamp, ()):
            pos = positions.get(action["symbol"])
            if pos is None:
                continue
            if action["kind"] == "DIVIDEND":
                amount = action.get("amount_per_share_inr")
                if type(amount) not in (int, float) or not 0 <= amount <= 100_000:
                    raise BacktestError("INVALID_DIVIDEND_AMOUNT")
                receipt = pos["qty"] * amount
                dividend_receivable += receipt
                pos["dividend_income_remaining"] += receipt
                counts["DIVIDEND_ENTITLEMENTS"] += 1
            elif action["kind"] == "FACTOR":
                factor = action.get("factor")
                if type(factor) not in (int, float) or not 1 < factor <= 100:
                    raise BacktestError("INVALID_CORPORATE_ACTION_FACTOR")
                new_qty = pos["qty"] * factor
                whole_qty = math.floor(new_qty + 1e-9)
                if whole_qty < 1:
                    raise BacktestError("INVALID_FACTOR_SHARE_COUNT")
                if abs(new_qty - whole_qty) > 1e-8:
                    counts["FRACTIONAL_ENTITLEMENT_UNMODELED"] += 1
                    unmodeled_exposure.append({"date": stamp,
                        "symbol": action["symbol"], "subject": action["subject"]})
                # Cost basis and all levels transform to the new share unit.
                # Fractional entitlement value is unresolved and flagged.
                realized_factor = whole_qty / pos["qty"]
                pos["qty"] = whole_qty
                for key in ("entry_price", "stop", "t1", "t2", "high_water"):
                    pos[key] /= realized_factor
                counts["POSITION_FACTOR_EVENTS"] += 1
            else:
                unmodeled_exposure.append({"date": stamp,
                    "symbol": action["symbol"], "subject": action["subject"]})
                counts["UNMODELED_POSITION_ACTIONS"] += 1
        # Exits are evaluated before new entries. Prior high-water and stop
        # are frozen before today's high, removing same-bar trailing lookahead.
        for ticker, pos in list(positions.items()):
            row = bar(ticker, stamp)
            if is_special:
                continue
            stop = max(pos["stop"], pos["high_water"] * 0.92)
            locked = _locked(row)
            if idx - pos["entry_index"] >= max_hold:
                if locked:
                    counts["LOCKED_MAX_HOLD_EXIT_UNFILLED"] += 1
                else:
                    ref = row["open"]
                    px = round(ref * (1 - slippage_bps / 10000), 2)
                    sell(pos, pos["qty"], px, stamp, "MAX_HOLD_OPEN", idx, ref)
                continue
            if row["open"] <= stop or row["low"] <= stop:
                if locked:
                    counts["LOCKED_STOP_EXIT_UNFILLED"] += 1
                else:
                    ref = min(row["open"], stop)
                    px = round(ref * (1 - slippage_bps / 10000), 2)
                    sell(pos, pos["qty"], px, stamp,
                         "STOP_GAP" if row["open"] <= stop else "STOP_FIRST", idx, ref)
                continue
            if row["high"] >= pos["t2"] and pos["partial_done"]:
                ref = pos["t2"]
                px = round(ref * (1 - slippage_bps / 10000), 2)
                sell(pos, pos["qty"], px, stamp, "TARGET_2", idx, ref)
                continue
            if row["high"] >= pos["t1"] and not pos["partial_done"]:
                ref = pos["t1"]
                qty = max(1, pos["qty"] // 2)
                px = round(ref * (1 - slippage_bps / 10000), 2)
                pos["partial_done"] = True
                sell(pos, qty, px, stamp, "PARTIAL_TARGET_1", idx, ref)
            if ticker in positions:
                pos["high_water"] = max(pos["high_water"], row["high"])

        # A source signal may enter only on its next actual NSE session.
        if not is_special:
            for signal in queue:
                ticker = signal["ticker"]
                if ticker in positions or len(positions) >= 10:
                    counts["ENTRY_POSITION_LIMIT"] += 1
                    continue
                row = day_rows[ticker].get(stamp)
                if row is None or row["volume"] <= 0:
                    counts["ENTRY_BAR_UNAVAILABLE"] += 1
                    continue
                if _locked(row):
                    counts["ENTRY_LOCKED_BAR"] += 1
                    continue
                trigger = signal["entry"]
                if row["high"] < trigger:
                    counts["ENTRY_NOT_TRIGGERED"] += 1
                    continue
                ref = max(row["open"], trigger)
                if ref > signal["close"] * 1.05:
                    counts["ENTRY_GAP_OVER_5_PCT"] += 1
                    continue
                px = round(ref * (1 + slippage_bps / 10000), 2)
                if not signal["stop"] < px < signal["t1"]:
                    counts["ENTRY_BRACKET_INVALID"] += 1
                    continue
                exposure = sum(p["qty"] * bar(p["ticker"], stamp)["close"]
                               for p in positions.values())
                equity = cash + exposure + dividend_receivable
                risk = equity * signal["effective_risk_pct"] / 100
                qty = min(signal["sizing"]["qty"],
                          int(risk // (px - signal["stop"])),
                          int(equity * 0.20 // px),
                          int(max(0, equity * 0.60 - exposure) // px),
                          int(max(0, cash - equity * 0.10) // (px * 1.002)),
                          int(row["volume"] * 0.05))
                if qty < 1:
                    counts["ENTRY_SIZING_OR_CASH"] += 1
                    continue
                fee = fill_charges(_schedule(stamp), "BUY", px * qty)["total_inr"]
                while qty > 0 and px * qty + fee > cash - equity * 0.10:
                    qty -= 1
                    if qty:
                        fee = fill_charges(_schedule(stamp), "BUY", px * qty)["total_inr"]
                if qty < 1:
                    counts["ENTRY_FEE_CASH"] += 1
                    continue
                cash -= px * qty + fee
                charges += fee
                slippage_total += max(0, px - ref) * qty
                positions[ticker] = {"ticker": ticker, "qty": qty,
                    "entry_index": idx, "entry_session": stamp,
                    "entry_price": px, "remaining_entry_fee": fee,
                    "stop": signal["stop"], "t1": signal["t1"],
                    "t2": signal["t2"], "high_water": px,
                    "partial_done": False, "dividend_income_remaining": 0.0}
                fills.append({"session": stamp, "ticker": ticker, "side": "BUY",
                              "quantity": qty, "price_inr": px,
                              "reason": signal["setup"]})
                counts["ENTRY_FILLED"] += 1
                # The next bar's low might precede a stop-buy trigger. Treat
                # an overlapping low as an adverse same-day stop, never profit.
                if row["low"] <= signal["stop"] and ticker in positions:
                    exit_ref = signal["stop"]
                    exit_px = round(exit_ref * (1 - slippage_bps / 10000), 2)
                    sell(positions[ticker], qty, exit_px, stamp,
                         "AMBIGUOUS_ENTRY_DAY_STOP", idx, exit_ref)
            queue = []
        elif queue:
            counts["ENTRY_SKIPPED_SPECIAL_SESSION"] += len(queue)
            queue = []

        marked = cash + dividend_receivable + sum(
            p["qty"] * bar(ticker, stamp)["close"]
            for ticker, p in positions.items())
        curve.append({"session": stamp, "equity_inr": round(marked, 2),
                      "cash_inr": round(cash, 2), "open_positions": len(positions)})

        if next_day is not None and idx < last and not is_special:
            # Decision before the next session's open; data access remains
            # pinned to the completed current session throughout this call.
            feed.set_session(day)
            clock = datetime.combine(next_day, time(8, 0), IST)
            members = [ticker for ticker in tape.members_at(day)
                       if not any(0 <= idx - event_idx < 260
                                  for event_idx in discontinuities[ticker])]
            counts["ACTION_WARMUP_MEMBER_DAYS_SKIPPED"] += (
                len(tape.members_at(day)) - len(members))
            result = swing_scan.screen_swing(members,
                manager=feed, history_fetcher=feed.history, now=clock,
                as_of=day, capital=capital, max_signals=5,
                held_tickers=list(positions))
            if result["status"] not in ("SCANNED", "RISK_OFF"):
                raise BacktestError("SOURCE_SCREEN_BLOCKED:" + result["status"])
            queue = result["signals"] if result["status"] == "SCANNED" else []
            counts["SOURCE_SIGNALS"] += len(queue)
            counts["SOURCE_RISK_OFF_DAYS"] += result["status"] == "RISK_OFF"
            counts["SOURCE_SKIPPED_SYMBOL_DAYS"] += len(result["skipped"])
        if progress and (idx - first + 1) % 25 == 0:
            progress(idx - first + 1, last - first + 1, len(trades))

    index_start = bar("^NSEI", sessions[first].isoformat())["close"]
    index_end = bar("^NSEI", sessions[last].isoformat())["close"]
    metrics = _metrics(curve, trades, capital, index_start, index_end,
                       charges, slippage_total)
    blockers = list(tape.audit_failures) + [
        "HISTORICAL_FIRST_PUBLICATION_UNVERIFIED",
        "INTRADAY_STOP_TARGET_SEQUENCE_UNOBSERVED",
        "EXCHANGE_PRICE_BANDS_AND_FILL_QUEUE_UNVERIFIED",
        "HISTORICAL_BROKER_FEES_AND_CORPORATE_DISTRIBUTIONS_UNVERIFIED"]
    if positions:
        blockers.append("OPEN_POSITIONS_NOT_REALIZED_AT_END")
    if unmodeled_exposure:
        blockers.append("UNMODELED_CORPORATE_ACTION_WHILE_HELD")
    if any(p["qty"] > 0 and last - p["entry_index"] > max_hold for p in positions.values()):
        blockers.append("LOCKED_BAR_PREVENTED_MAX_HOLD_EXIT")
    return {"schema": 1, "strategy": "swing", "status": "COMPLETE_UNCERTIFIED",
            "acceptance": "NOT_ACCEPTED", "paper_only": True,
            "orders_possible": False, "source_sha256": tape.digest,
            "source_revision": "7e3443bc00fb8f0639406dcfcf4e4e39a08968bb",
            "start_session": sessions[first].isoformat(),
            "end_session": sessions[last].isoformat(),
            "execution_policy": "NEXT_SESSION_STOP_BUY_OHLC_STOP_FIRST_PARTIAL_T1_T2_TRAIL_8PCT_MAX30",
            "metrics": metrics, "counts": dict(counts),
            "dividend_receivable_inr": round(dividend_receivable, 2),
            "unmodeled_action_exposure": unmodeled_exposure,
            "trades": trades, "fills": fills, "equity_curve": curve,
            "open_positions": list(positions.values()),
            "acceptance_blockers": sorted(set(blockers))}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline uncertified swing OHLC research")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--first", type=int, default=260)
    parser.add_argument("--last", type=int)
    parser.add_argument("--slippage-bps", type=float, default=10)
    parser.add_argument("--actions", help="Normalized saved NSE action audit JSON")
    args = parser.parse_args(argv)
    source = Path(args.input)
    if not source.is_file() or source.is_symlink() or source.stat().st_size > 8_000_000:
        raise BacktestError("TAPE_UNAVAILABLE_OR_OVERSIZED")
    record = json.loads(source.read_text(encoding="utf-8"))
    actions = ()
    if args.actions:
        action_path = Path(args.actions)
        if not action_path.is_file() or action_path.is_symlink() or (
                action_path.stat().st_size > 1_000_000):
            raise BacktestError("CORPORATE_ACTION_FILE_UNAVAILABLE")
        actions = json.loads(action_path.read_text(encoding="utf-8"))
    report = run(record, first=args.first, last=args.last,
                 slippage_bps=args.slippage_bps, corporate_actions=actions,
                 progress=lambda n, total, trades: print(
                     f"processed {n}/{total} sessions, {trades} trade slices", flush=True))
    dest = Path(args.out)
    if dest.suffix != ".json" or dest.is_symlink() or any(
            part in (".git", "secrets", "settings") for part in dest.parts):
        raise BacktestError("UNSAFE_REPORT_OUTPUT")
    dest.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"status": report["status"],
                      "acceptance": report["acceptance"],
                      "trades": report["metrics"]["trades"],
                      "out": str(dest)}))


if __name__ == "__main__":
    main()
