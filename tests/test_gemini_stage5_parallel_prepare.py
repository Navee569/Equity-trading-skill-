"""Stage 5 secure isolated comparative paper-workspace setup tests.

These tests create NEW disposable accounts, never read operator VM ledgers.
Codex executes the authored suite.
"""
from copy import deepcopy
from pathlib import Path
import json
import pytest

from india_trader.gemini_stage5_parallel_prepare import (
    prepare, ParallelSetupError)
from india_trader.strategy_contracts import CANDIDATES, LEGACY


def template():
    path=Path(__file__).resolve().parents[1]/"examples"/"paper_lifecycle_config.json"
    assert path.is_file()
    return path


def test_new_paper_simulations_only_with_explicit_opt_in(tmp_path):
    capital={"intraday":30000,"swing":35000,"positional":35000}
    destination=tmp_path/"study"
    with pytest.raises(ParallelSetupError):
        prepare(destination,template(),100000,capital,explicit=False)
    assert not destination.exists()
    result=prepare(destination,template(),100000,capital,explicit=True)
    assert result["mode"]=="PAPER_ONLY"
    assert result["existing_portfolios_modified"] is False
    assert result["workers_started"] is False
    manifest=json.loads((destination/"six-paper-ledgers-manifest.json").read_text())
    assert manifest["capital_inr"]==100000
    assert len({p for m in manifest["accounts"].values() for p in m.values()})==6
    for label,version in (("baseline",LEGACY),("gemini",CANDIDATES)):
        paper=json.loads((destination/label/"trader/state/paper-lifecycle.json").read_text())
        assert paper["initial_capital_inr"]==30000
        assert paper["active_strategy_version"]==version["intraday"]
        assert not paper["positions"] and not paper["trades"]
        for horizon in ("swing","positional"):
            state=json.loads((destination/label/"trader/state/overnight"/horizon/
                              "ledger.json").read_text())
            assert state["active_strategy_version"]==version[horizon]
            assert state["initial_capital_inr"]==35000
    with pytest.raises(ParallelSetupError,match="DESTINATION_MUST_BE_NEW"):
        prepare(destination,template(),100000,capital,explicit=True)


def test_reject_paper_capital_double_spend_before_writing(tmp_path):
    target=tmp_path/"new-account"
    with pytest.raises(ParallelSetupError,match="SUM_TO_CAPITAL"):
        prepare(target,template(),100000,
                {"intraday":100000,"swing":100000,"positional":100000},
                explicit=True)
    assert not target.exists()
