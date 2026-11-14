"""Point-2 F04/F05/F06/F09 replay correctness regression fixtures.

These do not download market history, claim real returns, or access user
accounts. Codex owns execution of the full test suite.
"""
from copy import deepcopy
from datetime import date
import pytest

from india_trader.gemini_stage5_replay import (
    Evidence, ReplayError, compare, replay, _chronological_partitions, _digest)
from india_trader.strategy_contracts import CANDIDATES, LEGACY

NAMES = [f"MOCK{i:03d}.NS" for i in range(500)]
START = "2026-11-12"
END = "2026-11-13"
SLEEVES = {"intraday":100000, "swing":100000, "positional":350000}


def fill(horizon, label, ticker, side, name, *,
         day=START, sec=10, quantity=10, sector="GROUP", price=None):
    hour = 10 if horizon=="positional" else 9
    minute = 5 if horizon=="positional" else 21
    when = f"{day}T{hour:02}:{minute:02}:{sec:02}+05:30"
    stamp = f"{day}T{hour:02}:{minute:02}:{sec-1:02}+05:30"
    version=(CANDIDATES if label=="gemini" else LEGACY)[horizon]
    bid,ask = ("105","105.1") if side=="SELL" else ("100","100.2")
    output={
        "mode":"PAPER_ONLY","fill_id":name,
        "order_id":"ORDER_"+name,"ticker":ticker,
        "product":"I" if horizon=="intraday" else "D",
        "side":side,"timestamp":when,
        "quantity":quantity,"price_inr":price or (105 if side=="SELL" else 100.2),
        "horizon":horizon,"strategy_version":version,
        "decision_at": (f"{day}T09:20:00+05:30" if side=="SELL"
                        else "2026-11-11T17:00:00+05:30"),
        "signal_at":"2026-11-11T16:30:00+05:30",
        "signal_session":"2026-11-11","sector":sector,
        "quote_at":stamp,
        "bid_inr":bid,"ask_inr":ask,
        "quote_provider":"UPSTOX",
        "quote_source_sha256":"a"*64,
        "execution_evidence":"EXECUTABLE_LEVEL1_ARCHIVED",
    }
    if side=="BUY":
        output["reservation_at_fill"]={
            "as_of":when, "order_id":output["order_id"],
            "source":"PAPER_LEDGER_ATOMIC_PRE_FILL",
            "cash_before_inr":350000,
            "own_reserved_before_fill_inr":quantity*101,
            "own_remaining_after_fill_inr":0,
            "other_orders_reserved_inr":0,
            "other_pending_buys":[],
        }
        output["reservation_source_sha256"]=_digest(
            output["reservation_at_fill"])
    return output


def bundle(sleeves=SLEEVES):
    marks={}
    for ticker in NAMES:
        marks[ticker]={
            "close_inr":"100.6","as_of":START+"T16:00:00+05:30",
            "adjustment_verified":True,"source_sha256":"e"*64}
    first={"date":START,"session_kind":"NORMAL","nifty500_tri":"25000",
           "pending_buy_reservations_inr":"0","marks":marks}
    second=deepcopy(first)
    second["date"]=END
    second["nifty500_tri"]="25100"
    for point in second["marks"].values():
        point["as_of"]=END+"T16:00:00+05:30"
        point["close_inr"]="105.1"
    return {
        "schema":1,"mode":"PAPER_ONLY","capital_inr":sum(sleeves.values()),
        "sleeves":dict(sleeves),
        "captured_at":"2026-11-14T16:00:00+05:30",
        "membership_policy":"POINT_IN_TIME_OBSERVED",
        "price_policy":"CORPORATE_ACTION_ADJUSTMENT_AUDITED",
        "membership_snapshots":[{
            "observed_at":"2026-11-11T15:50:00+05:30",
            "effective_date":"2026-11-11",
            "source_sha256":"b"*64, "members":NAMES}],
        "sessions":[first,second],
        "profiles":{"baseline":[],"gemini":[]},
    }


def test_f04_session_end_reservation_never_backdates_to_buy():
    tape=bundle()
    tape["profiles"]["gemini"]=[
        fill("swing","gemini",NAMES[0],"BUY","one")]
    tape["sessions"][0]["pending_buy_reservations_inr"]=900000
    # This obsolete session-level figure is not used to authorize a
    # 09:21 fill or to infer that later orders were already open.
    out=replay(Evidence(tape),"gemini")
    assert out["source_fill_count"]==1


def test_f04_real_at_fill_other_orders_not_future_eod_total():
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    row["reservation_at_fill"]["other_orders_reserved_inr"]=99999
    row["reservation_at_fill"]["other_pending_buys"]=[{
        "order_id":"another-pending","ticker":NAMES[1],
        "sector":"OTHER_SECTOR","remaining_quantity":1,
        "reserved_inr":99999,"max_fill_price_inr":101,
    }]
    row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="SHARED_CASH_OR_PENDING_ORDER"):
        replay(Evidence(tape),"gemini")


