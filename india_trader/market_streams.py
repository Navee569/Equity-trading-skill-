"""Optional read-only broker market-data WebSockets for watched equities.

The sockets deliver quotes, not order or portfolio events. Five-minute candles
continue to come from the validated historical/intraday data manager. No SDK
is imported until a stream is started with a locally supplied data token.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
import re
import time as clock_time
from threading import Event, Thread

from .core import DataError, IST
from .market_data_manager import DEFAULT_AUDIT, MarketDataManager, _clock, _valid_ticker
from .provider_credentials import resolve_credentials


def _stamp(value):
    if isinstance(value, str) and not value.isdigit():
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise DataError("stream quote timestamp has no timezone")
        return parsed.astimezone(IST)
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise DataError("stream quote timestamp is invalid")
    return datetime.fromtimestamp(number / (1000 if number > 1e11 else 1), IST)


def _quote(ticker, provider, price, when, now, bid=None, ask=None,
           bid_quantity=None, ask_quantity=None, prev_close=None):
    if isinstance(price, bool):
        raise DataError("stream quote price is invalid")
    try:
        px = float(price)
    except (TypeError, ValueError, OverflowError) as exc:
        raise DataError("stream quote price is invalid") from exc
    if not math.isfinite(px) or px <= 0:
        raise DataError("stream quote price is invalid")
    at = _stamp(when)
    age = (now - at).total_seconds()
    if at.date() != now.date() or not 0 <= age <= 30:
        raise DataError("stream quote is stale or future-dated")
    if bid is not None or ask is not None:
        if isinstance(bid, bool) or isinstance(ask, bool):
            raise DataError("stream bid/ask depth is invalid")
        try:
            bid, ask = float(bid), float(ask)
        except (ValueError, TypeError) as exc:
            raise DataError("stream bid/ask depth is invalid") from exc
        if not all(math.isfinite(x) and x > 0 for x in (bid, ask)) or ask < bid:
            raise DataError("stream bid/ask depth is invalid")
    for size in (bid_quantity, ask_quantity):
        if size is not None and (isinstance(size, bool) or
                                 not (type(size) is int and size >= 0 or
                                      isinstance(size, str) and size.isdigit())):
            raise DataError("invalid stream depth quantity")
    bid_quantity = int(bid_quantity) if bid_quantity is not None else None
    ask_quantity = int(ask_quantity) if ask_quantity is not None else None
    if (bid_quantity is not None or ask_quantity is not None) and (bid is None or ask is None):
        raise DataError("stream depth quantity has no book price")
    try:
        previous = (float(prev_close) if prev_close is not None and
                    not isinstance(prev_close, bool) else None)
        if previous is not None and (not math.isfinite(previous) or previous <= 0):
            previous = None
    except (ValueError, TypeError):
        previous = None
    return {"ticker": ticker, "provider": provider, "price": px,
            "prev_close": previous,
            "bid_quantity": bid_quantity, "ask_quantity": ask_quantity,
            "bid": bid, "ask": ask,
            "time": at.isoformat(), "age_seconds": round(age, 1),
            "orders_possible": False}


def parse_upstox_message(message, key_to_ticker, now=None, ignore_invalid_quotes=False):
    """Decode the official SDK's V3 dictionary; ignore market-info packets."""
    now = _clock(now)
    if not isinstance(message, dict):
        raise DataError("Upstox stream message must be decoded by the official SDK")
    feeds = message.get("feeds") or {}
    if not isinstance(feeds, dict):
        raise DataError("Upstox stream feed has invalid shape")
    result = []
    for key, value in feeds.items():
        try:
            if key not in key_to_ticker:
                raise DataError("Upstox stream instrument key was not subscribed")
            if not isinstance(value, dict):
                raise DataError("Upstox stream feed item is invalid")
            full = value.get("fullFeed") or value.get("ff") or {}
            if not isinstance(full, dict):
                raise DataError("Upstox Full feed has invalid shape")
            market = full.get("marketFF") or full.get("market_ff") or {}
            if not isinstance(market, dict):
                raise DataError("Upstox Full market feed has invalid shape")
            ltpc = value.get("ltpc") or market.get("ltpc")
            if ltpc is None:
                continue
            if not isinstance(ltpc, dict):
                raise DataError("Upstox stream LTPC is invalid")
            levels = market.get("marketLevel") or market.get("market_level") or {}
            if not isinstance(levels, dict):
                raise DataError("Upstox Full depth has invalid shape")
            quotes = levels.get("bidAskQuote") or levels.get("bid_ask_quote") or []
            if not isinstance(quotes, list) or (quotes and not isinstance(quotes[0], dict)):
                raise DataError("Upstox Full quote levels have invalid shape")
            top = quotes[0] if isinstance(quotes, list) and quotes else {}
            bid = top.get("bidP", top.get("bid_p")) if isinstance(top, dict) else None
            ask = top.get("askP", top.get("ask_p")) if isinstance(top, dict) else None
            bid_q = top.get("bidQ", top.get("bid_q")) if isinstance(top, dict) else None
            ask_q = top.get("askQ", top.get("ask_q")) if isinstance(top, dict) else None
            result.append(_quote(key_to_ticker[key], "UPSTOX", ltpc["ltp"], ltpc["ltt"],
                                 now, bid, ask, bid_q, ask_q,
                                 prev_close=ltpc.get("cp")))
        except (DataError, KeyError, TypeError, ValueError, OverflowError):
            if not ignore_invalid_quotes:
                raise
    return result


