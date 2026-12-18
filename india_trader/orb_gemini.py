"""Versioned Gemini intraday ORB v1 rules, separate from legacy midpoint ORB.

Pure deterministic rules for the shared NSE 500 paper scanner, local broker
and protector. No order routing; no live trades. A missing historical candle,
exchange session, scheduled event or broker proof never becomes a green entry.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from statistics import median

from .auto_paper_broker import dec, money
from .core import IST
from .strategy_contracts import CANDIDATES

PROFILE = CANDIDATES["intraday"]
START = time(9, 35)
LAST_SIGNAL = time(13, 30)
LAST_FILL = time(13, 35)
REGULAR_OPEN = time(9, 15)
FLAT = time(15, 5)
MIN_PRICE = Decimal("100")
TURNOVER = Decimal("500000000")  # Rs 50 crore median over 20 prior sessions.
VOLUME = Decimal("500000")
MIN_RVOL = Decimal("1.5")
SPREAD_PCT = Decimal(".12")
MIN_STOP_PCT, MAX_STOP_PCT = Decimal(".006"), Decimal(".02")
MAX_TRADE_RISK, MAX_DAILY_LOSS = Decimal(".005"), Decimal(".015")
MAX_SLOTS, MAX_SECTOR_NAMES = 2, 1
MAX_POSITION_VALUE = Decimal(".25")


class ORBGeminiError(ValueError):
    pass


def _time(raw):
    try:
        stamp = datetime.fromisoformat(str(raw))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("NAIVE")
        return stamp.astimezone(IST)
    except (TypeError, ValueError) as exc:
        raise ORBGeminiError("ORB_BAR_TIMESTAMP_UNVERIFIED") from exc


def _history(doc, as_of, minimum=21, *, require_volume=True):
    if (not isinstance(doc, dict) or
            doc.get("provider") not in ("UPSTOX", "FYERS", "NSE") or
            not isinstance(doc.get("bars"), list) or
            len(doc["bars"]) < minimum):
        raise ORBGeminiError("ORB_OFFICIAL_DAILY_HISTORY_UNAVAILABLE")
    rows = [row for row in doc["bars"] if isinstance(row, dict)]
    if len(rows) != len(doc["bars"]):
        raise ORBGeminiError("ORB_MALFORMED_DAILY_BAR")
    finished = []
    for bar in rows:
        try:
            day = date.fromisoformat(bar["date"])
            values = [dec(bar[k]) for k in ("open", "high", "low", "close")]
            values.append(dec(bar["volume"]) if require_volume else
                          dec(bar.get("volume") or 0))
        except (ValueError, TypeError, KeyError) as exc:
            raise ORBGeminiError("ORB_DAILY_PRICE_PROOF_INVALID") from exc
        opening, high, low, close, vol = values
        if (min(opening, high, low, close) <= 0 or
                low > min(opening, close) or high < max(opening, close)
                or (require_volume and vol <= 0) or
                not all(x.is_finite() for x in values)):
            raise ORBGeminiError("ORB_DAILY_OHLCV_INVALID")
        if day <= as_of:
            finished.append((day, opening, high, low, close, vol))
    if len(finished) < minimum or finished[-1][0] != as_of or (
            any(finished[i][0] >= finished[i+1][0]
                for i in range(len(finished)-1))):
        raise ORBGeminiError("ORB_DAILY_HISTORY_SESSION_ALIGNMENT_FAILED")
    return finished


def benchmark(day, index, vix):
    index_rows = _history(index, day, 51, require_volume=False)
    vol_rows = _history(vix, day, 1, require_volume=False)
    close = index_rows[-1][4]
    sma50 = sum((x[4] for x in index_rows[-50:]), Decimal(0)) / 50
    vix_latest = vol_rows[-1][4]
    if not 12 <= vix_latest <= 24 or close <= sma50:
        raise ORBGeminiError("ORB_NIFTY500_TREND_OR_VIX_OUTSIDE_LIMIT")
    return {"as_of": day.isoformat(), "nifty500_close": float(close),
            "nifty500_sma50": float(sma50),
            "last_51_sessions": [row[0].isoformat()
                                 for row in index_rows[-51:]],
            "vix": float(vix_latest), "provider": "UPSTOX"}


def daily_candidate(ticker, doc, as_of, audit, event,
                    *, expected_sessions=None):
    """Return rank evidence for exactly one official Nifty 500 stock."""
    from .positional_evidence_recovery import normalized_history_for_orb
    provider_mark_check = None
    if isinstance(doc, dict) and isinstance(doc.get('bars'), list):
        normalized, provider_mark_check = normalized_history_for_orb(
            ticker, doc['bars'], as_of, audit, provider=doc.get('provider'))
        doc = {**doc, 'bars': normalized}
    rows = _history(doc, as_of, 51)
    if expected_sessions is not None and [
            row[0].isoformat() for row in rows[-51:]] != list(
                expected_sessions):
        raise ORBGeminiError("ORB_DAILY_STOCK_BENCHMARK_SESSION_MISMATCH")
    closes = [r[4] for r in rows]
    previous = rows[-1]
    close, vol = previous[4], previous[5]
    sma50 = sum(closes[-50:], Decimal(0)) / 50
    before = rows[-21:-1]
    avg_vol = sum((r[5] for r in before), Decimal(0)) / 20
    turnover = median([r[4]*r[5] for r in rows[-20:]])
    if (close < MIN_PRICE or close <= sma50 or
            turnover < TURNOVER or avg_vol < VOLUME):
        raise ORBGeminiError("ORB_STOCK_PRICE_TREND_OR_LIQUIDITY_EXCLUSION")
    if (not isinstance(audit, dict) or
            audit.get("as_of") != as_of.isoformat() or
            audit.get("adjusted_prices_verified") is not True or
            audit.get("surveillance_verified") is not True or
            audit.get("circuit_history_verified") is not True or
            audit.get("asm_stage") != 0 or audit.get("gsm_stage") != 0 or
            audit.get("t2t") is not False or
            type(audit.get("circuit_hits_120")) is not int or
            not 0 <= audit["circuit_hits_120"] < 6 or
            type(audit.get("circuit_hits_5")) is not int or
            audit["circuit_hits_5"] != 0 or
            not isinstance(audit.get("sector"), str) or
            len(audit["sector"].strip()) < 2):
        raise ORBGeminiError("ORB_DATED_NSE_ELIGIBILITY_UNVERIFIED")
    if not isinstance(event, dict) or event.get("clear") is not True:
        raise ORBGeminiError("ORB_FUTURE_EVENTS_UNVERIFIED_OR_BLOCKED")
    candidate = {
        "ticker": ticker, "as_of": as_of.isoformat(),
        "sector": audit["sector"],
        "prev_close": float(close), "stock_sma50": float(sma50),
        "median_turnover_inr": float(turnover),
        "average_volume_20": float(avg_vol),
        "prior_day_relative_volume": float(vol / avg_vol),
        "nse_event_clear": True, "orders_possible": False,
        "strategy_version": PROFILE,
    }
    if provider_mark_check is not None:
        candidate["provider_mark_check"] = provider_mark_check
    return candidate


def validate_nightly(market, selection):
    """Replay the same numeric Nifty500/VIX/stock/volume gates at final entry.

    An upstream scan's boolean "READY" can never replace the exact
    previous-session prices, participation and benchmark figures.
    """
    if (not isinstance(market, dict) or
            not isinstance(selection, dict) or
            market.get("provider") != "UPSTOX" or
            not isinstance(market.get("last_51_sessions"), list) or
            len(market["last_51_sessions"]) != 51 or
            market["last_51_sessions"][-1] != selection.get("as_of") or
            len(set(market["last_51_sessions"])) != 51 or
            market["last_51_sessions"] != sorted(
                market["last_51_sessions"]) or
            selection.get("strategy_version") != PROFILE or
            selection.get("nse_event_clear") is not True or
            not isinstance(selection.get("sector"), str) or
            len(selection["sector"].strip()) < 2):
        raise ORBGeminiError("ORB_EOD_PROVENANCE_NOT_VERIFIED")
    try:
        index = dec(market["nifty500_close"])
        index_ma = dec(market["nifty500_sma50"])
        vix = dec(market["vix"])
        close = dec(selection["prev_close"])
        ma = dec(selection["stock_sma50"])
        turnover = dec(selection["median_turnover_inr"])
        vol = dec(selection["average_volume_20"])
        rvol = dec(selection["prior_day_relative_volume"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ORBGeminiError("ORB_EOD_METRIC_MISSING") from exc
    if (index <= index_ma or not Decimal(12) <= vix <= Decimal(24)
            or close < MIN_PRICE or close <= ma or
            turnover < TURNOVER or vol < VOLUME or rvol <= 0):
        raise ORBGeminiError("ORB_DAILY_STOCK_NIFTY500_VIX_VOLUME_GATE_FAILED")
    return {"source_status": "DAILY_GATES_RECHECKED", "paper_only": True}


def _minutes(bars, now):
    """Exact completed five-minute NSE cash bars, including previous sessions."""
    if not isinstance(bars, (list, tuple)) or not bars:
        raise ORBGeminiError("ORB_FIVE_MINUTE_HISTORY_MISSING")
    result = []
    for row in bars:
        if not isinstance(row, dict):
            raise ORBGeminiError("ORB_5M_ROW_INVALID")
        at = _time(row.get("timestamp", row.get("time")))
        try:
            opening, high, low, close, vol = (
                dec(row[k]) for k in ("open", "high", "low", "close", "volume"))
        except (ValueError, TypeError, KeyError) as exc:
            raise ORBGeminiError("ORB_5M_OHLCV_INVALID") from exc
        if (min(opening, low, high, close) <= 0 or
                low > min(opening, close) or high < max(opening, close)
                or vol <= 0):
            raise ORBGeminiError("ORB_5M_OHLCV_INVALID")
        if at + timedelta(minutes=5) <= now:
            result.append({
                "at": at, "open": opening, "high": high,
                "low": low, "close": close, "volume": vol})
    if any(result[i]["at"] >= result[i+1]["at"]
           for i in range(len(result)-1)):
        raise ORBGeminiError("ORB_DUPLICATE_OR_UNORDERED_5M_CANDLE")
    return result


def atr14(completed, signal_at):
    """14 completed true ranges, including *previous session* 5m bars."""
    history = [row for row in completed if row["at"] <= signal_at]
    if len(history) < 15:
        raise ORBGeminiError("ORB_ATR14_PREVIOUS_SESSION_WARMUP_REQUIRED")
    window = history[-15:]
    out = []
    for previous, row in zip(window, window[1:]):
        tr = max(row["high"]-row["low"],
                 abs(row["high"]-previous["close"]),
                 abs(row["low"]-previous["close"]))
        out.append(tr)
    return sum(out, Decimal(0)) / 14


def first_signal(bars, now, *, session_normal, previously_signalled=False):
    """Find first volume-qualified (not first price-only) completed ORB."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ORBGeminiError("ORB_CLOCK_UNVERIFIED")
    clock = now.astimezone(IST)
    if (not session_normal or clock.date().weekday() >= 5 or
            previously_signalled):
        raise ORBGeminiError("ORB_NORMAL_SESSION_OR_ONCE_PER_DAY_REQUIRED")
    completed = _minutes(bars, clock)
    today = [r for r in completed if r["at"].date() == clock.date()]
    expected = datetime.combine(clock.date(), REGULAR_OPEN, IST)
    if len(today) < 4 or any(
            candle["at"] != expected+timedelta(minutes=i*5)
            for i, candle in enumerate(today)):
        # No missing 09:30 or intermediate cash candle may silently turn a
        # later bar into the "first" eligible breakout.
        raise ORBGeminiError("ORB_COMPLETED_SESSION_5M_BAR_GAP")
    if [x["at"] for x in today[:3]] != [
            expected+timedelta(minutes=i*5) for i in range(3)]:
        raise ORBGeminiError("ORB_OPENING_THREE_BARS_MISSING")
    opening, opening_high, opening_low = today[:3], max(
        r["high"] for r in today[:3]), min(r["low"] for r in today[:3])
    average = sum((r["volume"] for r in opening), Decimal(0)) / 3
    for row in today[3:]:
        bar_end = row["at"] + timedelta(minutes=5)
        if bar_end.time() < START:
            continue
        if bar_end.time() > LAST_SIGNAL:
            break
        if row["close"] <= opening_high:
            continue
        if row["volume"] < MIN_RVOL * average:
            continue
        atr = atr14(completed, row["at"])
        stop = max(opening_low * Decimal(".998"),
                   row["close"] - Decimal("1.5")*atr)
        fraction = (row["close"] - stop) / row["close"]
        if not MIN_STOP_PCT <= fraction <= MAX_STOP_PCT:
            continue
        return {
            "at": row["at"].isoformat(),
            "trigger_at": bar_end.isoformat(),
            "or_high": float(opening_high),
            "or_low": float(opening_low),
            "session_open_price": float(opening[0]["open"]),
            "signal_close": float(row["close"]),
            "atr14_5m": float(atr), "stop_inr": float(money(stop)),
            "volume_multiple": float(row["volume"]/average),
            "expires_at": min(
                bar_end + timedelta(minutes=5),
                datetime.combine(clock.date(), LAST_FILL, IST)).isoformat(),
            "strategy_version": PROFILE,
        }
    raise ORBGeminiError("ORB_NO_QUALIFIED_FRESH_BREAKOUT")


