"""Stage 1 contract regression fixtures for subsequent independent Codex QA.

These tests are intentionally committed without claiming they were run here.
"""
import copy
import unittest

from india_trader.strategy_contracts import (
    CANDIDATES, ContractError, LEGACY, contract, horizon_for_ledger,
    migrate_ledger, stamp, summary,
)
from india_trader.policy_migration_f02 import PolicyMigrationError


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

    def test_legacy_exits_remain_readable_after_active_metadata_change(self):
        state = ledger()
        migrate_ledger(state)
        state["active_strategy_version"] = CANDIDATES["swing"]
        state["active_policy_versions"] = contract("swing", CANDIDATES["swing"])
        migrate_ledger(state)
        self.assertEqual(state["trades"][0]["strategy_version"], LEGACY["swing"])
        self.assertEqual(state["positions"][0]["exit_policy_version"],
                         contract("swing")["exit_policy_version"])
        self.assertTrue(summary(state)["strategy_switch_performed"])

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

    def test_noninteger_contract_schema_values_are_rejected(self):
        with self.assertRaises(ContractError):
            stamp({"contract_schema_version": True}, "swing")
        with self.assertRaises(ContractError):
            migrate_ledger({**ledger(), "contract_schema_version": True})

    def test_unversioned_record_cannot_carry_candidate_fee_marker(self):
        with self.assertRaises(ContractError):
            stamp({"stage5_execution_fee_policy": "delivery-cost-gemini-v1"},
                  "swing")

    def test_unknown_account_kind_does_not_default_to_intraday(self):
        with self.assertRaises(ContractError):
            horizon_for_ledger({"account_kind": "UNKNOWN_PAPER_ACCOUNT"})
        self.assertEqual(horizon_for_ledger({"account_kind": "INTRADAY_PAPER"}),
                         "intraday")
        with self.assertRaises(ContractError):
            migrate_ledger({**ledger("intraday"),
                            "account_kind": "OVERNIGHT_PAPER",
                            "overnight_strategy": "swing"}, "intraday")

    def test_incomplete_schema2_registry_fails_before_active_contract_check(self):
        state = ledger("swing")
        migrate_ledger(state)
        state["active_strategy_version"] = CANDIDATES["swing"]
        state["active_policy_versions"] = contract(
            "swing", CANDIDATES["swing"])
        state["paper_policy_schema_version"] = 2
        with self.assertRaisesRegex(PolicyMigrationError, "INCOMPLETE"):
            migrate_ledger(state)


if __name__ == "__main__":
    unittest.main()
