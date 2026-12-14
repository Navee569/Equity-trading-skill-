"""Fresh schema-2 accounts must save/reload for every supported profile."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from india_trader.core import IST
from india_trader import strategy_controls as controls
from india_trader import strategy_contracts as contracts
from india_trader import overnight_paper as overnight
from india_trader.paper_lifecycle import _blank, _save, _state, load_config
from india_trader.policy_migration_f02 import migrate_policy_metadata
from india_trader.paper_accounting import reconcile

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=IST)


class FreshProfileContracts(TestCase):
    def test_all_seven_profiles_round_trip_with_current_fee_registry(self):
        for horizon, profiles in controls.CATALOG.items():
            for version, label in profiles:
                with self.subTest(horizon=horizon, version=version), TemporaryDirectory() as directory:
                    root = Path(directory)
                    preferences = {"mode": "PAPER_ONLY", **{
                        name: {"enabled": True, "strategy_version": contracts.LEGACY[name]}
                        for name in controls.CATALOG}}
                    preferences[horizon]["strategy_version"] = version
                    config = root / controls.PATH
                    config.parent.mkdir(parents=True)
                    config.write_text(json.dumps(controls.validate(preferences)))
                    if horizon == "intraday":
                        path = root / "trader/state/paper-lifecycle.json"
                        state = _blank(load_config())
                        contracts.migrate_ledger(state, horizon)
                    else:
                        overnight.initialize(root, horizon, 100000, now=NOW)
                        path = overnight._path(root, horizon)
                        state = overnight._load(path, horizon)
                    before = {key: deepcopy(state[key]) for key in
                              ("cash_inr", "positions", "orders", "events", "trades")}
                    migrate_policy_metadata(state, horizon=horizon, now=NOW)
                    controls.apply(state, horizon, root, NOW)
                    _save(path, state)
                    loaded = (_state(path, load_config()) if horizon == "intraday"
                              else overnight._load(path, horizon))
                    self.assertEqual(loaded["active_strategy_version"], version)
                    self.assertEqual(contracts.summary(loaded)["active_contract"],
                                     contracts.active_contract_for_ledger(loaded, horizon, version))
                    self.assertEqual(reconcile(loaded)["status"], "BALANCED")
                    for key, value in before.items():
                        self.assertEqual(loaded[key], value)

    def test_tampered_participation_active_fee_identity_still_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            overnight.initialize(root, "swing", 100000, now=NOW)
            state = overnight._load(overnight._path(root, "swing"), "swing")
            migrate_policy_metadata(state, horizon="swing", now=NOW)
            state["active_strategy_version"] = contracts.PARTICIPATION
            state["active_policy_versions"] = contracts.contract("swing", contracts.PARTICIPATION)
            with self.assertRaisesRegex(contracts.ContractError, "ACTIVE_POLICY_VERSION_MISMATCH"):
                contracts.migrate_ledger(state, "swing")