def entry_quote(quote, *, now, expected, previous_close,
                opening_price, verified_normal, spread_limit=SPREAD_PCT):
    if (not verified_normal or now.tzinfo is None or
            now.utcoffset() is None or
            not START <= now.astimezone(IST).time() < LAST_FILL):
        raise ORBGeminiError("ORB_ENTRY_OUTSIDE_NORMAL_0935_1335")
    if (not isinstance(quote, dict) or
            quote.get("ticker") != expected or
            quote.get("provider") not in ("UPSTOX", "FYERS") or
            quote.get("entry_ready") is not True):
        raise ORBGeminiError("ORB_BROKER_QUOTE_UNVERIFIED")
    seen = _time(quote.get("time"))
    age = (now - seen).total_seconds()
    if not 0 <= age <= 10:
        raise ORBGeminiError("ORB_QUOTE_MORE_THAN_TEN_SECONDS_OLD")
    bid, ask, price = (dec(quote[k]) for k in ("bid", "ask", "price"))
    if bid <= 0 or ask < bid or price <= 0 or (
            abs(price / ((ask+bid)/2)-1) > Decimal(".02")):
        raise ORBGeminiError("ORB_BOOK_UNVERIFIED")
    spread = (ask-bid)*100/((ask+bid)/2)
    if spread > dec(spread_limit):
        raise ORBGeminiError("ORB_SPREAD_OVER_12BPS")
    # The report constrains the 09:15 *opening gap*, not the later
    # profitable breakout quote. Using the current LAST as a proxy would
    # incorrectly reject a breakout that rose beyond +2% after opening.
    opened = dec(opening_price)
    if opened <= 0:
        raise ORBGeminiError("ORB_OFFICIAL_OPEN_UNVERIFIED")
    gap = (opened/dec(previous_close)-1)*100
    if not Decimal("-.5") <= gap <= Decimal("2"):
        raise ORBGeminiError("ORB_OPENING_GAP_OUTSIDE_BAND")
    return {"price": price, "ask": ask, "bid": bid,
            "gap_pct": gap, "spread_pct": spread}


