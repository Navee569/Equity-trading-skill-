"""Stage 1 contract regression fixtures for subsequent independent Codex QA.

These tests are intentionally committed without claiming they were run here.
"""
import copy
import unittest

from india_trader.strategy_contracts import (
    CANDIDATES, ContractError, LEGACY, contract, migrate_ledger, stamp, summary,
)


def ledger(horizon="swing"):
    result = {
        "mode": "PAPER_ONLY", "orders_possible": False,
        "initial_capital_inr": 100000.0, "cash_inr": 80000.0,
        "realized_pnl_inr": 0.0,
        "positions": [{"ticker": "TEST.NS", "signal_id": "old-buy",
                       "quantity": 10, "stop_inr": 900.0,
                       "target_inr": 1250.0, "high_water_inr": 1050.0}],
        "orders": [{"id": "old-buy", "ticker": "TEST.NS", "side": "BUY",
                    "quantity": 10, "filled_quantity": 10},
                   {"id": "old-sell", "ticker": "TEST.NS", "side": "SELL",
                    "quantity": 2, "filled_quantity": 2}],
        "events": [{"kind": "SIMULATED_FILL", "order_id": "old-buy",
                    "ticker": "TEST.NS", "quantity": 10},
                   {"kind": "SIMULATED_FILL", "order_id": "old-sell",
                    "ticker": "TEST.NS", "quantity": 2}],
        "trades": [{"ticker": "TEST.NS", "signal_id": "old-buy",
                    "quantity": 2, "net_pnl_inr": 100.0}],
    }
    if horizon in ("swing", "positional"):
        result.update({"account_kind": "OVERNIGHT_PAPER",
                       "overnight_strategy": horizon,
                       "overnight_cost_schedule": {"market": "LEGACY"},
                       "overnight_risk_policy": {"max_positions": 10},
                       "overnight_batches": [
                           {"id": "old-batch", "actions": [
                               {"ticker": "TEST.NS", "side": "BUY"}]}]})
    return result


class StrategyContractsTest(unittest.TestCase):
    def test_preserves_open_position_exit_and_capital(self):
        state = ledger()
        old = copy.deepcopy(state)
        migrate_ledger(state)
        self.assertEqual(state["cash_inr"], old["cash_inr"])
        self.assertEqual(state["initial_capital_inr"], old["initial_capital_inr"])
        self.assertEqual(state["realized_pnl_inr"], old["realized_pnl_inr"])
        for field in ("stop_inr", "target_inr", "high_water_inr", "quantity"):
            self.assertEqual(state["positions"][0][field],
                             old["positions"][0][field])
        self.assertEqual(state["positions"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["orders"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["events"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["trades"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["overnight_batches"][0]["actions"][0]
                         ["strategy_version"], LEGACY["swing"])

    def test_idempotent_legacy_upgrade(self):
        state = ledger()
        migrate_ledger(state)
        snapshot = copy.deepcopy(state)
        migrate_ledger(state)
        self.assertEqual(state, snapshot)

    def test_cannot_silently_activate_gemini_profile(self):
        state = ledger()
        migrate_ledger(state)
        state["active_strategy_version"] = CANDIDATES["swing"]
        state["active_policy_versions"] = contract("swing", CANDIDATES["swing"])
        with self.assertRaisesRegex(ContractError,
                                    "CANDIDATE_STRATEGY_NOT_YET_ACTIVATED"):
            migrate_ledger(state)
        self.assertEqual(state["trades"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["positions"][0]["exit_policy_version"],
                         contract("swing")["exit_policy_version"])

    def test_exit_order_carries_held_position_contract(self):
        position = {}
        stamp(position, "swing")
        exit_ticket = {"side": "SELL"}
        stamp(exit_ticket, "swing", source=position)
        self.assertEqual(exit_ticket["exit_policy_version"],
                         position["exit_policy_version"])

    def test_mixed_exit_versions_fail_closed(self):
        position = {}
        stamp(position, "swing")
        exit_ticket = {"side": "SELL",
                       "strategy_version": CANDIDATES["swing"]}
        with self.assertRaises(ContractError):
            stamp(exit_ticket, "swing", source=position)

    def test_cross_horizon_and_partial_contracts_rejected(self):
        with self.assertRaises(ContractError):
            contract("positional", LEGACY["swing"])
        with self.assertRaises(ContractError):
            stamp({"strategy_id": "INTRA_ORB"}, "intraday")
        with self.assertRaises(ContractError):
            stamp({"strategy_version": "unknown"}, "intraday")

    def test_overnight_policy_tampering_rejected(self):
        state = ledger()
        migrate_ledger(state)
        state["overnight_risk_policy"]["max_positions"] = 99
        with self.assertRaises(ContractError):
            migrate_ledger(state)

    def test_intraday_legacy_no_overnight_policy_needed(self):
        state = ledger("intraday")
        migrate_ledger(state)
        self.assertEqual(summary(state)["active_contract"]["strategy_id"], "INTRA_ORB")
        self.assertEqual(state["positions"][0]["strategy_version"],
                         LEGACY["intraday"])


if __name__ == "__main__":
    unittest.main()
