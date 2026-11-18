"""F03: recompute independently verifiable SELL signals from historical data.

Only the actual pinned pure EOD exit functions may assert a Gemini
structural SELL. Vendor stop/target checks require archived executable
bid/ask quotes. A paper SELL without independently observable rationale
is reported UNVERIFIED, never treated as validated strategy performance.
No historical broker order can be created by this module.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from .gemini_point3_provenance import clock
from .gemini_stage5_replay import Evidence
from .strategy_contracts import CANDIDATES
from .gemini_point3_signal_research import (
    Point3Dataset, HistoricalSignalError, _at, _stock_inventory, fail,
)


class PositionCycleCursor:
    """One chronological scan for every horizon, not O(sessions x fills)."""

    def __init__(self, evidence, label, horizon):
        self.events=[r for r in evidence.validated_fills(label)
                     if r["horizon"]==horizon]
        self.offset=0
        self.last=None
        self.cycles={}

    def before(self, until):
        if self.last is not None and until<self.last:
            fail("EXIT_CYCLE_DECISION_MOVED_BACKWARD")
        while self.offset<len(self.events):
            row=self.events[self.offset]
            if clock(row["timestamp"])>=until:
                break
            self.offset+=1
            ticker=row["ticker"]
            record=self.cycles.get(ticker)
            if row["side"]=="BUY":
                if record is None:
                    record={
                        "ticker":ticker,
                        "opened_at":row["timestamp"],
                        "initial_fill_inr":row["price_inr"],
                        "source_buy_signal_session":row["signal_session"],
                        "quantity":0,"buy_fills":0,
                    }
                    self.cycles[ticker]=record
                record["quantity"]+=row["quantity"]
                record["buy_fills"]+=1
            else:
                if record is None or record["quantity"]<row["quantity"]:
                    fail("SELL_BEFORE_AUDITABLE_HISTORICAL_BUY")
                record["quantity"]-=row["quantity"]
                if record["quantity"]==0:
                    del self.cycles[ticker]
        self.last=until
        return {ticker:dict(value) for ticker,value in self.cycles.items()}


def _position_cycles(evidence, label, horizon, until):
    """One-shot helper for tests; running audits use persistent cursors."""
    return PositionCycleCursor(evidence,label,horizon).before(until)


def _entry_source(signals, label, horizon, position):
    matches=[
        s for s in signals["signals"][label][horizon]
        if s.get("side")=="BUY" and s["ticker"]==position["ticker"] and
        s["signal_session"]==position["source_buy_signal_session"]]
    if len(matches)!=1:
        fail("F03_POSITION_HAS_NO_INDEPENDENTLY_RECOMPUTED_ENTRY_SIGNAL")
    return matches[0]


def _first_crossing(data, ticker, session, *,
                    stop=None, target=None, after=None, before=None):
    """A verified Level-1 bid can show an exit trigger, NOT a filled order."""
    quotes=data.archived_quotes(ticker,session)
    stop=Decimal(str(stop)) if stop is not None else None
    target=Decimal(str(target)) if target is not None else None
    for quote in quotes:
        seen=clock(quote["time"])
        if after is not None and seen<after:
            continue
        if before is not None and seen>before:
            continue
        bid=Decimal(str(quote["bid"]))
        if stop is not None and bid<=stop:
            return {"reason":"OBSERVED_BID_CROSSED_STOP",
                    "trigger_at":seen.isoformat(),
                    "bid_inr":str(bid)}
        if target is not None and bid>=target:
            return {"reason":"OBSERVED_BID_CROSSED_TARGET",
                    "trigger_at":seen.isoformat(),
                    "bid_inr":str(bid)}
    return None


def recalculate_exit_signals(data, generated, evidence):
    """F03 separate, past-only, source-pinned entry and exit audit.

    The EOD structural signal is generated *after* the completed session;
    it is only available to next-session orders. A same-session EOD close
    cannot retroactively justify a 09:20 SELL.
    """
    if not isinstance(data, Point3Dataset) or not isinstance(evidence, Evidence):
        fail("VERIFIED_SOURCE_AND_PAPER_TAPE_REQUIRED_FOR_EXIT_AUDIT")
    verified={label:{h:[] for h in (
        "swing","positional","intraday")} for label in ("baseline","gemini")}
    trail={}
    cursors={
        (label,horizon):PositionCycleCursor(evidence,label,horizon)
        for label in ("baseline","gemini")
        for horizon in ("swing","positional")}
    # A baseline swing position may hit its stop/target and SELL during
    # today's session. Such a position is absent from an 18:30-only
    # snapshot, so preserve its separate pre-open inventory chronology.
    baseline_open=PositionCycleCursor(evidence,"baseline","swing")
    for d in data.sessions:
        if data.kind[d]!="NORMAL":
            continue
        cutoff=_at(d)
        before_open=_at(d,9,15)
        baseline_at_open=baseline_open.before(before_open)
        members=set(data.members_at(cutoff))
        for label in ("baseline","gemini"):
            for horizon in ("swing","positional"):
                end_of_day=cursors[(label,horizon)].before(cutoff)
                cycles=(baseline_at_open if label=="baseline" and
                        horizon=="swing" else end_of_day)
                for ticker,position in sorted(cycles.items()):
                    source=_entry_source(generated,label,horizon,position)
                    opened=clock(position["opened_at"])
                    rows=data.bars(ticker,d,cutoff)
                    rule=None
                    if label=="gemini" and horizon=="swing":
                        from .swing_donchian_eod import evaluate
                        atr=source.get("atr14")
                        if atr is None or Decimal(str(atr))<=0:
                            fail("GEMINI_SWING_INITIAL_ATR_NOT_REPRODUCED")
                        stable=(label,horizon,ticker,position["opened_at"])
                        original_stop=Decimal(
                            str(position["initial_fill_inr"]))-Decimal(2)*Decimal(str(atr))
                        position_doc={
                            **position,
                            "strategy_version":CANDIDATES["swing"],
                            "initial_atr14":atr,
                            "initial_stop_inr":float(original_stop),
                            "trailing_stop_inr":float(
                                max(original_stop,trail.get(stable,original_stop))),
                        }
                        confirmed=data.eligibility.get(d.isoformat(),{}).get(ticker)
                        rule=evaluate(
                            position_doc,rows,d,
                            member=ticker in members,
                            surveillance=confirmed)
                        if rule is not None:
                            if rule.get("trailing_stop") is not None:
                                trail[stable]=Decimal(str(rule["trailing_stop"]))
                            if rule.get("reason"):
                                verified[label][horizon].append({
                                    "ticker":ticker,
                                    "side":"SELL",
                                    "signal_session":d.isoformat(),
                                    "earliest_execution_session":"NEXT_VERIFIED_NSE_CASH_SESSION",
                                    "reason":rule["reason"],
                                    "decision_at":cutoff.isoformat(),
                                    "source":"STAGE3_EXACT_DONCHIAN_EOD_EVALUATE",
                                    "strategy_version":CANDIDATES[horizon],
                                })
                    elif label=="gemini" and horizon=="positional":
                        from .positional_momentum_eod import structural_reason
                        confirmed=data.eligibility.get(d.isoformat(),{}).get(ticker)
                        position_doc={
                            **position,
                            "strategy_version":CANDIDATES["positional"],
                            "average_cost_inr":position["initial_fill_inr"],
                        }
                        why=structural_reason(
                            position_doc,rows,d,member=ticker in members,
                            surveillance=confirmed)
                        if why:
                            verified[label][horizon].append({
                                "ticker":ticker,"side":"SELL",
                                "signal_session":d.isoformat(),
                                "earliest_execution_session":"NEXT_VERIFIED_NSE_CASH_SESSION",
                                "reason":why,
                                "decision_at":cutoff.isoformat(),
                                "source":"STAGE2_EXACT_POSITIONAL_STRUCTURAL_EOD",
                                "strategy_version":CANDIDATES[horizon],
                            })
                    elif label=="baseline" and horizon=="swing":
                        # Only holdings that existed at the session OPEN may
                        # create same-day stop/target entry evidence. The
                        # original 09:20 entry cannot trigger a 09:15 exit.
                        # Pinned live source uses stop and T1/T2 target
                        # crossings. A data source quote may prove a price
                        # crossing, but NOT actual completion or partial
                        # volume; never infer shares sold from that alone.
                        target=source.get("target_t1_reference")
                        if target is None:
                            target=source.get("target_t2_reference")
                        hit=_first_crossing(
                            data,ticker,d,
                            stop=source.get("initial_stop_reference"),
                            target=target,after=opened)
                        if hit:
                            verified[label][horizon].append({
                                "ticker":ticker,"side":"SELL",
                                "signal_session":d.isoformat(),
                                "earliest_execution_session":d.isoformat(),
                                "reason":hit["reason"],
                                "decision_at":hit["trigger_at"],
                                "source":"PRESERVED_MOMENTUM_SWING_STOP_TARGET_LEVEL1",
                                "trigger_bid_inr":hit["bid_inr"],
                                "strategy_version":"swing-momentum-legacy-v1",
                            })
    # Weekly/monthly rebalances are separately computed by their exact
    # strategy source and include both BUY and SELL directions.
    for label in verified:
        for horizon in ("positional",):
            for signal in generated["signals"][label][horizon]:
                if signal.get("side")=="SELL":
                    verified[label][horizon].append({
                        "ticker":signal["ticker"],"side":"SELL",
                        "signal_session":signal["signal_session"],
                        "decision_at":signal["asof_decision_at"],
                        "earliest_execution_session":"NEXT_VERIFIED_NSE_CASH_SESSION",
                        "reason":signal["setup"],
                        "source":signal["signal_source"],
                        "strategy_version":signal["strategy_version"],
                    })
    return verified


def _intraday_exit_rationale(data, generated, evidence, label, row,
                             cursor):
    """Independent quote-time ORB catastrophe/target or regular flat proof.

    This does NOT claim a broker fill. Actual SELL execution still requires
    F10's independently matching Level-1 packet for the archived paper fill.
    """
    when=clock(row["timestamp"])
    if data.kind.get(when.date())!="NORMAL":
        return None
    open_cycles=cursor.before(when)
    holding=open_cycles.get(row["ticker"])
    if not holding or holding["quantity"]<row["quantity"]:
        return None
    source=_entry_source(generated,label,"intraday",holding)
    opened=clock(holding["opened_at"])
    if opened.date()!=when.date():
        fail("INTRADAY_POSITION_SURVIVED_PREVIOUS_SESSION_IN_ARCHIVE")
    # Regular-session flat time is independent from a candle-derived price
    # target. Current audit intentionally excludes SPECIAL sessions.
    if when.time()>=datetime.strptime("15:05","%H:%M").time():
        return {
            "ticker":row["ticker"],"side":"SELL",
            "signal_session":when.date().isoformat(),
            "decision_at":when.isoformat(),
            "earliest_execution_session":when.date().isoformat(),
            "reason":"REGULAR_SESSION_1505_OR_LATER_FLAT",
            "source":"PINNED_PAPER_INTRADAY_TIME_EXIT",
            "strategy_version":source["strategy_version"],
        }
    if label=="gemini":
        from .orb_gemini import actual_bracket
        try:
            stop,target,_=actual_bracket(
                holding["initial_fill_inr"],source["stop_inr"])
        except ValueError:
            fail("ORB_GEMINI_INITIAL_STOP_NOT_REPRODUCIBLE")
        crossed=_first_crossing(
            data,row["ticker"],when.date(),
            stop=stop,target=target,after=opened,before=when)
        if crossed:
            return {
                "ticker":row["ticker"],"side":"SELL",
                "signal_session":when.date().isoformat(),
                "decision_at":crossed["trigger_at"],
                "earliest_execution_session":when.date().isoformat(),
                "reason":crossed["reason"],
                "source":"STAGE4_ACTUAL_FILL_BRACKET_LEVEL1_CROSS",
                "strategy_version":CANDIDATES["intraday"],
            }
    # Baseline AI stop parameters, Gemini cost-aware trailing milestones,
    # quote/1m confirmation and special-session timing need their ORIGINAL
    # source proof. An OHLC midpoint must never be substituted.
    return None


def audit_sell_causality(data, generated, evidence):
    """Reconstruct SELLs with exact original position and decision provenance.

    A historical EOD exit suggestion or earlier bid crossing is not a proof
    that an executed SELL was caused by that trigger. Only the signed,
    individually linked decision chain may enter the fully matched set.
    """
    from .gemini_historical_sell_gate_audit import check_exit_trace
    exits = recalculate_exit_signals(data, generated, evidence)
    matched = []
    unexplained = []
    source_rationales = []
    cursors = {
        (label, horizon): PositionCycleCursor(evidence, label, horizon)
        for label in ("baseline", "gemini")
        for horizon in ("intraday", "swing", "positional")
    }
    for label in ("baseline", "gemini"):
        for row in evidence.validated_fills(label):
            if row["side"] != "SELL":
                continue
            when = clock(row["timestamp"])
            holding = cursors[(label, row["horizon"])].before(when).get(row["ticker"])
            if holding is None or holding["quantity"] < row["quantity"]:
                fail("SELL_HAS_NO_PRE_EXECUTION_POSITION_CYCLE")
            if row["horizon"] == "intraday":
                rationale = _intraday_exit_rationale(
                    data, generated, evidence, label, row,
                    cursors[(label, "intraday")])
                if rationale is not None:
                    exits[label]["intraday"].append(rationale)
            candidates = [
                source for source in exits[label][row["horizon"]]
                if source["ticker"] == row["ticker"]
                and clock(source["decision_at"]) <= when
                and (
                    (source["earliest_execution_session"] ==
                     "NEXT_VERIFIED_NSE_CASH_SESSION"
                     and date.fromisoformat(source["signal_session"]) < when.date())
                    or source["earliest_execution_session"] == when.date().isoformat())
            ]
            metadata = {
                "profile": label, "horizon": row["horizon"],
                "ticker": row["ticker"], "fill_id": row["fill_id"],
            }
            if candidates:
                latest = max(candidates, key=lambda x: x["decision_at"])
                source_rationales.append({
                    **metadata, "source": latest["source"],
                    "reason": latest["reason"],
                    "source_signal_date": latest["signal_session"],
                })
            entry = _entry_source(generated, label, row["horizon"], holding)
            proof = check_exit_trace(data, row, label, holding, candidates,
                                     entry_signal=entry)
            if proof["status"] == "SIGNED_ORIGINAL_EXIT_CHAIN_RECONSTRUCTED":
                matched.append({**metadata, "original_exit_proof": proof,
                                "source_signature_verified": True,
                                "full_broker_order_execution_independently_verified": False})
            else:
                unexplained.append({
                    **metadata, "reason": proof["status"],
                    "has_possible_independent_source_rationale": bool(candidates),
                    "source_signature_verified": False,
                })
    return {
        "status": ("ALL_SELL_DECISION_CHAINS_RECONSTRUCTED"
                   if not unexplained else
                   "INCOMPLETE_INDEPENDENT_SELL_CAUSALITY"),
        "matched": matched,
        "unverified": unexplained,
        "source_rationale_only_not_order_causality": source_rationales,
        "exit_research": exits,
        "does_not_prove_order_execution": True,
    }
