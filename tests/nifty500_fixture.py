"""Explicit synthetic NIFTY 500 membership for legacy paper replay tests.

Use only in tests that exercise unrelated market, risk, P&L and settlement
invariants. Real production entry gates always read a verified current index
cache. Dedicated membership regression tests do not install this fixture.
"""
from pathlib import Path
from unittest.mock import patch

from india_trader.core import DataError
from india_trader.market_scanner import symbols_from_file


class SyntheticApproval:
    """A deliberately broad test stub, never an official constituent source."""
    def __contains__(self, ticker):
        return isinstance(ticker, str) and ticker.endswith(".NS") and len(ticker) > 3


def allow_synthetic_nifty500(case, *, overnight_members=False):
    approval = SyntheticApproval()
    for target in (
        "india_trader.nifty500_universe.current_nifty500_master",
        "india_trader.paper_lifecycle.current_nifty500_master",
    ):
        handle = patch(target, return_value=approval)
        handle.start()
        case.addCleanup(handle.stop)
    if overnight_members:
        def members(root, *, now=None):
            path = Path(root) / "trader/universe.txt"
            if not path.is_file():
                raise DataError("SYNTHETIC_INDEX_FIXTURE_MISSING")
            names = symbols_from_file(path)
            return {name: "IN" + str(index).zfill(10)
                    for index, name in enumerate(names)}
        handle = patch("india_trader.overnight_universe.load_nifty500_master",
                       side_effect=members)
        handle.start()
        case.addCleanup(handle.stop)
