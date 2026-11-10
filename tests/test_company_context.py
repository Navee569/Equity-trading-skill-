"""Offline automatic context checks; all network readers are replaced by fixtures."""
from tests.nifty500_fixture import allow_synthetic_nifty500
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit

from india_trader.company_context import (ContextCollector, ContextError,
                                          NseIndexReader, _item, _safe_url)
from india_trader.news_monitor import NewsError
from india_trader.earnings_analyst import EarningsError
from india_trader.insider_tracker import InsiderError
from india_trader.core import IST


NOW = datetime(2026, 10, 28, 9, 41, tzinfo=IST)
XBRL_URL = "https://nsearchives.nseindia.com/corporate/xbrl/RESULT.xml"
PIT_URL = "https://nsearchives.nseindia.com/corporate/xbrl/PIT.xml"


def rss(title="", date="Wed, 28 Oct 2026 09:40:00 +0530", link=""):
    item = (f"<item><title>{title}</title><pubDate>{date}</pubDate>"
            f"<link>{link}</link><description>Public update</description></item>") if title else ""
    return ("<rss><channel>" + item + "</channel></rss>").encode()


def result_xml(symbol="RELIANCE"):
    return (f'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:f="urn:fixture">'
            f'<xbrli:context id="OneD"><xbrli:entity/><xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate>'
            f'<xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>'
            f'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
            f'<xbrli:unit id="INRPerShare"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure>'
            f'</xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure>'
            f'</xbrli:unitDenominator></xbrli:divide></xbrli:unit>'
            f'<f:Symbol contextRef="OneD">{symbol}</f:Symbol>'
            f'<f:DescriptionOfPresentationCurrency contextRef="OneD">INR</f:DescriptionOfPresentationCurrency>'
            f'<f:NatureOfReportStandaloneConsolidated contextRef="OneD">Consolidated</f:NatureOfReportStandaloneConsolidated>'
            f'<f:RevenueFromOperations contextRef="OneD" unitRef="INR">120</f:RevenueFromOperations>'
            f'<f:ProfitLossForPeriod contextRef="OneD" unitRef="INR">20</f:ProfitLossForPeriod>'
            f'<f:DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations '
            f'contextRef="OneD" unitRef="INRPerShare">2</f:DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations>'
            f'</xbrli:xbrl>').encode()


def pit_xml(symbol="RELIANCE"):
    return (f'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:i="urn:fixture">'
            f'<i:Symbol contextRef="MainI">{symbol}</i:Symbol>'
            f'<i:DisclosureUnderRegulation contextRef="MainI">Regulation 7 (2)</i:DisclosureUnderRegulation>'
            f'<i:DateOfFiling contextRef="MainI">2026-10-28</i:DateOfFiling>'
            f'<i:NameOfThePerson contextRef="Disclosure1">A. Director</i:NameOfThePerson>'
            f'<i:CategoryOfPerson contextRef="Disclosure1">Director</i:CategoryOfPerson>'
            f'<i:TypeOfInstrument contextRef="Disclosure1">Equity</i:TypeOfInstrument>'
            f'<i:SecuritiesAcquiredOrDisposedTransactionType contextRef="Disclosure1">Buy</i:SecuritiesAcquiredOrDisposedTransactionType>'
            f'<i:SecuritiesAcquiredOrDisposedNumberOfSecurity contextRef="Disclosure1">100</i:SecuritiesAcquiredOrDisposedNumberOfSecurity>'
            f'<i:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate contextRef="Disclosure1">2026-10-27</i:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate>'
            f'<i:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate contextRef="Disclosure1">2026-10-27</i:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate>'
            f'</xbrli:xbrl>').encode()


class NewsFixture:
    def get(self, url, name):
        if name == "nse-announcements.xml":
            return rss("Reliance Industries Limited board update", "28-Oct-2026 09:40:00",
                       "https://nsearchives.nseindia.com/corporate/board.pdf")
        if name == "google-india-market.xml":
            return rss("Indian market advances", link="https://news.google.com/articles/example")
        if name == "yahoo-RELIANCE.NS.xml":
            return rss("Reliance Industries Limited gains", link="https://finance.yahoo.com/news/example")
        return rss()


