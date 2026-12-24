"""Foreground, paper-only NSE market scanner and candidate monitor.

The engine schedules work while its process is running. It never places an
order. Stage 4 can consume verified, once-only candidate events from state.
"""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
import json
import math
import os
from pathlib import Path
import sys
import time as clock_time
from uuid import uuid4

from .core import IST, DataError
from .entry_timer import evaluate as evaluate_entry, parse_chart as parse_entry_chart
from .intraday_sources import _bars_chart
from .market_data_manager import FeedUnavailable, MarketDataManager, _valid_ticker
from .provider_credentials import get_credential
from . import market_scanner as scanner
from . import daily_scan

DEFAULT_STATE = Path("trader/state/market-engine.json")
USER_SETTINGS = Path("trader/settings/market_engine.json")
SESSION_OPEN = time(9, 15)
FIRST_BROAD = time(9, 35)
LAST_NEW_SIGNAL = time(15, 10)
SESSION_END = time(15, 15)


class EngineError(ValueError):
    pass


def _settings(**overrides):
    values = {"broad_batch_size": 10, "detailed_batch_size": 2,
              "max_candidates": 8, "candidate_ttl_minutes": 45,
              "min_price": 20.0, "min_broad_volume": 10000.0,
              "min_turnover_inr": 1000000.0, "min_range_pct": 0.1,
              "max_range_pct": 8.0, "max_spread_pct": 0.5,
              "max_signal_age_minutes": 5.0,
              "intraday_strategy_version": "intra-orb-legacy-v1"}
    unknown = set(overrides) - set(values)
    if unknown:
        raise EngineError("unknown market-engine settings: " + ", ".join(sorted(unknown)))
    values.update(overrides)
    from .strategy_contracts import CANDIDATES, LEGACY
    if values["intraday_strategy_version"] not in (
            LEGACY["intraday"], CANDIDATES["intraday"]):
        raise EngineError("INVALID_INTRADAY_PROFILE_VERSION")
    if values["intraday_strategy_version"] == CANDIDATES["intraday"]:
        # Top 25 execution shortlist is a strategy selection, not the old
        # eight-symbol detailed-quote resource bound.
        values["max_candidates"] = max(25, values["max_candidates"])
        values["broad_batch_size"] = max(25, values["broad_batch_size"])
        # With Upstox alone, all 25 live candidates are sampled once per
        # five-minute breakout TTL. An explicitly configured FYERS fallback
        # retains its quota check below; no invented unlimited data calls.
        if not (get_credential("FYERS_APP_ID") and
                get_credential("FYERS_ACCESS_TOKEN")):
            values["detailed_batch_size"] = max(
                5, values["detailed_batch_size"])
        values["max_spread_pct"] = min(.12, values["max_spread_pct"])
        values["min_price"] = max(100.0, values["min_price"])
    if any(not isinstance(values[k], int) or isinstance(values[k], bool) or values[k] < 1
           for k in ("broad_batch_size", "detailed_batch_size", "max_candidates",
                     "candidate_ttl_minutes")):
        raise EngineError("market-engine batch sizes, candidate limit and TTL must be positive integers")
    if any(not isinstance(values[k], (int, float)) or isinstance(values[k], bool) or
           not math.isfinite(values[k]) or values[k] < 0
           for k in ("min_price", "min_broad_volume", "min_turnover_inr", "min_range_pct",
                     "max_range_pct", "max_spread_pct", "max_signal_age_minutes")):
        raise EngineError("market-engine numeric filters must be finite and nonnegative")
    if values["max_range_pct"] <= values["min_range_pct"] or values["max_spread_pct"] <= 0:
        raise EngineError("market-engine volatility and spread limits are inconsistent")
    # FYERS Standard currently permits 5,000 Data API requests/day. Count one
    # FYERS request per broad symbol and up to four per detailed symbol-minute
    # (two histories, quote, status), with headroom for manual checks.
    # Gemini refreshes up to 25 approved names in addition to the ordinary
    # rotating batch. Include that bounded work in fallback quota admission.
    broad_requests = values["broad_batch_size"] + (
        25 if values["intraday_strategy_version"] == CANDIDATES["intraday"] else 0)
    projected_fyers = broad_requests * 68 + values["detailed_batch_size"] * 4 * 336
    if get_credential("FYERS_APP_ID") and get_credential("FYERS_ACCESS_TOKEN") and \
            projected_fyers > 4500:
        raise EngineError("configured scan pace could exceed FYERS Standard data limits")
    return values


def _empty(day):
    return {"version": 1, "day": day, "broad_cursor": 0, "detail_cursor": 0,
            "broad_scanned_symbols": [], "premarket": {"status": "NOT_RUN", "watchlist": []},
            "last_broad_slot": None, "last_detail_slot": None,
            "last_broad": None, "last_detailed": None,
            "candidates": {}, "signals": [], "last_cycle": None,
            "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False}


def _read_state(path):
    if path.is_symlink():
        raise EngineError("market-engine state must not be a symlink")
    if not path.is_file():
        return _empty(None)
    if path.stat().st_size > 2_000_000:
        raise EngineError("market-engine state exceeds size limit")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise EngineError("market-engine state is corrupt; inspect before restarting") from exc
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("candidates"), dict) or \
            not isinstance(doc.get("signals"), list) or doc.get("orders_possible") is not False:
        raise EngineError("market-engine state has an unexpected schema")
    if any(not isinstance(candidate, dict) for candidate in doc["candidates"].values()) or \
            any(not isinstance(signal, dict) for signal in doc["signals"]) or \
            doc.get("last_broad") is not None and not isinstance(doc["last_broad"], dict):
        raise EngineError("market-engine state has malformed candidate or coverage records")
    premarket = doc.get("premarket")
    if isinstance(premarket, list) and len(premarket) == 1 and isinstance(premarket[0], dict):
        # Recover the exact report saved by the former trailing-comma tuple
        # bug; preserve its source fields rather than inventing a selection.
        doc["premarket"] = premarket[0]
    elif premarket is not None and not isinstance(premarket, dict):
        raise EngineError("market-engine premarket report has an unexpected schema")
    from .strategy_contracts import stamp
    for signal in doc["signals"]:
        stamp(signal, "intraday")
    return doc


