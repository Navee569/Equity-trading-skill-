"""Stage 3: versioned Nifty 500 Donchian swing EOD research, paper only.

Pure, deterministic signal mathematics. No side effects, broker orders,
unversioned Clenow fallback, same-close fills or historical source guessing.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_FLOOR
from statistics import median, pstdev
import math

from .positional_momentum import _bars, _number, MomentumError
from .strategy_contracts import CANDIDATES, stamp

PROFILE = CANDIDATES["swing"]
MIN_TURNOVER = 25 * 10_000_000  # NSE cash INR 25 crore / session
MAX_HOLDINGS = 5
SOURCE_REVISION = "LOCAL_GEMINI_20261114_STAGE3"


class DonchianError(ValueError):
    pass


def _atr14(frame):
    """Completed 14-day simple ATR; gap TR uses yesterday's completed close."""
    if len(frame) < 15:
        raise DonchianError("ATR14_REQUIRES_FIFTEEN_COMPLETED_SESSIONS")
    values = []
    for index in range(len(frame) - 14, len(frame)):
        current = frame[index]
        prev = frame[index - 1]["close"]
        values.append(max(current["high"] - current["low"],
                          abs(current["high"] - prev), abs(current["low"] - prev)))
    atr = sum(values) / 14
    if not math.isfinite(atr) or atr <= 0:
        raise DonchianError("ATR14_UNAVAILABLE")
    return atr


def benchmark_regime(index_history, vix_history, as_of):
    index = _bars(index_history, as_of, minimum=200, require_volume=False)
    iv = _bars(vix_history, as_of, minimum=1, require_volume=False)
    closes = [row["close"] for row in index]
    fast, slow = sum(closes[-50:]) / 50, sum(closes[-200:]) / 200
    vix = iv[-1]["close"]
    if not 0 < vix < 100:
        raise DonchianError("INVALID_INDIAVIX_BROKER_HISTORY")
    state = ("RISK-ON" if closes[-1] > slow and fast > slow and vix <= 28
             else "RISK-OFF")
    return {
        "state": state, "benchmark": "NIFTY500", "close": closes[-1],
        "sma50": fast, "sma200": slow, "vix": vix, "vix_limit": 28,
        "as_of": as_of.isoformat(),
        "entry_block": ("VIX_GT_28" if vix > 28 else
                        "NIFTY500_TREND_RISK_OFF" if state != "RISK-ON"
                        else None),
    }


