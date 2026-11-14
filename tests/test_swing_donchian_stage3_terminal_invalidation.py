"""Stage 3 terminal SELL integration: no EOD or catastrophe bypasses tombstones."""
from datetime import datetime
from unittest import TestCase

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.strategy_contracts import CANDIDATES, LEGACY, stamp
from india_trader.swing_donchian_eod import queue_exit


AT = datetime(2026, 11, 16, 18, 25, tzinfo=IST)


def state(*, version=CANDIDATES["swing"]):
    holding = {
        "ticker": "ABC.NS", "instrument_id": "NSE:ABC-EQ",
        "signal_id": "SWINGE|oldbatch|ABC.NS",
        "opened_at": "2026-11-13T09:21:00+05:30",
        "quantity": 10, "sector": "FINANCIALS",
        "strategy_version": version,
    }
    stamp(holding, "swing")
    return {
        "account_kind": "OVERNIGHT_PAPER",
        "overnight_strategy": "swing",
        "portfolio_id": "overnight-swing",
        "mode": "PAPER_ONLY",
        "orders_possible": False,
        "active_strategy_version": CANDIDATES["swing"],
        "positions": [holding],
        "blocked_signal_ids": [],
        "orders": [],
        "events": [],
        "cash_inr": 100000.0,
        "overnight_batches": [{
            "id": "b" * 32, "status": "STAGED",
            "execution_model": "NEXT_SESSION_INTRADAY_PAPER",
            "actions": [{"ticker": "ABC.NS", "side": "BUY"}],
        }],
    }


class VersionScopedExitTombstones(TestCase):
    def test_donchian_eod_exit_is_durably_accepted(self):
        doc = state()
        broker = LocalPaperBroker(doc, {"intraday_book_required": True})
        p = doc["positions"][0]
        verdict = {
            "ticker": "ABC.NS", "as_of": "2026-11-16",
            "reason": "EOD_SWING_ATR_TRAIL_EXIT",
        }
        order = queue_exit(doc, broker, p, verdict, AT)
        self.assertEqual(order["strategy_version"], CANDIDATES["swing"])
        self.assertTrue(broker.entry_invalidated(p["signal_id"]))
        self.assertIn(p["signal_id"], doc["blocked_signal_ids"])
        self.assertTrue(any(
            row["kind"] == "ENTRY_INVALIDATED"
            for row in doc["events"]))
        self.assertEqual(broker.pending("ABC.NS", "SELL")[0]["id"],
                         order["id"])
        replay = queue_exit(doc, broker, p, verdict, AT)
        self.assertEqual(replay["id"], order["id"])

    def test_catastrophe_exit_is_terminal_only_for_donchian_version(self):
        doc = state()
        broker = LocalPaperBroker(doc, {})
        p = doc["positions"][0]
        order = broker.submit({
            "id": "SWINGM|ABC|SWING_CATASTROPHE",
            "ticker": p["ticker"], "instrument_id": p["instrument_id"],
            "signal_id": p["signal_id"], "side": "SELL",
            "quantity": p["quantity"], "source_strategy": "swing",
            "reserved_inr": 0, "reason": "SWING_CATASTROPHE",
        }, AT)
        broker.invalidate_overnight_entry(
            p["ticker"], p["signal_id"], AT, order)
        self.assertTrue(broker.entry_invalidated(p["signal_id"]))

    def test_old_swing_position_cannot_invalidate_using_new_reason(self):
        doc = state(version=LEGACY["swing"])
        broker = LocalPaperBroker(doc, {})
        p = doc["positions"][0]
        order = broker.submit({
            "id": "SWINGM|legacy|SWING_CATASTROPHE",
            "ticker": p["ticker"], "instrument_id": p["instrument_id"],
            "signal_id": p["signal_id"], "side": "SELL",
            "quantity": p["quantity"], "source_strategy": "swing",
            "reserved_inr": 0, "reason": "SWING_CATASTROPHE",
        }, AT)
        with self.assertRaisesRegex(
                ValueError, "invalid terminal paper exit invalidation"):
            broker.invalidate_overnight_entry(
                p["ticker"], p["signal_id"], AT, order)

    def test_legacy_stop_reason_retains_original_terminal_semantics(self):
        doc = state(version=LEGACY["swing"])
        broker = LocalPaperBroker(doc, {})
        p = doc["positions"][0]
        order = broker.submit({
            "id": "SWINGM|legacy|STOP_OR_TRAIL",
            "ticker": p["ticker"], "instrument_id": p["instrument_id"],
            "signal_id": p["signal_id"], "side": "SELL",
            "quantity": p["quantity"], "source_strategy": "swing",
            "reserved_inr": 0, "reason": "STOP_OR_TRAIL",
        }, AT)
        broker.invalidate_overnight_entry(
            p["ticker"], p["signal_id"], AT, order)
        self.assertTrue(broker.entry_invalidated(p["signal_id"]))
