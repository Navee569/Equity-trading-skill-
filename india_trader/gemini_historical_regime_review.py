"""Point 8: independently reproduced pinned historical strategy market regimes.

Never derive an intraday regime from a future daily candle, swap Nifty50
legacy benchmark with Nifty500 without disclosure, or label missing
broker/VIX observations as RISK-ON.
"""
from __future__ import annotations

from datetime import datetime

from .gemini_point3_signal_research import Point3Dataset, _at


def snapshot(data):
    if not isinstance(data, Point3Dataset):
        raise ValueError("SIGNED_HISTORICAL_MARKET_SOURCES_REQUIRED")
    if not data.sessions:
        return {"status":"NO_SIGNED_NSE_HISTORICAL_SESSIONS", "by_horizon":{}}
    session = data.sessions[-1]
    cutoff = _at(session)
    source = data.archive.identity
    result = {}
    for horizon in ("intraday", "swing", "positional"):
        result[horizon] = {
            "benchmark":"NIFTY 500",
            "source_archive_sha256":source,
            "asof":cutoff.isoformat(),
            "state":"UNVERIFIED",
            "reason":"INSUFFICIENT_ORIGINAL_PAST_ONLY_SOURCE",
            "market_indicator_values":None,
            "source_account_or_broker_execution_verified":False,
        }
    # Exact Gemini strategy functions, not new invented regime thresholds.
    try:
        from .swing_donchian import benchmark_regime
        s=benchmark_regime(
            data.bars("^NIFTY500",session,cutoff),
            data.bars("^INDIAVIX",session,cutoff),session)
        result["swing"].update({
            "state":s["state"],"reason":s.get("entry_block") or "RISK_ON",
            "market_indicator_values":{
                "nifty500_close":s["close"],"sma50":s["sma50"],
                "sma200":s["sma200"],"india_vix":s["vix"],
                "india_vix_limit":s["vix_limit"]},
            "regime_rule":"GEMINI_DONCHIAN_200SMA_50SMA_VIX28",
        })
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):
        pass
    try:
        from .positional_momentum import index_regime
        s=index_regime(data.bars("^NIFTY500",session,cutoff),session)
        result["positional"].update({
            "state":s["state"],"reason":s["state"],
            "market_indicator_values":{
                "nifty500_close":s["close"],"sma200":s["sma200"]},
            "regime_rule":"GEMINI_POSITIONAL_NIFTY500_200SMA",
        })
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):
        pass
    # The Gemini ORB requires the latest *completed previous* daily
    # benchmark and VIX, not the current session's 18:30 price.
    previous = data.sessions[-2] if len(data.sessions)>1 else None
    if previous is not None:
        before = _at(previous)
        try:
            from .orb_gemini import benchmark
            # The preserved ORB pre-screen requires actual archived Upstox
            # daily index/VIX source, not a normalized NSE/Yahoo series
            # relabelled Upstox by the audit adapter.
            if any(data.source_provider(ticker,previous)!="UPSTOX"
                   for ticker in ("^NIFTY500","^INDIAVIX")):
                raise ValueError("ORIGINAL_NIGHTLY_UPSTOX_BENCHMARK_SOURCE_MISSING")
            s=benchmark(
                previous,
                {"provider":"UPSTOX", "bars":data.bars(
                    "^NIFTY500",previous,before)},
                {"provider":"UPSTOX", "bars":data.bars(
                    "^INDIAVIX",previous,before)},
            )
            result["intraday"].update({
                "state":"RISK-ON", "reason":"NIFTY500_SMA50_AND_VIX_CLEAR",
                "asof":before.isoformat(),
                "market_indicator_values":{
                    "nifty500_close":s["nifty500_close"],
                    "sma50":s["nifty500_sma50"],"india_vix":s["vix"],
                    "india_vix_allowed_range":[12,24]},
                "regime_rule":"GEMINI_ORB_NIGHTLY_SMA50_VIX12_24",
            })
        except (ValueError,TypeError,KeyError,IndexError,ArithmeticError) as exc:
            verified_policy_exclusion = (
                str(exc) == "ORB_NIFTY500_TREND_OR_VIX_OUTSIDE_LIMIT")
            result["intraday"].update({
                "state":("RISK-OFF" if verified_policy_exclusion
                         else "UNVERIFIED"),
                "reason":str(exc)[:120] if str(exc) else
                          "MISSING_INDEPENDENT_NIGHTLY_BENCHMARK",
                "asof":before.isoformat(),
                "regime_rule":"GEMINI_ORB_NIGHTLY_SMA50_VIX12_24",
            })
    return {
        "status":"HISTORICAL_SIGNED_SOURCE_REGIME_RECALCULATED",
        "mode":"PAPER_ONLY",
        "asof_session":session.isoformat(),
        "source_archive_sha256":source,
        "by_horizon":{
            h:{
                "baseline":{
                    "benchmark":("NIFTY 50 (legacy)" if h=="intraday"
                                 else "PINNED_LEGACY_STRATEGY_BENCHMARK"),
                    "state":"NOT_INDEPENDENTLY_REPRODUCED",
                    "reason":"LEGACY_REGIME_REQUIRES_ORIGINAL_SOURCE_DECISIONS",
                    "source_archive_sha256":source,
                },
                "gemini":result[h],
            }
            for h in result
        },
        "reviewer_signature_is_not_exchange_issuer_signature":True,
    }
