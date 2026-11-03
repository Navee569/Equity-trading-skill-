"""Offline official classification parsing and bounded cache checks."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from india_trader.sector_risk import SectorError, SectorResolver, parse_classifications
from tests.test_paper_lifecycle import DAY


def sample_csv():
    rows = ["Company Name,Industry,Symbol,Series,ISIN Code"]
    for number in range(100):
        rows.append(f"Company {number},Information Technology,SYM{number},EQ,IN{number:010d}")
    rows.append("Reliance,Oil Gas & Consumable Fuels,RELIANCE,EQ,IN1234567890")
    return ("\n".join(rows) + "\n").encode()


class SectorRiskTests(unittest.TestCase):
    def test_official_csv_maps_one_sector_per_symbol_and_rejects_bad_schema(self):
        mapping = parse_classifications(sample_csv())
        self.assertEqual(mapping["RELIANCE"], "Oil Gas & Consumable Fuels")
        with self.assertRaises(SectorError):
            parse_classifications(sample_csv().replace(b"Industry", b"Unknown"))

    def test_official_dummy_rows_do_not_block_real_equity_classifications(self):
        rows = sample_csv().decode().splitlines()
        rows.append("Placeholder,Capital Goods,DUMMYHEG,EQ,NOTANISIN")
        mapping = parse_classifications(("\n".join(rows) + "\n").encode())
        self.assertEqual(mapping["RELIANCE"], "Oil Gas & Consumable Fuels")
        self.assertNotIn("DUMMYHEG", mapping)
        rows.append("Real Company,Capital Goods,REAL,EQ,NOTANISIN")
        with self.assertRaises(SectorError):
            parse_classifications(("\n".join(rows) + "\n").encode())

    def test_resolver_uses_fresh_cache_and_fails_closed_for_unknown_stock(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sector.json"
            resolver = SectorResolver(path, fetch=sample_csv)
            self.assertEqual(resolver.resolve("RELIANCE.NS", DAY),
                             "Oil Gas & Consumable Fuels")
            cached = SectorResolver(path, fetch=lambda: self.fail("unexpected fetch"))
            self.assertEqual(cached.resolve("RELIANCE.NS", DAY + timedelta(days=1)),
                             "Oil Gas & Consumable Fuels")
            with self.assertRaises(SectorError):
                cached.resolve("UNKNOWN.NS", DAY + timedelta(days=1))


if __name__ == "__main__":
    unittest.main()