def candidate(ticker, raw_history, as_of, evidence):
    """Check all daily trend/turnover/Donchian criteria *before* ranking.

    Prior 20-day high excludes signal day. Yesterday's breakout is compared
    with the 20 sessions preceding yesterday (no off-by-one lookahead).
    The signal day's volume belongs in the 20-session mean by design.
    """
    from .positional_evidence_recovery import normalized_history
    bars = _bars(normalized_history(ticker, raw_history, as_of, evidence), as_of, minimum=260)
    if not isinstance(evidence, dict) or evidence.get("as_of") != as_of.isoformat():
        raise DonchianError("EXCHANGE_ELIGIBILITY_DATE_UNVERIFIED")
    if any(evidence.get(key) is not True for key in (
            "adjusted_prices_verified", "surveillance_verified",
            "circuit_history_verified")):
        raise DonchianError("EXCHANGE_OR_CORPORATE_EVENT_EVIDENCE_UNAVAILABLE")
    if (evidence.get("asm_stage") != 0 or
            evidence.get("gsm_stage") != 0 or evidence.get("t2t") is not False):
        raise DonchianError("NSE_SURVEILLANCE_EXCLUSION")
    # Unlike Stage 2 positional, the uploaded swing specification requires
    # fewer than six exchange-limit hits across the preceding 120 sessions.
    # A 126-session count cannot prove the 120-session threshold.
    hits120 = evidence.get("circuit_hits_120")
    if type(hits120) is not int or not 0 <= hits120 <= 120:
        raise DonchianError("CIRCUIT_120_SESSION_PROOF_REQUIRED")
    if hits120 >= 6:
        raise DonchianError("NSE_120_SESSION_CIRCUIT_EXCLUSION")
    if not isinstance(evidence.get("sector"), str) or len(evidence["sector"]) < 2:
        raise DonchianError("SECTOR_MAPPING_REQUIRED")
    if evidence.get("nse_future_event_clear") is not True:
        # No earnings announcement is NOT proven by a missing feed. The
        # event/calendar and board-meeting sources must be freshly fetched.
        raise DonchianError("NSE_EARNINGS_OR_EX_ACTION_BLACKOUT_UNVERIFIED")
    if any(not isinstance(item, dict) or not isinstance(item.get("ex_date"), str)
           for item in evidence.get("future_price_actions", ())):
        raise DonchianError("CORPORATE_ACTION_EVENT_UNVERIFIED")
    close = [row["close"] for row in bars]
    today = bars[-1]
    sma50, sma150 = sum(close[-50:]) / 50, sum(close[-150:]) / 150
    if close[-1] < 100 or not close[-1] > sma50 > sma150:
        raise DonchianError("PRICE_OR_STOCK_TREND_EXCLUSION")
    turnover = median(row["close"] * row["volume"] for row in bars[-20:])
    if turnover < MIN_TURNOVER:
        raise DonchianError("MEDIAN_TURNOVER_BELOW_25_CRORE")
    prior_high = max(row["high"] for row in bars[-21:-1])
    prior_prior_high = max(row["high"] for row in bars[-22:-2])
    if close[-1] <= prior_high:
        raise DonchianError("NO_FRESH_DONCHIAN_BREAKOUT")
    if bars[-2]["close"] > prior_prior_high:
        raise DonchianError("PRIOR_SESSION_ALREADY_BROKEN_OUT")
    vol_avg = sum(row["volume"] for row in bars[-20:]) / 20
    if today["volume"] < 1.3 * vol_avg:
        raise DonchianError("BREAKOUT_RELATIVE_VOLUME_LT_1_3")
    span = today["high"] - today["low"]
    if span <= 0 or (today["close"] - today["low"]) / span < .70:
        raise DonchianError("BREAKOUT_CLOSE_NOT_UPPER_30_PERCENT")
    atr = _atr14(bars)
    ret60 = close[-1] / close[-61] - 1
    daily = [math.log(close[i] / close[i - 1])
             for i in range(len(close) - 60, len(close))]
    variation = pstdev(daily)
    if variation <= 1e-12:
        raise DonchianError("MOMENTUM_VOLATILITY_ZERO")
    rank_score = ret60 / variation
    if not math.isfinite(rank_score):
        raise DonchianError("NONFINITE_SWING_RANK")
    ticket_reference = close[-1]
    stop_reference = ticket_reference - 2 * atr
    if stop_reference <= 0 or (ticket_reference - stop_reference) / ticket_reference > .10:
        raise DonchianError("SWING_2ATR_STOP_DISTANCE_GT_10_PERCENT")
    return {
        "ticker": ticker, "setup": "DONCHIAN_BREAKOUT",
        "as_of": as_of.isoformat(),
        "reference_close": ticket_reference,
        "entry": ticket_reference,
        "signal_close": ticket_reference,
        "prior_20d_high": prior_high,
        "prior_day_prior_20d_high": prior_prior_high,
        "atr14": atr, "stop": stop_reference, "target": None,
        "sma50": sma50, "sma150": sma150,
        "median_turnover_20": turnover, "volume_multiple": today["volume"] / vol_avg,
        "return_60": ret60, "volatility_60": variation,
        "rank_score": round(rank_score, 10),
        "sector": evidence["sector"],
        "max_gap_down_pct": -1.0, "max_gap_up_pct": 1.5,
        "requires_next_session_validation": True, "target_free": True,
        "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
        "entry_ready": False,
    }


