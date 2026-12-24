"""Read-only market-data selection and validation. No trading API imports.

Five-minute candles are start-stamped in IST. NSE public daily reports and the
delayed CM quote service are never represented as intraday candles. A Yahoo
candle can support labeled research, but cannot authorize a new paper entry.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import json
import math
import re
from pathlib import Path
import urllib.error

from .core import DataError, IST, completed_bar_age_limit
from .provider_credentials import credential_status, get_credential

PROVIDER_ORDER = ("UPSTOX", "FYERS", "NSE", "YAHOO")
OPEN = time(9, 15)
CLOSE = time(15, 15)
DEFAULT_AUDIT = Path("trader/state/data-provider-events.jsonl")


def provider_token_status(root=None, now=None, compose_dir=None):
    """Safe credential and last authentication result for dashboard display."""
    base = Path.cwd() if root is None else Path(root)
    statuses = credential_status(base, compose_dir=compose_dir, now=now)
    audit = base / DEFAULT_AUDIT
    latest = {}
    from .provider_audit import read
    omitted = False
    try:
        history = read(audit)
        omitted = history.files_omitted
        for event in history.events:
            try:
                provider = str(event.get("provider", "")).lower()
                if provider not in statuses or event.get("kind") not in (
                        "provider_validated", "provider_failed"):
                    continue
                if event["kind"] == "provider_failed" and event.get("reason") != "AUTH":
                    continue
                at = datetime.fromisoformat(event["at"])
                if at.tzinfo is None:
                    continue
                if provider not in latest or at >= latest[provider][0]:
                    latest[provider] = (at, event["kind"])
            except (ValueError, TypeError, KeyError, UnicodeError):
                continue
    except OSError:
        latest = {}
    if omitted:
        latest = {}  # An unread worker could contain a more recent rejection.
    for provider, status in statuses.items():
        observation = latest.get(provider)
        status["audit_sources_omitted"] = omitted
        if not status["configured"] or status["status"] == "EXPIRED":
            observation = None
        if observation and status["source"] == "dashboard":
            try:
                changed = datetime.fromtimestamp(
                    (base / "trader/secrets" / f"{provider}.json").stat().st_mtime,
                    tz=IST)
                if observation[0] < changed:
                    observation = None
            except OSError:
                observation = None
        status["auth_status"] = ("NOT_CHECKED" if not observation else
                                 "VERIFIED" if observation[1] == "provider_validated" else
                                 "AUTH_FAILED")
        status["last_auth_check_at"] = observation[0].isoformat() if observation else None
        if status["auth_status"] == "AUTH_FAILED":
            status["warning"] = True
    return statuses


class FeedUnavailable(DataError):
    """No provider passed the requested quality gate; entries must stop."""

    def __init__(self, attempts):
        self.attempts = attempts
        super().__init__("No validated market-data provider is available: " +
                         json.dumps(attempts, sort_keys=True))


def _category(exc):
    if isinstance(exc, FeedUnavailable):
        return "MARKET_STATUS_OR_FEED_UNAVAILABLE"
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return "AUTH"
        if exc.code == 429:
            return "RATE_LIMIT"
        if exc.code >= 500:
            return "OUTAGE"
        return "HTTP_ERROR"
    if isinstance(exc, (TimeoutError, urllib.error.URLError, ConnectionError)):
        return "OUTAGE"
    if isinstance(exc, (DataError, ValueError, TypeError, KeyError, OverflowError)):
        return "INVALID_DATA"
    return "UNAVAILABLE"


def _clock(value):
    now = datetime.now(IST) if value is None else value
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("market-data clock must be timezone-aware")
    return now.astimezone(IST)


def _valid_ticker(ticker):
    from .core import symbol
    if not isinstance(ticker, str) or not ticker.endswith((".NS", ".BO")):
        raise DataError("market data needs an explicit NSE/BSE cash-equity ticker")
    exchange = "NSE" if ticker.endswith(".NS") else "BSE"
    if symbol(ticker, exchange) != ticker:
        raise DataError("invalid or noncanonical cash-equity ticker")
    return exchange


def validate_candles(rows, ticker, interval=5, now=None, end_day=None, *, root="."):
    """Return completed, contiguous session bars and a conservative quality verdict.

    Historical bars are valid research data. Entry readiness additionally needs
    a current-session, recent, broker-sourced completed bar and a verified normal
    market session; the provider-specific origin gate is applied by the manager.
    """
    exchange = _valid_ticker(ticker)
    if interval not in (1, 5) or not isinstance(rows, list) or not rows:
        raise DataError("missing or unsupported one/five-minute candles")
    clock = _clock(now)
    # Resolve today's exchange-verified opening, including unusual NSE
    # special-session clocks, but retain legacy hours for historical research.
    from .market_scanner import session as nse_session
    verified_bounds = (nse_session(clock.date(), now=clock, root=root)
                       if exchange == "NSE" else None)
    active_open, active_close = verified_bounds or (OPEN, CLOSE)
    last_allowed = end_day or clock.date()
    if isinstance(last_allowed, str):
        last_allowed = date.fromisoformat(last_allowed)
    if not isinstance(last_allowed, date):
        raise DataError("invalid requested session date")
    selected, seen = [], set()
    for raw in rows:
        if not isinstance(raw, dict):
            raise DataError("candle must be an object")
        try:
            at = datetime.fromisoformat(str(raw["timestamp"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                raise ValueError("missing timezone")
            at = at.astimezone(IST)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DataError("candle lacks valid timestamp") from exc
        if at.date() > last_allowed or at > clock + timedelta(seconds=30):
            raise DataError("future or wrong-session candle")
        # Upstox can include closing-auction bars with zero volume. Those bars
        # are outside this app's conservative cash-session window.
        opened, closed = ((active_open, active_close)
                          if exchange == "NSE" and at.date() == clock.date()
                          else (OPEN, CLOSE))
        if not opened <= at.time() < closed or (
                at + timedelta(minutes=interval)).time() > closed:
            continue
        # Intraday APIs can include the current forming bar, including an
        # initial zero-volume placeholder. It is not completed evidence.
        if at + timedelta(minutes=interval) > clock:
            continue
        try:
            o, h, l, c = (float(raw[k]) for k in ("open", "high", "low", "close"))
            v = float(raw["volume"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DataError("candle lacks valid timestamp or OHLCV") from exc
        grid_minutes = (at.hour * 60 + at.minute -
                        opened.hour * 60 - opened.minute)
        if (at.second or at.microsecond or grid_minutes % interval or
                not all(math.isfinite(x) for x in (o, h, l, c, v)) or
                l <= 0 or l > min(o, c) or h < max(o, c) or v < 0 or
                (interval == 5 and v == 0)):
            raise DataError("invalid candle alignment, OHLC, or volume")
        if at in seen:
            raise DataError("duplicate candle timestamp")
        seen.add(at)
        selected.append({"timestamp": at.isoformat(), "open": o, "high": h,
                         "low": l, "close": c, "volume": v})
    if not selected:
        raise DataError("no completed normal-session candles")
    selected.sort(key=lambda b: b["timestamp"])
    by_day = {}
    for row in selected:
        at = datetime.fromisoformat(row["timestamp"])
        by_day.setdefault(at.date(), []).append(at)
    for stamps in by_day.values():
        if any(right - left != timedelta(minutes=interval)
               for left, right in zip(stamps, stamps[1:])):
            raise DataError("missing or discontinuous intraday candle")
    latest = datetime.fromisoformat(selected[-1]["timestamp"])
    latest_end = latest + timedelta(minutes=interval)
    age = (clock - latest_end).total_seconds()
    live = (latest.date() == clock.date() and
            0 <= age <= completed_bar_age_limit(interval) and
            active_open <= clock.time() < active_close)
    reasons = [] if live else ["NOT_RECENT_COMPLETED_BAR"]
    if live:
        from .market_scanner import trading_day
        session_ok, _ = trading_day(clock.date(), now=clock, root=root)
        if not session_ok:
            live = False
            reasons.append("SESSION_NOT_NORMAL")
        elif interval == 1 and selected[-1]["volume"] == 0:
            live = False
            reasons.append("LATEST_COMPLETED_BAR_ZERO_VOLUME")
        elif by_day[clock.date()][0].time() != active_open:
            live = False
            reasons.append("OPENING_BAR_MISSING")
    if exchange == "BSE" and live:
        from .calendar_source import status
        if status(clock.date(), "BSE")["state"] != "NORMAL":
            live = False
            reasons.append("BSE_SESSION_UNVERIFIED")
    return {"bars": selected, "last_bar_start": latest.isoformat(),
            "last_bar_end": latest_end.isoformat(), "age_seconds": max(0, round(age, 1)),
            "fresh_completed_bar": live, "reasons": reasons, "exchange": exchange,
            "interval_minutes": interval}


@dataclass
class ProviderHealth:
    state: dict = field(default_factory=dict)

    def available(self, provider, now):
        item = self.state.get(provider, {})
        until = item.get("cooldown_until")
        return until is None or now >= until

    def record(self, provider, outcome, now, category=None):
        item = self.state.setdefault(provider, {"failures": 0})
        item["last_checked_at"] = now.isoformat()
        item["status"] = outcome
        if outcome == "OK":
            item["failures"] = 0
            item.pop("cooldown_until", None)
            item.pop("reason", None)
        else:
            item["failures"] += 1
            item["reason"] = category or outcome
            wait = {"AUTH": 300, "RATE_LIMIT": 60, "OUTAGE": 15}.get(category, 0)
            if wait:
                item["cooldown_until"] = now + timedelta(seconds=wait)

    def snapshot(self):
        return {name: {k: (v.isoformat() if isinstance(v, datetime) else v)
                       for k, v in item.items()} for name, item in self.state.items()}


class MarketDataManager:
    def __init__(self, audit_path=DEFAULT_AUDIT, now=None,
                 stream_cache_path=None, root=None):
        self.audit_path = None if audit_path is None else Path(audit_path)
        self.now = now
        self.stream_cache_path = None if stream_cache_path is None else Path(stream_cache_path)
        # The independent watcher and paper workers share root/trader/state.
        # Derive the root from the configured cache, or use an explicit root.
        stream = self.stream_cache_path
        if root is None and stream is not None and (
                stream.parent.name == "state" and
                stream.parent.parent.name == "trader"):
            root = stream.parent.parent.parent
        self.root = Path.cwd() if root is None else Path(root)
        self.health = ProviderHealth()
        self.quote_health = ProviderHealth()
        self.status_health = ProviderHealth()
        self.daily_health = ProviderHealth()
        self.last_source = {}
        self._stream_validation_at = {}
        self.last_candle = {}
        self.status_cache = {}
        self._quote_observations = {}
        self._nse_daily_index = {}
        self._restore_sources()

    def _restore_sources(self):
        if self.audit_path is None:
            return
        from .provider_audit import read
        for event in read(self.audit_path).events:
            if isinstance(event, dict) and event.get("kind") in ("provider_selected", "provider_switch") and \
                    event.get("to") in PROVIDER_ORDER and isinstance(event.get("ticker"), str):
                capability = event.get("capability", "candles")
                self.last_source[(event["ticker"], capability)] = event["to"]
                if capability == "candles" and event.get("last_bar_start") and \
                        isinstance(event.get("last_close"), (int, float)) and \
                        math.isfinite(event["last_close"]) and event["last_close"] > 0:
                    self.last_candle[event["ticker"]] = {
                        "provider": event["to"], "last_bar_start": event["last_bar_start"],
                        "last_close": event["last_close"]}
                elif capability == "candles":
                    self.last_candle.pop(event["ticker"], None)

    def _audit(self, event):
        if self.audit_path is None:
            return
        from .provider_audit import append
        append(self.audit_path, event)

    def entry_provider_status(self, now=None):
        """Only providers with a credential that has not expired may be probed."""
        at = _clock(now if now is not None else self.now)
        statuses = credential_status(now=at)
        eligible = [name.upper() for name in ("upstox", "fyers")
                    if statuses[name]["eligible_for_probe"]]
        return {"eligible": eligible, "can_probe": bool(eligible),
                "status": {name.upper(): statuses[name]["status"]
                           for name in ("upstox", "fyers")}}

    def _selected(self, ticker, provider, now, quality=None, capability="candles"):
        previous = self.last_source.get((ticker, capability))
        if provider in ("UPSTOX", "FYERS"):
            last = self._stream_validation_at.get(provider)
            # This advisory heartbeat contains no ticker, quote or price.
            # Do not fsync the identical provider status for every Full-feed
            # instrument tick. Source changes below remain individually logged;
            # quote callbacks and protective journaling are unchanged.
            emit = (capability != "stream" or last is None or
                    not 0 <= (now - last).total_seconds() < 1)
            if emit:
                self._audit({"at": now.isoformat(), "kind": "provider_validated",
                             "provider": provider, "capability": capability})
                if capability == "stream":
                    self._stream_validation_at[provider] = now
        if previous != provider:
            event = {"at": now.isoformat(), "kind": "provider_selected" if previous is None
                     else "provider_switch", "ticker": ticker, "from": previous, "to": provider,
                     "capability": capability}
            if quality is not None:
                event.update({"last_bar_start": quality["last_bar_start"],
                              "last_close": quality["last_close"]})
            self._audit(event)
        self.last_source[(ticker, capability)] = provider
        if quality is not None and capability == "candles":
            self.last_candle[ticker] = {"provider": provider,
                                        "last_bar_start": quality["last_bar_start"],
                                        "last_close": quality["last_close"]}
        elif capability == "candles":
            self.last_candle.pop(ticker, None)

    def _reconcile(self, ticker, provider, quality):
        previous = self.last_candle.get(ticker)
        if not previous or previous["provider"] == provider:
            return
        try:
            prior_at = datetime.fromisoformat(previous["last_bar_start"])
            current_at = datetime.fromisoformat(quality["last_bar_start"])
            if prior_at.tzinfo is None or current_at.tzinfo is None:
                raise ValueError("timezone missing")
        except (ValueError, TypeError) as exc:
            raise DataError("previous provider audit has invalid timestamp") from exc
        if current_at.date() == prior_at.date() and current_at < prior_at:
            raise DataError("replacement provider candle timestamp regressed")
        if current_at == prior_at and abs(quality["last_close"] / previous["last_close"] - 1) > 0.02:
            raise DataError("replacement provider disagrees on same-bar close")

    def fetch_candles(self, ticker, range_="5d", interval=5, end_day=None,
                      require_entry_ready=False, allow_yahoo=True):
        """Try Upstox, FYERS, eligible NSE, then Yahoo; return no executable signal.

        `require_entry_ready` is for a future paper-only entry controller. It
        rejects stale and unofficial feeds rather than falling back silently.
        """
        _valid_ticker(ticker)
        if range_ not in ("1d", "5d", "1mo", "60d") or interval not in (1, 5):
            raise DataError("unsupported candle interval or range")
        now = _clock(self.now)
        attempts = []
        tokens = credential_status(now=now)
        from . import intraday_sources as source
        for provider in PROVIDER_ORDER:
            if provider == "NSE":
                attempts.append({"source": provider, "status": "NOT_SUPPORTED_FOR_INTRADAY_CANDLES"})
                continue
            if provider == "YAHOO" and not allow_yahoo:
                attempts.append({"source": provider, "status": "DISABLED"})
                continue
            if provider == "UPSTOX":
                token = get_credential("UPSTOX_ANALYTICS_TOKEN", now=now)
                configured = bool(token)
            elif provider == "FYERS":
                app_id = get_credential("FYERS_APP_ID", now=now)
                token = get_credential("FYERS_ACCESS_TOKEN", now=now)
                configured = ticker.endswith(".NS") and bool(app_id and token)
            else:
                configured = interval == 5 and end_day in (None, now.date(), now.date().isoformat())
            if not configured:
                attempts.append({"source": provider, "status": "EXPIRED"
                                 if provider in ("UPSTOX", "FYERS") and
                                 tokens[provider.lower()]["status"] == "EXPIRED" else
                                 "NOT_CONFIGURED" if provider != "YAHOO" else
                                 "NOT_SUPPORTED_FOR_REQUEST"})
                continue
            if not self.health.available(provider, now):
                attempts.append({"source": provider, "status": "COOLDOWN"})
                continue
            try:
                if provider == "UPSTOX":
                    isin = source.upstox_instrument(ticker, root=self.root)
                    rows = source.upstox_bars(ticker, isin, token, range_, interval, end_day)
                    label = "Upstox V3 read-only candles"
                elif provider == "FYERS":
                    rows = source.fyers_bars(ticker, app_id, token, range_, interval, end_day)
                    label = "FYERS read-only historical candles"
                else:
                    rows = source.yahoo_bars(ticker, range_=range_)
                    label = "Yahoo Finance unofficial five-minute candles"
                quality = validate_candles(rows, ticker, interval, _clock(self.now),
                                           end_day, root=self.root)
                quality["last_close"] = quality["bars"][-1]["close"]
                self._reconcile(ticker, provider, quality)
                broker_bar_ready = quality["fresh_completed_bar"] and provider in ("UPSTOX", "FYERS")
                entry_ready = False
                if broker_bar_ready and require_entry_ready:
                    self.fetch_market_status(quality["exchange"], require_open=True)
                    entry_ready = True
                if not broker_bar_ready and require_entry_ready:
                    raise DataError("provider is stale or not authorized for a fresh paper entry")
                quality["broker_bar_ready"] = broker_bar_ready
                quality["market_status_verified"] = entry_ready
                self.health.record(provider, "OK", now)
                self._selected(ticker, provider, now, quality)
                return {"source": label, "provider": provider, "bars": quality.pop("bars"),
                        "quality": quality, "entry_ready": entry_ready,
                        "exchange_verified": False, "attempts": attempts,
                        "orders_possible": False}
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                    ValueError, TypeError, KeyError, OverflowError, DataError) as exc:
                category = _category(exc)
                self.health.record(provider, "FAILED", now, category)
                detail = str(exc)[:160] if type(exc) is DataError else None
                attempt = {"source": provider, "status": "FAILED", "reason": category}
                if detail:
                    attempt["detail"] = detail
                attempts.append(attempt)
                self._audit({"at": now.isoformat(), "kind": "provider_failed", "ticker": ticker,
                             "capability": "candles", "provider": provider, "reason": category,
                             **({"detail": detail} if detail else {})})
        raise FeedUnavailable(attempts)

    def fetch_market_status(self, exchange="NSE", require_open=False):
        """Check normal cash session in priority order; public calendar is not live status."""
        if exchange not in ("NSE", "BSE"):
            raise DataError("unsupported cash-equity exchange")
        now = _clock(self.now)
        tokens = credential_status(now=now)
        cached = self.status_cache.get(exchange)
        if cached and 0 <= (now - cached["checked_at"]).total_seconds() < 15:
            result = cached["result"]
            # A cached market-open result cannot survive a session boundary
            # or expiry of the independent exchange proof.
            if exchange == "NSE":
                from .market_scanner import session as nse_session, trading_day
                bounds = nse_session(now.date(), now=now, root=self.root)
                ready = bool(result.get("open") is True and bounds and
                    trading_day(now.date(), now=now, root=self.root)[0] and
                    bounds[0] <= now.time() < bounds[1])
                result = {**result, "entry_ready": ready}
            if not require_open or result["entry_ready"]:
                return result
            # A negative/session-unverified cache entry is not an outage
            # cooldown. Recheck independently instead of suppressing recovery
            # for every remaining holding until the 15-second TTL elapses.
        attempts = []
        from . import intraday_sources as source
        for provider in ("UPSTOX", "FYERS"):
            configured = (bool(get_credential("UPSTOX_ANALYTICS_TOKEN", now=now)) if provider == "UPSTOX"
                          else exchange == "NSE" and bool(get_credential("FYERS_APP_ID", now=now) and
                                                           get_credential("FYERS_ACCESS_TOKEN", now=now)))
            if not configured:
                attempts.append({"source": provider, "status": "EXPIRED"
                                 if tokens[provider.lower()]["status"] == "EXPIRED"
                                 else "NOT_CONFIGURED_OR_INELIGIBLE"})
                continue
            if not self.status_health.available(provider, now):
                attempts.append({"source": provider, "status": "COOLDOWN"})
                continue
            try:
                status = (source.upstox_market_status(exchange) if provider == "UPSTOX"
                          else source.fyers_market_status(exchange))
                now = _clock(self.now)  # validate at response time, never request start
                if status.get("exchange") != exchange or not isinstance(status.get("open"), bool):
                    raise DataError("market-status identity or state mismatch")
                changed = status.get("updated_at")
                if status["open"] and changed:
                    updated = datetime.fromisoformat(changed)
                    if updated.tzinfo is None or updated.utcoffset() is None or (
                            updated.astimezone(IST).date() != now.date()) or updated > now:
                        raise DataError("broker market status is stale")
                from .market_scanner import trading_day, session as nse_session
                if exchange == "NSE":
                    calendar_ok = trading_day(now.date(), now=now, root=self.root)[0]
                    bounds = nse_session(now.date(), now=now, root=self.root)
                else:
                    from .calendar_source import status as calendar_status
                    calendar_ok = calendar_status(now.date(), "BSE")["state"] == "NORMAL"
                    bounds = (OPEN, CLOSE)
                ready = bool(status["open"] and calendar_ok and bounds and
                             bounds[0] <= now.time() < bounds[1])
                result = {**status, "provider": provider, "entry_ready": ready,
                          "checked_at": now.isoformat(), "attempts": attempts,
                          "orders_possible": False}
                self.status_cache[exchange] = {"checked_at": now, "result": result}
                self.status_health.record(provider, "OK", now)
                self._audit({"at": now.isoformat(), "kind": "provider_validated",
                             "provider": provider, "capability": "market_status"})
                if require_open and not ready:
                    code = ("BROKER_MARKET_NOT_OPEN" if not status["open"] else
                            "CONTINUOUS_SESSION_UNVERIFIED")
                    self._audit({"at": now.isoformat(), "kind": "provider_failed",
                        "provider": provider, "capability": "market_status",
                        "reason": "INVALID_DATA", "validation_code": code})
                    raise FeedUnavailable(attempts + [{"source": provider,
                        "status": "MARKET_NOT_OPEN", "validation_code": code}])
                return result
            except FeedUnavailable:
                raise
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                    ValueError, TypeError, KeyError, OverflowError, DataError) as exc:
                category = _category(exc)
                self.status_health.record(provider, "FAILED", now, category)
                attempts.append({"source": provider, "status": "FAILED", "reason": category})
                self._audit({"at": now.isoformat(), "kind": "provider_failed",
                             "capability": "market_status", "provider": provider, "reason": category})
        from .market_scanner import trading_day
        public_ok = trading_day(now.date(), now=now, root=self.root)[0] if exchange == "NSE" else False
        result = {"exchange": exchange, "state": "CALENDAR_ONLY" if public_ok else "UNVERIFIED",
                  "open": False, "entry_ready": False, "provider": "NSE",
                  "source": "NSE public session calendar (not live exchange status)",
                  "checked_at": now.isoformat(), "attempts": attempts,
                  "orders_possible": False}
        self.status_cache[exchange] = {"checked_at": now, "result": result}
        if require_open:
            raise FeedUnavailable(attempts + [{"source": "NSE", "status": "NOT_LIVE_STATUS"},
                                            {"source": "YAHOO", "status": "NOT_SUPPORTED"}])
        return result

    def _nse_daily(self, ticker, end_day):
        if end_day not in self._nse_daily_index:
            from .daily_scan import fetch_recent_reports
            self._nse_daily_index[end_day] = {}
            reports, _ = fetch_recent_reports(end_day.isoformat(), 35)
            index = {}
            for report in reports:
                for row in report["rows"]:
                    index.setdefault(row["symbol"] + ".NS", []).append({
                        "date": row["date"], "open": row["open"], "high": row["high"],
                        "low": row["low"], "close": row["close"], "volume": row["volume"]})
            self._nse_daily_index[end_day] = index
        return sorted(self._nse_daily_index[end_day].get(ticker, []), key=lambda row: row["date"])

    def fetch_daily_history(self, ticker, end_day, *, allow_short_history=False, recover_nse=False):
        """Get strategy-length daily history in broker, NSE, Yahoo order."""
        from . import intraday_sources as source, swing_scan
        from .market_scanner import ScanError
        end = date.fromisoformat(end_day) if isinstance(end_day, str) else end_day
        if not isinstance(end, date) or isinstance(end, datetime) or end > _clock(self.now).date():
            raise DataError("historical daily date is invalid")
        if ticker not in ("^NSEI", "^NIFTY500", "^INDIAVIX"):
            _valid_ticker(ticker)
        start = end - timedelta(days=760)
        minimum = (1 if ticker == "^INDIAVIX" else
                   200 if ticker in ("^NSEI", "^NIFTY500") else 260)
        attempts = []

        def sufficient(rows):
            if ticker in ("^NIFTY500", "^INDIAVIX"):
                from .positional_momentum import _bars
                _bars(rows, end, minimum=minimum, require_volume=False)
            else:
                frame = swing_scan._validated_rows(rows, end)
                if frame.index[-1].date() != end:
                    raise DataError("LATEST_COMPLETED_SESSION_MISMATCH")
                if len(frame) < minimum and not allow_short_history:
                    raise DataError("INSUFFICIENT_DAILY_HISTORY")
            return rows

        for provider in ("UPSTOX", "FYERS"):
            try:
                if provider == "UPSTOX":
                    token = get_credential("UPSTOX_ANALYTICS_TOKEN")
                    if not token:
                        attempts.append({"source": provider, "status": "NOT_CONFIGURED"})
                        continue
                    rows = (source.upstox_index_daily_bars(
                                token, end, start,
                                index_name=("Nifty 500" if ticker == "^NIFTY500" else
                                             "India VIX" if ticker == "^INDIAVIX" else
                                             "Nifty 50"))
                            if ticker in ("^NSEI", "^NIFTY500", "^INDIAVIX") else
                            source.upstox_daily_bars(ticker, source.upstox_instrument(ticker, root=self.root),
                                                     token, end, start))
                else:
                    if ticker in ("^NIFTY500", "^INDIAVIX"):
                        attempts.append({"source": "FYERS", "status": "STRATEGY_INDEX_NOT_MAPPED"})
                        continue
                    app_id = get_credential("FYERS_APP_ID")
                    token = get_credential("FYERS_ACCESS_TOKEN")
                    if not app_id or not token or ticker.endswith(".BO"):
                        attempts.append({"source": provider, "status": "NOT_CONFIGURED_OR_INELIGIBLE"})
                        continue
                    rows = source.fyers_daily_bars(ticker, app_id, token, end, start)
                sufficient(rows)
                return {"bars": rows, "provider": provider, "attempts": attempts,
                        "orders_possible": False}
            except (OSError, ValueError, TypeError, KeyError, DataError,
                    urllib.error.HTTPError, urllib.error.URLError) as exc:
                attempts.append({"source": provider, "status": "FAILED", "reason": _category(exc),
                                 "validation_code": (str(exc) if re.fullmatch(
                                     r"[A-Z][A-Z0-9_]{1,100}", str(exc)) else None)})

        if recover_nse and ticker.endswith(".NS") and ticker not in ("^NSEI", "^NIFTY500", "^INDIAVIX"):
            try:
                from .positional_evidence_recovery import verified_nse_history
                recovered = verified_nse_history(self.root, ticker, end,
                                                manager=self, now=_clock(self.now))
                sufficient(recovered["bars"])
                return {**recovered, "attempts": attempts}
            except (OSError, ValueError, TypeError, KeyError) as exc:
                from .failure_diagnostics import exception_details
                attempts.append({"source": "NSE", "status": "FAILED", "reason": _category(exc),
                                 "failure": exception_details(exc, "DAILY_HISTORY_RECOVERY")})

        nse_rows = []
        if ticker in ("^NSEI", "^NIFTY500", "^INDIAVIX"):
            attempts.append({"source": "NSE", "status": "INDEX_NOT_IN_EQUITY_BHAVCOPY"})
        elif ticker.endswith(".NS"):
            try:
                nse_rows = self._nse_daily(ticker, end)
                if not nse_rows or nse_rows[-1]["date"] != end.isoformat():
                    raise DataError("NSE final daily report is unavailable")
                swing_scan._validated_rows(nse_rows, end)
                if len(nse_rows) >= minimum:
                    return {"bars": nse_rows, "provider": "NSE", "attempts": attempts,
                            "orders_possible": False}
                attempts.append({"source": "NSE", "status": "NEEDS_OLDER_HISTORY"})
            except (OSError, ValueError, TypeError, KeyError, DataError,
                    urllib.error.HTTPError, urllib.error.URLError) as exc:
                nse_rows = []
                attempts.append({"source": "NSE", "status": "FAILED", "reason": _category(exc)})
        else:
            attempts.append({"source": "NSE", "status": "NOT_SUPPORTED_FOR_BSE"})

        if ticker in ("^NIFTY500", "^INDIAVIX"):
            # Index/VIX authority is the Upstox key explicitly requested above.
            # No substitute index and no silently mixed Yahoo fallback.
            raise FeedUnavailable(attempts)
        try:
            yahoo_rows = swing_scan.yahoo_daily_history(ticker, end)
            if nse_rows:
                overlap = {row["date"]: row for row in yahoo_rows}
                common = [row for row in nse_rows if row["date"] in overlap]
                if len(common) >= 3 and all(
                    abs(row["close"] / overlap[row["date"]]["close"] - 1) <= .02
                    for row in common[-20:]):
                    first = nse_rows[0]["date"]
                    combined = [row for row in yahoo_rows if row["date"] < first] + nse_rows
                    sufficient(combined)
                    return {"bars": combined, "provider": "NSE+YAHOO",
                            "attempts": attempts, "orders_possible": False}
                attempts.append({"source": "NSE+YAHOO", "status": "OVERLAP_UNVERIFIED"})
            sufficient(yahoo_rows)
            return {"bars": yahoo_rows, "provider": "YAHOO", "attempts": attempts,
                    "orders_possible": False}
        except (OSError, ValueError, TypeError, KeyError, DataError, ScanError,
                urllib.error.HTTPError, urllib.error.URLError) as exc:
            attempts.append({"source": "YAHOO", "status": "FAILED", "reason": _category(exc)})
        raise FeedUnavailable(attempts)

    def fetch_daily(self, ticker, end_day=None):
        """Completed daily data in priority order; Yahoo batch is scanner-managed."""
        _valid_ticker(ticker)
        now = _clock(self.now)
        end = end_day or now.date()
        if isinstance(end, str):
            end = date.fromisoformat(end)
        if not isinstance(end, date) or end > now.date():
            raise DataError("daily scan date is invalid or in the future")
        attempts = []
        tokens = credential_status(now=now)
        from . import intraday_sources as source
        for provider in PROVIDER_ORDER:
            if provider == "YAHOO":
                attempts.append({"source": provider, "status": "BATCH_FALLBACK_ONLY"})
                continue
            if provider == "UPSTOX":
                token = get_credential("UPSTOX_ANALYTICS_TOKEN", now=now)
                configured = bool(token)
            elif provider == "FYERS":
                app_id = get_credential("FYERS_APP_ID", now=now)
                token = get_credential("FYERS_ACCESS_TOKEN", now=now)
                configured = ticker.endswith(".NS") and bool(app_id and token)
            elif provider == "NSE":
                configured = ticker.endswith(".NS")
            if not configured:
                attempts.append({"source": provider, "status": "EXPIRED"
                                 if provider in ("UPSTOX", "FYERS") and
                                 tokens[provider.lower()]["status"] == "EXPIRED"
                                 else "NOT_CONFIGURED_OR_INELIGIBLE"})
                continue
            if not self.daily_health.available(provider, now):
                attempts.append({"source": provider, "status": "COOLDOWN"})
                continue
            try:
                if provider == "UPSTOX":
                    rows = source.upstox_daily_bars(ticker, source.upstox_instrument(ticker, root=self.root),
                                                    token, end)
                    label = "Upstox V3 completed daily candles"
                elif provider == "FYERS":
                    rows = source.fyers_daily_bars(ticker, app_id, token, end)
                    label = "FYERS completed daily candles"
                else:
                    rows = self._nse_daily(ticker, end)
                    label = "NSE official final CM-UDiFF Bhavcopy"
                if not isinstance(rows, list) or len(rows) < 30:
                    raise DataError("fewer than 30 completed daily candles")
                dates = [date.fromisoformat(row["date"]) for row in rows]
                if dates != sorted(set(dates)) or dates[-1] > end or (end - dates[-1]).days > 7:
                    raise DataError("daily candles are stale, duplicated or out of order")
                if ticker.endswith(".NS") and (end < now.date() or now.time() >= time(15, 30)):
                    from .market_scanner import trading_day
                    if trading_day(end)[0] and dates[-1] != end:
                        raise DataError("completed NSE session has no matching daily candle")
                for row in rows:
                    o, h, l, c, v = (float(row[k]) for k in
                                     ("open", "high", "low", "close", "volume"))
                    if not all(math.isfinite(x) for x in (o, h, l, c, v)) or \
                            l <= 0 or l > min(o, c) or h < max(o, c) or v < 0:
                        raise DataError("invalid daily OHLCV")
                self.daily_health.record(provider, "OK", now)
                self._selected(ticker, provider, now, capability="daily")
                return {"provider": provider, "source": label, "bars": rows,
                        "attempts": attempts, "entry_ready": False, "orders_possible": False}
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                    ValueError, TypeError, KeyError, OverflowError, DataError) as exc:
                category = _category(exc)
                self.daily_health.record(provider, "FAILED", now, category)
                attempts.append({"source": provider, "status": "FAILED", "reason": category})
                self._audit({"at": now.isoformat(), "kind": "provider_failed", "ticker": ticker,
                             "capability": "daily", "provider": provider, "reason": category})
        raise FeedUnavailable(attempts)

    def fetch_protective_book(self, ticker, max_age_seconds=30):
        """Observe a fresh authenticated book; NEVER authorize an order fill."""
        from .quote_observation import protective_book
        from .overnight_session import monitoring_window
        from .market_scanner import session as nse_session
        from . import intraday_sources as source
        _valid_ticker(ticker)
        if not ticker.endswith(".NS"):
            raise DataError("PROTECTIVE_BOOK_NSE_ONLY")
        at = _clock(self.now)
        bounds = monitoring_window(self.root, at,
            nse_session(at.date(), now=at, root=self.root))
        if not bounds or not bounds[0] <= at.time() < bounds[1]:
            raise DataError("PROTECTIVE_BOOK_OUTSIDE_MONITORING_WINDOW")
        # Reuse only the actual broker response, never refresh its timestamps.
        cached = self._quote_observations.get(ticker)
        try:
            result = protective_book(cached, ticker, at, bounds, max_age_seconds)
        except DataError:
            if not self.quote_health.available("UPSTOX", at):
                raise FeedUnavailable([{"source": "UPSTOX", "status": "COOLDOWN"}])
            token = get_credential("UPSTOX_ANALYTICS_TOKEN", root=self.root, now=at)
            if not token:
                raise DataError("PROTECTIVE_BOOK_CREDENTIAL_UNAVAILABLE")
            quote = source.upstox_quote(ticker, token=token)
            at = _clock(self.now)
            bounds = monitoring_window(self.root, at,
                nse_session(at.date(), now=at, root=self.root))
            result = protective_book({**quote, "provider": "UPSTOX"},
                                     ticker, at, bounds, max_age_seconds)
        try:
            self._audit({"at": at.isoformat(), "kind": "protective_book_observed",
                "ticker": ticker, "provider": "UPSTOX", "capability": "quote",
                "book_at": result["book_at"], "trade_at": result["time"],
                "book_age_seconds": result["book_age_seconds"],
                "trade_age_seconds": result["trade_age_seconds"],
                "execution_authorized": False})
            result["observation_audit_status"] = "RECORDED" if self.audit_path else "DISABLED"
        except (OSError, ValueError, TypeError):
            # Advisory audit I/O must not discard a source-proven stop INTENT.
            # Its bid/time/threshold remain persisted with the pending order.
            result["observation_audit_status"] = "UNAVAILABLE"
        return result

    def _fresh_stream_quote(self, ticker, provider, max_age_seconds):
        if not self.stream_cache_path:
            return None
        from .stream_cache import fresh_quote
        from .market_scanner import session as nse_session
        from .quote_observation import timing_issue
        streamed = fresh_quote(self.stream_cache_path, ticker, _clock(self.now), max_age_seconds)
        if not streamed or streamed["provider"] != provider:
            return None
        self.fetch_market_status("NSE" if ticker.endswith(".NS") else "BSE", require_open=True)
        checked = _clock(self.now)
        try:
            stamp = datetime.fromisoformat(streamed["time"])
            received = datetime.fromisoformat(streamed["stream_received_at"])
            if (stamp.tzinfo is None or stamp.utcoffset() is None or
                    received.tzinfo is None or received.utcoffset() is None or
                    stamp > received):
                raise ValueError("unverified stream source/receipt chronology")
            stamp, received = stamp.astimezone(IST), received.astimezone(IST)
        except (ValueError, TypeError, KeyError, OverflowError):
            error = DataError("stream quote timestamp invalid")
            error.quote_validation_code = "QUOTE_PRICE_OR_TIMESTAMP_INVALID"
            raise error from None
        bounds = nse_session(checked.date(), now=checked, root=self.root) if ticker.endswith(".NS") else (OPEN, CLOSE)
        code = timing_issue(stamp, checked, max_age_seconds, bounds)
        if code is None and not 0 <= (checked-received).total_seconds() <= max_age_seconds:
            code = "STREAM_RECEIPT_STALE_OR_FUTURE"
        if code:
            error = DataError("stream quote stale or outside continuous session")
            error.quote_validation_code = code
            raise error
        self.quote_health.record(provider, "OK", checked)
        self._selected(ticker, provider, checked, capability="quotes")
        self._audit({"at": checked.isoformat(), "kind": "stream_quote_used",
            "ticker": ticker, "provider": provider, "trade_at": streamed["time"],
            "received_at": streamed["stream_received_at"]})
        return {**streamed, "age_seconds": round((checked-stamp).total_seconds(), 1),
                "broker_quote_fresh": True, "entry_ready": True,
                "quote_transport": "WEBSOCKET"}

    def fetch_quote(self, ticker, require_fresh=False, max_age_seconds=30,
                    allow_nse_raw=False):
        """Read one quote in provider order; delayed fallbacks remain research-only.

        A fresh broker quote is still only market data. It is never a completed
        candle or an executable fill, and independent bar/risk gates remain due.
        """
        _valid_ticker(ticker)
        now = _clock(self.now)
        attempts = []
        tokens = credential_status(root=self.root, now=now)
        from . import intraday_sources as source
        for provider in PROVIDER_ORDER:
            # These sources can never satisfy a fresh executable broker quote.
            # Do not spend network time on them while held stocks need checks.
            if require_fresh and provider in ("NSE", "YAHOO"):
                attempts.append({"source": provider,
                                 "status": "INELIGIBLE_FOR_FRESH_QUOTES"})
                continue
            if provider == "UPSTOX":
                configured = bool(get_credential("UPSTOX_ANALYTICS_TOKEN", now=now))
            elif provider == "FYERS":
                configured = ticker.endswith(".NS") and bool(get_credential("FYERS_APP_ID", now=now) and
                                                               get_credential("FYERS_ACCESS_TOKEN", now=now))
            elif provider == "NSE":
                configured = ticker.endswith(".NS")
            else:
                configured = True
            if not configured:
                attempts.append({"source": provider, "status": "EXPIRED"
                                 if provider in ("UPSTOX", "FYERS") and
                                 tokens[provider.lower()]["status"] == "EXPIRED"
                                 else "NOT_CONFIGURED_OR_INELIGIBLE"})
                continue
            if require_fresh and provider in ("UPSTOX", "FYERS") and self.stream_cache_path:
                try:
                    streamed = self._fresh_stream_quote(ticker, provider, max_age_seconds)
                    if streamed:
                        return {**streamed, "attempts": attempts}
                except (FeedUnavailable, DataError, OSError, ValueError, TypeError) as exc:
                    from .quote_observation import TIMING_CODES
                    reason = getattr(exc, "quote_validation_code", None)
                    attempts.append({"source": provider + "_STREAM", "status": "FAILED",
                        "reason": reason if reason in TIMING_CODES else "MARKET_STATUS_UNVERIFIED"})
            if not self.quote_health.available(provider, now):
                attempts.append({"source": provider, "status": "COOLDOWN"})
                continue
            quote = None
            age = stamp = bounds = None
            try:
                if provider == "UPSTOX":
                    quote = source.upstox_quote(ticker)
                    # Keep a bounded observation of the exact response for
                    # stop INTENTS if LTP is stale; never rewrite its time.
                    fields = ("ticker", "currency", "time", "book_at", "book_time_source",
                              "price", "bid", "ask", "bid_quantity", "ask_quantity")
                    if len(self._quote_observations) >= 500 and ticker not in self._quote_observations:
                        self._quote_observations.pop(next(iter(self._quote_observations)))
                    self._quote_observations[ticker] = {
                        **{k: quote.get(k) for k in fields}, "provider": "UPSTOX"}
                elif provider == "FYERS":
                    quote = source.fyers_quote(ticker)
                    # Book quantity is optional; missing/unreconciled depth never authorizes a fill.
                    if (require_fresh and quote.get("bid") is not None and
                            quote.get("ask") is not None):
                        try:
                            from .intraday_sources import _fyers_depth_for_quote
                            ts = datetime.fromisoformat(quote["time"])
                            if not 0 <= (_clock(self.now) - ts).total_seconds() <= max_age_seconds:
                                raise DataError("FYERS quote too old for depth")
                            bq, aq = _fyers_depth_for_quote(
                                "NSE:" + ticker[:-3] + "-EQ",
                                get_credential("FYERS_APP_ID", now=_clock(self.now)),
                                get_credential("FYERS_ACCESS_TOKEN", now=_clock(self.now)),
                                ts, float(quote["bid"]), float(quote["ask"]))
                            quote = {**quote, "bid_quantity": bq, "ask_quantity": aq}
                        except (DataError, ValueError, TypeError, KeyError,
                                urllib.error.HTTPError, urllib.error.URLError,
                                TimeoutError, OSError):
                            pass
                elif provider == "NSE":
                    from .nse_sources import cm_live_quote
                    public = cm_live_quote(ticker[:-3], now)
                    if public.get("status") != "OK" or not public.get("quote"):
                        raise DataError("NSE public quote unavailable")
                    if require_fresh or not allow_nse_raw:
                        raise DataError("NSE public quote is delayed or unverified")
                    self.quote_health.record(provider, "OK", now)
                    self._selected(ticker, provider, now, capability="quotes")
                    return {"provider": provider, "source": public["source"], "ticker": ticker,
                            "price": None, "time": None, "research_payload": public["quote"],
                            "entry_ready": False, "attempts": attempts, "orders_possible": False}
                else:
                    rows = source.yahoo_bars(ticker, range_="5d")
                    quality = validate_candles(rows, ticker, 5, now, root=self.root)
                    valid_bars = quality["bars"]
                    last = valid_bars[-1]
                    last_day = date.fromisoformat(last["timestamp"][:10])
                    previous = next((bar["close"] for bar in reversed(valid_bars[:-1])
                                     if date.fromisoformat(bar["timestamp"][:10]) < last_day), None)
                    if require_fresh:
                        raise DataError("Yahoo close is not a fresh verified quote")
                    quote = {"ticker": ticker, "price": last["close"],
                             "prev_close": previous,
                             "time": quality["last_bar_end"], "currency": "INR",
                             "source": "Yahoo Finance unofficial completed-candle close"}
                if quote.get("ticker") != ticker or quote.get("currency") != "INR":
                    raise DataError("quote symbol or currency mismatch")
                price = float(quote["price"])
                stamp = datetime.fromisoformat(quote["time"])
                if not math.isfinite(price) or price <= 0 or stamp.tzinfo is None:
                    raise DataError("quote price or timestamp invalid")
                validated_at = _clock(self.now)
                age = (validated_at - stamp.astimezone(IST)).total_seconds()
                from .market_scanner import session as nse_session
                bounds = (nse_session(validated_at.date(), now=validated_at,
                                      root=self.root)
                          if ticker.endswith(".NS") else (OPEN, CLOSE))
                broker_quote_fresh = bool(
                    provider in ("UPSTOX", "FYERS") and
                    0 <= age <= max_age_seconds and
                    stamp.astimezone(IST).date() == validated_at.date() and
                    bounds and bounds[0] <= validated_at.time() < bounds[1] and
                    bounds[0] <= stamp.astimezone(IST).time() < bounds[1])
                if require_fresh and not broker_quote_fresh:
                    raise DataError("quote is stale or not eligible for fresh paper research")
                if require_fresh:
                    self.fetch_market_status("NSE" if ticker.endswith(".NS") else "BSE",
                                             require_open=True)
                    # Authentication/status fetch may consume the last seconds
                    # of a quote's TTL or cross the continuous-session close.
                    verified_at = _clock(self.now)
                    verified_age = (verified_at - stamp.astimezone(IST)).total_seconds()
                    refreshed_bounds = (nse_session(verified_at.date(), now=verified_at,
                                                    root=self.root)
                                        if ticker.endswith(".NS") else (OPEN, CLOSE))
                    if (not refreshed_bounds or
                            stamp.astimezone(IST).date() != verified_at.date() or
                            not refreshed_bounds[0] <= verified_at.time() < refreshed_bounds[1] or
                            not refreshed_bounds[0] <= stamp.astimezone(IST).time() <
                                refreshed_bounds[1] or
                            not 0 <= verified_age <= max_age_seconds):
                        raise DataError("quote expired during market-status verification")
                    age = verified_age
                selected_at = _clock(self.now)
                self.quote_health.record(provider, "OK", selected_at)
                self._selected(ticker, provider, selected_at, capability="quotes")
                return {**quote, "provider": provider, "age_seconds": round(age, 1),
                        "broker_quote_fresh": broker_quote_fresh,
                        "entry_ready": bool(require_fresh and broker_quote_fresh),
                        "attempts": attempts, "orders_possible": False}
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                    ValueError, TypeError, KeyError, OverflowError, DataError) as exc:
                category = _category(exc)
                self.quote_health.record(provider, "FAILED", _clock(self.now), category)
                attempt = {"source": provider, "status": "FAILED", "reason": category}
                if isinstance(exc, DataError) and str(exc) == \
                        "quote is stale or not eligible for fresh paper research" and \
                        isinstance(quote, dict) and isinstance(age, (int, float)):
                    attempt.update({"detail": "QUOTE_STALE", "quote_at": quote.get("time"),
                                    "age_seconds": round(age, 1),
                                    "allowed_age_seconds": max_age_seconds})
                attempts.append(attempt)
                codes = {
                    "quote is stale or not eligible for fresh paper research": "QUOTE_STALE_OR_SESSION_UNVERIFIED",
                    "quote expired during market-status verification": "QUOTE_EXPIRED_DURING_STATUS_CHECK",
                    "quote symbol or currency mismatch": "QUOTE_IDENTITY_OR_CURRENCY_MISMATCH",
                    "quote price or timestamp invalid": "QUOTE_PRICE_OR_TIMESTAMP_INVALID",
                    "unusable Upstox quote for requested equity": "UPSTOX_QUOTE_SCHEMA_OR_IDENTITY_INVALID",
                    "NIFTY500_MEMBERSHIP_REQUIRED": "INSTRUMENT_NOT_IN_CURRENT_UNIVERSE",
                }
                code = codes.get(str(exc))
                if code:
                    attempt["validation_code"] = code
                if isinstance(exc, FeedUnavailable):
                    attempt["validation_code"] = "BROKER_MARKET_STATUS_UNVERIFIED"
                # Retain legacy aggregate codes, but distinguish actual trade
                # staleness from session/phase rejection and post-I/O expiry.
                from .quote_observation import timing_issue
                failed_at = _clock(self.now)
                attempt["checked_at"] = failed_at.isoformat()
                attempt["allowed_age_seconds"] = max_age_seconds
                if isinstance(stamp, datetime) and stamp.tzinfo is not None:
                    stamp = stamp.astimezone(IST)
                    attempt["quote_at"] = stamp.isoformat()
                    attempt["age_seconds"] = round((failed_at-stamp).total_seconds(), 3)
                    from .market_scanner import session as nse_session
                    current_bounds = nse_session(failed_at.date(), now=failed_at,
                        root=self.root) if ticker.endswith(".NS") else (OPEN, CLOSE)
                    issue = timing_issue(stamp, failed_at, max_age_seconds, current_bounds)
                    if issue:
                        attempt["validation_reason"] = issue
                from .failure_diagnostics import exception_details, encode
                attempt["failure"] = json.loads(encode({"failure": exception_details(
                    exc, "QUOTE_VALIDATION")}))["failure"]
                self._audit({"at": failed_at.isoformat(), "kind": "provider_failed", "ticker": ticker,
                             "capability": "quote", **attempt, "provider": provider})
                if require_fresh and provider in ("UPSTOX", "FYERS") and self.stream_cache_path:
                    # One bounded re-read: a new valid trade may have arrived
                    # while REST/status I/O was in flight. Never reuse the
                    # rejected quote or refresh a cached trade's timestamp.
                    try:
                        recovered = self._fresh_stream_quote(ticker, provider, max_age_seconds)
                        if recovered:
                            return {**recovered, "attempts": attempts}
                    except (FeedUnavailable, DataError, OSError, ValueError, TypeError):
                        pass  # the original failure remains visible
        raise FeedUnavailable(attempts)


_default_manager = MarketDataManager()


def fetch_candles(ticker, range_="5d", **kwargs):
    return _default_manager.fetch_candles(ticker, range_, **kwargs)


def provider_health():
    return {"candles": _default_manager.health.snapshot(),
            "daily": _default_manager.daily_health.snapshot(),
            "quotes": _default_manager.quote_health.snapshot(),
            "market_status": _default_manager.status_health.snapshot()}
