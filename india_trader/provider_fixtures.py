"""B3: record allowlisted market-data responses and replay them without network.

Only public quote/candle fields enter the ignored local fixture directory.
Authorization headers, URLs, unknown response fields and account data are never
written. The normal adapters must accept a response before it is saved.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import patch

from .core import DataError, IST, symbol
from .provider_credentials import credential_status, get_credential
from .provider_crosscheck import _session_rows
from .provider_validation import _bars_check, _failure, _session_day


MAX_HTTP_BYTES = 8 * 1024 * 1024
MAX_FIXTURE_BYTES = 1_000_000
KINDS = {"UPSTOX": ("quote", "1m", "5m"),
         "FYERS": ("quote", "1m", "5m"), "YAHOO": ("5m",)}


def _endpoint(request):
    url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
    parts = urllib.parse.urlparse(url)
    path = parts.path
    if parts.scheme != "https":
        return None
    if parts.hostname == "api.upstox.com":
        if path == "/v3/market-quote/quotes":
            return "UPSTOX", "quote"
        match = re.search(r"/minutes/(1|5)(?:/|$)", path)
        if path.startswith("/v3/historical-candle/") and match:
            return "UPSTOX", match.group(1) + "m"
    if parts.hostname == "api-t1.fyers.in":
        if path == "/data/quotes":
            return "FYERS", "quote"
        if path == "/data/history":
            resolution = urllib.parse.parse_qs(parts.query).get("resolution", [])
            if resolution in (["1"], ["5"]):
                return "FYERS", resolution[0] + "m"
    if parts.hostname in ("query1.finance.yahoo.com", "query2.finance.yahoo.com") and \
            path.startswith("/v8/finance/chart/"):
        return "YAHOO", "5m"
    return None


@contextmanager
def _capture_http():
    """Capture only successful whitelisted GET responses inside this CLI call."""
    original = urllib.request.urlopen
    captured = []

    def opened(request, *args, **kwargs):
        endpoint = _endpoint(request)
        if endpoint is None:
            raise DataError("non-market-data request blocked during fixture recording")
        if isinstance(request, urllib.request.Request) and request.get_method() != "GET":
            raise DataError("fixture recorder accepts market-data GET only")
        response = original(request, *args, **kwargs)
        with response:
            body = response.read(MAX_HTTP_BYTES + 1)
        if len(body) > MAX_HTTP_BYTES:
            raise DataError("provider response exceeds fixture capture limit")
        captured.append((endpoint, body))
        return io.BytesIO(body)

    with patch("urllib.request.urlopen", side_effect=opened):
        yield captured


def _number(value, allow_none=False):
    if allow_none and value is None:
        return None
    if isinstance(value, str):
        if len(value) > 40 or not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
            raise DataError("non-public or invalid numeric market-data field")
        numeric = float(value)
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError("non-public or invalid numeric market-data field")
    else:
        numeric = value
    if not math.isfinite(numeric):
        raise DataError("non-public or invalid numeric market-data field")
    return value


def _candle_payload(provider, doc):
    if provider == "UPSTOX":
        if doc.get("status") != "success" or not isinstance(doc.get("data"), dict):
            raise DataError("Upstox candle response is unsuccessful")
        rows = doc["data"].get("candles")
    else:
        if doc.get("s") != "ok":
            raise DataError("FYERS candle response is unsuccessful")
        rows = doc.get("candles")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise DataError("candle fixture count is invalid")
    clean = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            raise DataError("candle fixture row is invalid")
        stamp = row[0]
        if provider == "UPSTOX":
            if not isinstance(stamp, str):
                raise DataError("Upstox candle timestamp is invalid")
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise DataError("Upstox candle timestamp lacks offset")
        elif isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0:
            raise DataError("FYERS candle epoch is invalid")
        clean.append([stamp, *(_number(value) for value in row[1:6])])
    return ({"status": "success", "data": {"candles": clean}} if provider == "UPSTOX"
            else {"s": "ok", "candles": clean})


def _quote_payload(provider, doc, ticker, isin):
    if provider == "UPSTOX":
        if doc.get("status") != "success" or not isinstance(doc.get("data"), dict):
            raise DataError("Upstox quote response is unsuccessful")
        key = "NSE_EQ:" + ticker[:-3]
        item = doc["data"].get(key)
        if not isinstance(item, dict) or item.get("instrument_token") != "NSE_EQ|" + isin:
            raise DataError("Upstox quote fixture identity mismatch")
        depth = item.get("depth") or {}
        if not isinstance(depth, dict):
            raise DataError("Upstox quote depth is invalid")
        book = {}
        for side in ("buy", "sell"):
            rows = depth.get(side) or []
            if not isinstance(rows, list):
                raise DataError("Upstox quote depth is invalid")
            book[side] = [{"price": _number(row["price"])} for row in rows[:5]
                          if isinstance(row, dict) and "price" in row]
        when = item.get("last_trade_time")
        if not isinstance(when, (str, int)) or not str(when).isdigit():
            raise DataError("Upstox quote trade time is invalid")
        return {"status": "success", "data": {key: {
            "instrument_token": item["instrument_token"],
            "last_price": _number(item["last_price"]),
            "prev_close_price": _number(item["prev_close_price"]),
            "last_trade_time": when, "depth": book}}}
    if doc.get("s") != "ok" or not isinstance(doc.get("d"), list) or len(doc["d"]) != 1:
        raise DataError("FYERS quote response is unsuccessful")
    item = doc["d"][0]
    expected = "NSE:" + ticker[:-3] + "-EQ"
    if not isinstance(item, dict) or item.get("n") != expected or not isinstance(item.get("v"), dict):
        raise DataError("FYERS quote fixture identity mismatch")
    values = item["v"]
    clean = {key: _number(values[key]) for key in ("lp", "prev_close_price", "tt")}
    for key in ("bid", "ask"):
        if key in values:
            clean[key] = _number(values[key], allow_none=True)
    return {"s": "ok", "d": [{"n": expected, "v": clean}]}


def _yahoo_payload(doc, ticker):
    chart = doc.get("chart")
    if not isinstance(chart, dict) or chart.get("error") or \
            not isinstance(chart.get("result"), list) or len(chart["result"]) != 1:
        raise DataError("Yahoo chart fixture is invalid")
    result = chart["result"][0]
    if not isinstance(result, dict):
        raise DataError("Yahoo chart result is invalid")
    meta = result.get("meta") or {}
    if not isinstance(meta, dict) or meta.get("symbol") != ticker or \
            meta.get("currency") not in (None, "INR"):
        raise DataError("Yahoo chart fixture identity mismatch")
    stamps = result.get("timestamp")
    if not isinstance(stamps, list) or not 1 <= len(stamps) <= 3000 or \
            any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in stamps):
        raise DataError("Yahoo chart timestamps are invalid")
    quotes = (result.get("indicators") or {}).get("quote")
    if not isinstance(quotes, list) or len(quotes) != 1 or not isinstance(quotes[0], dict):
        raise DataError("Yahoo chart quote is invalid")
    values = {}
    for field in ("open", "high", "low", "close", "volume"):
        column = quotes[0].get(field)
        if not isinstance(column, list) or len(column) != len(stamps):
            raise DataError("Yahoo chart column length mismatch")
        values[field] = [_number(value, allow_none=True) for value in column]
    safe_meta = {"symbol": ticker, "currency": meta.get("currency")}
    if meta.get("dataGranularity") == "5m":
        safe_meta["dataGranularity"] = "5m"
    return {"chart": {"result": [{"meta": safe_meta, "timestamp": stamps,
                                    "indicators": {"quote": [values]}}], "error": None}}


def _sanitize(provider, kind, raw, ticker, isin=None):
    if provider not in KINDS or kind not in KINDS[provider] or len(raw) > MAX_HTTP_BYTES:
        raise DataError("unsupported fixture endpoint")
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise DataError("provider response is not an object")
        if provider == "YAHOO":
            return _yahoo_payload(doc, ticker)
        if kind == "quote":
            return _quote_payload(provider, doc, ticker, isin)
        return _candle_payload(provider, doc)
    except (ValueError, TypeError, KeyError, OverflowError, UnicodeError) as exc:
        raise DataError("provider response could not be safely redacted") from exc


def _fixture_dir(root, session, ticker):
    base = Path(root).resolve()
    target = base / "trader/state/provider-fixtures" / session.isoformat() / ticker.replace(".", "_")
    if not target.resolve().is_relative_to(base):
        raise DataError("fixture directory leaves the project")
    return target


def _file_name(provider, kind):
    if provider not in KINDS or kind not in KINDS[provider]:
        raise DataError("unsupported fixture kind")
    return provider.lower() + "_" + kind + ".json"


def _verify_payload(fixture, now):
    from . import intraday_sources as source
    provider, kind = fixture["provider"], fixture["kind"]
    ticker = fixture["symbol"]
    session = date.fromisoformat(fixture["session"])
    payload = fixture["payload"]
    raw = json.dumps(payload, allow_nan=False).encode("utf-8")
    if _sanitize(provider, kind, raw, ticker, fixture.get("isin")) != payload:
        raise DataError("fixture contains unapproved response fields")
    with patch("urllib.request.urlopen", side_effect=lambda *_a, **_k: io.BytesIO(raw)) as opened:
        if provider == "UPSTOX":
            with patch("india_trader.intraday_sources.upstox_instrument", return_value=fixture["isin"]):
                result = (source.upstox_quote(ticker, "offline-fixture-token") if kind == "quote" else
                          source.upstox_bars(ticker, fixture["isin"], "offline-fixture-token",
                                             "1d", int(kind[0]), session))
        elif provider == "FYERS":
            result = (source.fyers_quote(ticker, "TEST-100", "offline-fixture-token") if kind == "quote" else
                      source.fyers_bars(ticker, "TEST-100", "offline-fixture-token",
                                        "1d", int(kind[0]), session))
        else:
            result = source.yahoo_bars(ticker, range_="5d")
    if opened.call_count != 1:
        raise DataError("offline replay made an unexpected request")
    if kind == "quote":
        if result["ticker"] != ticker or result["currency"] != "INR":
            raise DataError("offline quote replay identity mismatch")
    else:
        _bars_check(_session_rows(result, session), ticker, int(kind[0]), session, now)
    return True


def _write_fixture(path, fixture, forbidden, root):
    raw = (json.dumps(fixture, sort_keys=True, allow_nan=False,
                      separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > MAX_FIXTURE_BYTES or any(value and value.encode("utf-8") in raw for value in forbidden):
        raise DataError("fixture is oversized or contains credential material")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.resolve().is_relative_to(Path(root).resolve()):
        raise DataError("fixture path is unsafe")
    temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record(root, ticker, session, now):
    from . import intraday_sources as source
    directory = _fixture_dir(root, session, ticker)
    report = {}
    credentials = [get_credential(name, root=root, now=now) for name in
                   ("UPSTOX_ANALYTICS_TOKEN", "FYERS_APP_ID", "FYERS_ACCESS_TOKEN")]
    for provider, kinds in KINDS.items():
        eligible = (True if provider == "YAHOO" else
                    credential_status(root=root, now=now)[provider.lower()]["eligible_for_probe"])
        if not eligible:
            for kind in kinds:
                report[_file_name(provider, kind)] = {"status": "NOT_RUN", "detail": "provider not configured or expired"}
            continue
        isin = None
        if provider == "UPSTOX":
            try:
                isin = source.upstox_instrument(ticker)
            except (DataError, ValueError, OSError) as exc:
                for kind in kinds:
                    report[_file_name(provider, kind)] = {"status": "FAIL", "detail": _failure(exc)}
                continue
        with _capture_http() as captured:
            for kind in kinds:
                name = _file_name(provider, kind)
                start = len(captured)
                try:
                    if provider == "UPSTOX":
                        result = (source.upstox_quote(ticker, credentials[0]) if kind == "quote" else
                                  source.upstox_bars(ticker, isin, credentials[0], "1d", int(kind[0]), session))
                    elif provider == "FYERS":
                        result = (source.fyers_quote(ticker, credentials[1], credentials[2]) if kind == "quote" else
                                  source.fyers_bars(ticker, credentials[1], credentials[2],
                                                    "1d", int(kind[0]), session))
                    else:
                        range_ = "5d" if (now.date() - session).days <= 6 else "1mo"
                        result = source.yahoo_bars(ticker, range_=range_)
                    if kind == "quote":
                        if result["ticker"] != ticker or result["currency"] != "INR":
                            raise DataError("recorded quote identity mismatch")
                    else:
                        _bars_check(_session_rows(result, session), ticker, int(kind[0]), session, now)
                    entries = captured[start:]
                    if len(entries) != 1 or entries[0][0] != (provider, kind):
                        raise DataError("provider adapter made unexpected market-data requests")
                    safe = _sanitize(provider, kind, entries[0][1], ticker, isin)
                    fixture = {"version": 1, "paper_only": True, "redacted": True,
                               "provider": provider, "kind": kind, "symbol": ticker,
                               "session": session.isoformat(), "recorded_at": now.isoformat(),
                               "payload": safe}
                    if isin:
                        fixture["isin"] = isin
                    _verify_payload(fixture, now)
                    path = directory / name
                    _write_fixture(path, fixture, credentials, root)
                    report[name] = {"status": "PASS", "detail": "redacted response saved and replayed offline",
                                    "path": str(path)}
                except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                        DataError, ValueError, TypeError, KeyError, OverflowError) as exc:
                    report[name] = {"status": "FAIL", "detail": _failure(exc)}
                finally:
                    del captured[start:]
    return report


def verify(root, ticker, session, now):
    directory = _fixture_dir(root, session, ticker)
    report = {}
    for provider, kinds in KINDS.items():
        for kind in kinds:
            name = _file_name(provider, kind)
            path = directory / name
            if not path.is_file():
                report[name] = {"status": "NOT_RUN", "detail": "fixture missing"}
                continue
            try:
                if path.is_symlink() or path.stat().st_size > MAX_FIXTURE_BYTES:
                    raise DataError("fixture path or size is unsafe")
                fixture = json.loads(path.read_bytes())
                if not isinstance(fixture, dict) or fixture.get("version") != 1 or \
                        fixture.get("paper_only") is not True or fixture.get("redacted") is not True or \
                        (fixture.get("provider"), fixture.get("kind"), fixture.get("symbol"),
                         fixture.get("session")) != (provider, kind, ticker, session.isoformat()):
                    raise DataError("fixture metadata is invalid")
                _verify_payload(fixture, now)
                report[name] = {"status": "PASS", "detail": "offline adapter replay passed", "path": str(path)}
            except (OSError, DataError, ValueError, TypeError, KeyError, OverflowError) as exc:
                report[name] = {"status": "FAIL", "detail": _failure(exc)}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader provider-fixtures",
                                     description="Record or replay redacted market-data fixtures")
    parser.add_argument("command", choices=("record", "verify"))
    parser.add_argument("--symbol", default="RELIANCE")
    parser.add_argument("--session", help="completed NSE session, YYYY-MM-DD")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        now = datetime.now(IST)
        ticker = symbol(args.symbol, "NSE")
        session = _session_day(now, args.session)
        results = (record(Path.cwd(), ticker, session, now) if args.command == "record" else
                   verify(Path.cwd(), ticker, session, now))
    except (DataError, ValueError, OSError) as exc:
        print("provider-fixtures: " + str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"command": args.command, "symbol": ticker,
                          "session": session.isoformat(), "results": results}, sort_keys=True))
    else:
        print(f"Read-only provider fixtures: {args.command}, {ticker}, {session} IST")
        for name, item in results.items():
            print(f"  {item['status']:7} {name}: {item['detail']}")
        print("Local ignored directory: " + str(_fixture_dir(Path.cwd(), session, ticker)))
    return 1 if any(item["status"] == "FAIL" for item in results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
