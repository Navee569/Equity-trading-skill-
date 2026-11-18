"""Dated, read-only company and market context for the paper AI committee.

Exchange filings are parsed by the repository's existing NSE readers. News
syndication is explicitly labeled as an unverified headline, never a verified
article or a trading signal. Missing sources remain visible to the committee.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import io
import ipaddress
import json
import math
import os
from pathlib import Path
import re
from uuid import uuid4
import urllib.parse
import urllib.request
import http.cookiejar

from .core import IST, DataError
from . import earnings_analyst as earnings
from . import insider_tracker as insiders
from . import news_monitor as news


from .nse_public_urls import NSE_PUBLIC_HOSTS, same_nse_resource
OFFICIAL = NSE_PUBLIC_HOSTS
INDEX_PAGE = "https://www.nseindia.com/market-data/live-market-indices"
INDEX_API = "https://www.nseindia.com/api/allIndices"
QUOTE_API = "https://www.nseindia.com/api/quote-equity?symbol={}"
CACHE = Path("trader/state/ai-context-cache.json")
MEMBERSHIP_CACHE = Path("trader/state/sector-membership-cache.json")
MAX_ITEMS = 20


def _atomic_context_cache(path, document):
    path = Path(path)
    if path.is_symlink():
        raise ContextError("context cache path is redirected")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(document, sort_keys=True,
                                    allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise ContextError("context cache path is redirected")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
SECTOR_INDICES = frozenset({
    "NIFTY AUTO", "NIFTY BANK", "NIFTY FINANCIAL SERVICES", "NIFTY FMCG",
    "NIFTY IT", "NIFTY MEDIA", "NIFTY METAL", "NIFTY PHARMA",
    "NIFTY PRIVATE BANK", "NIFTY PSU BANK", "NIFTY REALTY",
    "NIFTY CONSUMER DURABLES", "NIFTY OIL & GAS", "NIFTY HEALTHCARE INDEX",
    "NIFTY ENERGY", "NIFTY CAPITAL GOODS", "NIFTY CHEMICALS", "NIFTY POWER",
})
CONSTITUENT_FILES = {
    "NIFTY AUTO": "ind_niftyautolist.csv",
    "NIFTY BANK": "ind_niftybanklist.csv",
    "NIFTY CONSUMER DURABLES": "ind_niftyconsumerdurableslist.csv",
    "NIFTY ENERGY": "ind_niftyenergylist.csv",
    "NIFTY FINANCIAL SERVICES": "ind_niftyfinancelist.csv",
    "NIFTY FMCG": "ind_niftyfmcglist.csv",
    "NIFTY HEALTHCARE INDEX": "ind_niftyhealthcarelist.csv",
    "NIFTY IT": "ind_niftyitlist.csv",
    "NIFTY MEDIA": "ind_niftymedialist.csv",
    "NIFTY METAL": "ind_niftymetallist.csv",
    "NIFTY OIL & GAS": "ind_niftyoilgaslist.csv",
    "NIFTY PHARMA": "ind_niftypharmalist.csv",
    "NIFTY PRIVATE BANK": "ind_nifty_privatebanklist.csv",
    "NIFTY PSU BANK": "ind_niftypsubanklist.csv",
    "NIFTY REALTY": "ind_niftyrealtylist.csv",
}
CONSTITUENT_BASE = "https://www.niftyindices.com/IndexConstituent/"


class ContextError(ValueError):
    pass


def _safe_url(value, official=False):
    try:
        parsed = urllib.parse.urlsplit(str(value))
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or parsed.username or parsed.password or \
                parsed.port not in (None, 443) or host == "localhost" or host.endswith(".localhost"):
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        if official and host not in OFFICIAL:
            return None
        if len(parsed.geturl()) > 1000:
            return None
        return urllib.parse.urlunsplit(("https", host, parsed.path, parsed.query, ""))
    except ValueError:
        return None


def _clean(value, limit=300):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _at(value, now, max_age=timedelta(days=1)):
    try:
        date = datetime.fromisoformat(value) if isinstance(value, str) else value
        if date.tzinfo is None:
            return None
        date = date.astimezone(IST)
    except (AttributeError, TypeError, ValueError):
        return None
    return date if now - max_age <= date <= now else None


def _item(ticker, kind, observed, url, summary, verification, now, official=False):
    date = _at(observed, now)
    link = _safe_url(url, official)
    summary = _clean(summary)
    if not date or not link or not summary:
        return None
    digest = hashlib.sha256((ticker + "|" + kind + "|" + date.isoformat() + "|" +
                             link + "|" + summary).encode("utf-8")).hexdigest()[:16]
    return {"evidence_id": "AUTO_" + digest, "ticker": ticker, "kind": kind,
            "observed_at": date.isoformat(), "source_url": link,
            "summary": summary, "verification": verification}


class NseIndexReader:
    """Read the public NSE index display; never use it as a broker entry quote."""

    def __init__(self, timeout=5, root="."):
        self.timeout = timeout
        self.root = Path(root)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.ready = False
        self.legacy_quote_unavailable = (self.root / MEMBERSHIP_CACHE).is_file()
        self.membership_source = None
        self.membership_status = None

    def _json(self, url):
        if not self.ready:
            self._get(INDEX_PAGE)
            self.ready = True
        try:
            return json.loads(self._get(url))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ContextError("NSE returned invalid JSON") from exc

    def _get(self, url):
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; IndiaTraderPaperResearch/0.2.1)",
            "Accept": "application/json, text/html, */*", "Referer": INDEX_PAGE})
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                if not same_nse_resource(url, response.geturl()):
                    raise ContextError("NSE index source redirected outside the exchange")
                body = response.read(2_000_001)
        except (OSError, TimeoutError) as exc:
            raise ContextError("public NSE index source unavailable") from exc
        if len(body) > 2_000_000:
            raise ContextError("public NSE index response too large")
        return body

    def indices(self):
        result = self._json(INDEX_API)
        rows = result.get("data") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            raise ContextError("NSE index list has an unexpected shape")
        # NSE currently dates the response at the top level, rather than on
        # every index row. Carry that exchange timestamp into each row.
        stamp = result.get("timestamp")
        return [dict(row, timeStamp=row.get("timeStamp") or stamp) if isinstance(row, dict)
                else row for row in rows]

    def memberships(self, symbol):
        if not re.fullmatch(r"[A-Z0-9&.-]{1,30}", symbol):
            raise ContextError("invalid NSE company symbol")
        if not self.legacy_quote_unavailable:
            try:
                result = self._json(QUOTE_API.format(urllib.parse.quote(symbol, safe="")))
                if not isinstance(result, dict) or not isinstance(result.get("info"), dict) or \
                        result["info"].get("symbol") != symbol:
                    raise ContextError("NSE company identity was not confirmed")
                metadata = result.get("metadata") or {}
                memberships = metadata.get("pdSectorIndAll") if isinstance(metadata, dict) else None
                if isinstance(memberships, list):
                    self.membership_source = "NSE company metadata"
                    self.membership_status = "OK"
                    return [str(item).upper() for item in memberships if isinstance(item, str)]
            except (ContextError, OSError, ValueError, TypeError):
                self.legacy_quote_unavailable = True
        mapping, status = self._constituent_memberships()
        self.membership_source = "NSE Indices public constituent CSV"
        self.membership_status = status
        return mapping.get(symbol, [])

    @staticmethod
    def _parse_constituents(data):
        if len(data) > 1_000_000 or b"\x00" in data:
            raise ContextError("NSE constituent file is oversized or invalid")
        try:
            table = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
            if not table.fieldnames or not {"Symbol", "Series", "ISIN Code"} <= set(table.fieldnames):
                raise ContextError("NSE constituent file has an unexpected header")
            symbols = set()
            for row in table:
                symbol = str(row.get("Symbol") or "").strip().upper()
                isin = str(row.get("ISIN Code") or "").strip().upper()
                if row.get("Series") == "EQ" and re.fullmatch(r"[A-Z0-9&.-]{1,30}", symbol) and \
                        re.fullmatch(r"IN[A-Z0-9]{10}", isin):
                    symbols.add(symbol)
            if not 1 <= len(symbols) <= 1000:
                raise ContextError("NSE constituent file has no usable equity members")
            return symbols
        except (UnicodeError, csv.Error) as exc:
            raise ContextError("NSE constituent CSV could not be parsed") from exc

    def _constituent_file(self, name):
        url = CONSTITUENT_BASE + name
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Accept": "text/csv, */*"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                final = urllib.parse.urlsplit(response.geturl())
                if final.scheme != "https" or final.hostname not in ("www.niftyindices.com",
                                                                      "niftyindices.com") or \
                        final.path != "/IndexConstituent/" + name:
                    raise ContextError("NSE constituent URL redirected unexpectedly")
                return response.read(1_000_001)
        except (OSError, TimeoutError) as exc:
            raise ContextError("public NSE constituent download unavailable") from exc

    def _constituent_memberships(self):
        path = self.root / MEMBERSHIP_CACHE
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= 250_000:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                now = datetime.now(IST)
                if doc.get("version") == 1 and _at(doc.get("checked_at"), now,
                                                    timedelta(hours=24)) and \
                        isinstance(doc.get("memberships"), dict) and len(doc["memberships"]) <= 5000 and \
                        all(re.fullmatch(r"[A-Z0-9&.-]{1,30}", symbol) and
                            isinstance(indices, list) and len(indices) <= len(CONSTITUENT_FILES) and
                            all(index in CONSTITUENT_FILES for index in indices)
                            for symbol, indices in doc["memberships"].items()) and \
                        doc.get("status") in ("OK", "PARTIAL"):
                    return doc["memberships"], doc["status"]
            except (OSError, ValueError, TypeError):
                pass
        mapping, failures = {}, 0
        with ThreadPoolExecutor(max_workers=6) as executor:
            jobs = {executor.submit(self._constituent_file, filename): index
                    for index, filename in CONSTITUENT_FILES.items()}
            for future in as_completed(jobs):
                try:
                    for symbol in self._parse_constituents(future.result()):
                        mapping.setdefault(symbol, []).append(jobs[future])
                except (ContextError, OSError, ValueError, TypeError):
                    failures += 1
        if not mapping:
            raise ContextError("no NSE sector constituent lists available")
        mapping = {symbol: sorted(set(indices)) for symbol, indices in mapping.items()}
        status = "PARTIAL" if failures else "OK"
        _atomic_context_cache(path, {
            "version": 1, "checked_at": datetime.now(IST).isoformat(),
            "memberships": mapping, "status": status})
        return mapping, status


class ContextCollector:
    def __init__(self, root=".", news_fetcher=None, earnings_factory=None,
                 insider_factory=None, index_reader=None):
        self.root = Path(root)
        self.news_fetcher = news_fetcher or news.Fetcher(timeout=5)
        self.earnings_factory = earnings_factory or (lambda: earnings.Fetcher(timeout=5))
        self.insider_factory = insider_factory or (lambda: insiders.Fetcher(timeout=5))
        self.index_reader = index_reader or NseIndexReader(root=self.root)

    def _cache(self, tickers, now):
        path = self.root / CACHE
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 100_000:
            return None
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            checked = _at(doc["checked_at"], now, timedelta(minutes=5))
            if doc.get("version") != 1 or doc.get("tickers") != tickers or not checked or \
                    doc.get("orders_possible") is not False or not isinstance(doc.get("items"), list) or \
                    not isinstance(doc.get("sources"), dict):
                return None
            items = []
            allowed = {"NSE_XBRL_FACTS_VALIDATED", "NSE_INSIDER_XBRL_VALIDATED",
                       "NSE_ATTACHMENT_INDEX_MATCHED", "NSE_RSS_NOTICE",
                       "NSE_INDEX_AND_MEMBERSHIP", "NSE_INDEX_SNAPSHOT",
                       "SYNDICATED_HEADLINE_UNVERIFIED"}
            for row in doc["items"]:
                if not isinstance(row, dict) or row.get("ticker") not in tickers or \
                        row.get("verification") not in allowed:
                    return None
                rebuilt = _item(row["ticker"], row.get("kind"), row.get("observed_at"),
                                row.get("source_url"), row.get("summary"),
                                row["verification"], now,
                                official=row["verification"].startswith("NSE_"))
                if not rebuilt or rebuilt != row:
                    return None
                items.append(row)
            return {"items": items[:MAX_ITEMS], "sources": doc["sources"], "cached": True}
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _save(self, tickers, now, items, sources):
        path = self.root / CACHE
        doc = {"version": 1, "checked_at": now.isoformat(), "tickers": tickers,
               "items": items, "sources": sources, "orders_possible": False}
        _atomic_context_cache(path, doc)

    def _news(self, watch, now):
        try:
            rows, _, notes, status = news.collect(
                self.news_fetcher, watch, include_moves=False,
                cutoff=now - timedelta(days=1), nse_feeds=tuple(news.NSE_FEEDS))
            rows = news.dedupe(rows)
        except (news.NewsError, OSError, ValueError, TypeError) as exc:
            return [], {"news": "UNAVAILABLE"}
        result = []
        for row in sorted(rows, key=lambda r: r["time"], reverse=True):
            if not _at(row["time"], now):
                continue
            official = row["source"].startswith("NSE ")
            source = row.get("link")
            if official and row.get("link_type") == "company_search_not_individual_filing":
                source = news.NSE_FEEDS[row["source"].removeprefix("NSE ")]
            kind = ("EARNINGS" if row["source"] == "NSE financial_results" else
                    "ANNOUNCEMENT" if official else "NEWS")
            verification = ("NSE_RSS_NOTICE" if official else
                            "SYNDICATED_HEADLINE_UNVERIFIED")
            for ticker in row.get("touches", []):
                item = _item(ticker, kind, row["time"], source,
                             row["title"] + (" — " + row["summary"] if row["summary"] else ""),
                             verification, now, official)
                if item:
                    result.append(item)
        sources = {}
        for key, value in status.items():
            source_status = value.get("status")
            if source_status == "error":
                sources[key] = "UNAVAILABLE"
            elif source_status == "ok" and value.get("items", value.get("feed_items")) == 0:
                sources[key] = "NO_RECENT_ITEMS"
            else:
                sources[key] = str(source_status or "unknown").upper()
        if notes:
            sources["news_partial"] = "UNAVAILABLE"
        query = urllib.parse.urlencode({"q": "NIFTY 50 India stocks RBI market",
                                        "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            feed = news.parse_rss(self.news_fetcher.get(news.GOOGLE_RSS.format(query),
                                                        "google-india-market.xml"), "Google News")
            recent = [row for row in feed if _at(row["time"], now)]
            market_items = 0
            for row in sorted(recent, key=lambda x: x["time"], reverse=True)[:2]:
                for ticker in watch:
                    item = _item(ticker, "MARKET", row["time"], row["link"], row["title"],
                                 "SYNDICATED_HEADLINE_UNVERIFIED", now)
                    if item:
                        result.append(item)
                        market_items += 1
            sources["market_news"] = "OK" if market_items else "NO_RECENT_ITEMS"
        except (news.NewsError, OSError, ValueError, TypeError):
            sources["market_news"] = "UNAVAILABLE"
        sources["news_context"] = "OK" if result else "NO_RECENT_ITEMS"
        return result, sources

    def _announcements(self, ticker, now):
        symbol = ticker[:-3]
        try:
            rows = self.earnings_factory().announcements(symbol)
        except (earnings.EarningsError, OSError, ValueError, TypeError):
            return [], "UNAVAILABLE"
        items = []
        for row in rows:
            if not isinstance(row, dict) or row.get("symbol") != symbol:
                continue
            try:
                observed = earnings._stamp(row.get("an_dt"))
            except earnings.EarningsError:
                continue
            link = earnings._attachment(row.get("attchmntFile"))
            summary = _clean((row.get("desc") or "") + ": " +
                             (row.get("attchmntText") or ""))
            item = _item(ticker, "ANNOUNCEMENT", observed, link, summary,
                         "NSE_ATTACHMENT_INDEX_MATCHED", now, official=True)
            if item:
                items.append(item)
        items.sort(key=lambda r: r["observed_at"], reverse=True)
        return items[:3], "OK" if items else "NO_RECENT_ATTACHMENT"

    def _earnings(self, ticker, now):
        if ticker.endswith(".BO"):
            return [], "UNAVAILABLE_BSE_ONLY"
        symbol = ticker[:-3]
        fetch = self.earnings_factory()
        found = []
        errors = 0
        for kind in ("integrated", "quarterly", "annual"):
            try:
                rows = fetch.index(symbol, kind)
                for basis in ("consolidated", "standalone"):
                    found += earnings.filings(rows, symbol, basis, kind, now)
            except (earnings.EarningsError, OSError, ValueError, TypeError):
                errors += 1
        found = [r for r in found if _at(r["filed_at"], now)]
        found.sort(key=lambda r: r["filed_at"], reverse=True)
        for filing in found[:3]:
            try:
                facts = earnings.parse_xbrl(fetch.xbrl(filing["xbrl"]), filing)
                report = earnings.analyse(symbol, facts, quarters=2, as_of=now)
                latest = report["rows"][0]
                if latest["filed_at"] != filing["filed_at"]:
                    continue
                values = [f'{name} {latest[key]:,.2f} INR' if latest.get(key) is not None
                          else f'{name} not filed' for name, key in
                          (("revenue", "revenue_inr"), ("net income", "net_income_inr"),
                           ("diluted EPS", "eps_diluted_inr"))]
                summary = (f'NSE filed {latest["basis"]} {latest["end"]} results: ' +
                           "; ".join(values) + ". Figures are filed facts, not a forecast.")
                item = _item(ticker, "EARNINGS", filing["filed_at"], filing["xbrl"],
                             summary, "NSE_XBRL_FACTS_VALIDATED", now, official=True)
                if item:
                    return [item], "OK" if errors == 0 else "PARTIAL"
            except (earnings.EarningsError, OSError, ValueError, TypeError, IndexError):
                errors += 1
        return [], "PARTIAL" if errors else "NO_RECENT_FILING"

    def _insiders(self, ticker, now):
        fetch = self.insider_factory()
        try:
            rows = [insiders._current(row) for row in fetch.index(False, ticker[:-3])]
        except (insiders.InsiderError, OSError, ValueError, TypeError):
            return [], "UNAVAILABLE"
        rows = [r for r in rows if r and r["symbol"] == ticker[:-3] and _at(r["filed_at"], now)]
        rows.sort(key=lambda r: r["filed_at"], reverse=True)
        result = []
        errors = 0
        for filing in rows[:2]:
            try:
                transactions = insiders.parse_xml(fetch.xml(filing["xbrl_url"]), filing)
                for trade in transactions[:3]:
                    summary = (f'Public insider disclosure: {trade["person"]} '
                               f'({trade.get("category") or "category unspecified"}) '
                               f'{trade.get("transaction_type") or "reported a transaction"}; '
                               f'{trade.get("quantity") or "quantity unavailable"} '
                               f'{trade.get("instrument") or "securities"}. '
                               f'Trade date {trade.get("trade_to") or "unavailable"}; '
                               'filing may lag the trade. No price direction is inferred.')
                    item = _item(ticker, "ANNOUNCEMENT", filing["filed_at"],
                                 filing["xbrl_url"], summary,
                                 "NSE_INSIDER_XBRL_VALIDATED", now, official=True)
                    if item:
                        result.append(item)
            except (insiders.InsiderError, OSError, ValueError, TypeError):
                errors += 1
        return result, "PARTIAL" if errors else "OK" if result else "NO_RECENT_FILING"

    @staticmethod
    def _index_row(row, now):
        if not isinstance(row, dict):
            return None
        name = str(row.get("index") or row.get("indexName") or "").upper()
        raw_time = row.get("lastUpdateTime") or row.get("timeStamp") or row.get("timestamp")
        stamp = None
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
            try:
                stamp = datetime.strptime(str(raw_time), fmt).replace(tzinfo=IST)
                break
            except ValueError:
                pass
        if not stamp or not _at(stamp, now, timedelta(minutes=15)):
            return None
        try:
            change = float(row.get("percentChange", row.get("percChange")))
        except (TypeError, ValueError):
            return None
        return (name, stamp, change) if math.isfinite(change) and abs(change) <= 30 else None

    def _indices(self, tickers, now):
        try:
            rows = self.index_reader.indices()
        except (ContextError, OSError, ValueError, TypeError):
            return [], {"indices": "UNAVAILABLE", **{"sector:" + t: "UNAVAILABLE"
                                                   for t in tickers}}
        values = [self._index_row(row, now) for row in rows]
        by_name = {value[0]: value for value in values if value}
        market = by_name.get("NIFTY 50")
        result = []
        statuses = {"indices": "OK" if market else "STALE_OR_UNAVAILABLE"}
        for ticker in tickers:
            if market:
                item = _item(ticker, "MARKET", market[1], INDEX_PAGE,
                             f'NIFTY 50 change {market[2]:+.2f}% at {market[1].strftime("%H:%M IST")}. '
                             'Public index display, not an entry quote.',
                             "NSE_INDEX_SNAPSHOT", now, official=True)
                if item:
                    result.append(item)
            try:
                memberships = self.index_reader.memberships(ticker[:-3])
            except (ContextError, OSError, ValueError, TypeError):
                memberships = []
                statuses["sector:" + ticker] = "UNAVAILABLE"
            if getattr(self.index_reader, "membership_status", None) == "PARTIAL":
                statuses["sector_constituents"] = "PARTIAL"
            sector = next((by_name[name] for name in memberships
                           if name in SECTOR_INDICES and name in by_name), None)
            if sector:
                statuses["sector:" + ticker] = "OK"
                item = _item(ticker, "SECTOR", sector[1], INDEX_PAGE,
                             f'{sector[0]} constituent benchmark change {sector[2]:+.2f}% '
                             f'at {sector[1].strftime("%H:%M IST")}. '
                             f'Membership came from {getattr(self.index_reader, "membership_source", None) or "NSE company metadata"}.',
                             "NSE_INDEX_AND_MEMBERSHIP", now, official=True)
                if item:
                    result.append(item)
            elif "sector:" + ticker not in statuses:
                statuses["sector:" + ticker] = "NO_CURRENT_BENCHMARK"
        return result, statuses

    def _company(self, ticker, now):
        items = []
        sources = {}
        for name, operation in (("earnings", self._earnings),
                                ("announcements", self._announcements),
                                ("insider", self._insiders)):
            found, status = operation(ticker, now)
            items.extend(found)
            sources[name + ":" + ticker] = status
        return items, sources

    def collect(self, tickers, now):
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ContextError("context needs an offset-aware clock")
        now = now.astimezone(IST)
        tickers = sorted(set(tickers))
        if not tickers or len(tickers) > 5 or any(not re.fullmatch(r"[A-Z0-9&.-]{1,30}\.(NS|BO)", t)
                                                for t in tickers):
            raise ContextError("context needs 1-5 NSE/BSE equity tickers")
        cached = self._cache(tickers, now)
        if cached:
            return cached
        nse_tickers = [ticker for ticker in tickers if ticker.endswith(".NS")]
        # Corporate-news context must not consult the retired broad NSE EQ file.
        from .nifty500_universe import (
            current_nifty500_master, nifty500_company_names)
        try:
            approved = current_nifty500_master(self.root, now=now) if nse_tickers else {}
        except (DataError, OSError, ValueError, TypeError):
            # Company context is advisory only; missing index proof must not
            # invent a verified company name or block independent exit checks.
            approved = {}
        labels = nifty500_company_names(self.root, now=now) if approved else {}
        names = {ticker: labels.get(ticker, ticker.removesuffix(".NS"))
                 for ticker in nse_tickers if ticker in approved}
        watch = {ticker: names.get(ticker) for ticker in nse_tickers}
        items, sources = [], {f"earnings:{ticker}": "UNAVAILABLE_BSE_ONLY"
                              for ticker in tickers if ticker.endswith(".BO")}
        for ticker in tickers:
            if ticker.endswith(".BO"):
                sources[f"insider:{ticker}"] = "UNAVAILABLE_BSE_ONLY"
                sources[f"sector:{ticker}"] = "UNAVAILABLE_BSE_ONLY"
        with ThreadPoolExecutor(max_workers=min(5, len(nse_tickers) + 2)) as executor:
            jobs = ({executor.submit(self._news, watch, now): "news",
                     executor.submit(self._indices, nse_tickers, now): "indices"}
                    if nse_tickers else {})
            jobs.update({executor.submit(self._company, ticker, now): ticker
                         for ticker in nse_tickers})
            for future in as_completed(jobs):
                key = jobs[future]
                try:
                    found, detail = future.result()
                    items.extend(found)
                    sources.update(detail)
                except (ContextError, OSError, ValueError, TypeError, KeyError):
                    sources[key] = "UNAVAILABLE"
        # Verified filings precede syndicated headlines. Keep per-symbol coverage.
        priority = {"NSE_XBRL_FACTS_VALIDATED": 0, "NSE_INSIDER_XBRL_VALIDATED": 1,
                    "NSE_ATTACHMENT_INDEX_MATCHED": 2, "NSE_RSS_NOTICE": 3,
                    "NSE_INDEX_AND_MEMBERSHIP": 4, "NSE_INDEX_SNAPSHOT": 5,
                    "SYNDICATED_HEADLINE_UNVERIFIED": 6}
        unique = {row["evidence_id"]: row for row in items}
        per_symbol = {ticker: 0 for ticker in tickers}
        chosen = []
        ordered = sorted(unique.values(), key=lambda r: (priority.get(r["verification"], 9),
                                                         -datetime.fromisoformat(r["observed_at"]).timestamp()))
        covered = set()
        for row in ordered:
            key = (row["ticker"], row["kind"])
            if key not in covered and per_symbol[row["ticker"]] < 7 and len(chosen) < MAX_ITEMS:
                chosen.append(row)
                per_symbol[row["ticker"]] += 1
                covered.add(key)
        for row in ordered:
            if row not in chosen and per_symbol[row["ticker"]] < 7 and len(chosen) < MAX_ITEMS:
                chosen.append(row)
                per_symbol[row["ticker"]] += 1
        self._save(tickers, now, chosen, sources)
        return {"items": chosen, "sources": sources, "cached": False}
