"""Stage 5 strict chronological baseline-vs-Gemini shared-capital replay.

Consumes independently generated, timestamped strategy decision/fill evidence.
Never invents 09:20, 10:00, or 5-minute fills from EOD candles. Does not
generate signals, change paper accounts, optimize parameters or route orders.
A retrospective tape is NOT equivalent to audited point-in-time data.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
import math
import statistics

from .core import IST
from .strategy_contracts import CANDIDATES, LEGACY
from .gemini_costs_stage5 import D, rup, apply_fill, CostEvidenceError, POLICY

VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
HORIZONS = ("intraday", "swing", "positional")
STRESSES_BPS = (0, 15, 30, 50)
PAPER_ONLY = "PAPER_ONLY"


class ReplayError(ValueError):
    pass


def _fail(message):
    raise ReplayError(message)


def _day(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (ValueError, TypeError, AttributeError):
        pass
    _fail("INVALID_SESSION_DATE")


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            return parsed.astimezone(IST)
    except (TypeError, ValueError):
        pass
    _fail("INVALID_TIMESTAMP_OR_TIMEZONE")


def _digest(value):
    try:
        data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf8")
    except (ValueError, TypeError) as exc:
        raise ReplayError("NONCANONICAL_EVIDENCE") from exc
    return hashlib.sha256(data).hexdigest()


def _numbers(value):
    number = D(value)
    if number <= 0:
        _fail("INVALID_NONPOSITIVE_VALUE")
    return number


class Evidence:
    def __init__(self, tape):
        if (not isinstance(tape, dict) or tape.get("schema") != 1 or
                tape.get("mode") != PAPER_ONLY or
                tape.get("membership_policy") != "POINT_IN_TIME_OBSERVED" or
                tape.get("price_policy") != "CORPORATE_ACTION_ADJUSTMENT_AUDITED" or
                set(tape.get("profiles", {})) != {"baseline", "gemini"}):
            _fail("UNVERIFIED_OR_UNSUPPORTED_STAGE5_TAPE")
        self.tape = tape
        self.digest = _digest(tape)
        self.capture = _stamp(tape["captured_at"])
        self.capital = rup(_numbers(tape["capital_inr"]))
        if not 1000 <= self.capital <= 100000000:
            _fail("CAPITAL_OUTSIDE_PAPER_REPLAY_RANGE")
        allocation = tape.get("sleeves")
        if not isinstance(allocation, dict) or set(allocation) != set(HORIZONS):
            _fail("EXPLICIT_SHARED_SLEEVES_REQUIRED")
        self.sleeves = {h: rup(_numbers(allocation[h])) for h in HORIZONS}
        if sum(self.sleeves.values()) != self.capital:
            _fail("SLEEVES_MUST_SUM_TO_SHARED_CAPITAL")
        rows = tape.get("sessions")
        if not isinstance(rows, list) or len(rows) < 2:
            _fail("CHRONOLOGICAL_SESSIONS_REQUIRED")
        self.sessions = {}
        for item in rows:
            if not isinstance(item, dict):
                _fail("BAD_SESSION_RECORD")
            day = _day(item["date"])
            if day in self.sessions or (self.sessions and day <= list(self.sessions)[-1]):
                _fail("UNSORTED_OR_DUPLICATE_SESSIONS")
            if day > self.capture.date() or item.get("session_kind") != "NORMAL":
                _fail("SESSION_NOT_HISTORICALLY_VERIFIED_NORMAL")
            if not isinstance(item.get("marks"), dict):
                _fail("MISSING_ADJUSTED_EOD_MARK_EVIDENCE")
            # F04: old tapes may include an end-of-session pending-reserve
            # summary. Retain it only as optional descriptive provenance,
            # never as spendable cash or a historical BUY-time assumption.
            if ("pending_buy_reservations_inr" in item and
                    D(item["pending_buy_reservations_inr"]) < 0):
                _fail("INVALID_DESCRIPTIVE_EOD_PENDING_RESERVATIONS")
            _numbers(item["nifty500_tri"])
            for symbol, point in item["marks"].items():
                if (not symbol.endswith(".NS") or
                        not isinstance(point, dict) or
                        point.get("adjustment_verified") is not True or
                        len(str(point.get("source_sha256", ""))) != 64 or
                        _stamp(point["as_of"]).date() != day or
                        _numbers(point["close_inr"]) <= 0):
                    _fail("EOD_MARK_OR_CORPORATE_ACTION_UNVERIFIED")
            self.sessions[day] = item
        self.trading_calendar = None
        # F09: a pair of observed endpoints is never proof of uninterrupted
        # cash-session coverage. A separately sourced expected-session
        # calendar is REQUIRED to claim a structurally complete window.
        cal = tape.get("trading_calendar")
        if cal is not None:
            if (not isinstance(cal, dict) or
                    set(cal) != {"source", "source_sha256",
                                 "verified_from", "verified_through",
                                 "sessions"} or
                    cal["source"] != "NSE_CASH_OFFICIAL_CALENDAR_ARCHIVE" or
                    not isinstance(cal["source_sha256"], str) or
                    len(cal["source_sha256"]) != 64 or
                    not isinstance(cal["sessions"], list)):
                _fail("INVALID_EXPECTED_TRADING_CALENDAR_SOURCE")
            start, end = _day(cal["verified_from"]), _day(cal["verified_through"])
            dates = cal["sessions"]
            if (start > end or not dates or dates != sorted(set(dates)) or
                    any(not start <= _day(x) <= end for x in dates)):
                _fail("EXPECTED_TRADING_SESSIONS_OUTSIDE_ATTESTED_WINDOW")
            # Sessions in this replay must have verified NORMAL boundaries;
            # special trading days need their own fill/session model.
            if any(day.isoformat() not in dates for day in self.sessions):
                _fail("REPLAY_SESSIONS_ABSENT_FROM_EXPECTED_NSE_CALENDAR")
            self.trading_calendar = cal
        self.events = tape.get("membership_snapshots")
        if not isinstance(self.events, list) or not self.events:
            _fail("MISSING_POINT_IN_TIME_MEMBERSHIP")
        last = None
        for entry in self.events:
            observed = _stamp(entry["observed_at"])
            effective = _day(entry["effective_date"])
            members = entry["members"]
            if (observed > self.capture or (last is not None and observed <= last) or
                    not isinstance(members, list) or
                    members != sorted(set(members)) or
                    not 500 <= len(members) <= 510 or
                    any(not s.endswith(".NS") for s in members) or
                    len(str(entry.get("source_sha256", ""))) != 64):
                _fail("PIT_MEMBERSHIP_SOURCE_OR_CHRONOLOGY_INVALID")
            last = observed
        self.review_evidence = tape.get("independent_audit", {})
        # Audit acknowledgements must come from actual source review; a
        # self-asserted boolean in an uploaded tape cannot certify itself.
        self.warnings = [
            "PIT_INDEX_MEMBERSHIP_REQUIRES_INDEPENDENT_SOURCE_AUDIT",
            "CORPORATE_ACTION_AND_MARKS_REQUIRE_INDEPENDENT_SOURCE_AUDIT",
            "EXECUTION_LEVEL1_AND_BROKER_COST_REQUIRE_INDEPENDENT_AUDIT",
            "2026_TARIFF_APPLIED_RETROSPECTIVELY_FOR_PRE_2026_SESSIONS",
        ]

    def members_at(self, when):
        possible = [r for r in self.events
                    if _stamp(r["observed_at"]) <= when and
                    _day(r["effective_date"]) <= when.date()]
        if not possible:
            _fail("NO_PIT_MEMBERSHIP_KNOWN_BEFORE_DECISION")
        return frozenset(possible[-1]["members"])

    def validated_fills(self, label):
        raw = self.tape["profiles"][label]
        if not isinstance(raw, list):
            _fail("PROFILE_FILLS_NOT_LIST")
        result = []
        ids = set()
        for row in raw:
            if not isinstance(row, dict) or row.get("mode") != PAPER_ONLY:
                _fail("NON_PAPER_REPLAY_EVENT")
            required = ("fill_id", "order_id", "ticker", "product", "side",
                        "timestamp", "quantity", "price_inr", "horizon",
                        "strategy_version", "decision_at", "signal_at",
                        "signal_session", "sector", "quote_at", "bid_inr",
                        "ask_inr", "quote_provider", "quote_source_sha256",
                        "execution_evidence", "mode")
            if any(k not in row for k in required):
                _fail("MISSING_STRATEGY_OR_EXECUTION_PROVENANCE")
            if (not isinstance(row["fill_id"], str) or not row["fill_id"] or
                    not isinstance(row["order_id"], str) or not row["order_id"] or
                    row["side"] not in ("BUY", "SELL") or
                    type(row["quantity"]) is not int or row["quantity"] < 1):
                _fail("INVALID_REPLAY_FILL_IDENTITY_OR_QUANTITY")
            if row["fill_id"] in ids:
                _fail("DUPLICATE_SIMULATED_FILL")
            ids.add(row["fill_id"])
            horizon = row["horizon"]
            if horizon not in HORIZONS or row["strategy_version"] != VERSIONS[label][horizon]:
                _fail("WRONG_PROFILE_VERSION_FOR_HORIZON")
            if row["product"] != ("I" if horizon == "intraday" else "D"):
                _fail("CROSS_HORIZON_PRODUCT_LEAK")
            at = _stamp(row["timestamp"])
            decision, signal, observed = (_stamp(row[k]) for k in
                                          ("decision_at", "signal_at", "quote_at"))
            if (at.date() not in self.sessions or at > self.capture or
                    not signal <= decision <= at or
                    not observed <= at or (at-observed).total_seconds() > 15 or
                    _day(row["signal_session"]) > at.date()):
                _fail("LOOKAHEAD_OR_STALE_EXECUTION_EVIDENCE")
            if row["quote_provider"] not in ("UPSTOX", "NSE_ARCHIVED_LEVEL1", "FYERS"):
                _fail("UNTRUSTED_EXECUTION_QUOTE_PROVIDER")
            if (row["execution_evidence"] != "EXECUTABLE_LEVEL1_ARCHIVED" or
                    len(str(row["quote_source_sha256"])) != 64):
                _fail("NO_AUDITABLE_LEVEL1_FILL")
            if row["side"] == "BUY":
                _checked_fill_reservations(row)
                if row["ticker"] not in self.members_at(decision):
                    _fail("BUY_OUTSIDE_HISTORICAL_NIFTY500")
                if horizon in ("swing", "positional") and _day(row["signal_session"]) >= at.date():
                    _fail("SAME_DAY_EOD_SIGNAL_LOOKAHEAD")
                if horizon == "swing" and label == "gemini" and not (
                        at.hour == 9 and 20 <= at.minute < 25):
                    _fail("SWING_NOT_EXECUTED_IN_MORNING_WINDOW")
                if horizon == "positional" and label == "gemini" and not (
                        10 <= at.hour < 11):
                    _fail("POSITIONAL_NOT_EXECUTED_IN_MORNING_WINDOW")
                if horizon == "intraday" and not (
                        (at.hour, at.minute) >= (9, 35) and
                        (at.hour, at.minute) < (
                            (13, 35) if label == "gemini" else (15, 10))):
                    _fail("INTRADAY_OUTSIDE_ENTRY_WINDOW")
            if (not isinstance(row["sector"], str) or len(row["sector"].strip()) < 2 or
                    _numbers(row["bid_inr"]) > _numbers(row["ask_inr"])):
                _fail("UNKNOWN_SECTOR_OR_INVALID_LEVEL1_BOOK")
            if _numbers(row["price_inr"]) <= 0:
                _fail("UNVERIFIED_FILL_PRICE")
            result.append(row)
        # Equal timestamps across independent paper ledgers have no
        # authoritative global order. A SELL-first tie would let a new
        # BUY spend same-timestamp proceeds that may not yet exist.
        # BUY-before-SELL is the conservative, fail-closed ordering.
        return sorted(result, key=lambda r: (
            _stamp(r["timestamp"]), 0 if r["side"] == "BUY" else 1,
            r["horizon"], r["ticker"], r["fill_id"]))


def _checked_fill_reservations(row):
    """F04: require cash-reservation state captured for THIS actual BUY fill.

    An end-of-day aggregate is NOT an entry-time fact. This proof comes from
    the LocalPaperBroker SIMULATED_FILL journal at the same timestamp.
    Missing historical evidence blocks a historical cash authorization.
    """
    snap = row.get("reservation_at_fill")
    if not isinstance(snap, dict) or set(snap) != {
            "as_of", "order_id", "source", "cash_before_inr",
            "own_reserved_before_fill_inr",
            "own_remaining_after_fill_inr", "other_orders_reserved_inr",
            "other_pending_buys"}:
        _fail("MISSING_FILL_TIME_RESERVATION_PROOF")
    if (snap.get("source") != "PAPER_LEDGER_ATOMIC_PRE_FILL" or
            snap.get("order_id") != row["order_id"] or
            _stamp(snap["as_of"]) != _stamp(row["timestamp"])):
        _fail("RESERVATION_PROOF_NOT_AT_FILL_DECISION_TIME")
    original_order = row.get("reservation_original_order_id", row["order_id"])
    if (not isinstance(original_order, str) or not original_order or
            not (row["order_id"] == original_order or
                 row["order_id"].endswith("|" + original_order))):
        _fail("RESERVATION_ORIGINAL_ORDER_LINK_INVALID")
    source_digest = row.get("reservation_source_sha256")
    if (not isinstance(source_digest, str) or len(source_digest) != 64 or
            _digest({**snap, "order_id": original_order}) != source_digest):
        _fail("RESERVATION_BROKER_JOURNAL_HASH_MISMATCH")
    amounts = {}
    for name in ("cash_before_inr", "own_reserved_before_fill_inr",
                 "own_remaining_after_fill_inr",
                 "other_orders_reserved_inr"):
        amounts[name] = D(snap[name])
        if amounts[name] < 0:
            _fail("NEGATIVE_FILL_TIME_RESERVATION")
    if (amounts["own_remaining_after_fill_inr"] >
            amounts["own_reserved_before_fill_inr"]):
        _fail("RESERVATION_INCREASES_AFTER_EXECUTED_BUY")
    # The source's original simulated fill cannot have spent more cash
    # than was actually in its locked paper ledger, even before accounting
    # for the real fee. This is independent from our stress-scenario cash.
    min_original_outflow = rup(D(row["price_inr"])*row["quantity"])
    if (amounts["cash_before_inr"] <
            min_original_outflow +
            amounts["other_orders_reserved_inr"] +
            amounts["own_remaining_after_fill_inr"]):
        _fail("ORIGINAL_BUY_FILL_RESERVATION_CASH_PROOF_INCONSISTENT")
    # Exact contemporary pending-order identities (not just gross cash).
    # A large positional paper account may have 11 slots, but 10 currently
    # filled and a pending 11th still prevent another new BUY.
    pending = snap["other_pending_buys"]
    if not isinstance(pending, list) or len(pending) > 1000:
        _fail("INVALID_FILL_TIME_PENDING_ORDER_EVIDENCE")
    seen = set()
    normalized = []
    total_reservation = Decimal(0)
    for doc in pending:
        if (not isinstance(doc, dict) or set(doc) != {
                "order_id", "ticker", "sector", "remaining_quantity",
                "reserved_inr", "max_fill_price_inr"} or
                not isinstance(doc["order_id"], str) or
                not doc["order_id"] or doc["order_id"] == original_order or
                doc["order_id"] in seen or
                not isinstance(doc["ticker"], str) or
                not doc["ticker"].endswith(".NS") or
                not isinstance(doc["sector"], str) or
                len(doc["sector"].strip()) < 2 or
                type(doc["remaining_quantity"]) is not int or
                doc["remaining_quantity"] < 1):
            _fail("MISSING_PENDING_BUY_POSITION_OR_SECTOR_PROVENANCE")
        seen.add(doc["order_id"])
        reserved_amount = D(doc["reserved_inr"])
        limit_price = D(doc["max_fill_price_inr"])
        if reserved_amount < 0 or limit_price <= 0:
            _fail("INVALID_PENDING_BUY_RESERVATION_OR_LIMIT")
        total_reservation += reserved_amount
        normalized.append({
            **doc, "reserved_inr": reserved_amount,
            "max_fill_price_inr": limit_price})
    if rup(total_reservation) != rup(amounts["other_orders_reserved_inr"]):
        _fail("PENDING_ORDER_IDENTITIES_DISAGREE_WITH_RESERVED_CASH")
    amounts["other_pending_buys"] = normalized
    return amounts


def _metrics(points, trades, fees, turnover, initial):
    if not points:
        _fail("NO_CHRONOLOGICAL_ACCOUNTING")
    peak = float(initial)
    max_dd = 0.
    returns = []
    last = float(initial)
    for p in points:
        equity = p["equity_inr"]
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak-equity)/peak if peak else 0.)
        returns.append(equity/last-1 if last else 0.)
        last = equity
    pnl = [t["net_pnl_inr"] for t in trades]
    wins = sum(x > 0 for x in pnl)
    gains = sum(x for x in pnl if x > 0)
    losses = -sum(x for x in pnl if x < 0)
    observations = len(returns)
    annualized = ((last/float(initial))**(252/observations)-1)*100 if (
        observations >= 2 and last > 0) else None
    volatility = statistics.pstdev(returns) if len(returns)>1 else 0.
    down = [min(0.,r) for r in returns]
    downside = math.sqrt(sum(r*r for r in down)/observations)
    annual_vol = volatility*math.sqrt(252)*100
    sharpe = (statistics.mean(returns)/volatility*math.sqrt(252)
              if volatility>1e-12 else None)
    sortino = (statistics.mean(returns)/downside*math.sqrt(252)
               if downside>1e-12 else None)
    below = sorted(returns)[:max(1,int(math.ceil(.05*observations)))]
    cvar = statistics.mean(below)*100
    return {
        "annualized_return_pct":round(annualized,4) if annualized is not None else None,
        "annualized_volatility_pct":round(annual_vol,4),
        "sharpe_zero_cash_rate":round(sharpe,4) if sharpe is not None else None,
        "sortino_zero_cash_rate":round(sortino,4) if sortino is not None else None,
        "worst_5pct_session_tail_mean_pct":round(cvar,4),
        "initial_inr": float(initial), "final_equity_inr": round(last, 2),
        "return_pct": round((last/float(initial)-1)*100, 4),
        "max_drawdown_pct": round(max_dd*100, 4),
        "closed_trades": len(pnl),
        "closed_sell_fills": sum(t.get("sell_fill_count", 1) for t in trades),
        "trade_sample_basis": "CLOSED_FLAT_TO_FLAT_POSITIONS",
        "net_expectancy_inr": round(sum(pnl)/len(pnl), 2) if pnl else None,
        "win_rate_pct": round(wins*100/len(pnl), 3) if pnl else None,
        "profit_factor": round(gains/losses, 4) if losses else None,
        "modeled_fees_inr": round(fees, 2),
        "gross_turnover_inr": round(turnover, 2),
        "mean_exposure_pct": round(sum(p["exposure_pct"] for p in points)/len(points), 3),
        "max_exposure_pct": round(max(p["exposure_pct"] for p in points), 3),
        "min_cash_inr": round(min(p["cash_inr"] for p in points), 2),
        "session_count": len(points),
        "daily_returns": returns,
    }



def _chronological_partitions(points, sessions, trading_calendar=None):
    """F09: reject endpoint-only claims of historical window completeness.

    An internally consistent NSE calendar archive is a COVERAGE reference;
    only independent verification can certify the archive's authenticity.
    """
    windows = (
        ("TRAIN_2005_2015", "2005-01-01", "2015-12-31"),
        ("OOS_2016_2020", "2016-01-01", "2020-12-31"),
        ("LOCKED_2021_2026", "2021-01-01", "2026-11-14"),
        ("INTRADAY_TRAIN_2022_2023", "2022-01-01", "2023-12-31"),
        ("INTRADAY_VALIDATION_2024", "2024-01-01", "2024-12-31"),
        ("INTRADAY_LOCKED_2025_2026", "2025-01-01", "2026-11-14"),
    )
    result = {}
    for name, low, high in windows:
        subset = [p for p in points if low <= p["date"] <= high]
        if not subset:
            calendar_spans = (
                trading_calendar is not None and
                trading_calendar["verified_from"] <= low and
                trading_calendar["verified_through"] >= high)
            expected = ([d for d in trading_calendar["sessions"]
                         if low <= d <= high] if calendar_spans else [])
            result[name] = {
                "status":"MISSING_HISTORICAL_SESSIONS",
                "sessions":0, "complete_requested_history":False,
                "structurally_covered_against_supplied_calendar":False,
                "expected_session_count":len(expected) if calendar_spans else None,
                "missing_session_count":len(expected) if calendar_spans else None,
                "missing_sessions_sample":expected[:20],
                "unexpected_sessions_sample":[],
                "calendar_independently_audited":False,
                "result_is_not_edge_evidence":True,
            }
            continue
        first, last = subset[0], subset[-1]
        peak = first["equity_inr"]
        max_dd = 0.
        for point in subset:
            peak = max(peak, point["equity_inr"])
            max_dd = max(max_dd, (peak-point["equity_inr"])/peak if peak else 0)
        first_tri = D(sessions[_day(first["date"])]["nifty500_tri"])
        last_tri = D(sessions[_day(last["date"])]["nifty500_tri"])
        calendar_spans = (
            trading_calendar is not None and
            trading_calendar["verified_from"] <= low and
            trading_calendar["verified_through"] >= high)
        expected = ([d for d in trading_calendar["sessions"]
                     if low <= d <= high] if calendar_spans else [])
        observed = {p["date"] for p in subset}
        missing = [day for day in expected if day not in observed]
        unexpected = ([day for day in sorted(observed)
                       if day not in set(expected)] if calendar_spans else [])
        complete = bool(calendar_spans and expected and not missing
                        and not unexpected)
        result[name] = {
            "status": (
                "STRUCTURALLY_COVERED_SOURCE_UNAUDITED" if complete else
                "MISSING_EXPECTED_NSE_SESSIONS" if calendar_spans else
                "EXPECTED_CALENDAR_WINDOW_UNVERIFIED"),
            "sessions":len(subset), "start":first["date"], "end":last["date"],
            "return_pct":round((last["equity_inr"]/first["equity_inr"]-1)*100,4),
            "max_drawdown_pct":round(max_dd*100,4),
            "nifty500_tri_return_pct":float(rup((last_tri/first_tri-1)*100)),
            "return_interval": "OBSERVED_SUBSET_ONLY",
            # A supplied SHA256 and complete date list provide structural
            # evidence, not independent authenticity. Never mark the
            # requested history as fully VERIFIED without external audit.
            "complete_requested_history": False,
            "structurally_covered_against_supplied_calendar": complete,
            "expected_session_count":len(expected) if calendar_spans else None,
            "missing_session_count":len(missing) if calendar_spans else None,
            "missing_sessions_sample":missing[:20],
            "unexpected_sessions_sample":unexpected[:20],
            "calendar_independently_audited":False,
            "result_is_not_edge_evidence":True,
        }
    return result

def replay(evidence, label, slippage_bps=0, *, signed_historical_tariffs=None):
    """Reconstruct cash/positions chronologically from documented paper fills.

    A fill missing historical quote evidence is rejected by Evidence, never
    guessed from a candle high, low, opening price, or future close.
    """
    if label not in VERSIONS or slippage_bps not in STRESSES_BPS:
        _fail("UNSUPPORTED_PROFILE_OR_SLIPPAGE_STRESS")
    fills = evidence.validated_fills(label)
    cash = dict(evidence.sleeves)
    positions = {}
    fee_book = []
    closed = []
    points = []
    sleeve_points = {h: [] for h in HORIZONS}
    sleeve_fees = defaultdict(Decimal)
    sleeve_turnover = defaultdict(Decimal)
    sleeve_closed_count = defaultdict(int)
    sleeve_closed_net = defaultdict(Decimal)
    turnover = Decimal(0)
    by_day = defaultdict(list)
    for row in fills:
        by_day[_stamp(row["timestamp"]).date()].append(row)
    for day, session in evidence.sessions.items():
        for row in by_day[day]:
            key = (row["horizon"], row["ticker"])
            horizon = row["horizon"]
            qty = row["quantity"]
            if type(qty) is not int or qty <= 0:
                _fail("INVALID_POSITION_QUANTITY")
            bid, ask = D(row["bid_inr"]), D(row["ask_inr"])
            multiplier = (Decimal(1) + D(slippage_bps)/10000 if row["side"] == "BUY"
                          else Decimal(1) - D(slippage_bps)/10000)
            modeled_price = rup((ask if row["side"] == "BUY" else bid)*multiplier)
            # A valid historical executed fill may be worse than its L1
            # quote. Never erase that adverse slippage by replacing it with
            # an optimistic best-ask/bid hypothetical.
            actual_price = D(row["price_inr"])
            exec_price = (max(rup(actual_price), modeled_price)
                          if row["side"] == "BUY" else
                          min(rup(actual_price), modeled_price))
            if exec_price <= 0:
                _fail("NONEXECUTABLE_STRESS_PRICE")
            # Feed truth: source reported modeled fill must not be better than
            # executable quote without explaining the difference.
            if (row["side"] == "BUY" and D(row["price_inr"]) < ask or
                    row["side"] == "SELL" and D(row["price_inr"]) > bid):
                _fail("SOURCE_FILL_BEATS_LEVEL1_WITHOUT_PROOF")
            original = {k: row[k] for k in (
                "fill_id", "order_id", "ticker", "product", "side",
                "timestamp", "quantity", "price_inr")}
            original["price_inr"] = str(exec_price)
            if signed_historical_tariffs is not None:
                from .gemini_historical_tariffs import apply_historical_fill
                fee_book, charge, was_new = apply_historical_fill(
                    fee_book, original, signed_historical_tariffs)
            else:
                fee_book, charge, was_new = apply_fill(
                    fee_book, original, counterfactual=day<date(2026, 3, 1))
            if not was_new:
                _fail("DUPLICATE_FILL_DURING_REPLAY")
            fee = D(charge["total_inr"])
            sleeve_fees[horizon] += fee
            gross = rup(exec_price*qty)
            turnover += gross
            sleeve_turnover[horizon] += gross
            if row["side"] == "BUY":
                reserved = _checked_fill_reservations(row)
                # The source broker attested these amounts under its actual
                # order lock, immediately BEFORE this fill. Using a session
                # end-of-day total here would leak the day's future orders.
                other = reserved["other_orders_reserved_inr"]
                own_after = reserved["own_remaining_after_fill_inr"]
                if cash[horizon] < gross + fee + other + own_after:
                    _fail("SHARED_CASH_OR_PENDING_ORDER_RESERVATION_EXCEEDED")
                # Distinct horizons share the same account; no duplicate
                # symbol can be independently counted as available inventory.
                if any(k[1] == row["ticker"] and k != key
                       for k in positions):
                    _fail("CROSS_SLEEVE_SAME_SYMBOL_DUPLICATION")
                # Only last available completed-session or already
                # executed intraday price may authorize a morning BUY.
                # Today's closing marks are future information until EOD.
                marked_before = sum(
                    D(v["known_price_inr"])*v["qty"] for v in positions.values())
                other_sector = sum(
                    D(v["known_price_inr"])*v["qty"]
                    for v in positions.values() if v["sector"] == row["sector"])
                pending_docs = reserved["other_pending_buys"]
                held_tickers = {stock for _, stock in positions}
                pending_sector_exposure = sum(
                    (p["max_fill_price_inr"]*p["remaining_quantity"]
                     for p in pending_docs if p["sector"] == row["sector"]),
                    Decimal(0))
                pending_new_tickers = {
                    p["ticker"] for p in pending_docs
                    if p["ticker"] not in held_tickers}
                if any(p["ticker"] == row["ticker"] for p in pending_docs):
                    _fail("DUPLICATE_PENDING_BUY_ON_SAME_STOCK")
                equity_at_decision = sum(cash.values()) + marked_before
                stock_cap = (Decimal(".25") if horizon == "intraday"
                             else Decimal(".20"))
                existing_stock = (D(positions[key]["known_price_inr"])*
                                  positions[key]["qty"] if key in positions else Decimal(0))
                if existing_stock + gross > equity_at_decision*stock_cap:
                    _fail("SHARED_PORTFOLIO_SYMBOL_CONCENTRATION_CAP")
                pending_sector_names = {
                    p["ticker"] for p in pending_docs
                    if p["sector"] == row["sector"] and
                    p["ticker"] not in held_tickers}
                if (other_sector + pending_sector_exposure + gross >
                        equity_at_decision*Decimal(".40") or
                        (sum(v["sector"] == row["sector"]
                             for v in positions.values()) +
                         len(pending_sector_names) >=
                         (1 if horizon == "intraday" else 2) and
                         key not in positions)):
                    _fail("SHARED_PORTFOLIO_SECTOR_CAP")
                held_names = sum(h == horizon for h, _ in positions)
                if horizon == "positional" and label == "gemini":
                    # F05: the production strategy's 5/10/15-slot rule
                    # depends on the POSITIONAL SLEEVE's marked equity,
                    # not on the sum of all three sleeves.
                    from .positional_momentum import slots_for
                    sleeve_equity = cash[horizon] + sum(
                        D(v["known_price_inr"])*v["qty"]
                        for (h, _), v in positions.items()
                        if h == horizon)
                    slot_limit = slots_for(sleeve_equity)
                elif horizon in ("swing", "positional") and label == "baseline":
                    from .overnight_paper import RISK_POLICY
                    slot_limit = RISK_POLICY["max_positions"]
                else:
                    slot_limit = 2 if horizon == "intraday" else 5
                if (key not in positions and
                        held_names + len(pending_new_tickers) >= slot_limit):
                    _fail("STRATEGY_MAX_OPEN_POSITIONS")
                entry = positions.setdefault(
                    key, {"qty": 0, "basis": Decimal(0), "entry_fees": Decimal(0),
                          "sector": row["sector"], "known_price_inr": exec_price,
                           "realized_partial_net": Decimal(0),
                           "closed_sell_fills": 0})
                if entry["sector"] != row["sector"]:
                    _fail("POSITION_SECTOR_CHANGED_WITHOUT_PROOF")
                if entry["qty"]:
                    entry["known_price_inr"] = rup(
                        (entry["known_price_inr"]*entry["qty"] + gross) /
                        (entry["qty"] + qty))
                entry["qty"] += qty
                entry["basis"] += gross
                entry["entry_fees"] += fee
                cash[horizon] = rup(cash[horizon] - gross - fee)
            else:
                position = positions.get(key)
                if position is None or position["qty"] < qty:
                    _fail("SELL_WITHOUT_STRATEGY_MATCHED_INVENTORY")
                original_qty = position["qty"]
                basis = rup(position["basis"]*qty/original_qty)
                paid_entry = rup(position["entry_fees"]*qty/original_qty)
                net = rup(gross - fee - basis - paid_entry)
                # F06: a partial SELL closes a slice of *inventory*, not a
                # separate round-trip trade. Accumulate all realized slices
                # in this flat-to-flat position lifecycle; only the final
                # closing SELL produces one sample for win rate/expectancy.
                position["realized_partial_net"] += net
                position["closed_sell_fills"] += 1
                cash[horizon] = rup(cash[horizon] + gross - fee)
                position["qty"] -= qty
                position["basis"] -= basis
                position["entry_fees"] -= paid_entry
                if position["qty"] == 0:
                    sleeve_closed_count[horizon] += 1
                    sleeve_closed_net[horizon] += position["realized_partial_net"]
                    closed.append({
                        "session": day.isoformat(), "horizon": horizon,
                        "ticker": row["ticker"],
                        "net_pnl_inr": float(rup(position["realized_partial_net"])),
                        "sell_fill_count": position["closed_sell_fills"],
                        "close_basis": "ONE_FLAT_TO_FLAT_POSITION",
                    })
                    del positions[key]
        held = Decimal(0)
        held_per_sleeve = defaultdict(Decimal)
        sector_weights = defaultdict(Decimal)
        for (horizon, ticker), position in positions.items():
            mark = session["marks"].get(ticker)
            if mark is None:
                _fail("HOLDING_MISSING_ADJUSTED_EOD_MARK")
            notional = rup(position["qty"]*D(mark["close_inr"]))
            held += notional
            held_per_sleeve[horizon] += notional
            sector_weights[position["sector"]] += notional
            # This mark becomes available for NEXT session, never the
            # morning BUY checks already completed above.
            position["known_price_inr"] = D(mark["close_inr"])
        liquid = sum(cash.values())
        equity = rup(liquid + held)
        if equity < 0:
            _fail("NEGATIVE_SHARED_PORTFOLIO_EQUITY")
        if any(weight > equity*Decimal(".40") for weight in sector_weights.values()):
            _fail("DRIFTED_SECTOR_EXPOSURE_CAP_NOT_HONOURED")
        points.append({"date": day.isoformat(),
                       "equity_inr": float(equity),
                       "cash_inr": float(rup(liquid)),
                       "exposure_inr": float(rup(held)),
                       "nifty500_tri": float(D(session["nifty500_tri"])),
                       "exposure_pct": float(held*100/equity) if equity else 0})
        for h in HORIZONS:
            cash_h = rup(cash[h])
            held_h = rup(held_per_sleeve[h])
            equity_h = rup(cash_h + held_h)
            if equity_h < 0:
                _fail("NEGATIVE_SLEEVE_EQUITY")
            sleeve_points[h].append({
                "date": day.isoformat(),
                "equity_inr": float(equity_h),
                "cash_inr": float(cash_h),
                "exposure_inr": float(held_h),
                "nifty500_tri": float(D(session["nifty500_tri"])),
                "modeled_fees_cumulative_inr": float(rup(sleeve_fees[h])),
                "gross_turnover_cumulative_inr": float(
                    rup(sleeve_turnover[h])),
                "completed_cycles_cumulative": sleeve_closed_count[h],
                "completed_cycle_net_pnl_cumulative_inr": float(
                    rup(sleeve_closed_net[h])),
                "exposure_pct": float(held_h*100/equity_h)
                                if equity_h else 0.,
            })
    fees = sum((D(row["charges"]["total_inr"]) for row in fee_book), Decimal(0))
    metrics = _metrics(points, closed, float(fees), float(turnover), evidence.capital)
    first_tri = D(next(iter(evidence.sessions.values()))["nifty500_tri"])
    last_tri = D(list(evidence.sessions.values())[-1]["nifty500_tri"])
    by_horizon = {
        h: {
            "metrics": {k:v for k,v in _metrics(
                sleeve_points[h],
                [row for row in closed if row["horizon"] == h],
                float(sleeve_fees[h]), float(sleeve_turnover[h]),
                evidence.sleeves[h]).items() if k != "daily_returns"},
            "points": sleeve_points[h],
            "capital_inr": float(evidence.sleeves[h]),
            "broker_fees_are_modeled_not_account_certified": True,
            "historical_fee_policy_source": (
                "INDEPENDENTLY_SIGNED_EFFECTIVE_DATED_MODEL"
                if signed_historical_tariffs is not None else
                "2026_PUBLIC_TARIFF_COUNTERFACTUAL"),
        } for h in HORIZONS
    }
    if any(len(by_horizon[h]["points"]) != len(points) for h in HORIZONS):
        _fail("SLEEVE_AND_SHARED_PORTFOLIO_SESSIONS_DISAGREE")
    return {"profile": label, "slippage_bps_each_side": slippage_bps,
            "per_horizon": by_horizon,
            "historical_fee_policy_source": (
                "INDEPENDENTLY_SIGNED_EFFECTIVE_DATED_MODEL"
                if signed_historical_tariffs is not None else
                "2026_PUBLIC_TARIFF_COUNTERFACTUAL"),
            "cost_policy": POLICY, "cost_note_reconciled": False,
            "data_audit_status": "NOT_INDEPENDENTLY_VERIFIED",
            "metrics": {k:v for k,v in metrics.items() if k!="daily_returns"},
            "nifty500_tri_return_pct": float(rup((last_tri/first_tri-1)*100)),
            "points": points, "closed": closed,
            "chronological_partitions": _chronological_partitions(
                points, evidence.sessions, evidence.trading_calendar),
            "fee_book_digest": _digest(fee_book),
            "source_fill_count": len(fills)}


def compare(bundle, *, signed_historical_tariffs=None):
    evidence = Evidence(bundle)
    outcomes = {str(bps): {label: replay(
                              evidence, label, bps,
                              signed_historical_tariffs=signed_historical_tariffs)
                          for label in ("baseline", "gemini")}
                for bps in STRESSES_BPS}
    deltas = {}
    for stress, profiles in outcomes.items():
        old, new = profiles["baseline"]["metrics"], profiles["gemini"]["metrics"]
        deltas[stress] = {
            "net_return_delta_pct_points": round(
                new["return_pct"]-old["return_pct"], 4),
            "max_drawdown_delta_pct_points": round(
                new["max_drawdown_pct"]-old["max_drawdown_pct"], 4),
            "net_turnover_delta_inr": round(
                new["gross_turnover_inr"]-old["gross_turnover_inr"], 2),
            "avg_capital_usage_delta_pct_points": round(
                new["mean_exposure_pct"]-old["mean_exposure_pct"], 3)}
    return {"status": "REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED",
            "mode": PAPER_ONLY, "source_sha256": evidence.digest,
            "capital_inr": float(evidence.capital),
            "sleeves_inr": {k:float(v) for k,v in evidence.sleeves.items()},
            "same_sessions_cost_and_fill_model": True,
            "fee_tariff_scenario": (
                "SIGNED_DATE_SPECIFIC_TARIFF_MODEL_NOT_CONTRACT_NOTE_RECONCILED"
                if signed_historical_tariffs is not None else
                "2026_TARIFF_HISTORICAL_COUNTERFACTUAL"),
        "execution_windows": ("NATIVE_PROFILE_SIGNAL_WINDOWS_WITH_SHARED_LEVEL1_FILL_MECHANICS"),
            "nifty500_pit_policy": "OBSERVED_AT_OR_BEFORE_DECISION",
            "warnings": evidence.warnings,
            "scenario_results": outcomes, "deltas": deltas}


def main(argv=None):
    import argparse
    from pathlib import Path
    cli = argparse.ArgumentParser(description="Offline Stage5 paper action comparison")
    cli.add_argument("--evidence", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args(argv)
    if opts.evidence.resolve() == opts.output.resolve():
        _fail("INPUT_OUTPUT_MUST_BE_DIFFERENT")
    doc = json.loads(opts.evidence.read_text(encoding="utf8"))
    result = compare(doc)
    from .private_files import write_private_json_new
    try:
        write_private_json_new(opts.output, result)
    except (OSError, ValueError) as exc:
        raise ReplayError("REFUSE_OVERWRITE_OR_UNSAFE_STAGE5_OUTPUT") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