@pytest.mark.parametrize("fault",["absent","future","cross_order","negative","increases"])
def test_f04_bad_or_missing_fill_time_proof_fails_closed(fault):
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    proof=row["reservation_at_fill"]
    if fault=="absent":
        del row["reservation_at_fill"]
    elif fault=="future":
        proof["as_of"]=START+"T09:21:11+05:30"
    elif fault=="cross_order":
        proof["order_id"]="unrelated_order"
    elif fault=="negative":
        proof["other_orders_reserved_inr"]=-1
    else:
        proof["own_remaining_after_fill_inr"]=proof["own_reserved_before_fill_inr"]+1
    if "reservation_at_fill" in row:
        row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="RESERVATION"):
        replay(Evidence(tape),"gemini")


def test_f05_positional_sleeve_over_3_lakh_allows_more_than_five_positions():
    tape=bundle()
    tape["profiles"]["gemini"]=[
        fill("positional","gemini",NAMES[i],"BUY",f"pos{i}",
             sec=10+i,sector=f"SECTOR_{i}") for i in range(6)]
    result=replay(Evidence(tape),"gemini")
    assert result["source_fill_count"]==6
    assert result["metrics"]["closed_trades"]==0
    assert result["points"][-1]["exposure_inr"]>0


def test_f05_enforces_production_slot_limit_for_positional_sleeve():
    tape=bundle()
    # ₹3.5 lakh positional sleeve => min(15, max(10, 350000//30000))
    # gives eleven slots, never a hardcoded five nor unlimited positions.
    tape["profiles"]["gemini"]=[
        fill("positional","gemini",NAMES[i],"BUY",f"pos{i}",
             sec=10+i,sector=f"SECTOR_{i}") for i in range(12)]
    with pytest.raises(ReplayError,match="STRATEGY_MAX_OPEN_POSITIONS"):
        replay(Evidence(tape),"gemini")


def test_f05_same_large_shared_equity_does_not_expand_small_positional_sleeve():
    sleeves={"intraday":400000, "swing":90000, "positional":60000}
    tape=bundle(sleeves)
    tape["profiles"]["gemini"]=[
        fill("positional","gemini",NAMES[i],"BUY",f"pos{i}",
             sec=10+i,sector=f"SECTOR_{i}") for i in range(6)]
    with pytest.raises(ReplayError,match="STRATEGY_MAX_OPEN_POSITIONS"):
        replay(Evidence(tape),"gemini")


def test_f06_partial_sell_fills_become_one_completed_trade():
    tape=bundle()
    tape["profiles"]["gemini"]=[
        fill("swing","gemini",NAMES[0],"BUY","buy",quantity=100),
        fill("swing","gemini",NAMES[0],"SELL","exit1",
             day=END,quantity=40,sec=10),
        fill("swing","gemini",NAMES[0],"SELL","exit2",
             day=END,quantity=60,sec=11)]
    outcome=replay(Evidence(tape),"gemini")
    metrics=outcome["metrics"]
    assert outcome["source_fill_count"]==3
    assert metrics["closed_trades"]==1
    assert metrics["closed_sell_fills"]==2
    assert metrics["trade_sample_basis"]=="CLOSED_FLAT_TO_FLAT_POSITIONS"
    assert len(outcome["closed"])==1
    assert outcome["closed"][0]["sell_fill_count"]==2
    assert metrics["net_expectancy_inr"]==outcome["closed"][0]["net_pnl_inr"]


def test_f06_partial_sale_without_flatten_is_not_a_complete_trade():
    tape=bundle()
    tape["profiles"]["gemini"]=[
        fill("swing","gemini",NAMES[0],"BUY","buy",quantity=100),
        fill("swing","gemini",NAMES[0],"SELL","partial",
             day=END,quantity=30,sec=10)]
    result=replay(Evidence(tape),"gemini")
    assert result["metrics"]["closed_trades"]==0
    assert result["metrics"]["net_expectancy_inr"] is None
    assert result["points"][-1]["exposure_inr"]>0


def _partitions(calendar=None):
    dates=["2005-01-03","2015-12-31"]
    points=[{"date":d,"equity_inr":100000+1000*i}
            for i,d in enumerate(dates)]
    sessions={date.fromisoformat(d):{"nifty500_tri":25000+i*500}
              for i,d in enumerate(dates)}
    return _chronological_partitions(points,sessions,calendar)


def test_f09_endpoint_presence_does_not_prove_interior_sessions():
    cal={"source":"NSE_CASH_OFFICIAL_CALENDAR_ARCHIVE",
         "source_sha256":"a"*64,
         "verified_from":"2005-01-01","verified_through":"2015-12-31",
         "sessions":["2005-01-03","2005-01-04","2015-12-31"]}
    row=_partitions(cal)["TRAIN_2005_2015"]
    assert row["sessions"]==2
    assert row["missing_session_count"]==1
    assert row["missing_sessions_sample"]==["2005-01-04"]
    assert row["complete_requested_history"] is False
    assert row["status"]=="MISSING_EXPECTED_NSE_SESSIONS"


