"""Gemini Stage 2: pure monthly Nifty 500 positional momentum research.

No broker API, no live orders. Every calculation uses completed as-of bars,
dated sector/surveillance/circuit evidence, and explicit profile version.
"""
from __future__ import annotations
from datetime import date
from decimal import Decimal, ROUND_FLOOR
from statistics import median, pstdev
import math

from .strategy_contracts import CANDIDATES, stamp

PROFILE = CANDIDATES["positional"]
MIN_TURNOVER = 20 * 10_000_000  # INR 20 crore


class MomentumError(ValueError):
    pass


def _number(value):
    if type(value) not in (float, int, Decimal) or not math.isfinite(float(value)):
        raise MomentumError("INVALID_OR_NONFINITE_NUMERIC_EVIDENCE")
    return float(value)


def _bars(rows, day, minimum=260, require_volume=True):
    if not isinstance(rows, (list, tuple)) or len(rows) < minimum:
        raise MomentumError("INSUFFICIENT_DAILY_HISTORY")
    out, before = [], None
    for raw in rows:
        if not isinstance(raw, dict):
            raise MomentumError("INVALID_DAILY_CANDLE")
        at = date.fromisoformat(raw["date"])
        prices = [_number(raw[k]) for k in ("open", "high", "low", "close")]
        vol = _number(raw["volume"])
        if (at > day or before is not None and at <= before or
                min(prices) <= 0 or vol < 0 or (require_volume and vol <= 0) or
                not prices[2] <= min(prices[0], prices[3]) <=
                max(prices[0], prices[3]) <= prices[1]):
            raise MomentumError("NONCANONICAL_COMPLETED_CANDLE")
        out.append({"date": at, "close": prices[3], "volume": vol,
                    "low": prices[2], "high": prices[1]})
        before = at
    if out[-1]["date"] != day:
        raise MomentumError("LATEST_COMPLETED_SESSION_MISMATCH")
    return out


def stock_metrics(rows, day):
    frame = _bars(rows, day)
    close = [b["close"] for b in frame]
    # P[t-21], P[t-126], P[t-252] in zero-based Python indexing
    r12 = close[-22] / close[-253] - 1
    r6 = close[-22] / close[-127] - 1
    lr = [math.log(close[i] / close[i - 1])
          for i in range(len(close) - 252, len(close))]
    vol = pstdev(lr) * math.sqrt(252)
    if vol <= 1e-12:
        raise MomentumError("ZERO_RETURN_VOLATILITY")
    return {"close": close[-1], "r12": r12, "r6": r6,
            "mr12": r12 / vol, "mr6": r6 / vol,
            "vol252": vol, "sma150": sum(close[-150:]) / 150,
            "sma200": sum(close[-200:]) / 200,
            "median_turnover": median(b["close"] * b["volume"] for b in frame[-126:])}


def index_regime(bars, day):
    close = [bar["close"] for bar in _bars(bars, day, 200, require_volume=False)]
    sma200 = sum(close[-200:]) / 200
    return {"state": "RISK-ON" if close[-1] > sma200 else "RISK-OFF",
            "close": close[-1], "sma200": sma200, "date": day.isoformat()}


def _zscore(values):
    mean = sum(values) / len(values)
    sd = pstdev(values)
    if sd <= 1e-12:
        raise MomentumError("CROSS_SECTIONAL_VARIANCE_UNAVAILABLE")
    return [(x - mean) / sd for x in values]


def rank(as_of, members, histories, eligibility):
    if not isinstance(members, (tuple, list)) or not members or (
            len(members) != len(set(members))):
        raise MomentumError("INVALID_NIFTY500_UNIVERSE")
    accepted, rejected = [], {}
    for ticker in sorted(members):
        try:
            evidence = eligibility[ticker]
            if (not isinstance(evidence, dict) or
                    evidence.get("as_of") != as_of.isoformat() or
                    any(evidence.get(k) is not True for k in (
                        "adjusted_prices_verified", "surveillance_verified",
                        "circuit_history_verified"))):
                raise MomentumError("ELIGIBILITY_EVIDENCE_UNVERIFIED")
            if (evidence.get("asm_stage") not in (0, 1) or
                    evidence.get("gsm_stage") != 0 or
                    evidence.get("t2t") is not False):
                raise MomentumError("EXCHANGE_SURVEILLANCE_EXCLUSION")
            hits, recent = (evidence.get("circuit_hits_126"),
                            evidence.get("circuit_hits_5"))
            if (type(hits) is not int or type(recent) is not int or
                    not 0 <= hits <= 126 or not 0 <= recent <= 5):
                raise MomentumError("CIRCUIT_HISTORY_MISSING")
            if hits / 126 >= .15:
                raise MomentumError("CIRCUIT_FREQUENCY_EXCLUSION")
            sector = evidence.get("sector")
            if not isinstance(sector, str) or len(sector) < 2:
                raise MomentumError("SECTOR_UNVERIFIED")
            from .positional_evidence_recovery import normalized_history
            row = stock_metrics(normalized_history(ticker, histories[ticker], as_of, evidence), as_of)
            if row["close"] < 100 or row["median_turnover"] < MIN_TURNOVER:
                raise MomentumError("PRICE_OR_MEDIAN_TURNOVER_EXCLUSION")
            accepted.append({"ticker": ticker, "sector": sector, **row,
                             "recent_circuit_free": recent == 0,
                             "can_enter": row["r6"] > 0 and
                             row["close"] > row["sma150"] and recent == 0
                             and evidence["asm_stage"] == 0})
        except (MomentumError, KeyError, ValueError, TypeError, IndexError,
                OverflowError) as exc:
            rejected[ticker] = (str(exc) if isinstance(exc, MomentumError)
                                else "INVALID_OR_MISSING_DATED_HISTORY")
    if len(accepted) < 2:
        raise MomentumError("NOT_ENOUGH_VERIFIED_NIFTY500_HISTORY")
    z12 = _zscore([r["mr12"] for r in accepted])
    z6 = _zscore([r["mr6"] for r in accepted])
    for item, a, b in zip(accepted, z12, z6):
        item["score"] = round(.5 * a + .5 * b, 10)
    accepted.sort(key=lambda r: (-r["score"], r["ticker"]))
    for idx, row in enumerate(accepted, 1):
        row["rank"] = idx
    return accepted, rejected