def screen(as_of, members, histories, index_history, vix_history, eligibility,
           held_tickers, equity, generated_at, *, max_signals=30,
           drawdown_paused=False):
    if not isinstance(members, (list, tuple)) or not 495 <= len(members) <= 510 or (
            len(set(members)) != len(members)):
        raise DonchianError("FULL_OFFICIAL_NIFTY500_UNIVERSE_REQUIRED")
    if not isinstance(held_tickers, (list, tuple, set, frozenset)):
        raise DonchianError("INVALID_VERSIONED_HOLDINGS")
    capital = Decimal(str(_number(equity)))
    if capital <= 0:
        raise DonchianError("INVALID_SWING_EQUITY")
    if type(max_signals) is not int or not 1 <= max_signals <= 30:
        raise DonchianError("INVALID_SWING_REPORT_CAP")
    regime = benchmark_regime(index_history, vix_history, as_of)
    selection, excluded, incomplete = [], {}, []
    for ticker in sorted(members):
        if ticker not in eligibility or ticker not in histories:
            incomplete.append(ticker)
            excluded[ticker] = "UNVERIFIED_NIFTY500_MEMBER_INPUTS"
            continue
        try:
            row = candidate(ticker, histories[ticker], as_of, eligibility[ticker])
            selection.append(row)
        except (DonchianError, KeyError, ValueError, TypeError,
                IndexError, OverflowError) as exc:
            excluded[ticker] = (str(exc) if isinstance(exc, (DonchianError, MomentumError))
                                else "INVALID_COMPLETED_HISTORY")
    selection.sort(key=lambda r: (-r["rank_score"], r["ticker"]))
    for idx, row in enumerate(selection, 1):
        row["rank"] = idx
    selected = [row for row in selection if row["ticker"] not in held_tickers]
    blocked = bool(incomplete or regime["state"] != "RISK-ON" or
                   drawdown_paused)
    signals = [] if blocked else selected[:max_signals]
    stamp_source = {"strategy_version": PROFILE}
    report = {
        "strategy": "SWING_DONCHIAN", "strategy_version": PROFILE,
        "upstream_revision": SOURCE_REVISION, "as_of": as_of.isoformat(),
        "generated_at": generated_at.isoformat(),
        "status": ("INCOMPLETE_UNIVERSE_RESEARCH_ONLY" if incomplete else
                   "DRAWDOWN_PAUSED" if drawdown_paused else
                   "RISK_OFF" if regime["state"] != "RISK-ON" else "SCANNED"),
        "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
        "entry_ready": False, "backtest_ready": False,
        "benchmark": "^NIFTY500", "regime": regime,
        "requested": len(members), "eligible": len(selection),
        "ranked": len(selection),
        "ranked_top25": [{"ticker": r["ticker"], "rank": r["rank"],
                          "rank_score": r["rank_score"]}
                         for r in selection[:25]],
        "signals": signals,
        "watchlist": (selected[:50] if blocked else
                      selected[max_signals:max_signals + 50]),
        "skipped": [{"ticker": ticker, "reason": reason}
                    for ticker, reason in sorted(excluded.items())],
        "source_quality": {ticker: {
            "latest_date": as_of.isoformat(),
            "provider": (histories[ticker].get("provider") if isinstance(
                histories.get(ticker), dict) else "UNKNOWN"),
            "corporate_actions_verified": (
                eligibility[ticker].get("adjusted_prices_verified") is True),
            "surveillance_verified": (
                eligibility[ticker].get("surveillance_verified") is True),
            "circuit_history_verified": (
                eligibility[ticker].get("circuit_history_verified") is True),
        } for ticker in sorted(members) if ticker in histories and
            ticker in eligibility and ticker not in incomplete},
        "universe_coverage": {
            "total": len(members), "valid": len(members) - len(incomplete),
            "excluded": len(incomplete), "complete": not incomplete,
            "paper_staging_eligible": not incomplete,
        },
        "drawdown_paused": drawdown_paused,
        "historically_point_in_time_verified": False, "paper_only": True,
    }
    stamp(report, "swing", source=stamp_source)
    for row in report["signals"]:
        stamp(row, "swing", source=report)
    return report