def test_f09_no_official_calendar_never_claims_complete_history():
    row=_partitions()["TRAIN_2005_2015"]
    assert row["complete_requested_history"] is False
    assert row["expected_session_count"] is None
    assert row["status"]=="EXPECTED_CALENDAR_WINDOW_UNVERIFIED"


def test_f09_complete_structural_window_still_needs_external_source_audit():
    cal={"source":"NSE_CASH_OFFICIAL_CALENDAR_ARCHIVE",
         "source_sha256":"a"*64,
         "verified_from":"2005-01-01","verified_through":"2015-12-31",
         "sessions":["2005-01-03","2015-12-31"]}
    row=_partitions(cal)["TRAIN_2005_2015"]
    assert row["complete_requested_history"] is False
    assert row["structurally_covered_against_supplied_calendar"] is True
    assert row["status"]=="STRUCTURALLY_COVERED_SOURCE_UNAUDITED"
    assert row["calendar_independently_audited"] is False
    assert row["result_is_not_edge_evidence"] is True


def test_f04_original_cash_snapshot_must_cover_actual_source_fill():
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    row["reservation_at_fill"]["cash_before_inr"]=10
    row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(
            ReplayError,match="ORIGINAL_BUY_FILL_RESERVATION_CASH_PROOF"):
        replay(Evidence(tape),"gemini")


def test_f04_same_timestamp_sell_proceeds_cannot_fund_earlier_buy():
    tape=bundle()
    tape["profiles"]["gemini"]=[
        fill("swing","gemini",NAMES[0],"BUY","first_day",
             day=START,quantity=900,sector="OLD_SECTOR"),
        fill("swing","gemini",NAMES[1],"BUY","second_day",
             day=END,quantity=100,sector="NEW_SECTOR"),
        fill("swing","gemini",NAMES[0],"SELL","sell_to_release_cash",
             day=END,quantity=900,sector="OLD_SECTOR"),
    ]
    # If SELL wins an ambiguous 09:21:10 tie, the BUY incorrectly
    # inherits cash that did not yet exist. BUY-first must reject.
    with pytest.raises(ReplayError,match="SHARED_CASH_OR_PENDING_ORDER"):
        replay(Evidence(tape),"gemini")


def test_f04_no_legacy_end_of_day_reservation_field_is_required():
    tape=bundle()
    tape["profiles"]["gemini"]=[fill(
        "swing","gemini",NAMES[0],"BUY","one")]
    for day in tape["sessions"]:
        del day["pending_buy_reservations_inr"]
    assert replay(Evidence(tape),"gemini")["source_fill_count"]==1


def test_f04_historical_reservation_witness_mutation_breaks_source_hash():
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    row["reservation_at_fill"]["other_orders_reserved_inr"]=1
    # Deliberately leave source SHA unchanged. This is not a new broker
    # observation and must not be trusted as a paper execution fact.
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="BROKER_JOURNAL_HASH_MISMATCH"):
        replay(Evidence(tape),"gemini")


@pytest.mark.parametrize("quantity",["10",0,-2,True])
def test_f04_untrusted_share_counts_fail_before_cash_arithmetic(quantity):
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    row["quantity"]=quantity
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="INVALID_REPLAY_FILL_IDENTITY"):
        replay(Evidence(tape),"gemini")


def test_f04_pending_buy_identity_sum_must_reconcile_to_reserved_cash():
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","one")
    row["reservation_at_fill"]["other_orders_reserved_inr"]=500
    # The alleged cash is not explained by any source journal order.
    row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(
            ReplayError,match="PENDING_ORDER_IDENTITIES_DISAGREE"):
        replay(Evidence(tape),"gemini")


def test_f05_pending_five_swing_buys_reserve_position_slots():
    tape=bundle()
    row=fill("swing","gemini",NAMES[0],"BUY","new")
    pending=[{
        "order_id":f"pending_{i}",
        "ticker":NAMES[i+1],
        "sector":f"PENDING_SECTOR_{i}",
        "remaining_quantity":1,
        "max_fill_price_inr":101,
        "reserved_inr":101,
    } for i in range(5)]
    row["reservation_at_fill"]["other_pending_buys"]=pending
    row["reservation_at_fill"]["other_orders_reserved_inr"]=505
    row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="STRATEGY_MAX_OPEN_POSITIONS"):
        replay(Evidence(tape),"gemini")


def test_f05_pending_positional_orders_count_against_dynamic_eleven_slots():
    tape=bundle()
    row=fill("positional","gemini",NAMES[0],"BUY","new")
    pending=[{
        "order_id":f"pending_{i}",
        "ticker":NAMES[i+1],
        "sector":f"PENDING_SECTOR_{i}",
        "remaining_quantity":1,
        "max_fill_price_inr":101,
        "reserved_inr":101,
    } for i in range(11)]
    row["reservation_at_fill"]["other_pending_buys"]=pending
    row["reservation_at_fill"]["other_orders_reserved_inr"]=1111
    row["reservation_source_sha256"]=_digest(row["reservation_at_fill"])
    tape["profiles"]["gemini"]=[row]
    with pytest.raises(ReplayError,match="STRATEGY_MAX_OPEN_POSITIONS"):
        replay(Evidence(tape),"gemini")
