"""Stage 5 shared-capital replay contract tests (authored, Codex to execute)."""
from copy import deepcopy
import pytest

from india_trader.gemini_stage5_replay import (
    Evidence, ReplayError, compare, replay, _digest)
from india_trader.strategy_contracts import LEGACY, CANDIDATES


def stock_names():
    return [f"MOCK{i:03d}.NS" for i in range(500)]


def paper_fill(name, version, side, day, fid, price):
    row = {
        "fill_id":fid, "order_id":"order-"+fid, "ticker":name,
        "product":"D", "side":side,
        "timestamp":day+"T09:21:10+05:30", "quantity":100,
        "price_inr":price, "horizon":"swing", "strategy_version":version,
        "decision_at":(day+"T09:20:40+05:30" if side == "SELL"
                       else "2026-11-11T17:30:00+05:30"),
        "signal_at":"2026-11-11T17:00:00+05:30",
        "signal_session":"2026-11-11", "sector":"MOCK_SECTOR",
        "quote_at":day+"T09:21:09+05:30",
        "bid_inr":("105" if side == "SELL" else "100.0"),
        "ask_inr":("105.1" if side == "SELL" else "100.2"),
        "quote_provider":"UPSTOX", "quote_source_sha256":"a"*64,
        "execution_evidence":"EXECUTABLE_LEVEL1_ARCHIVED", "mode":"PAPER_ONLY",
    }
    if side=="BUY":
        row["reservation_at_fill"]={
            "as_of": row["timestamp"],
            "order_id": row["order_id"],
            "source": "PAPER_LEDGER_ATOMIC_PRE_FILL",
            "cash_before_inr":35000,
            "own_reserved_before_fill_inr":12000,
            "own_remaining_after_fill_inr":0,
            "other_orders_reserved_inr":0,
            "other_pending_buys":[],
        }
        row["reservation_source_sha256"]=_digest(
            row["reservation_at_fill"])
    return row


def fixture():
    names = stock_names()
    ticker = names[0]
    session = []
    for day, close, tri in (
        ("2026-11-12", "100.6", "25000"),
        ("2026-11-13", "105.1", "25100"),
    ):
        session.append({
            "date":day, "session_kind":"NORMAL",
            "nifty500_tri":tri, "pending_buy_reservations_inr":"0",
            "marks":{ticker:{
                "close_inr":close, "as_of":day+"T16:30:00+05:30",
                "adjustment_verified":True, "source_sha256":"f"*64,
            }},
        })
    profiles={}
    for label, version in (("baseline", LEGACY["swing"]),
                           ("gemini", CANDIDATES["swing"])):
        profiles[label] = [
            paper_fill(ticker, version, "BUY", "2026-11-12", label+"b", "100.2"),
            paper_fill(ticker, version, "SELL", "2026-11-13", label+"s", "105"),
        ]
    return {
        "schema":1, "mode":"PAPER_ONLY",
        "captured_at":"2026-11-14T16:00:00+05:30",
        "membership_policy":"POINT_IN_TIME_OBSERVED",
        "price_policy":"CORPORATE_ACTION_ADJUSTMENT_AUDITED",
        "capital_inr":100000,
        "sleeves":{"intraday":30000,"swing":35000,"positional":35000},
        "membership_snapshots":[{
            "observed_at":"2026-11-11T16:00:00+05:30",
            "effective_date":"2026-11-11",
            "members":names, "source_sha256":"b"*64,
        }],
        "sessions":session,
        "profiles":profiles,
    }


def test_same_data_cost_capital_and_fill_stresses():
    result=compare(fixture())
    assert result["mode"] == "PAPER_ONLY"
    assert result["capital_inr"] == 100000
    assert set(result["scenario_results"]) == {"0","15","30","50"}
    assert all(result["deltas"][str(bps)]["net_return_delta_pct_points"] == 0
               for bps in (0,15,30,50))
    assert result["scenario_results"]["0"]["gemini"]["metrics"]["closed_trades"] == 1
    assert result["scenario_results"]["50"]["gemini"]["metrics"]["return_pct"] < (
           result["scenario_results"]["0"]["gemini"]["metrics"]["return_pct"])
    assert result["status"] != "VALIDATED_EDGE"


def test_missing_exec_level1_is_not_synthesized_from_daily_marks():
    tape=fixture()
    tape["profiles"]["gemini"][0]["execution_evidence"]="DAILY_OHLC"
    with pytest.raises(ReplayError, match="NO_AUDITABLE_LEVEL1_FILL"):
        compare(tape)


def test_no_future_membership_event_can_authorize_a_buy():
    tape=fixture()
    tape["membership_snapshots"][0]["observed_at"]="2026-11-12T10:00:00+05:30"
    with pytest.raises(ReplayError, match="NO_PIT_MEMBERSHIP"):
        compare(tape)


def test_strict_strategy_source_version_identity():
    tape=fixture()
    tape["profiles"]["baseline"][0]["strategy_version"]=CANDIDATES["swing"]
    with pytest.raises(ReplayError, match="WRONG_PROFILE_VERSION"):
        compare(tape)


def test_cash_not_spent_three_times_across_sleeves():
    tape=fixture()
    # Keep the source fill reservation internally valid, but allocate less
    # replay cash to Swing than the fill requires. This reaches the shared
    # sleeve-cash guard instead of failing the earlier source-proof check.
    tape["sleeves"].update({"intraday":50000,"swing":20000,"positional":30000})
    buy=tape["profiles"]["gemini"][0]
    buy["quantity"]=300
    buy["reservation_at_fill"]["own_reserved_before_fill_inr"]=35000
    buy["reservation_source_sha256"]=_digest(buy["reservation_at_fill"])
    with pytest.raises(ReplayError, match="SHARED_CASH"):
        compare(tape)


def test_wrong_product_type_rejected_before_any_accounting():
    tape=fixture()
    tape["profiles"]["baseline"][0]["product"]="I"
    with pytest.raises(ReplayError, match="CROSS_HORIZON"):
        compare(tape)


def test_fills_cannot_precede_signal():
    tape=fixture()
    tape["profiles"]["gemini"][0]["signal_at"]="2026-11-13T09:21:00+05:30"
    with pytest.raises(ReplayError, match="LOOKAHEAD"):
        compare(tape)


def test_ordering_and_hash_deterministic():
    tape=fixture()
    first=compare(tape)
    second=compare(deepcopy(tape))
    assert first == second
