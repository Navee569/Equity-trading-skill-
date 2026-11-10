"""The retired NSE EQ full-master export is replaced with NIFTY 500."""
import unittest
from india_trader.core import DataError
from india_trader.nifty500_universe import parse_constituents
from tests.test_nifty500_upstox_only import csv_rows


class Nifty500UniverseTests(unittest.TestCase):
    def test_only_official_index_symbols_and_isins(self):
        doc = parse_constituents(csv_rows())
        self.assertEqual(len(doc), 500)
        self.assertEqual(doc["STK0000.NS"], "IN0000000000")

    def test_duplicate_symbol_rejected(self):
        with self.assertRaises(DataError):
            parse_constituents(csv_rows().replace(b"STK0001", b"STK0000"))

    def test_unexpected_old_nse_eq_schema_rejected(self):
        with self.assertRaises(DataError):
            parse_constituents(
                b"SYMBOL,NAME OF COMPANY,SERIES,ISIN NUMBER\n"
                b"RELIANCE,Reliance Industries,EQ,INE002A01018\n")