def parse_fyers_message(message, subscribed, now=None):
    """Normalize FYERS SymbolUpdate with an exact equity-symbol match."""
    now = _clock(now)
    if not isinstance(message, dict):
        raise DataError("FYERS stream message must be a dictionary")
    code = message.get("symbol")
    if code is None:
        return []  # connect, heartbeat and subscription acknowledgements
    ticker = subscribed.get(code)
    if ticker is None:
        raise DataError("FYERS stream symbol was not subscribed")
    when = message.get("last_traded_time", message.get("timestamp"))
    return [_quote(ticker, "FYERS", message["ltp"], when, now,
                   message.get("bid_price"), message.get("ask_price"))]


class ReadOnlyStreamSupervisor:
    """Run one watched-symbol socket, switching Upstox → FYERS on failure.

    `run` is blocking. Call it from a dedicated service thread or process. A
    callback only receives validated, dated quotes. If no eligible live socket
    remains, the supervisor reports unavailable and waits; it never promotes
    delayed NSE/Yahoo research data into a live stream.
    """
    def __init__(self, symbols, on_quote, on_status=None, now=None, audit_path=None,
                 max_silence_seconds=45, retry_seconds=5, credentials=None):
        if not callable(on_quote):
            raise ValueError("on_quote callback is required")
        self.symbols = list(dict.fromkeys(symbols))
        if not self.symbols:
            raise ValueError("at least one watched cash-equity symbol is required")
        for ticker in self.symbols:
            _valid_ticker(ticker)
        self.on_quote = on_quote
        self.on_status = on_status or (lambda event: None)
        self.now = now
        self.credentials = resolve_credentials() if credentials is None else credentials
        self.manager = MarketDataManager(audit_path=DEFAULT_AUDIT if audit_path is None else audit_path,
                                         now=now)
        if max_silence_seconds <= 0 or retry_seconds <= 0:
            raise ValueError("stream watchdog and retry durations must be positive")
        self.max_silence_seconds = max_silence_seconds
        self.retry_seconds = retry_seconds
        self.stop_event = Event()
        self._socket = None
        self._last_tick = None
        self._disconnected = Event()
        self._connected = Event()
        self._had_quote = False
        self._active_provider = None

    def _status(self, provider, status, reason=None, *, diagnostics=None):
        if status == "CONNECTED":
            self._connected.set()
        event = {"at": _clock(self.now).isoformat(), "kind": "stream_status",
                 "provider": provider, "status": status}
        if reason:
            event["reason"] = reason
        if diagnostics:
            event.update(diagnostics)
        # Revoke executable cache state before advisory disk IO can block.
        self.on_status(event)
        self.manager._audit(event)

    def _message(self, provider, message, identities):
        if self._active_provider not in (None, provider):
            return
        try:
            now = _clock(self.now)
            rows = (parse_upstox_message(message, identities, now,
                                         ignore_invalid_quotes=True) if provider == "UPSTOX"
                    else parse_fyers_message(message, identities, now))
            for row in rows:
                self._last_tick = now
                self._had_quote = True
                self.manager._selected(row["ticker"], provider, now, capability="stream")
                self.manager.health.record(provider, "OK", now)
                self.on_quote(row)
        except (DataError, KeyError, TypeError, ValueError, OverflowError):
            self.manager.health.record(provider, "FAILED", _clock(self.now), "INVALID_DATA")
            self._status(provider, "INVALID_DATA")

    def _socket_error(self, provider, error=None):
        if self._active_provider not in (None, provider):
            return
        code = (getattr(error, "status_code", None) or getattr(error, "status", None)
                or getattr(error, "code", None))
        if isinstance(error, dict):
            code = error.get("status") or error.get("code")
        reason = "AUTH" if code in (401, 403, "401", "403") else \
                 "RATE_LIMIT" if code in (429, "429") else "SOCKET_ERROR"
        self.manager.health.record(provider, "FAILED", _clock(self.now), reason)
        self._disconnected.set()
        # Never persist exception text, authorization URIs, headers or tokens.
        diagnostics = {"error_type": type(error).__name__[:64]}
        if type(code) is int and 100 <= code <= 599 or (
                isinstance(code, str) and re.fullmatch(r"[1-5][0-9]{2}", code)):
            diagnostics["http_status"] = int(code)
        if isinstance(error, dict):
            candidates = [error.get("code"), error.get("errorCode")]
            candidates += [row.get("errorCode") for row in error.get("errors", [])[:5]
                           if isinstance(row, dict)] if isinstance(error.get("errors"), list) else []
            codes = sorted({value for value in candidates if isinstance(value, str)
                            and re.fullmatch(r"UDAPI[0-9]{3,8}", value)})
            if codes:
                diagnostics["provider_error_codes"] = codes
        self._status(provider, "DISCONNECTED", reason, diagnostics=diagnostics)

    def _socket_closed(self, provider):
        if self._active_provider == provider:
            self._status(provider, "DISCONNECTED", "SOCKET_CLOSED")
            self._disconnected.set()

    def _upstox_socket(self):
        token = self.credentials.get("UPSTOX_ANALYTICS_TOKEN", "").strip()
        if not token:
            raise DataError("Upstox data token not configured")
        import upstox_client  # optional official market-data SDK
        from .intraday_sources import upstox_instrument
        identities = {}
        for ticker in self.symbols:
            segment = "NSE_EQ" if ticker.endswith(".NS") else "BSE_EQ"
            identities[segment + "|" + upstox_instrument(ticker)] = ticker
        cfg = upstox_client.Configuration()
        cfg.access_token = token
        stream = upstox_client.MarketDataStreamerV3(
            upstox_client.ApiClient(cfg), instrumentKeys=list(identities), mode="full")
        # The supervisor owns reconnection and failover. SDK reconnects in
        # parallel can leave overlapping sockets and stale callbacks behind.
        stream.auto_reconnect(False)
        stream.on("message", lambda message: self._message("UPSTOX", message, identities))
        stream.on("open", lambda: self._status("UPSTOX", "CONNECTED"))
        stream.on("error", lambda error=None, *_: self._socket_error("UPSTOX", error))
        stream.on("close", lambda *_: self._socket_closed("UPSTOX"))
        return stream

    def _fyers_socket(self):
        app_id = self.credentials.get("FYERS_APP_ID", "").strip()
        token = self.credentials.get("FYERS_ACCESS_TOKEN", "").strip()
        if not app_id or not token:
            raise DataError("FYERS data token not configured")
        if any(not ticker.endswith(".NS") for ticker in self.symbols) or len(self.symbols) > 100:
            raise DataError("FYERS standard data socket cannot cover this watched-symbol set")
        from fyers_apiv3.FyersWebsocket import data_ws  # optional official data SDK
        identities = {"NSE:" + ticker[:-3] + "-EQ": ticker for ticker in self.symbols}
        stream = None

        def on_connect():
            self._status("FYERS", "CONNECTED")
            stream.subscribe(symbols=list(identities), data_type="SymbolUpdate")
            stream.keep_running()

        stream = data_ws.FyersDataSocket(
            access_token=app_id + ":" + token, log_path="", litemode=False,
            write_to_file=False, reconnect=True, on_connect=on_connect,
            on_message=lambda message: self._message("FYERS", message, identities),
            on_error=lambda error=None, *_: self._socket_error("FYERS", error),
            on_close=lambda *_: self._socket_closed("FYERS"))
        return stream

    def stop(self):
        self.stop_event.set()
        self._disconnected.set()
        if self._socket is not None:
            self._disconnect_socket()

    def _disconnect_socket(self):
        close = (getattr(self._socket, "disconnect", None) or
                 getattr(self._socket, "close_connection", None))
        if close is not None:
            try:
                close()
            except (OSError, AttributeError, RuntimeError):
                pass

    def run(self):
        while not self.stop_event.is_set():
            for provider, factory in (("UPSTOX", self._upstox_socket),
                                      ("FYERS", self._fyers_socket)):
                if self.stop_event.is_set():
                    break
                if not self.manager.health.available(provider, _clock(self.now)):
                    continue
                if provider == "FYERS" and not (self.credentials.get("FYERS_APP_ID") and
                                                self.credentials.get("FYERS_ACCESS_TOKEN")):
                    continue
                self._disconnected.clear()
                self._connected.clear()
                self._last_tick = _clock(self.now)
                try:
                    self._active_provider = provider
                    socket = factory()
                    self._socket = socket
                    def connect_worker():
                        try:
                            socket.connect()
                        except Exception:
                            self._disconnected.set()
                    worker = Thread(target=connect_worker, daemon=True)
                    self._status(provider, "CONNECTING")
                    worker.start()
                    started = clock_time.monotonic()
                    while not self.stop_event.is_set() and not self._disconnected.wait(1):
                        # Optional Full-only rotating controller runs in the
                        # owning SDK loop; scanner/UI must never race it.
                        subscription_tick = getattr(self, "_sync_subscriptions", None)
                        if subscription_tick is not None:
                            subscription_tick()
                        if (not worker.is_alive() and not self._connected.is_set() and
                                clock_time.monotonic() - started > 15) or \
                                _clock(self.now) - self._last_tick > \
                                timedelta(seconds=self.max_silence_seconds):
                            self._status(provider, "DISCONNECTED", "HEARTBEAT_OR_SOCKET_LOST")
                            break
                    self._disconnect_socket()
                    worker.join(timeout=2)
                except (ImportError, OSError, ValueError, AttributeError, DataError):
                    self._status(provider, "UNAVAILABLE", "SDK_TOKEN_OR_CONNECTION")
                finally:
                    self._active_provider = "NONE"
                    self._socket = None
                if self.stop_event.is_set():
                    break
            if not self._had_quote and not self.stop_event.is_set():
                self._status("ALL", "NO_LIVE_STREAM", "NEW_PAPER_ENTRIES_BLOCKED")
            self._had_quote = False
            self.stop_event.wait(self.retry_seconds)