def actual_bracket(fill_price, stop):
    """Freeze the initial stop and calculate 2R from the actual fill."""
    px, base = dec(fill_price), dec(stop)
    if not 0 < base < px:
        raise ORBGeminiError("ORB_FILL_STOP_INVALID")
    ratio = (px-base)/px
    if not MIN_STOP_PCT <= ratio <= MAX_STOP_PCT:
        raise ORBGeminiError("ORB_ACTUAL_FILL_STOP_NOT_0_6_TO_2_PCT")
    target = money(px+Decimal(2)*(px-base))
    return base, target, money(px-base)


def trailing(position, quote, completed_five, *,
             exit_fee_per_share=0):
    """Cumulative 1.2R cost-aware breakeven +1.5R two-completed-low trail.

    No return based on incomplete candles and no lowering previous stop.
    """
    if (position.get("strategy_version") != PROFILE or
            position.get("exit_mode") != "ORB_GEMINI_R_MILESTONES"):
        raise ORBGeminiError("ORB_TRAILING_WRONG_VERSION")
    anchor = dec(position["initial_fill_inr"])
    r = dec(position["initial_risk_inr"])
    if anchor <= 0 or r <= 0:
        raise ORBGeminiError("ORB_INITIAL_R_UNKNOWN")
    px = dec(quote["price"])
    high = max(dec(position.get("high_water_inr", anchor)), px)
    stop = max(dec(position["stop_inr"]),
               dec(position["trailing_stop_inr"]))
    if high >= anchor + Decimal("1.2")*r:
        fees = dec(position.get("entry_fees_inr", 0))
        qty = position["quantity"]
        if type(qty) is not int or qty < 1:
            raise ORBGeminiError("ORB_TRAILING_SHARES_UNKNOWN")
        # A partial second fill changes the actual average cost. A
        # breakeven level based only on the first fill can leave the
        # combined holding below cost after fees.
        actual_basis = dec(position.get("average_cost_inr", anchor))
        exit_cost = dec(exit_fee_per_share)
        if actual_basis <= 0 or fees < 0 or exit_cost < 0:
            raise ORBGeminiError("ORB_BREAKEVEN_COST_PROOF_INVALID")
        cost = actual_basis + (fees / qty) + exit_cost
        stop = max(stop, money(cost))
    missing_two_bar_evidence = False
    if high >= anchor + Decimal("1.5")*r:
        if (not isinstance(completed_five, (list, tuple)) or
                len(completed_five) < 2):
            # Do not discard a verified +1.2R breakeven improvement merely
            # because two completed bars for the next tier are unavailable.
            missing_two_bar_evidence = True
        else:
            lows = [dec(row["low"]) for row in completed_five[-2:]]
            if min(lows) <= 0:
                raise ORBGeminiError("ORB_FIVE_MIN_LOW_INVALID")
            stop = max(stop, money(min(lows)))
    return {"trailing_stop_inr": float(stop),
            "high_water_inr": float(money(high)),
            "r_multiple": float((high-anchor)/r),
            "two_completed_five_min_lows_missing": missing_two_bar_evidence,
            "exit_mode": "ORB_GEMINI_R_MILESTONES"}


