"""Official NSE Indices industry classifications for paper exposure limits."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

from .core import IST


SOURCE = "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv"
SYMBOL = re.compile(r"[A-Z0-9&.-]{1,30}\Z")
ISIN = re.compile(r"IN[A-Z0-9]{10}\Z")
SECTOR = re.compile(r"[A-Za-z0-9 &(),./-]{2,100}\Z")


class SectorError(ValueError):
    pass


def parse_classifications(raw):
    if len(raw) > 2_000_000 or b"\x00" in raw:
        raise SectorError("sector source oversized or invalid")
    try:
        table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not table.fieldnames or not {"Industry", "Symbol", "Series", "ISIN Code"} <= set(table.fieldnames):
            raise SectorError("sector source header changed")
        mapping = {}
        for row in table:
            symbol = str(row.get("Symbol") or "").strip().upper()
            industry = str(row.get("Industry") or "").strip()
            isin = str(row.get("ISIN Code") or "").strip().upper()
            if row.get("Series") != "EQ":
                continue
            # The official constituent CSV includes DUMMY placeholders with
            # no valid ISIN. They are not tradable equities or sector members.
            if symbol.startswith("DUMMY") and not ISIN.fullmatch(isin):
                continue
            if not SYMBOL.fullmatch(symbol) or not ISIN.fullmatch(isin) or not SECTOR.fullmatch(industry):
                raise SectorError("invalid equity classification")
            if symbol in mapping and mapping[symbol] != industry:
                raise SectorError("conflicting equity classification")
            mapping[symbol] = industry
        if not 100 <= len(mapping) <= 1000:
            raise SectorError("sector source coverage unexpectedly small")
        return mapping
    except (UnicodeError, csv.Error) as exc:
        raise SectorError("sector source CSV invalid") from exc


class SectorResolver:
    def __init__(self, cache_path, fetch=None):
        self.cache_path = Path(cache_path)
        self.fetch = fetch or self._fetch
        self.mapping = None
        self.checked_at = None

    @staticmethod
    def _fetch():
        request = urllib.request.Request(SOURCE, headers={"User-Agent": "Mozilla/5.0",
                                                              "Accept": "text/csv, */*"})
        with urllib.request.urlopen(request, timeout=5) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if (final.scheme != "https" or final.hostname not in (
                    "www.niftyindices.com", "niftyindices.com") or
                    final.path != "/IndexConstituent/ind_niftytotalmarket_list.csv"):
                raise SectorError("sector source redirected unexpectedly")
            return response.read(2_000_001)

    def _cached(self, now):
        path = self.cache_path
        if not path.is_file() or path.stat().st_size > 100_000:
            return None
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            checked = datetime.fromisoformat(doc["checked_at"])
            if checked.tzinfo is None:
                return None
            checked = checked.astimezone(IST)
            mapping = doc["industries"]
            if (doc.get("version") != 1 or doc.get("source") != SOURCE or
                    not now - timedelta(days=7) <= checked <= now or
                    not isinstance(mapping, dict) or not 100 <= len(mapping) <= 1000 or
                    any(not SYMBOL.fullmatch(k) or not isinstance(v, str) or
                        not SECTOR.fullmatch(v) for k, v in mapping.items())):
                return None
            return mapping, checked
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None

    def resolve(self, ticker, now):
        if (not isinstance(ticker, str) or not ticker.endswith(".NS") or
                not SYMBOL.fullmatch(ticker[:-3])):
            raise SectorError("unsupported sector symbol")
        if self.checked_at is not None and not self.checked_at <= now <= self.checked_at + timedelta(days=7):
            self.mapping = None
        if self.mapping is None:
            cached = self._cached(now)
            if cached is not None:
                self.mapping, self.checked_at = cached
            else:
                try:
                    mapping = parse_classifications(self.fetch())
                except (OSError, TimeoutError, SectorError) as exc:
                    raise SectorError("NSE sector classification unavailable") from exc
                self.mapping, self.checked_at = mapping, now
                try:
                    self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = self.cache_path.with_name(self.cache_path.name + ".tmp")
                    temporary.write_text(json.dumps({"version": 1, "source": SOURCE,
                        "checked_at": now.isoformat(), "industries": self.mapping,
                        "orders_possible": False}, sort_keys=True) + "\n", encoding="utf-8")
                    temporary.replace(self.cache_path)
                except OSError:
                    # A current verified response can still be used this cycle.
                    pass
        sector = self.mapping.get(ticker[:-3])
        if not sector:
            raise SectorError("symbol outside NSE classified universe")
        return sector