class EarningsFixture:
    def index(self, symbol, kind):
        return [{"symbol": symbol, "type": "Integrated Filing- Financials",
                 "consolidated": "Consolidated", "qe_Date": "30-Sep-2026",
                 "broadcast_Date": "28-Oct-2026 09:39:00", "xbrl": XBRL_URL,
                 "cmName": "Reliance Industries Limited"}] if kind == "integrated" else []

    def xbrl(self, url):
        return result_xml()

    def announcements(self, symbol):
        return [{"symbol": symbol, "an_dt": "28-Oct-2026 09:38:00",
                 "desc": "Board Meeting", "attchmntText": "Directors approved a report",
                 "attchmntFile": "https://nsearchives.nseindia.com/corporate/board.pdf"}]


class InsiderFixture:
    def index(self, archive, symbol):
        return [{"appId": "100", "broadcastDateTime": "28-Oct-2026 09:37:00",
                 "symbol": symbol, "companyName": "Reliance Industries Limited",
                 "regulation": "Regulation 7 (2)", "typeOfSubmission": "Original",
                 "xmlFileName": PIT_URL}]

    def xml(self, url):
        return pit_xml()


class IndexFixture:
    def indices(self):
        return [{"index": "NIFTY 50", "timeStamp": "28-Oct-2026 09:40:00",
                 "percentChange": 0.7},
                {"index": "NIFTY ENERGY", "timeStamp": "28-Oct-2026 09:40:00",
                 "percentChange": 1.2}]

    def memberships(self, symbol):
        return ["NIFTY ENERGY"]


class ContextTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        from unittest.mock import patch as _patch
        handle = _patch("india_trader.nifty500_universe.load_nifty500_master",
                        return_value={"RELIANCE.NS": "INE002A01018", "TCS.NS": "INE467B01029"})
        handle.start()
        self.addCleanup(handle.stop)

        local_temp = Path.cwd() / "trader"
        local_temp.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="context-test-", dir=local_temp)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "trader").mkdir()
        (self.root / "trader/universe.txt").write_text(
            "RELIANCE.NS|Reliance Industries Limited|INE002A01018\n", encoding="utf-8")

    def collector(self):
        return ContextCollector(self.root, NewsFixture(), EarningsFixture,
                                InsiderFixture, IndexFixture())

    def test_verified_facts_and_source_labeled_market_context(self):
        result = self.collector().collect(["RELIANCE.NS"], NOW)
        by_kind = {kind: [x for x in result["items"] if x["kind"] == kind]
                   for kind in ("NEWS", "EARNINGS", "ANNOUNCEMENT", "SECTOR", "MARKET")}
        self.assertTrue(all(by_kind.values()))
        self.assertIn("NSE_XBRL_FACTS_VALIDATED",
                      {x["verification"] for x in by_kind["EARNINGS"]})
        self.assertIn("NSE_INSIDER_XBRL_VALIDATED",
                      {x["verification"] for x in by_kind["ANNOUNCEMENT"]})
        self.assertIn("NSE_ATTACHMENT_INDEX_MATCHED",
                      {x["verification"] for x in by_kind["ANNOUNCEMENT"]})
        self.assertEqual(result["sources"]["indices"], "OK")
        self.assertEqual(result["sources"]["sector:RELIANCE.NS"], "OK")
        self.assertFalse(result["cached"])
        self.assertTrue(all(x["ticker"] == "RELIANCE.NS" for x in result["items"]))
        self.assertTrue(all(len(x["summary"]) <= 300 for x in result["items"]))
        for item in result["items"]:
            self.assertIsNotNone(datetime.fromisoformat(item["observed_at"]).tzinfo)
            self.assertEqual(urlsplit(item["source_url"]).scheme, "https")
            self.assertTrue(urlsplit(item["source_url"]).hostname)

    def test_bse_only_earnings_are_explicitly_unavailable(self):
        result = self.collector().collect(["500325.BO"], NOW)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["sources"]["earnings:500325.BO"],
                         "UNAVAILABLE_BSE_ONLY")

    def test_no_recent_insider_filing_is_missing_evidence_not_negative_signal(self):
        class EmptyInsiders:
            def index(self, archive, symbol):
                return []
        collector = ContextCollector(self.root, NewsFixture(), EarningsFixture,
                                     EmptyInsiders, IndexFixture())
        result = collector.collect(["RELIANCE.NS"], NOW)
        self.assertEqual(result["sources"]["insider:RELIANCE.NS"], "NO_RECENT_FILING")
        self.assertFalse(any("insider" in item["summary"].lower()
                             for item in result["items"]))

    def test_cache_and_tamper_detection(self):
        collector = self.collector()
        first = collector.collect(["RELIANCE.NS"], NOW)
        self.assertEqual(first["items"], collector.collect(["RELIANCE.NS"], NOW + timedelta(minutes=1))["items"])
        path = self.root / "trader/state/ai-context-cache.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["items"][0]["source_url"] = "https://127.0.0.1/private"
        path.write_text(json.dumps(doc), encoding="utf-8")
        second = collector.collect(["RELIANCE.NS"], NOW + timedelta(minutes=1))
        self.assertFalse(second["cached"])
        self.assertTrue(second["items"])

    def test_rejects_wrong_identity_stale_and_unsafe_links(self):
        class WrongEarnings(EarningsFixture):
            def xbrl(self, url):
                return result_xml("TCS")
        collector = ContextCollector(self.root, NewsFixture(), WrongEarnings,
                                     InsiderFixture, IndexFixture())
        self.assertEqual(collector._earnings("RELIANCE.NS", NOW)[0], [])
        self.assertIsNone(_safe_url("https://localhost/private"))
        self.assertIsNone(_item("RELIANCE.NS", "NEWS", NOW - timedelta(days=2),
                                "https://news.google.com/a", "stale", "UNVERIFIED", NOW))
        self.assertIsNone(_item("RELIANCE.NS", "EARNINGS", NOW,
                                "https://nseindia.com.evil.test/file", "fake",
                                "NSE_XBRL_FACTS_VALIDATED", NOW, official=True))

    def test_all_source_failures_yield_explicit_missing_context(self):
        class NoNews:
            def get(self, url, name):
                raise NewsError("feed unavailable")
        class NoEarnings:
            def index(self, symbol, kind):
                raise EarningsError("filings unavailable")
            def announcements(self, symbol):
                raise EarningsError("announcements unavailable")
        class NoInsiders:
            def index(self, archive, symbol):
                raise InsiderError("PIT unavailable")
        class NoIndices:
            def indices(self):
                raise ContextError("indices unavailable")
        result = ContextCollector(self.root, NoNews(), NoEarnings,
                                  NoInsiders, NoIndices()).collect(["RELIANCE.NS"], NOW)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["sources"]["market_news"], "UNAVAILABLE")
        self.assertEqual(result["sources"]["insider:RELIANCE.NS"], "UNAVAILABLE")
        self.assertEqual(result["sources"]["sector:RELIANCE.NS"], "UNAVAILABLE")

    def test_official_constituent_csv_fallback_and_daily_cache(self):
        content = (b"Company Name,Industry,Symbol,Series,ISIN Code\n"
                   b"Reliance Industries,Energy,RELIANCE,EQ,INE002A01018\n")
        reader = NseIndexReader(root=self.root)
        def no_quote(url):
            raise ContextError("old company endpoint denied")
        def constituent(name):
            if name == "ind_niftyenergylist.csv":
                return content
            raise ContextError("list unavailable")
        reader._json = no_quote
        reader._constituent_file = constituent
        self.assertEqual(reader.memberships("RELIANCE"), ["NIFTY ENERGY"])
        self.assertEqual(reader.membership_status, "PARTIAL")
        self.assertEqual(reader.membership_source, "NSE Indices public constituent CSV")
        later = NseIndexReader(root=self.root)
        later._json = no_quote
        later._constituent_file = lambda name: (_ for _ in ()).throw(
            AssertionError("daily membership cache was not used"))
        self.assertEqual(later.memberships("RELIANCE"), ["NIFTY ENERGY"])
        with self.assertRaises(ContextError):
            NseIndexReader._parse_constituents(b"<html>not a CSV</html>")

    def test_index_response_uses_exchange_level_timestamp(self):
        reader = NseIndexReader(root=self.root)
        reader._json = lambda url: {"timestamp": "28-Oct-2026 09:40",
                                    "data": [{"index": "NIFTY 50", "percentChange": 1.2}]}
        row = reader.indices()[0]
        self.assertEqual(row["timeStamp"], "28-Oct-2026 09:40")
        self.assertEqual(ContextCollector._index_row(row, NOW),
                         ("NIFTY 50", NOW.replace(minute=40), 1.2))


if __name__ == "__main__":
    unittest.main()
