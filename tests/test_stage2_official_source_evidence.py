"""Stage 2 deterministic NSE/Upstox evidence test fixtures for Codex."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.positional_nse_surveillance import (
    parse as parse_reg1, SurveillanceUnavailable)
from india_trader.positional_nse_circuits import (
    daily as detect_circuit, rolling, CircuitUnavailable)
from india_trader.positional_upstox_actions import (
    classify as classify_actions, ActionUnavailable)
from india_trader.positional_nse_actions import (
    parse as parse_nse_actions, reconcile as reconcile_nse_actions,
    NSEActionError)
from india_trader.positional_eligibility_auto import build
from india_trader.positional_eligibility import load as load_eligibility


DAY = date(2026, 11, 13)
NOW = datetime(2026, 11, 14, 18, 30, tzinfo=IST)
NAMES = {f"S{n:04}.NS": f"INE{n:09}" for n in range(500)}


def reg1_raw(member_codes=None):
    flags = member_codes or {}
    rows = []
    for ticker in NAMES:
        fields = [""] * 60
        fields[0] = "1"
        fields[1] = ticker[:-3]
        fields[2] = "N"
        fields[3] = "A"
        fields[4] = "EQ"
        fields[5] = str(flags.get(ticker, 100))
        fields[6] = "100"
        fields[9] = "100"
        rows.append(",".join(fields))
    return ("\n".join(rows) + "\n").encode()


class OfficialSurveillanceTests(TestCase):
    def test_reg1_100_is_clean_but_nse_code_zero_is_flagged(self):
        tagged = "S0000.NS"
        report = parse_reg1(reg1_raw({tagged: 0}), DAY, NAMES)
        self.assertEqual(report["count"], 500)
        self.assertEqual(report["stocks"]["S0001.NS"]["gsm_stage"], 0)
        self.assertGreater(report["stocks"][tagged]["gsm_stage"], 0)
        self.assertEqual(report["stocks"][tagged]["nse_gsm_code"], 0)

    def test_invalid_unknown_nse_code_fails_closed(self):
        with self.assertRaises(SurveillanceUnavailable):
            parse_reg1(reg1_raw({"S0000.NS": 99}), DAY, NAMES)

    def test_partial_surveillance_never_passes(self):
        raw = reg1_raw()
        with self.assertRaises(SurveillanceUnavailable):
            parse_reg1(raw.split(b"\n", 1)[1], DAY, NAMES)


class NSEPriceBandTests(TestCase):
    def test_exact_limit_hit_and_missing_stock_stays_unknown(self):
        band = b"Symbol,Series,Security Name,Band,Remarks\n"
        bhav = (b"SYMBOL, SERIES, PREV_CLOSE, HIGH_PRICE, LOW_PRICE, "
                b"CLOSE_PRICE, TTL_TRD_QNTY\n")
        for n in range(499):
            sym = f"S{n:04}"
            band += f"{sym},EQ,X,10%,\n".encode()
            close = "110" if n == 0 else "100"
            high = "110" if n == 0 else "105"
            bhav += (f"{sym},EQ,100,{high},95,{close},1000\n").encode()
        snapshot = detect_circuit(band, bhav, NAMES, DAY)
        self.assertEqual(snapshot["hits"]["S0000.NS"], 1)
        self.assertEqual(snapshot["hits"]["S0001.NS"], 0)
        self.assertIsNone(snapshot["hits"]["S0499.NS"])


class UpstoxActionTests(TestCase):
    def test_no_adjustment_is_identity_only(self):
        sample = {"status": "success", "data": [
            {"name": "Dividend", "expiry_date": "10 Nov 2026",
             "event_details": []}]}
        record = classify_actions(sample, "INE000000001",
                                  DAY - timedelta(days=400), DAY)
        self.assertTrue(record["adjusted_prices_verified"])

    def test_split_requires_history_rebuild_and_blocks_new_buy(self):
        sample = {"status": "success", "data": [
            {"name": "Stock Split", "expiry_date": "10 Nov 2026",
             "event_details": []}]}
        record = classify_actions(sample, "INE000000001",
                                  DAY - timedelta(days=400), DAY)
        self.assertFalse(record["adjusted_prices_verified"])

    def test_missing_provider_data_never_implies_no_events(self):
        with self.assertRaises(ActionUnavailable):
            classify_actions({"status": "error", "data": []},
                             "INE000000001", DAY - timedelta(days=400), DAY)


class FullAuditTests(TestCase):
    def test_generates_complete_audit_and_explicit_exclusions(self):
        days = [DAY - timedelta(days=259 - index) for index in range(260)]
        bars = [{"date": day.isoformat(), "open": 200, "high": 210,
                 "low": 190, "close": 200, "volume": 1}
                for day in days]
        fixed = {"provider": "UPSTOX", "bars": bars}
        reg = {"sha256": "a" * 64,
               "source_url": "https://nsearchives.nseindia.com/archives/equities/mkt/REG1_IND131126.csv",
               "stocks": {t: {"asm_stage": 0, "gsm_stage": 0, "t2t": False,
                              "nse_gsm_code": 100, "nse_long_asm_code": 100,
                              "nse_short_asm_code": 100, "nse_series": "EQ",
                              "nse_status": "A"} for t in NAMES}}
        ci = {"sha256": "b" * 64,
              "stocks": {t: {"circuit_hits_126": 0, "circuit_hits_120": 0,
                             "circuit_hits_5": 0,
                             "circuit_history_verified": True} for t in NAMES}}
        action = {"stocks": {t: {"adjusted_prices_verified": t != "S0000.NS",
                                "response_sha256": "c" * 64,
                                "future_price_actions": [],
                                "events_requiring_rebuild":
                                    [{"name": "Split"}] if t == "S0000.NS" else []}
                             for t in NAMES}, "missing": {}}
        nse = {"sha256": "d" * 64,
               "source_url": "https://www.nseindia.com/api/corporates-corporateActions?index=equities",
               "stocks": {t: [] for t in NAMES}}
        sector = {"stocks": {t: {
            "sector": "Financial Services", "response_sha256": "e" * 64}
            for t in NAMES}, "missing": {}}

        class Manager:
            def fetch_daily_history(self, symbol, day):
                self.assert_date = day
                return fixed

        with TemporaryDirectory() as root:
            with patch("india_trader.positional_eligibility_auto.current_nifty500_master",
                       return_value=NAMES), patch(
                "india_trader.positional_eligibility_auto.verified_industries",
                return_value={t: "Financial Services" for t in NAMES}), patch(
                "india_trader.positional_eligibility_auto.surveillance.collect",
                return_value=reg), patch(
                "india_trader.positional_eligibility_auto.circuits.rolling",
                return_value=ci), patch(
                "india_trader.positional_eligibility_auto.actions.all_members",
                return_value=action), patch(
                "india_trader.positional_eligibility_auto.nse_actions.collect",
                return_value=nse), patch(
                "india_trader.positional_eligibility_auto.sectors.collect",
                return_value=sector):
                result = build(root, DAY, now=NOW, manager=Manager())
            self.assertEqual(result["status"], "AUTO_AUDIT_WRITTEN")
            verified = load_eligibility(root, DAY, NAMES, now=NOW)
            self.assertEqual(len(verified), 500)
            self.assertFalse(verified["S0000.NS"]["adjusted_prices_verified"])
            self.assertTrue(verified["S0001.NS"]["adjusted_prices_verified"])
            self.assertEqual(verified["S0001.NS"]["sector"],
                             "Financial Services")
            with patch("india_trader.positional_eligibility_auto.current_nifty500_master",
                       return_value=NAMES):
                report = build(root, DAY, now=NOW, manager=Manager())
            self.assertEqual(report["status"], "ALREADY_AUDITED")


class OfficialCorporateActionTests(TestCase):
    def test_nse_split_blocks_even_when_upstox_omits_it(self):
        records = [{"symbol": "S0000", "series": "EQ",
                    "subject": "Face Value Split",
                    "exDate": "10-Nov-2026"}]
        raw = b'[{"symbol":"S0000","series":"EQ","subject":"Face Value Split","exDate":"10-Nov-2026"}]'
        nse = parse_nse_actions(raw, records,
                                date(2026, 11, 1), DAY, NAMES)
        upstream = {"stocks": {ticker: {
            "adjusted_prices_verified": True, "future_price_actions": []}
            for ticker in NAMES}}
        clean = reconcile_nse_actions(upstream, nse,
                                      first=date(2026, 11, 1), as_of=DAY)
        self.assertFalse(clean["S0000.NS"]["adjusted_prices_verified"])
        self.assertTrue(clean["S0001.NS"]["adjusted_prices_verified"])
        self.assertEqual(len(clean), 500)

    def test_unclassified_nse_event_requires_review(self):
        records = [{"symbol": "S0000", "series": "EQ",
                    "subject": "Restructuring Proposal",
                    "exDate": "10-Nov-2026"}]
        raw = b'[{"symbol":"S0000","subject":"Restructuring Proposal"}]'
        nse = parse_nse_actions(raw, records,
                                date(2026, 11, 1), DAY, NAMES)
        upstream = {"stocks": {ticker: {
            "adjusted_prices_verified": True, "future_price_actions": []}
            for ticker in NAMES}}
        result = reconcile_nse_actions(upstream, nse,
                                      first=date(2026, 11, 1), as_of=DAY)
        self.assertFalse(result["S0000.NS"]["adjusted_prices_verified"])

    def test_no_fixed_price_band_cannot_be_cleared_as_no_circuit(self):
        band = b"Symbol,Series,Security Name,Band,Remarks\nS0000,EQ,X,No Band,\n"
        bhav = (b"SYMBOL, SERIES, PREV_CLOSE, HIGH_PRICE, LOW_PRICE, "
                b"CLOSE_PRICE, TTL_TRD_QNTY\nS0000,EQ,100,104,96,100,1000\n")
        result = detect_circuit(band, bhav, NAMES, DAY)
        self.assertIsNone(result["hits"]["S0000.NS"])


class ProfileSectorTests(TestCase):
    def test_missing_upstox_profile_never_substitutes_nse_industry(self):
        from india_trader.positional_upstox_sectors import _profile, SectorUnavailable
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return None
            def read(self, *_):
                return b'{"status":"success","data":{"company_profile":"Example"}}'
            def geturl(self):
                return "https://api.upstox.com/v2/fundamentals/INE000000001/profile"
        with self.assertRaises(SectorUnavailable):
            _profile("INE000000001", "token", opener=lambda *_args, **_kw: Response())
