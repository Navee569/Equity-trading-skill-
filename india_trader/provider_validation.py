"""Bounded, read-only validation of configured broker market-data adapters.

No token or raw provider response is printed or saved. The rate-limit and
staleness drills exercise the existing local safety code without deliberately
exhausting a provider's API allowance. WebSocket checks are opt-in and bounded.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
import sys
import urllib.error

from .core import DataError, IST, symbol
from .market_data_manager import ProviderHealth, _category, validate_candles
from .provider_credentials import credential_status, get_credential


CHECKS = ("token_expiry", "instrument_mapping", "quote", "candles_1m",
          "candles_5m", "ist_timestamps", "volume_present",
          "websocket_connect", "websocket_stale_detection", "rate_limit_handling")


def _result(state, detail, method="live"):
    return {"status": state, "detail": detail, "method": method}


def _failure(exc):
    # Exception text may contain a request URL or other provider data.
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} ({_category(exc)})"
    return f"{type(exc).__name__} ({_category(exc)})"


def _session_day(now, requested):
    from .market_scanner import trading_day
    if requested:
        day = date.fromisoformat(requested)
        if day > now.date() or (day == now.date() and now.time() < time(15, 30)) or \
                not trading_day(day)[0]:
            raise ValueError("session must be a normal NSE trading day no later than today")
        return day
    day = now.date() if now.time() >= time(15, 30) else now.date() - timedelta(days=1)
    for _ in range(15):
        if trading_day(day)[0]:
            return day
        day -= timedelta(days=1)
    raise ValueError("no completed normal NSE session found")


def _bars_check(rows, ticker, interval, session, now):
    quality = validate_candles(rows, ticker, interval, now=now, end_day=session)
    bars = [row for row in quality["bars"] if date.fromisoformat(row["timestamp"][:10]) == session]
    expected = 360 // interval
    first = f"{session.isoformat()}T09:15:00+05:30"
    last_time = "15:14" if interval == 1 else "15:10"
    last = f"{session.isoformat()}T{last_time}:00+05:30"
    if len(bars) != expected or bars[0]["timestamp"] != first or bars[-1]["timestamp"] != last:
        raise DataError("normal session has missing or incomplete candles")
    return bars


def _local_drills(provider, ticker, now):
    from .market_streams import parse_fyers_message, parse_upstox_message
    stale_ok = False
    try:
        stale = int((now - timedelta(seconds=31)).timestamp())
        if provider == "UPSTOX":
            key = "NSE_EQ|IN0000000000"
            parse_upstox_message({"feeds": {key: {"ltpc": {"ltp": 100,
                "ltt": stale * 1000}}}}, {key: ticker}, now)
        else:
            key = "NSE:" + ticker[:-3] + "-EQ"
            parse_fyers_message({"symbol": key, "ltp": 100,
                                 "last_traded_time": stale}, {key: ticker}, now)
    except DataError:
        stale_ok = True
    health = ProviderHealth()
    limited = urllib.error.HTTPError("https://provider.invalid/", 429, "", {}, None)
    rate_ok = _category(limited) == "RATE_LIMIT"
    health.record(provider, "FAILED", now, _category(limited))
    rate_ok = (rate_ok and not health.available(provider, now + timedelta(seconds=59))
               and health.available(provider, now + timedelta(seconds=60)))
    return stale_ok, rate_ok


def _socket_check(provider, ticker, timeout):
    from .market_streams import ReadOnlyStreamSupervisor
    from threading import Thread
    import time as clock
    events = []
    supervisor = ReadOnlyStreamSupervisor([ticker], lambda _: None,
                                          on_status=events.append, audit_path=None,
                                          max_silence_seconds=timeout + 5,
                                          retry_seconds=timeout + 5)
    # Reuse the production socket factory, but do not run the fallback loop.
    try:
        socket = (supervisor._upstox_socket() if provider == "UPSTOX"
                  else supervisor._fyers_socket())
    except (ImportError, OSError, ValueError, AttributeError, DataError):
        return _result("NOT_RUN", "market-data SDK unavailable or socket setup failed")
    connected = False
    def connect():
        try:
            socket.connect()
        except Exception:
            pass
    worker = Thread(target=connect, daemon=True)
    worker.start()
    deadline = clock.monotonic() + timeout
    try:
        while clock.monotonic() < deadline:
            connected = any(event.get("provider") == provider and
                            event.get("status") == "CONNECTED" for event in events)
            if connected or any(event.get("status") == "DISCONNECTED" for event in events):
                break
            clock.sleep(0.2)
    finally:
        close = getattr(socket, "disconnect", None) or getattr(socket, "close_connection", None)
        if close:
            try:
                close()
            except (OSError, AttributeError, RuntimeError):
                pass
        worker.join(timeout=2)
    return (_result("PASS", "read-only market-data socket opened") if connected else
            _result("FAIL", "market-data socket did not open within the time limit"))


def validate(provider, ticker, session, now, try_socket=False, socket_timeout=10):
    from . import intraday_sources as source
    provider = provider.upper()
    if provider not in ("UPSTOX", "FYERS"):
        raise ValueError("unsupported provider")
    status = credential_status(now=now)[provider.lower()]
    results = {name: _result("NOT_RUN", "provider credentials unavailable") for name in CHECKS}
    if not status["eligible_for_probe"]:
        results["token_expiry"] = _result(
            "FAIL" if status["status"] in ("EXPIRED", "STORAGE_ERROR") else "NOT_RUN",
            status["status"], "local")
        return results

    results["token_expiry"] = (_result("PASS", "expiry metadata is in the future", "local")
                               if status["expiry_known"] else
                               _result("NOT_RUN", "expiry time was not supplied; API acceptance is checked by quote/candles", "local"))
    token = get_credential("UPSTOX_ANALYTICS_TOKEN" if provider == "UPSTOX" else "FYERS_ACCESS_TOKEN", now=now)
    app_id = get_credential("FYERS_APP_ID", now=now) if provider == "FYERS" else None
    try:
        if provider == "UPSTOX":
            isin = source.upstox_instrument(ticker)
            results["instrument_mapping"] = _result("PASS", "equity ticker resolved to current exchange ISIN", "local NSE master")
        elif ticker.endswith(".NS"):
            results["instrument_mapping"] = _result("PASS", "NSE equity symbol can be mapped to FYERS format", "local")
        else:
            raise DataError("FYERS adapter supports NSE cash equities only")
    except (DataError, OSError, ValueError, KeyError, TypeError) as exc:
        results["instrument_mapping"] = _result("FAIL", _failure(exc))
        return results

    try:
        quote = (source.upstox_quote(ticker, token) if provider == "UPSTOX" else
                 source.fyers_quote(ticker, app_id, token))
        stamp = datetime.fromisoformat(quote["time"])
        if quote["ticker"] != ticker or quote["currency"] != "INR" or stamp.tzinfo is None:
            raise DataError("quote identity, currency or timezone invalid")
        results["quote"] = _result("PASS", f"dated read-only quote at {stamp.astimezone(IST).isoformat()}; freshness not implied")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
            DataError, ValueError, KeyError, TypeError, OverflowError) as exc:
        results["quote"] = _result("FAIL", _failure(exc))

    valid = {}
    for interval in (1, 5):
        name = f"candles_{interval}m"
        try:
            rows = (source.upstox_bars(ticker, isin, token, "1d", interval, session) if provider == "UPSTOX" else
                    source.fyers_bars(ticker, app_id, token, "1d", interval, session))
            bars = _bars_check(rows, ticker, interval, session, now)
            valid[interval] = bars
            results[name] = _result("PASS", f"{len(bars)} contiguous completed normal-session bars on {session}")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                DataError, ValueError, KeyError, TypeError, OverflowError) as exc:
            results[name] = _result("FAIL", _failure(exc))

    if len(valid) == 2:
        stamps = [datetime.fromisoformat(row["timestamp"]) for bars in valid.values() for row in bars]
        results["ist_timestamps"] = (_result("PASS", "all accepted candles are offset-aware IST")
                                      if all(stamp.utcoffset() == timedelta(hours=5, minutes=30) for stamp in stamps)
                                      else _result("FAIL", "non-IST candle timestamp"))
        results["volume_present"] = (_result("PASS", "all accepted normal-session candles have positive volume")
                                     if all(row["volume"] > 0 for bars in valid.values() for row in bars)
                                     else _result("FAIL", "missing or zero normal-session volume"))
    else:
        for name in ("ist_timestamps", "volume_present"):
            results[name] = _result("NOT_RUN", "both complete candle series are required")

    stale_ok, rate_ok = _local_drills(provider, ticker, now)
    results["websocket_stale_detection"] = _result(
        "PASS" if stale_ok else "FAIL", "stale stream quote rejected by production parser", "offline simulation")
    results["rate_limit_handling"] = _result(
        "PASS" if rate_ok else "FAIL", "HTTP 429 classified and 60-second cooldown enforced", "offline simulation")
    results["websocket_connect"] = (_socket_check(provider, ticker, socket_timeout) if try_socket else
                                    _result("NOT_RUN", "use --socket during normal market hours for a bounded connection check"))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader validate-providers",
                                     description="Read-only Upstox/FYERS market-data validation")
    parser.add_argument("--symbol", default="RELIANCE", help="NSE cash-equity symbol")
    parser.add_argument("--session", help="completed normal NSE session, YYYY-MM-DD")
    parser.add_argument("--socket", action="store_true", help="try a bounded read-only market-data socket")
    parser.add_argument("--socket-timeout", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not 2 <= args.socket_timeout <= 30:
            raise ValueError("socket timeout must be 2–30 seconds")
        now = datetime.now(IST)
        session = _session_day(now, args.session)
        ticker = symbol(args.symbol, "NSE")
        checks = {provider: validate(provider, ticker, session, now, args.socket,
                                     args.socket_timeout) for provider in ("UPSTOX", "FYERS")}
    except (ValueError, DataError) as exc:
        print("validate-providers: " + str(exc), file=sys.stderr)
        return 2
    report = {"paper_only": True, "ticker": ticker, "session": session.isoformat(),
              "checked_at": now.isoformat(), "providers": checks}
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"Read-only provider validation: {ticker}, session {session}, checked {now.isoformat()}")
        for provider, items in checks.items():
            print(provider)
            for name, item in items.items():
                print(f"  {item['status']:7} {name}: {item['detail']} [{item['method']}]")
    return 1 if any(item["status"] == "FAIL" for items in checks.values() for item in items.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
