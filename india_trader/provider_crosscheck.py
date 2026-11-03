"""B2: compare independent five-minute feeds for one completed NSE session.

This diagnostic never merges bars, picks a trade, or authorizes paper entry.
Yahoo is an unofficial research feed; disagreement has no automatic winner.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import sys
import urllib.error

from .core import DataError, IST, symbol
from .provider_credentials import credential_status, get_credential
from .provider_validation import _bars_check, _failure, _session_day


PROVIDERS = ("UPSTOX", "FYERS", "YAHOO")
PAIRS = (("UPSTOX", "FYERS"), ("UPSTOX", "YAHOO"), ("FYERS", "YAHOO"))
FIELDS = ("open", "high", "low", "close")


def _session_rows(rows, session):
    if not isinstance(rows, list):
        raise DataError("provider candle response is not a list")
    selected = []
    for row in rows:
        try:
            stamp = datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("missing offset")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DataError("provider candle timestamp is invalid") from exc
        if stamp.astimezone(IST).date() == session:
            selected.append(row)
    return selected


def _fetch(provider, ticker, session, now):
    from . import intraday_sources as source
    if provider != "YAHOO":
        state = credential_status(now=now)[provider.lower()]
        if not state["eligible_for_probe"]:
            outcome = "FAIL" if state["status"] in ("EXPIRED", "STORAGE_ERROR") else "NOT_RUN"
            return {"status": outcome, "detail": state["status"], "bars": 0}, None
    try:
        if provider == "UPSTOX":
            token = get_credential("UPSTOX_ANALYTICS_TOKEN", now=now)
            rows = source.upstox_bars(ticker, source.upstox_instrument(ticker),
                                      token, "1d", 5, session)
        elif provider == "FYERS":
            app_id = get_credential("FYERS_APP_ID", now=now)
            token = get_credential("FYERS_ACCESS_TOKEN", now=now)
            rows = source.fyers_bars(ticker, app_id, token, "1d", 5, session)
        elif provider == "YAHOO":
            if (now.date() - session).days > 31:
                return {"status": "NOT_RUN", "detail": "session is beyond Yahoo adapter's one-month five-minute range", "bars": 0}, None
            range_ = "5d" if (now.date() - session).days <= 6 else "1mo"
            rows = source.yahoo_bars(ticker, range_=range_)
        else:
            raise ValueError("unknown data provider")
        bars = _bars_check(_session_rows(rows, session), ticker, 5, session, now)
        return {"status": "PASS", "detail": "complete 09:15-15:15 IST session",
                "bars": len(bars), "last_bar_start": bars[-1]["timestamp"],
                "unofficial": provider == "YAHOO"}, bars
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
            DataError, ValueError, KeyError, TypeError, OverflowError) as exc:
        return {"status": "FAIL", "detail": _failure(exc), "bars": 0}, None


def _percent_difference(left, right):
    a, b = float(left), float(right)
    if not all(math.isfinite(v) and v >= 0 for v in (a, b)) or max(a, b) <= 0:
        raise DataError("invalid values in provider comparison")
    return 100 * abs(a - b) / max(a, b)


def compare(left, right, price_limit_pct=0.5, volume_limit_pct=10.0,
            bar_volume_limit_pct=50.0):
    """Symmetric pairwise comparison; bars remain separate and start-stamped."""
    if not left or not right:
        raise DataError("two nonempty validated series are required")
    a = {row["timestamp"]: row for row in left}
    b = {row["timestamp"]: row for row in right}
    if len(a) != len(left) or len(b) != len(right):
        raise DataError("duplicate provider candle timestamp")
    common = sorted(set(a) & set(b))
    missing_left = sorted(set(b) - set(a))
    missing_right = sorted(set(a) - set(b))
    if not common:
        raise DataError("providers have no matching candle timestamps")
    field_max = {field: {"pct": 0.0, "timestamp": None} for field in FIELDS}
    price_exceedances = 0
    max_bar_volume = {"pct": 0.0, "timestamp": None}
    volume_bar_exceedances = 0
    for stamp in common:
        for field in FIELDS:
            pct = _percent_difference(a[stamp][field], b[stamp][field])
            if pct > field_max[field]["pct"]:
                field_max[field] = {"pct": pct, "timestamp": stamp}
            if pct > price_limit_pct:
                price_exceedances += 1
        pct = _percent_difference(a[stamp]["volume"], b[stamp]["volume"])
        if pct > max_bar_volume["pct"]:
            max_bar_volume = {"pct": pct, "timestamp": stamp}
        if pct > bar_volume_limit_pct:
            volume_bar_exceedances += 1
    left_total = sum(float(a[stamp]["volume"]) for stamp in common)
    right_total = sum(float(b[stamp]["volume"]) for stamp in common)
    total_volume_pct = _percent_difference(left_total, right_total)
    for field in FIELDS:
        field_max[field]["pct"] = round(field_max[field]["pct"], 4)
    max_bar_volume["pct"] = round(max_bar_volume["pct"], 4)
    aligned = not missing_left and not missing_right
    within = (aligned and not price_exceedances and not volume_bar_exceedances
              and total_volume_pct <= volume_limit_pct)
    return {"status": "PASS" if within else "FAIL", "matched_bars": len(common),
            "missing_from_left": len(missing_left), "missing_from_right": len(missing_right),
            "first_missing_from_left": missing_left[0] if missing_left else None,
            "first_missing_from_right": missing_right[0] if missing_right else None,
            "max_ohlc_difference_pct": field_max,
            "price_exceedances": price_exceedances,
            "total_volume_difference_pct": round(total_volume_pct, 4),
            "max_bar_volume_difference_pct": max_bar_volume,
            "bar_volume_exceedances": volume_bar_exceedances,
            "thresholds_pct": {"ohlc_each_bar": price_limit_pct,
                               "total_volume": volume_limit_pct,
                               "bar_volume": bar_volume_limit_pct},
            "detail": "same-session feeds agree within configured limits" if within else
                      "feed timestamps, prices or volume diverge; no source is automatically preferred"}


def cross_check(ticker, session, now, price_limit_pct=0.5,
                volume_limit_pct=10.0, bar_volume_limit_pct=50.0):
    sources, bars = {}, {}
    for provider in PROVIDERS:
        sources[provider], bars[provider] = _fetch(provider, ticker, session, now)
    pairs = {}
    for left, right in PAIRS:
        key = left + "_vs_" + right
        if bars[left] is None or bars[right] is None:
            pairs[key] = {"status": "NOT_RUN", "detail": "both complete provider sessions are required"}
            continue
        try:
            pairs[key] = compare(bars[left], bars[right], price_limit_pct,
                                 volume_limit_pct, bar_volume_limit_pct)
        except (DataError, KeyError, TypeError, ValueError, OverflowError) as exc:
            pairs[key] = {"status": "FAIL", "detail": _failure(exc)}
    failed = any(item["status"] == "FAIL" for item in [*sources.values(), *pairs.values()])
    incomplete = any(item["status"] == "NOT_RUN" for item in [*sources.values(), *pairs.values()])
    return {"paper_only": True, "symbol": ticker, "session": session.isoformat(),
            "checked_at": now.isoformat(), "interval_minutes": 5,
            "sources": sources, "comparisons": pairs,
            "overall": "DIVERGENT_OR_FAILED" if failed else "INCOMPLETE" if incomplete else "MATCHED",
            "note": "Yahoo is unofficial; this comparison does not authorize a paper entry or select a source."}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader provider-cross-check",
                                     description="Compare independent read-only NSE five-minute feeds")
    parser.add_argument("--symbol", default="RELIANCE", help="NSE cash-equity symbol")
    parser.add_argument("--session", help="completed normal NSE session, YYYY-MM-DD")
    parser.add_argument("--price-limit-pct", type=float, default=0.5)
    parser.add_argument("--volume-limit-pct", type=float, default=10.0)
    parser.add_argument("--bar-volume-limit-pct", type=float, default=50.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        limits = (args.price_limit_pct, args.volume_limit_pct, args.bar_volume_limit_pct)
        if not all(math.isfinite(v) and 0 < v <= 100 for v in limits):
            raise ValueError("comparison limits must be finite percentages between 0 and 100")
        now = datetime.now(IST)
        ticker = symbol(args.symbol, "NSE")
        session = _session_day(now, args.session)
        report = cross_check(ticker, session, now, *limits)
    except (DataError, ValueError) as exc:
        print("provider-cross-check: " + str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        print(f"Read-only five-minute comparison: {ticker}, {session} IST")
        for name, item in report["sources"].items():
            print(f"  {name}: {item['status']} - {item['detail']} ({item['bars']} bars)")
        for name, item in report["comparisons"].items():
            print(f"  {name}: {item['status']} - {item['detail']}")
            if item.get("matched_bars") is not None:
                print(f"    matched={item['matched_bars']} OHLC max %=" +
                      ", ".join(f"{field}:{item['max_ohlc_difference_pct'][field]['pct']:.4f}"
                                for field in FIELDS))
                print(f"    volume total difference={item['total_volume_difference_pct']:.4f}%"
                      f", max bar difference={item['max_bar_volume_difference_pct']['pct']:.4f}%")
                largest = max(FIELDS, key=lambda field: item["max_ohlc_difference_pct"][field]["pct"])
                print(f"    largest price difference: {largest} at "
                      f"{item['max_ohlc_difference_pct'][largest]['timestamp']}; "
                      f"largest volume difference at {item['max_bar_volume_difference_pct']['timestamp']}")
        print("Overall: " + report["overall"])
        print(report["note"])
    return 1 if report["overall"] == "DIVERGENT_OR_FAILED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