def risk_room(state, order, now, price, fee_budget=0, *, cost_schedule=None):
    """Recheck actual marked equity/one-sector/one-name/1.5% daily loss.

    All positions and pending BUYs, including legacy, consume slots and cash.
    Marks must be fresh enough for new BUY admission; SELLs never use this.
    """
    if (order.get("side") != "BUY" or
            order.get("strategy_version") != PROFILE or
            state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False or
            state.get("active_strategy_version") != PROFILE or
            now.tzinfo is None or now.utcoffset() is None):
        raise ORBGeminiError("ORB_FILL_VERSION_OR_PAPER_IDENTITY_INVALID")
    cash, px, charges = (dec(state["cash_inr"]),
                         dec(price), dec(fee_budget))
    if px <= 0 or charges < 0:
        raise ORBGeminiError("ORB_FILL_PRICE_OR_CHARGE_INVALID")
    holdings = state.get("positions", ())
    marks = state.get("last_marks", {})
    if not isinstance(marks, dict):
        raise ORBGeminiError("ORB_HOLDING_MARKS_UNAVAILABLE")
    held_value = held_sector = own_value = Decimal(0)
    names, sectors = set(), set()
    unrealized = Decimal(0)
    for p in holdings:
        name = p["ticker"]
        if name in names:
            raise ORBGeminiError("ORB_DUPLICATE_POSITION")
        if (not isinstance(p.get("sector"), str) or
                len(p["sector"].strip()) < 2):
            raise ORBGeminiError("ORB_EXISTING_HOLDING_SECTOR_UNVERIFIED")
        names.add(name)
        # A continuation fill consumes the same ticker/sector slot as its
        # existing holding. Only other holdings can conflict by sector.
        if name != order["ticker"]:
            sectors.add(p["sector"])
        mark = marks.get(name)
        if not isinstance(mark, dict):
            raise ORBGeminiError("ORB_MARK_MISSING")
        at = _time(mark["at"])
        if not 0 <= (now - at).total_seconds() <= 30 or (
                mark.get("provider") not in ("UPSTOX", "FYERS")):
            raise ORBGeminiError("ORB_MARK_UNVERIFIED_OR_STALE")
        value = dec(mark["price_inr"]) * p["quantity"]
        held_value += value
        # Intraday drawdown is combined REALIZED+UNREALIZED NET. A gross
        # mark can conceal losses after already-paid BUY fees and an
        # executable SELL's tax/broker charges. Fees reduce risk room.
        unrealized += ((dec(mark["price_inr"]) -
                        dec(p["average_cost_inr"])) * p["quantity"] -
                       dec(p.get("entry_fees_inr", 0)))
        if cost_schedule is not None:
            from .stage5_paper_fee_bridge import anticipated_fees
            pending_exit = next((
                o for o in state["orders"] if
                o.get("ticker") == name and o.get("side") == "SELL"
                and o.get("status") in ("PENDING", "PARTIAL")), None)
            unrealized -= dec(anticipated_fees(
                state, "intraday", p["strategy_version"], "SELL",
                name, p["quantity"], mark["price_inr"], now,
                cost_schedule, existing_order=pending_exit)["total_inr"])
        if p.get("sector") == order["sector"]:
            held_sector += value
        if name == order["ticker"]:
            if (p.get("strategy_version") != PROFILE or
                    p.get("signal_id") != order.get("signal_id")):
                raise ORBGeminiError("ORB_CROSS_PROFILE_PARTIAL_FILL")
            if p["sector"] != order["sector"]:
                raise ORBGeminiError("ORB_PARTIAL_FILL_SECTOR_MISMATCH")
            own_value += value
    pending = [o for o in state["orders"] if o.get("side") == "BUY"
               and o.get("status") in ("PENDING", "PARTIAL")
               and o.get("id") != order["id"]]
    if any(not isinstance(o.get("sector"), str) or
           len(o["sector"].strip()) < 2 for o in pending):
        raise ORBGeminiError("ORB_OTHER_PENDING_SECTOR_UNVERIFIED")
    names.update(o["ticker"] for o in pending)
    sectors.update(o["sector"] for o in pending)
    day = now.astimezone(IST).date().isoformat()
    if any(o["ticker"] == order["ticker"] and
           o.get("side") == "BUY" and
           o.get("submitted_at", "")[:10] == day and
           o["id"] != order["id"] for o in state["orders"]):
        return 0, "ORB_ONE_BUY_PER_TICKER_DAY"
    if (len(names | {order["ticker"]}) > MAX_SLOTS or
            order["sector"] in sectors or
            not isinstance(order.get("sector"), str) or
            len(order["sector"].strip()) < 2):
        return 0, "ORB_SLOT_OR_ONE_SECTOR_RULE"
    pending_value = sum((
        dec(o["max_fill_price_inr"])*(o["quantity"]-o["filled_quantity"])
        for o in pending), Decimal(0))
    equity = cash + held_value - charges
    if equity <= 0:
        raise ORBGeminiError("ORB_ACCOUNT_EQUITY_UNVERIFIED")
    daily_realized = sum((
        dec(t["net_pnl_inr"]) for t in state.get("trades", ())
        if t["closed_at"][:10] == day), Decimal(0))
    if daily_realized + unrealized <= -MAX_DAILY_LOSS*equity:
        return 0, "ORB_COMBINED_DAILY_DRAWDOWN_LIMIT"
    room = min(
        MAX_POSITION_VALUE*equity-own_value,
        Decimal(".985")*equity-held_value-pending_value,
        cash-pending_value-charges)
    per_r = px-dec(order["stop_inr"])
    if per_r <= 0:
        raise ORBGeminiError("ORB_FILL_STOP_BREACHED")
    risk = MAX_TRADE_RISK*equity - dec(order.get("filled_risk_inr", 0))
    pending_risk = sum(
        (dec(o.get("risk_cap_inr", 0)) - dec(o.get("filled_risk_inr", 0)))
        for o in pending)
    combined_cap = MAX_DAILY_LOSS*equity - max(
        Decimal(0), -(daily_realized+unrealized)) - pending_risk
    risk = min(risk, combined_cap)
    shares = min(
        int(max(Decimal(0), room/px).to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0), (risk-charges)/per_r)
            .to_integral_value(rounding=ROUND_FLOOR)))
    if shares < 1:
        return 0, "ORB_INSUFFICIENT_CASH_OR_0_5PCT_RISK"
    return shares, "READY"