def _write_state(path, doc):
    path = Path(path)
    if path.is_symlink():
        raise EngineError("market-engine state must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Parallel/manual scanner invocations must never use the same temporary
    # pathname. Exclusive creation also prevents a stale .tmp symlink from
    # redirecting a state write outside this paper workspace.
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(doc, sort_keys=True, indent=2,
                                    allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise EngineError("market-engine state path changed to a symlink")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _metrics(bars, quote):
    if not bars:
        raise EngineError("no completed five-minute bars")
    day = datetime.fromisoformat(bars[-1]["timestamp"]).date()
    today = [b for b in bars if datetime.fromisoformat(b["timestamp"]).date() == day]
    volume = sum(b["volume"] for b in today)
    turnover = sum(b["close"] * b["volume"] for b in today)
    open_price = today[0]["open"]
    range_pct = 100 * (max(b["high"] for b in today) - min(b["low"] for b in today)) / open_price
    vwap = sum(((b["high"] + b["low"] + b["close"]) / 3) * b["volume"] for b in today) / volume
    closes = [b["close"] for b in bars]
    ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    rsi14 = None
    if len(closes) >= 15:
        changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
        gain = sum(max(0, x) for x in changes) / 14
        loss = sum(max(0, -x) for x in changes) / 14
        rsi14 = 100 if loss == 0 else 100 - 100 / (1 + gain / loss)
    atr14 = None
    if len(bars) >= 15:
        ranges = [max(bars[i]["high"] - bars[i]["low"],
                      abs(bars[i]["high"] - closes[i - 1]),
                      abs(bars[i]["low"] - closes[i - 1]))
                  for i in range(len(bars) - 14, len(bars))]
        atr14 = sum(ranges) / 14
    bid, ask = quote.get("bid"), quote.get("ask")
    spread_pct = None
    if bid is not None and ask is not None:
        bid, ask = float(bid), float(ask)
        if all(math.isfinite(x) and x > 0 for x in (bid, ask)) and ask >= bid:
            spread_pct = 100 * (ask - bid) / ((ask + bid) / 2)
    return {"day_volume": volume, "turnover_inr": round(turnover, 2),
            "range_pct": round(range_pct, 3), "vwap": round(vwap, 3),
            "spread_pct": None if spread_pct is None else round(spread_pct, 4),
            "ma20": None if ma20 is None else round(ma20, 3),
            "rsi14": None if rsi14 is None else round(rsi14, 2),
            "atr14": None if atr14 is None else round(atr14, 3)}


class ContinuousMarketEngine:
    """One bounded scan cycle at a time; no account or order API dependency."""

    def __init__(self, symbols, state_path=DEFAULT_STATE, manager=None, broad_fetch=None,
                 daily_fetch=None,
                 **settings):
        self.symbols = list(dict.fromkeys(symbols))
        if not self.symbols or any(not s.endswith(".NS") for s in self.symbols):
            raise EngineError("provide at least one canonical NSE EQ ticker")
        for ticker in self.symbols:
            _valid_ticker(ticker)
        self.state_path = Path(state_path)
        self.manager = manager or MarketDataManager(
            stream_cache_path=self.state_path.with_name("market-stream-quotes.json"))
        self.broad_fetch = broad_fetch or self._fetch_broad
        self.daily_fetch = daily_fetch or daily_scan.scan_nse_daily
        self._configured_settings = dict(settings)
        self.settings = _settings(**settings)
        self.state = _read_state(self.state_path)
        self._last_provider_call = None

    def _pace(self):
        if not (get_credential("FYERS_APP_ID") and get_credential("FYERS_ACCESS_TOKEN")):
            return
        now = clock_time.monotonic()
        if self._last_provider_call is not None:
            clock_time.sleep(max(0, 0.3 - (now - self._last_provider_call)))
        self._last_provider_call = clock_time.monotonic()

    def _fetch_broad(self, symbols, now):
        pause = 0.3 if get_credential("FYERS_APP_ID") and get_credential("FYERS_ACCESS_TOKEN") else 0
        result = scanner.fetch_spark(symbols, "1d", "5m", pause, day=now.date(), manager=self.manager)
        if pause:
            self._last_provider_call = clock_time.monotonic()
        return result

    def _expire(self, now):
        limit = now - timedelta(minutes=self.settings["candidate_ttl_minutes"])
        from .strategy_contracts import CANDIDATES
        premarket = self.state.get("premarket", {})
        approved = ({row["ticker"] for row in premarket.get("watchlist", [])}
                    if self.settings["intraday_strategy_version"] == CANDIDATES["intraday"]
                    and premarket.get("status") == "READY"
                    and premarket.get("entry_date") == now.date().isoformat() else set())
        removed = []
        for ticker, candidate in list(self.state["candidates"].items()):
            try:
                first = datetime.fromisoformat(candidate["first_seen"])
                freshness = first
                if ticker in approved:
                    try:
                        seen = datetime.fromisoformat(candidate["last_seen"])
                        if seen.tzinfo is not None and first <= seen <= now:
                            # Approved Gemini names are refreshed every broad
                            # slot. Retain a recently seen watch between slots;
                            # expiring from its original admission could omit
                            # detailed checks for an entire breakout lifetime.
                            freshness = seen
                    except (KeyError, ValueError, TypeError):
                        pass
                expired = (first.tzinfo is None or freshness < limit
                           or first.date() != now.date())
            except (ValueError, KeyError, TypeError):
                expired = True
            if expired:
                removed.append(ticker)
                del self.state["candidates"][ticker]
        return removed

    def _premarket(self, now):
        """Build verified watchlist, retaining legacy daily scanner unchanged."""
        from .strategy_contracts import CANDIDATES
        if self.settings["intraday_strategy_version"] == CANDIDATES["intraday"]:
            from .intraday_orb_universe import load
            from .nifty500_universe import current_nifty500_master
            try:
                root = self.state_path.parents[2]
                members = current_nifty500_master(root, now=now)
                report = load(root, now, members)
                self.state["premarket"] = {
                    "status": "READY", "at": now.isoformat(),
                    "watchlist": [
                        {"ticker": row["ticker"], "prior_day_relative_volume":
                         row["prior_day_relative_volume"],
                         "report_date": report["research_date"]}
                        for row in report["watchlist"]],
                    "profile": CANDIDATES["intraday"],
                    "coverage": report["coverage"],
                    "index_sha256": report["index_sha256"],
                    "research_date": report["research_date"],
                    "entry_date": report["entry_date"],
                    "source": "VERIFIED_NIFTY500_UPSTOX_EOD"}
                return self.state["premarket"]
            except (ValueError, TypeError, OSError, KeyError) as exc:
                from .intraday_orb_universe import _failure
                failure = _failure(exc)
                self.state["premarket"] = {
                    "status": "BLOCKED", "at": now.isoformat(),
                    "watchlist": [], "profile": CANDIDATES["intraday"],
                    "reason": failure["reason"], "failure": failure,
                    "orders_possible": False}
                return self.state["premarket"]
        previous = now.date() - timedelta(days=1)
        result = {"status": "UNAVAILABLE", "at": now.isoformat(),
                  "source": "NSE final CM-UDiFF Bhavcopy", "watchlist": []}
        try:
            scan = self.daily_fetch(as_of=previous.isoformat(), count=35, max_hits=50)
            report_day = datetime.fromisoformat(scan["latest_report"]).date()
            if scan.get("status") not in ("OK", "PARTIAL_HISTORY") or \
                    scan.get("reports", 0) < 30 or not previous - timedelta(days=5) <= report_day <= previous:
                result["status"] = "STALE_OR_INCOMPLETE"
            else:
                universe = set(self.symbols)
                allowed = {"breakout_20d", "bull_flag", "reclaim_ma20", "oversold", "oversold_bounce"}
                for hit in scan.get("hits", []):
                    symbol = hit.get("symbol")
                    if not isinstance(symbol, str):
                        continue
                    ticker = symbol if symbol.endswith(".NS") else symbol + ".NS"
                    if ticker not in universe or hit.get("date") != report_day.isoformat() or \
                            not isinstance(hit.get("setups"), list) or not hit["setups"] or \
                            not set(hit["setups"]) <= allowed:
                        continue
                    result["watchlist"].append({"ticker": ticker, "setups": hit["setups"],
                                                "report_date": hit["date"]})
                result["status"] = "READY"
                result["latest_report"] = report_day.isoformat()
                result["total_hits"] = scan.get("total_hits", 0)
        except (FeedUnavailable, DataError, OSError, ValueError, TypeError, KeyError, IndexError):
            pass
        self.state["premarket"] = result
        return result

    def _broad(self, now):
        size = min(self.settings["broad_batch_size"], len(self.symbols))
        start = int(self.state["broad_cursor"]) % len(self.symbols)
        watched = [item["ticker"] for item in self.state.get("premarket", {}).get("watchlist", [])
                   if item.get("ticker") in self.symbols]
        ordered = list(dict.fromkeys(watched + self.symbols))
        # Every incoming Full-mode quote is prefiltered in the rotating
        # socket cache; prioritize recent movers for completed-candle
        # verification. At least half each cycle stays round-robin, so a
        # quiet ticker is never excluded from research indefinitely.
        from .full_rotation_cache import recent_movers
        movers = recent_movers(
            self.state_path.with_name("market-full-rotation.json"),
            now, self.symbols, limit=size // 2)
        step = max(1, size - len(movers))
        batch = list(dict.fromkeys(
            [ordered[(start + i) % len(ordered)] for i in range(step)] + movers))
        cursor = step
        while len(batch) < size:
            sym = ordered[(start + cursor) % len(ordered)]
            if sym not in batch:
                batch.append(sym)
            cursor += 1
        from .strategy_contracts import CANDIDATES
        if self.settings["intraday_strategy_version"] == CANDIDATES["intraday"]:
            # A rotating universe revisit can exceed a five-minute signal's
            # lifetime. Refresh every approved Gemini name each broad slot,
            # while retaining the complete ordinary rotation and mover batch.
            priority = list(dict.fromkeys(watched))
            if len(priority) > 25:
                raise EngineError("GEMINI_WATCHLIST_EXCEEDS_25")
            batch = list(dict.fromkeys(priority + batch))
        self.state["broad_cursor"] = (start + step) % len(self.symbols)
        seen = set(self.state.get("broad_scanned_symbols", []))
        self.state["broad_scanned_symbols"] = [ticker for ticker in self.symbols
                                                  if ticker in seen or ticker in batch]
        try:
            data, failures = self.broad_fetch(batch, now)
        except (FeedUnavailable, DataError, OSError, ValueError, TypeError, KeyError):
            data, failures = {}, {ticker: "PROVIDER_UNAVAILABLE" for ticker in batch}
        if not isinstance(data, dict) or not isinstance(failures, dict):
            raise EngineError("broad scanner returned an invalid result")
        cutoff = now.replace(tzinfo=None, second=0, microsecond=0)
        counts = {"attempted": len(batch), "fetched": 0, "usable": 0,
                  "shortlisted": 0, "expired_before_detail": 0, "failed": 0,
                  "not_attempted_this_cycle": len(self.symbols) - len(batch)}
        for ticker in batch:
            series = data.get(ticker)
            if not series:
                counts["failed"] += 1
                continue
            counts["fetched"] += 1
            try:
                bars = scanner.session_bars(series, now.date(), cutoff,
                                            root=self.state_path.parents[2], now=now)
                if not scanner.usable(bars, now.date(), cutoff, 3,
                                      root=self.state_path.parents[2], now=now):
                    continue
                volume = sum(b["v"] or 0 for b in bars)
                if any(b["v"] is None or b["v"] <= 0 for b in bars):
                    continue
                counts["usable"] += 1
                if bars[-1]["c"] < self.settings["min_price"] or \
                        volume < self.settings["min_broad_volume"] or not scanner.orb_candidate(bars, 3):
                    continue
                # Full OHLCV broad charts can establish that the *first*
                # opening-range breakout has already aged out. Such a stock
                # cannot produce a new first-break signal later today, so do
                # not spend scarce detailed requests on it.
                from .strategy_contracts import CANDIDATES
                candidate_profile = (self.settings["intraday_strategy_version"] ==
                                     CANDIDATES["intraday"])
                first_break = None if candidate_profile else scanner.orb_hit(bars, 3)
                if first_break is not None and (
                        now.replace(tzinfo=None) - first_break["_t"]
                        ).total_seconds() / 60 > self.settings["max_signal_age_minutes"]:
                    counts["expired_before_detail"] += 1
                    existing = self.state["candidates"].get(ticker)
                    if existing is not None:
                        existing["status"] = "EXPIRED_TRIGGER"
                        existing["checks"] = ["TRIGGER_OLDER_THAN_MAX_AGE"]
                        existing["trigger_at"] = first_break["_t"].replace(
                            tzinfo=IST).isoformat()
                    continue
                if candidate_profile and ticker not in {
                        row["ticker"] for row in
                        self.state.get("premarket", {}).get("watchlist", [])}:
                    continue
                counts["shortlisted"] += 1
                existing = self.state["candidates"].get(ticker)
                if existing is None and len(self.state["candidates"]) >= self.settings["max_candidates"]:
                    # A small detailed watch must keep admitting new research
                    # hits after old, failed or untriggered watches age out.
                    disposable = []
                    priority = {"DATA_UNAVAILABLE": (0, 5),
                                "EXPIRED_TRIGGER": (1, 5),
                                "SIGNAL_ALREADY_RECORDED": (2, 5),
                                "QUALITY_BLOCKED": (3, 15),
                                "MONITORING": (4, 15)}
                    for watched, item in self.state["candidates"].items():
                        if item.get("status") not in priority:
                            continue
                        rank, minimum_age = priority[item["status"]]
                        try:
                            first = datetime.fromisoformat(item["first_seen"])
                            age = (now - first).total_seconds() / 60
                        except (KeyError, TypeError, ValueError):
                            age = 999
                        if age >= minimum_age:
                            disposable.append((rank, first.isoformat() if age != 999 else "", watched))
                    if disposable:
                        del self.state["candidates"][min(disposable)[2]]
                if existing is None and len(self.state["candidates"]) < self.settings["max_candidates"]:
                    self.state["candidates"][ticker] = {
                        "ticker": ticker, "first_seen": now.isoformat(), "last_seen": now.isoformat(),
                        "broad_source": (series.get("meta") or {}).get("data_provider", "UNSPECIFIED"),
                        "status": "RESEARCH_CANDIDATE", "orders_possible": False}
                elif existing is not None:
                    existing["last_seen"] = now.isoformat()
            except (KeyError, ValueError, TypeError, IndexError, OSError):
                continue
        return counts

    def _detail_one(self, ticker, now, *, live=False):
        from .orb_gemini import ORBGeminiError
        from .orb_macro_blackout import MacroBlackoutError
        candidate = self.state["candidates"][ticker]
        try:
            self._pace()
            from .strategy_contracts import CANDIDATES
            candidate_profile = (self.settings["intraday_strategy_version"] ==
                                 CANDIDATES["intraday"])
            if candidate_profile and ticker not in {
                    row["ticker"] for row in
                    self.state.get("premarket", {}).get("watchlist", [])}:
                raise EngineError("ORB_GEMINI_NOT_IN_TOP_25")
            five = self.manager.fetch_candles(ticker, "5d" if candidate_profile else "1d",
                                              interval=5,
                                              require_entry_ready=True, allow_yahoo=False)
            self._pace()
            one = self.manager.fetch_candles(ticker, "1d", interval=1,
                                             require_entry_ready=True, allow_yahoo=False)
            self._pace()
            quote = self.manager.fetch_quote(ticker, require_fresh=True,
                                             max_age_seconds=10)
            if not (five.get("entry_ready") and one.get("entry_ready") and
                    quote.get("entry_ready")):
                raise EngineError("broker data did not pass all entry-readiness gates")
            # Live requests can outlast a session-proof refresh. Evaluate new
            # evidence at the actual decision time, never at cycle start.
            # Explicit replay calls retain their supplied point-in-time clock.
            if live:
                now = datetime.now(IST)
            metrics = _metrics(five["bars"], quote)
            candidate["metrics"] = metrics
            candidate["five_minute_provider"] = five["provider"]
            candidate["one_minute_provider"] = one["provider"]
            candidate["quote_provider"] = quote["provider"]
            candidate["quote_transport"] = quote.get("quote_transport", "REST")
            candidate["last_verified_at"] = now.isoformat()
            candidate.pop("feed_details", None)
            candidate.pop("last_error_type", None)
            reasons = []
            if metrics["turnover_inr"] < self.settings["min_turnover_inr"]:
                reasons.append("ILLIQUID")
            if not self.settings["min_range_pct"] <= metrics["range_pct"] <= self.settings["max_range_pct"]:
                reasons.append("VOLATILITY_OUTSIDE_LIMIT")
            if metrics["spread_pct"] is None:
                reasons.append("SPREAD_UNVERIFIED")
            elif metrics["spread_pct"] > self.settings["max_spread_pct"]:
                reasons.append("SPREAD_TOO_WIDE")
            raw5, _ = _bars_chart(ticker, five["bars"], 5, five["source"])
            chart5 = parse_entry_chart(raw5, ticker, "5m", five["source"])
            chart5["entry_ready"] = True
            if candidate_profile:
                from .orb_gemini import first_signal, entry_quote
                from .market_session_runtime import current_window
                from .intraday_orb_universe import load
                from .nifty500_universe import current_nifty500_master
                root = self.state_path.parents[2]
                proof = current_window(now.date(), root=root, now=now)
                from .orb_macro_blackout import entry_clear
                macro = entry_clear(now.date(), root=root, now=now)
                verified = load(root, now, current_nifty500_master(root, now=now))
                selected = next(row for row in verified["watchlist"]
                                if row["ticker"] == ticker)
                from .orb_gemini import validate_nightly
                validate_nightly(verified["market"], selected)
                # EOD/context lookups can span a bar or expiry boundary too.
                if live:
                    now = datetime.now(IST)
                    proof = current_window(now.date(), root=root, now=now)
                gemini = first_signal(
                    five["bars"], now, session_normal=bool(
                        isinstance(proof, dict) and proof.get("kind") == "NORMAL"))
                if now >= datetime.fromisoformat(gemini["expires_at"]):
                    candidate["status"] = "EXPIRED_TRIGGER"
                    candidate["checks"] = ["ORB_SIGNAL_NEXT_BAR_EXPIRED"]
                    return None
                entry_quote(
                    quote, now=now, expected=ticker,
                    previous_close=selected["prev_close"],
                    opening_price=gemini["session_open_price"],
                    verified_normal=isinstance(proof, dict) and
                    proof.get("kind") == "NORMAL")
                result5 = {
                    "status": "TRIGGERED", "level": gemini["or_high"],
                    "range_low": gemini["or_low"], "last_close":
                    gemini["signal_close"],
                    "trigger_at": gemini["trigger_at"],
                    "trigger_bar_start": gemini["at"],
                    "volume_multiple": gemini["volume_multiple"],
                    "atr14_5m": gemini["atr14_5m"],
                    "stop_inr": gemini["stop_inr"],
                    "expires_at": gemini["expires_at"]}
            else:
                result5 = evaluate_entry(chart5, now, interval="5m", live=True,
                                         root=self.state_path.parents[2])
            raw1, _ = _bars_chart(ticker, one["bars"], 1, one["source"])
            chart1 = parse_entry_chart(raw1, ticker, "1m", one["source"])
            chart1["entry_ready"] = True
            last1 = max((bar for bar in chart1["bars"] if bar["time"].date() == now.date() and
                         bar["time"] + timedelta(minutes=1) <= now),
                        key=lambda bar: bar["time"], default=None)
            candidate["one_minute_last_bar"] = last1["time"].isoformat() if last1 else None
            candidate["five_minute_status"] = result5["status"]
            candidate["five_minute_reason"] = result5.get("reason")
            candidate["breakout_level"] = result5.get("level")
            candidate["five_minute_last_close"] = result5.get("last_close")
            candidate["distance_pct"] = result5.get("distance_pct")
            candidate["trigger_at"] = result5.get("trigger_at")
            candidate["checks"] = reasons
            if not last1 or last1["time"] + timedelta(minutes=1) < now - timedelta(minutes=2):
                reasons.append("ONE_MINUTE_STALE")
            if last1 and abs(float(quote["price"]) / last1["close"] - 1) > 0.02:
                reasons.append("QUOTE_BAR_DIVERGENCE")
            if not candidate_profile and result5["status"] == "TRIGGERED" and last1 and \
                    last1["close"] <= result5["level"]:
                reasons.append("ONE_MINUTE_BELOW_BREAKOUT")
            if result5["status"] != "TRIGGERED" or reasons:
                candidate["status"] = "MONITORING" if not reasons else "QUALITY_BLOCKED"
                return None
            trigger = datetime.fromisoformat(result5["trigger_at"])
            if (now - trigger).total_seconds() / 60 > self.settings["max_signal_age_minutes"]:
                candidate["status"] = "EXPIRED_TRIGGER"
                candidate["checks"] = ["TRIGGER_OLDER_THAN_MAX_AGE"]
                return None
            signal_id = f"{now.date()}|{ticker}|orb|{result5['trigger_bar_start']}"
            if any(item.get("id") == signal_id for item in self.state["signals"]):
                candidate["status"] = "SIGNAL_ALREADY_RECORDED"
                return None
            event = {"id": signal_id, "ticker": ticker, "setup": "orb",
                     "trigger_at": result5["trigger_at"], "recorded_at": now.isoformat(),
                     "exchange": "NSE", "instrument_id": "NSE:" + ticker[:-3] + "-EQ",
                     "instrument_id_type": "NSE_EQ_SYMBOL",
                     "five_minute_bar_complete": True,
                     "one_minute_last_bar": candidate["one_minute_last_bar"],
                     "one_minute_last_close": last1["close"],
                     "five_minute_last_close": (result5["last_close"] if candidate_profile
                                                else five["bars"][-1]["close"]),
                     "opening_range_high": result5["level"],
                     "opening_range_low": result5["range_low"],
                     "quote_at": quote["time"], "quote_price": quote["price"],
                     "market_status_verified": True,
                     "data_gaps": 0, "volume_quality": "POSITIVE",
                     "source_5m": five["provider"], "source_1m": one["provider"],
                     "quote_source": quote["provider"],
                     "quote_transport": quote.get("quote_transport", "REST"),
                     "metrics": metrics,
                     "status": "AWAITING_AI_REVIEW", "orders_possible": False}
            if candidate_profile:
                from .orb_signal_evidence import snapshot as evidence_snapshot, save as save_evidence
                source_digest = save_evidence(root, evidence_snapshot(ticker, five, now, signal=gemini))
                event.update({
                    "orb_scanner_evidence_sha256": source_digest,
                    "strategy_version": CANDIDATES["intraday"],
                    "atr14_5m": result5["atr14_5m"],
                    "initial_stop_inr": result5["stop_inr"],
                    "signal_close": result5["last_close"],
                    "volume_multiple": result5["volume_multiple"],
                    "expires_at": result5["expires_at"],
                    "entry_research_date": verified["research_date"],
                    "entry_research_sha256": verified["index_sha256"],
                    "market_regime": verified["market"],
                    "macro_entry_clear": macro["status"] == "CLEAR_FOR_ENTRY_RESEARCH",
                    "nifty500_top25_verified": True,
                    "prior_close": selected["prev_close"],
                    "session_open_price": gemini["session_open_price"],
                    "sector": selected["sector"],
                })
            from .strategy_contracts import stamp
            stamp(event, "intraday")
            self.state["signals"].append(event)
            candidate["status"] = "AWAITING_AI_REVIEW"
            return event
        except (FeedUnavailable, DataError, EngineError, OSError, ValueError, TypeError,
                KeyError, IndexError) as exc:
            if isinstance(exc, ORBGeminiError) and str(exc) in (
                    "ORB_NO_QUALIFIED_FRESH_BREAKOUT",
                    "ORB_OPENING_GAP_OUTSIDE_BAND", "ORB_SPREAD_OVER_12BPS"):
                waiting = str(exc) == "ORB_NO_QUALIFIED_FRESH_BREAKOUT"
                candidate.update(status="MONITORING" if waiting else "QUALITY_BLOCKED",
                                 trigger_at=None,
                                 five_minute_status="NOT_TRIGGERED" if waiting else "BLOCKED",
                                 five_minute_reason=str(exc), checks=[str(exc)])
                candidate.pop("last_error_type", None)
                candidate.pop("feed_details", None)
                return None
            if isinstance(exc, MacroBlackoutError):
                reason = str(exc)
                blocked = reason in (
                    "ORB_RBI_MPC_POLICY_DAY", "ORB_UNION_BUDGET_DAY",
                    "ORB_UNION_BUDGET_ADJACENT_DAY",
                    "ORB_ADJACENT_MIDWEEK_NSE_HOLIDAY")
                candidate.update(status="QUALITY_BLOCKED" if blocked else "DATA_UNAVAILABLE",
                                 five_minute_status="BLOCKED", five_minute_reason=reason,
                                 trigger_at=None, checks=[reason])
                candidate.pop("feed_details", None)
                candidate.pop("last_error_type", None)
                return None
            candidate["status"] = "DATA_UNAVAILABLE"
            candidate["five_minute_status"] = None
            candidate["five_minute_reason"] = None
            candidate["trigger_at"] = None
            attempts = exc.attempts if isinstance(exc, FeedUnavailable) else []
            candidate["checks"] = [
                f"{attempt['source']}_{attempt.get('reason') or attempt['status']}"
                for attempt in attempts
                if isinstance(attempt, dict) and attempt.get("source") in ("UPSTOX", "FYERS")
                and isinstance(attempt.get("reason") or attempt.get("status"), str)
            ] or ["VERIFIED_FEED_OR_CALCULATION_FAILED"]
            candidate["feed_details"] = [
                f"{attempt['source']}: {attempt['detail']}"
                for attempt in attempts
                if isinstance(attempt, dict) and attempt.get("source") in ("UPSTOX", "FYERS")
                and isinstance(attempt.get("detail"), str)
            ][:2]
            candidate["last_error_type"] = type(exc).__name__
            return None

    def _detail(self, now, *, live=False):
        tickers = sorted(ticker for ticker, candidate in self.state["candidates"].items()
                         if candidate.get("status") not in (
                             "EXPIRED_TRIGGER", "SIGNAL_ALREADY_RECORDED"))
        if not tickers:
            return {"attempted": 0, "verified_live": 0, "new_signals": []}
        size = min(self.settings["detailed_batch_size"], len(tickers))
        start = int(self.state["detail_cursor"]) % len(tickers)
        batch = [tickers[(start + i) % len(tickers)] for i in range(size)]
        self.state["detail_cursor"] = (start + size) % len(tickers)
        signals = []
        verified = 0
        for ticker in batch:
            started = datetime.now(IST) if live else now
            signal = self._detail_one(ticker, started, live=live)
            if signal:
                signals.append(signal)
            stamp = self.state["candidates"][ticker].get("last_verified_at")
            try:
                checked = datetime.fromisoformat(stamp)
                ended = datetime.now(IST) if live else now
                if checked.tzinfo is not None and started <= checked <= ended:
                    verified += 1
            except (TypeError, ValueError):
                pass
        return {"attempted": len(batch), "verified_live": verified,
                "new_signals": signals, "not_attempted_this_cycle": len(tickers) - len(batch)}

    def cycle(self, now=None):
        live = now is None
        now = datetime.now(IST) if now is None else now
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise EngineError("market-engine clock must include a timezone")
        now = now.astimezone(IST)
        if self.state["day"] != now.date().isoformat():
            self.state = _empty(now.date().isoformat())
        from .strategy_controls import explicit
        preferences = explicit(self.state_path.parents[2])
        strategy_enabled = preferences is None or preferences["intraday"]["enabled"]
        if preferences is not None:
            selected = preferences["intraday"]["strategy_version"]
            if selected != self.settings["intraday_strategy_version"]:
                self.settings = _settings(**{**self._configured_settings, "intraday_strategy_version": selected})
                self.state["candidates"] = {}
                self.state["premarket"] = {"status": "NOT_RUN"}
                self.state["last_broad_slot"] = None
        self.state["strategy_enabled"] = strategy_enabled
        expired = self._expire(now)
        runtime_root = self.state_path.parent.parent.parent
        window = scanner.session(now.date(), now=now, root=runtime_root)
        eligible = window is not None
        reason = None if eligible else scanner.trading_day(
            now.date(), now=now, root=runtime_root)[1]
        opening, closing = window if window else (SESSION_OPEN, SESSION_END)
        special = eligible and opening != SESSION_OPEN
        # Shift the initial ORB scan to the actual continuous-session open.
        # Keep the final entry cutoff conservative, never using CAS auctions.
        start = datetime.combine(now.date(), opening, IST)
        first_broad = (start + timedelta(minutes=20)).time()
        last_signal = (datetime.combine(now.date(), closing, IST) -
                       timedelta(minutes=5)).time()
        if opening == SESSION_OPEN:
            last_signal = min(last_signal, LAST_NEW_SIGNAL)
        active = strategy_enabled and eligible and opening <= now.time() < closing
        from .strategy_contracts import CANDIDATES
        candidate_profile = (self.settings["intraday_strategy_version"] ==
                             CANDIDATES["intraday"])
        if strategy_enabled and eligible and (
                (time(8, 30) <= now.time() < opening and
                 self.state.get("premarket", {}).get("status") == "NOT_RUN") or
                (candidate_profile and opening <= now.time() < time(13, 30)
                 and self.state.get("premarket", {}).get("status") != "READY")):
            # Scanner restarts after 09:15 must still recover the approved
            # top25 nightly watchlist; 08:30 is not its only load chance.
            self._premarket(now)
        broad = None
        detail = None
        if candidate_profile:
            # No new Gemini candidates outside the report's ordinary
            # completed-signal window; legacy scanner remains unchanged.
            from .market_session_runtime import current_window
            proof = current_window(now.date(), root=runtime_root, now=now)
            active = (active and isinstance(proof, dict) and
                      proof.get("kind") == "NORMAL" and
                      opening == SESSION_OPEN)
            last_signal = min(last_signal, time(13, 35))
        if active and first_broad <= now.time() < last_signal:
            broad_slot = int((now - start).total_seconds() // 300)
            if self.state["last_broad_slot"] != broad_slot:
                broad = self._broad(now)
                self.state["last_broad_slot"] = broad_slot
                self.state["last_broad"] = {"at": now.isoformat(), "counts": broad}
        if active and now.time() < last_signal:
            detail_slot = int((now - start).total_seconds() // 60)
            if self.state["last_detail_slot"] != detail_slot:
                detail = self._detail(now, live=live)
                self.state["last_detail_slot"] = detail_slot
                self.state["last_detailed"] = {"at": now.isoformat(),
                                               "attempted": detail["attempted"],
                                               "verified_live": detail["verified_live"]}
        status = ("MARKET_CLOSED" if not eligible else "WAIT_SESSION" if not active else
                  "MONITORING" if now.time() < last_signal else "NEW_SIGNALS_CLOSED")
        if not strategy_enabled:
            status = "DISABLED"
        last_broad = self.state.get("last_broad") or {}
        last_broad_counts = last_broad.get("counts") or {}
        coverage_clock = datetime.now(IST) if live else now
        live_now = 0
        for candidate in self.state["candidates"].values():
            try:
                checked = datetime.fromisoformat(candidate["last_verified_at"])
                if active and checked.tzinfo is not None and \
                        0 <= (coverage_clock - checked).total_seconds() <= 120 and \
                        candidate.get("status") != "DATA_UNAVAILABLE":
                    live_now += 1
            except (KeyError, ValueError, TypeError):
                pass
        coverage = {"universe": len(self.symbols), "attempted_this_broad_cycle":
                    broad["attempted"] if broad else 0,
                    "usable_broad_charts": broad["usable"] if broad else 0,
                    "reliable_live_this_detail_cycle": detail["verified_live"] if detail else 0,
                    "latest_broad_scan_at": last_broad.get("at"),
                    "latest_broad_scanned": last_broad_counts.get("usable", 0),
                    "reliable_live_now": live_now,
                    "not_covered_by_broad_scan_this_cycle": len(self.symbols) -
                    (broad["attempted"] if broad else 0),
                    "not_proven_reliable_live": len(self.symbols) - live_now,
                    "securities_scanned": len(self.state.get("broad_scanned_symbols", [])),
                    "securities_reliable_live": live_now,
                    "securities_not_covered": len(self.symbols) -
                    len(self.state.get("broad_scanned_symbols", [])),
                    "candidate_pool": len(self.state["candidates"])}
        result = {"at": now.isoformat(), "status": status, "reason": reason if not eligible else None,
                  "broad": broad, "detailed": detail, "expired": expired,
                  "coverage": coverage, "orders_possible": False}
        self.state["last_cycle"] = result
        self.state["signals"] = self.state["signals"][-500:]
        _write_state(self.state_path, self.state)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader market-engine",
                                     description="Continuous NSE paper-research scanner; no orders")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("once", "run", "status"):
        p = sub.add_parser(name)
        p.add_argument("--state", default=str(DEFAULT_STATE))
        if name != "status":
            p.add_argument("--universe", help="optional restricted NIFTY 500 watchlist; no broad NSE universe")
            p.add_argument("--symbols", help="comma-separated NSE EQ tickers, for bounded research")
            p.add_argument("--broad-batch-size", type=int)
            p.add_argument("--detailed-batch-size", type=int)
            p.add_argument("--max-candidates", type=int)
            p.add_argument("--max-cycles", type=int, default=None)
    a = parser.parse_args(argv)
    try:
        if a.command == "status":
            print(json.dumps(_read_state(Path(a.state)), indent=2))
            return 0
        if a.max_cycles is not None and a.max_cycles < 1:
            raise EngineError("--max-cycles must be positive")
        from .nifty500_universe import load_nifty500_master
        # Even an explicit --symbols / --universe research override cannot
        # expand new paper signals beyond the current official index.
        index = load_nifty500_master(Path(a.state).parent.parent.parent)
        if a.symbols:
            from .entry_timer import ticker as canonical
            symbols = [canonical(s.strip()) for s in a.symbols.split(",") if s.strip()]
        elif a.universe:
            symbols = scanner.symbols_from_file(a.universe)
        else:
            symbols = sorted(index)
        if not symbols or any(ticker not in index for ticker in symbols):
            raise EngineError("NIFTY500_MEMBERSHIP_REQUIRED")
        saved_settings = {}
        if USER_SETTINGS.is_file():
            if USER_SETTINGS.stat().st_size > 64_000:
                raise EngineError("market settings exceed size limit")
            saved_settings = json.loads(USER_SETTINGS.read_text(encoding="utf-8"))
            if not isinstance(saved_settings, dict):
                raise EngineError("market settings must be a JSON object")
        for key, value in (("broad_batch_size", a.broad_batch_size),
                           ("detailed_batch_size", a.detailed_batch_size),
                           ("max_candidates", a.max_candidates)):
            if value is not None:
                saved_settings[key] = value
        effective_settings = _settings(**saved_settings)
        engine = ContinuousMarketEngine(symbols, state_path=a.state,
                                        **effective_settings)
        # Only full_rotation_bridge owns the Upstox NIFTY 500 Full socket.
        # A manually run scanner must not create a second watched-name socket.
        restricted = tuple(symbols) if a.symbols or a.universe else None
        cycles = 0
        while True:
            if a.command == "run":
                from .nifty500_universe import current_nifty500_master
                # Refresh current verified membership on every manual scanner
                # cycle, without making an HTTP call in this control path.
                membership = current_nifty500_master(
                    Path(a.state).parent.parent.parent)
                current = (sorted(membership) if restricted is None else
                           [ticker for ticker in restricted if ticker in membership])
                if not current:
                    raise EngineError("NIFTY500_MEMBERSHIP_REQUIRED")
                if current != engine.symbols:
                    valid = set(current)
                    engine.symbols = current
                    engine.state["candidates"] = {
                        t: row for t, row in engine.state["candidates"].items()
                        if t in valid}
                    engine.state["signals"] = [
                        row for row in engine.state["signals"]
                        if row.get("ticker") in valid]
                    engine.state["broad_scanned_symbols"] = [
                        t for t in engine.state.get("broad_scanned_symbols", [])
                        if t in valid]
                    engine.state["broad_cursor"] = 0
                    engine.state["detail_cursor"] = 0
                    engine.state["last_broad_slot"] = None
                    engine.state["last_detail_slot"] = None
            result = engine.cycle()
            print(json.dumps(result, allow_nan=False), flush=True)
            cycles += 1
            if a.command == "once" or a.max_cycles is not None and cycles >= a.max_cycles:
                return 0
            clock_time.sleep(30)
    except KeyboardInterrupt:
        return 0
    except (EngineError, scanner.ScanError, DataError, OSError, ValueError, TypeError, KeyError) as exc:
        print("market-engine: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