def slots_for(equity):
    equity = Decimal(str(equity))
    if equity <= 0:
        raise MomentumError("EQUITY_NOT_POSITIVE")
    if equity <= 300_000:
        return 5
    return min(15, max(10, int(equity // 30_000)))


def allocate(as_of, members, histories, index_bars, eligibility, positions,
             cash_inr, *, reserved_cash=0, forced_exits=()):
    """Compute target share changes with actual equity and sector value limits.

    Existing legacy Clenow holdings are NEVER sold or resized by this strategy;
    their exposure is counted against the new profile's cash/concentration.
    """
    index = index_regime(index_bars, as_of)
    ranked, rejected = rank(as_of, members, histories, eligibility)
    known = {row["ticker"]: row for row in ranked}
    if not isinstance(positions, (list, tuple)):
        raise MomentumError("INVALID_PORTFOLIO_STATE")
    active, legacy = {}, {}
    for pos in positions:
        if not isinstance(pos, dict) or type(pos.get("quantity")) is not int or (
                pos["quantity"] < 1 or not isinstance(pos.get("ticker"), str) or
                not pos["ticker"].strip() or pos["ticker"] in active or
                pos["ticker"] in legacy):
            raise MomentumError("INVALID_POSITION_RECORD")
        if pos.get("strategy_version") == PROFILE:
            active[pos["ticker"]] = pos
        else:
            legacy[pos["ticker"]] = pos
    cash = Decimal(str(_number(cash_inr)))
    reserved = Decimal(str(_number(reserved_cash)))
    if reserved < 0 or reserved > cash or cash < 0:
        raise MomentumError("CASH_RESERVATIONS_UNRECONCILED")
    # The EOD price of *every* holding must be present; do not value legacy
    # positions at their acquisition prices, especially during risk-off.
    marks = {p["ticker"]: Decimal(str(_number(p["verified_close"])))
             for p in positions}
    if any(mark <= 0 for mark in marks.values()):
        raise MomentumError("INVALID_PORTFOLIO_MARK")
    equity = cash + sum(marks[p["ticker"]] * p["quantity"] for p in positions)
    count = slots_for(equity)
    keep_rank = 25 if count == 5 else 40
    fraction = Decimal(".985") if index["state"] == "RISK-ON" else Decimal(".40")
    exposure_cap = equity * fraction
    slot_value = min(equity * Decimal(".20"), equity / count)
    sector_used = {}
    sector_counts = {}
    invested = Decimal(0)
    for p in positions:
        if p["ticker"] in legacy:
            sector = p.get("sector")
            if not isinstance(sector, str):
                raise MomentumError("LEGACY_SECTOR_MAPPING_REQUIRED")
            value = marks[p["ticker"]] * p["quantity"]
            sector_used[sector] = sector_used.get(sector, Decimal(0)) + value
            sector_counts[sector] = sector_counts.get(sector, 0) + 1
            invested += value
    target, selected = {}, []
    selection_counts = dict(sector_counts)
    # Legacy positions still occupy account slots until they exit under
    # their own immutable policy. They cannot be displaced by this strategy.
    risk_slots = count if index["state"] == "RISK-ON" else max(1, int(.4 * count))
    allowed_slots = max(0, risk_slots - len(legacy))
    for ticker in sorted(active, key=lambda n: (
            known[n]["rank"] if n in known else 10**9, n)):
        row = known.get(ticker)
        if (row is None or row["rank"] > keep_rank or
                ticker in forced_exits or
                not (row["r6"] > 0 and row["close"] > row["sma150"]) or
                len(selected) >= allowed_slots or
                selection_counts.get(row["sector"], 0) >= 2):
            continue
        selected.append(ticker)
        selection_counts[row["sector"]] = selection_counts.get(row["sector"], 0) + 1
    if index["state"] == "RISK-ON":
        for row in ranked:
            if len(selected) >= allowed_slots:
                break
            if (row["ticker"] in active or row["ticker"] in legacy or
                    row["ticker"] in forced_exits or not row["can_enter"] or
                    selection_counts.get(row["sector"], 0) >= 2):
                continue
            selected.append(row["ticker"])
            selection_counts[row["sector"]] = (
                selection_counts.get(row["sector"], 0) + 1)
    # Deterministic selection; enforce <=2 names AND 40% value per sector.
    for ticker in selected:
        row = known[ticker]
        sec = row["sector"]
        if sector_counts.get(sec, 0) >= 2:
            continue
        value = min(slot_value, max(Decimal(0), exposure_cap - invested),
                    max(Decimal(0), equity * Decimal(".40") -
                        sector_used.get(sec, Decimal(0))))
        price = Decimal(str(row["close"]))
        qty = int((value / price).to_integral_value(rounding=ROUND_FLOOR))
        # Risk-off is a REDUCTION-only review. Never stage an increase to an
        # existing holding even when its target slot would otherwise be larger.
        if index["state"] == "RISK-OFF":
            qty = min(qty, active.get(ticker, {}).get("quantity", 0))
        if qty < 1:
            continue
        target[ticker] = qty
        value = price * qty
        invested += value
        sector_used[sec] = sector_used.get(sec, Decimal(0)) + value
        sector_counts[sec] = sector_counts.get(sec, 0) + 1
    proposals = []
    for ticker in sorted(set(active) | set(target)):
        pos = active.get(ticker)
        previous = pos["quantity"] if pos else 0
        desired = target.get(ticker, 0)
        info = known.get(ticker)
        price = Decimal(str(info["close"])) if info else marks[ticker]
        mandatory = ticker in forced_exits or desired == 0
        drift = abs((desired - previous) * price) / equity
        if desired == previous or (not mandatory and previous and drift <= Decimal(".05")):
            continue
        delta = desired - previous
        proposals.append({
            "ticker": ticker,
            "action": "SELL" if desired == 0 else "BUY" if previous == 0 else "RESIZE",
            "held_shares": previous, "target_shares": desired,
            "change_shares": delta, "reference_close": float(price),
            "stop": float(price * Decimal(".80")) if delta > 0 else None,
            "target": None, "sector": info["sector"] if info else pos["sector"],
            "as_of": as_of.isoformat(),
            "next_session_validation_required": True,
            "orders_possible": False, "entry_ready": False,
        })
    proposals.sort(key=lambda r: (r["change_shares"] > 0,
                                  known[r["ticker"]]["rank"]
                                  if r["ticker"] in known else 10**9, r["ticker"]))
    return {"regime": index, "ranked": ranked, "excluded": rejected,
            "proposals": proposals, "target_slots": count,
            "equity_inr": float(equity),
            "maximum_exposure_inr": float(exposure_cap)}


def report(as_of, members, histories, benchmark, eligibility, positions,
           cash_inr, generated_at, **kwargs):
    plan = allocate(as_of, members, histories, benchmark, eligibility,
                    positions, cash_inr, **kwargs)
    result = {
        "strategy": "POS_MOMENTUM",
        "upstream_revision": "LOCAL_GEMINI_20261114_STAGE2",
        "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
        "entry_ready": False, "backtest_ready": False,
        "status": "SCANNED" if plan["regime"]["state"] == "RISK-ON"
                  else "RISK_OFF",
        "as_of": as_of.isoformat(), "generated_at": generated_at.isoformat(),
        "benchmark": "NIFTY500", "regime": {
            "state": plan["regime"]["state"],
            "nifty_close": plan["regime"]["close"],
            "sma200": plan["regime"]["sma200"]},
        "ranked": plan["ranked"],
        "ranked_top25": plan["ranked"][:25],
        "eligible": len(plan["ranked"]),
        "proposals": plan["proposals"],
        "source_quality": {r["ticker"]: {
            "latest_date": as_of.isoformat(), "corporate_actions_verified": True,
            "circuit_history_verified": True, "surveillance_verified": True,
            "sector": r["sector"]} for r in plan["ranked"]},
        "skipped": plan["excluded"], "target_slots": plan["target_slots"],
        "portfolio_equity_inr": plan["equity_inr"],
        "maximum_exposure_inr": plan["maximum_exposure_inr"],
        "historically_point_in_time_verified": False, "paper_only": True,
    }
    stamp(result, "positional", source={"strategy_version": PROFILE})
    for action in result["proposals"]:
        stamp(action, "positional", source=result)
    return result
