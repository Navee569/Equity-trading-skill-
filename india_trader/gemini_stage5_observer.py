"""Stage 5 read-only observer for parallel baseline/Gemini PAPER simulations.

Observation is not an activation command. Both profiles must run as separate
independent simulations, each with its own explicitly allocated sleeves.
Never join their cash as one funded live account or infer absent fills.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import json

from .core import IST
from .gemini_costs_stage5 import D, rup
from .strategy_contracts import LEGACY, CANDIDATES
from .gemini_stage5_monthly_proof import validate as validate_months, MonthlyProofError

TARGETS = {"intraday": 100, "swing": 40, "positional": 3}
VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
HORIZONS = ("intraday", "swing", "positional")


class ObservationError(ValueError):
    pass


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(value).astimezone(IST)
        if datetime.fromisoformat(value).utcoffset() is not None:
            return stamp
    except (TypeError, ValueError):
        pass
    raise ObservationError("UNVERIFIED_OBSERVATION_TIMESTAMP")


def _account(row, version, amount, horizon, as_of=None):
    if not isinstance(row, dict) or row.get("mode") != "PAPER_ONLY" or (
            row.get("orders_possible") is not False or
            row.get("active_strategy_version") != version):
        raise ObservationError("PAPER_OR_STRATEGY_VERSION_MISMATCH")
    if rup(D(row.get("initial_capital_inr"))) != rup(amount):
        raise ObservationError("INDEPENDENT_SLEEVE_CAPITAL_CHANGED")
    if not isinstance(row.get("positions"), list) or not isinstance(row.get("trades"), list):
        raise ObservationError("MISSING_PAPER_POSITION_OR_TRADE_EVIDENCE")
    if not isinstance(row.get("last_marks"), dict):
        raise ObservationError("MISSING_LIVE_MARK_STATE")
    cash = D(row.get("cash_inr"))
    if cash < 0:
        raise ObservationError("NEGATIVE_PAPER_CASH")
    holdings = Decimal(0)
    sector_exposure = defaultdict(Decimal)
    for position in row["positions"]:
        if position.get("strategy_version") not in (version,):
            # Historical positions with their own legitimate policy versions
            # stay visible and sellable, but are not relabelled on transition.
            if position.get("strategy_version") != LEGACY[horizon]:
                raise ObservationError("UNKNOWN_HISTORICAL_POSITION_VERSION")
        ticker, qty = position.get("ticker"), position.get("quantity")
        if type(qty) is not int or qty < 1 or ticker not in row["last_marks"]:
            raise ObservationError("MISSING_POSITION_MARK")
        mark = D(row["last_marks"][ticker]["price_inr"])
        if mark <= 0:
            raise ObservationError("INVALID_PAPER_MARK")
        value = mark*qty
        holdings += value
        sector = position.get("sector")
        if not isinstance(sector, str) or len(sector) < 2:
            raise ObservationError("UNKNOWN_SECTOR_IN_PAPER_SNAPSHOT")
        sector_exposure[sector] += value
    net = rup(cash + holdings)
    closed = 0
    total_net = Decimal(0)
    historical_total_net = Decimal(0)
    legacy_closed_trades = 0
    fast = []
    fast_details = []
    unknown_holding_duration = []
    unverified_completion = []
    completed_cycles = 0
    for trade in row["trades"]:
        if not isinstance(trade, dict):
            raise ObservationError("BAD_CLOSED_TRADE")
        if "closed_at" not in trade or "net_pnl_inr" not in trade:
            raise ObservationError("INCOMPLETE_TRADE_EVIDENCE")
        result = D(trade["net_pnl_inr"])
        historical_total_net += result
        identity = trade.get("strategy_version", LEGACY[horizon])
        if identity != version:
            if identity != LEGACY[horizon]:
                raise ObservationError("UNRECOGNIZED_CLOSED_TRADE_PROFILE")
            legacy_closed_trades += 1
            continue
        closed += 1
        total_net += result
        remaining = trade.get("remaining_shares_after_exit")
        if type(remaining) is int and remaining >= 0:
            if remaining == 0:
                completed_cycles += 1
        else:
            # Historical rows are SELL fragments, not necessarily finished
            # flat-to-flat trades. They must not count towards sample gates.
            unverified_completion.append(trade.get("ticker", "UNKNOWN"))
        opened = trade.get("opened_at")
        source = trade.get("source_strategy")
        if source is not None and source != horizon:
            raise ObservationError("CLOSED_TRADE_ACCOUNT_STRATEGY_MISMATCH")
        if opened is not None:
            seconds = (_stamp(trade["closed_at"]) -
                       _stamp(opened)).total_seconds()
            if seconds < 0:
                raise ObservationError("TRADING_TIME_REVERSED")
            recorded_duration = trade.get("holding_duration_seconds")
            if recorded_duration is not None and (
                    abs(D(recorded_duration) - Decimal(str(seconds))) >
                    Decimal("0.000001")):
                raise ObservationError("RECORDED_TRADE_HOLDING_DURATION_CONFLICT")
            if trade.get("holding_duration_verified") is True and (
                    recorded_duration is None):
                raise ObservationError("MISSING_VERIFIED_TRADE_DURATION")
            if seconds <= 120 and horizon in ("swing", "positional"):
                fast.append(trade.get("ticker", "UNKNOWN"))
                fast_details.append({
                    "ticker":trade.get("ticker", "UNKNOWN"),
                    "holding_duration_seconds":seconds,
                    "exit_reason":trade.get("reason"),
                    "exit_order_id":trade.get("exit_order_id"),
                    "remaining_shares_after_exit":remaining,
                    "original_position_open_verified":True,
                })
        elif horizon in ("swing", "positional"):
            unknown_holding_duration.append(trade.get("ticker", "UNKNOWN"))
    month_proofs = None
    if horizon == "positional":
        proof_rows = row.get("monthly_review_evidence")
        if proof_rows is not None:
            try:
                month_proofs = validate_months(
                    proof_rows,
                    "baseline" if version == LEGACY["positional"] else "gemini",
                    as_of)
            except MonthlyProofError as exc:
                raise ObservationError(
                    "INVALID_SOURCE_BATCH_MONTHLY_REVIEW_RECEIPT") from exc
    return {"cash_inr":float(rup(cash)), "marked_equity_inr":float(net),
            "open_positions":len(row["positions"]), "closed_trades":closed,
            "completed_flat_to_flat_trades_with_proof":completed_cycles,
            "unverifiable_closed_trade_completion":unverified_completion,
            "completed_positional_review_months":month_proofs,
            "closed_net_pnl_inr":float(rup(total_net)),
            "historical_all_versions_net_pnl_inr":float(rup(historical_total_net)),
            "legacy_closed_trades_excluded_from_candidate_sample":legacy_closed_trades,
            # A SELL fragment is not one completed round trip. Until an
            # entire lifecycle of partial exits is proved, do not publish
            # fill-average P&L under the label "net expectancy per trade".
            "net_expectancy_inr":(
                float(rup(total_net/completed_cycles))
                if completed_cycles and completed_cycles==closed else None),
            "sell_fill_average_net_inr":(
                float(rup(total_net/closed)) if closed else None),
            "sector_exposure_inr": {k:float(rup(v)) for k,v in sector_exposure.items()},
            "suspicious_sub_two_minute_overnight_exits": fast,
            "suspicious_sub_two_minute_exit_details": fast_details,
            "unverifiable_holding_period_trades": unknown_holding_duration}


def observe(record):
    """Summarize snapshots without creating orders or changing any ledger."""
    if record is None:
        return {"status":"WAITING_FOR_PARALLEL_PAPER_OBSERVATIONS",
                "mode":"PAPER_ONLY", "sample_gates":TARGETS}
    if not isinstance(record, dict) or record.get("mode") != "PAPER_ONLY":
        raise ObservationError("NON_PAPER_OBSERVATION")
    sleeves = record.get("sleeves_inr")
    if not isinstance(sleeves, dict) or set(sleeves) != set(HORIZONS):
        raise ObservationError("MISSING_SLEEVE_ALLOCATION")
    if any(D(v) <= 0 for v in sleeves.values()):
        raise ObservationError("INVALID_SLEEVE_ALLOCATION")
    total = rup(sum((D(v) for v in sleeves.values()), Decimal(0)))
    if total != rup(D(record.get("capital_inr"))):
        raise ObservationError("UNALLOCATED_OR_DOUBLE_SPENT_PAPER_CAPITAL")
    observations = record.get("observations")
    if not isinstance(observations, list) or not observations:
        return {"status":"WAITING_FOR_PARALLEL_PAPER_OBSERVATIONS",
                "mode":"PAPER_ONLY", "sample_gates":TARGETS}
    capture = _stamp(record["captured_at"])
    previous = None
    series = []
    for point in observations:
        at = _stamp(point["as_of"])
        if at > capture:
            raise ObservationError("FUTURE_DATED_PAPER_SNAPSHOT")
        if previous is not None and at <= previous:
            raise ObservationError("NONCHRONOLOGICAL_OBSERVATION")
        previous = at
        batch = point.get("profiles")
        if not isinstance(batch, dict) or set(batch) != set(VERSIONS):
            raise ObservationError("MISSING_PARALLEL_PROFILE")
        summary = {}
        for label, expected in VERSIONS.items():
            accounts = batch[label]
            if not isinstance(accounts, dict) or set(accounts) != set(HORIZONS):
                raise ObservationError("MISSING_PARALLEL_SLEEVE")
            summary[label] = {
                h:_account(accounts[h], expected[h], D(sleeves[h]), h,
                           at.isoformat())
                for h in HORIZONS}
        series.append({"as_of":at.isoformat(),"profiles":summary})
    # A completed historical monthly review cannot disappear during a
    # later append-only observation. A source batch-truncation or replacement
    # must be reported rather than silently resetting milestone progress.
    for label in VERSIONS:
        previously=set()
        for point in series:
            months=point["profiles"][label]["positional"][
                "completed_positional_review_months"]
            if months is None:
                continue
            if not previously.issubset(set(months)):
                raise ObservationError("COMPLETED_MONTHLY_REVIEW_HISTORY_REGRESSED")
            previously=set(months)
    current = series[-1]["profiles"]
    if "monthly_rebalances" in record:
        declared=record["monthly_rebalances"]
        if (not isinstance(declared, dict) or
                set(declared)!=set(VERSIONS) or
                any(declared[label] !=
                    current[label]["positional"]["completed_positional_review_months"]
                    for label in VERSIONS)):
            raise ObservationError(
                "MONTHLY_REBALANCE_SUMMARY_NOT_DERIVED_FROM_SOURCE_BATCHES")
    progress = {}
    for label in VERSIONS:
        progress[label] = {}
        for horizon in HORIZONS:
            result=current[label][horizon]
            n=result["completed_flat_to_flat_trades_with_proof"]
            proof=result["completed_positional_review_months"]
            months=len(proof) if proof is not None else None
            progress[label][horizon]={
                "count":months if horizon=="positional" else n,
                "target":TARGETS[horizon],
                "sample_gate_met":(
                    months is not None and months>=TARGETS[horizon]
                    if horizon=="positional" else n>=TARGETS[horizon]),
                "observation_basis":(
                    "GEMINI_COMPLETED_MONTHLY_BATCHES"
                    if horizon=="positional" and label=="gemini" else
                    "BASELINE_DISTINCT_MONTHS_WITH_COMPLETED_WEEKLY_BATCH"
                    if horizon=="positional" else
                    "COMPLETE_FLAT_TO_FLAT_PAPER_POSITION_CYCLES"),
                "sell_fill_rows_observed":result["closed_trades"],
                "equity_inr":result["marked_equity_inr"],
                "remark":("NO_INDEPENDENT_SOURCE_PROOF_FOR_POS_MILESTONE"
                          if horizon=="positional" and months is None else
                          "SAMPLE_SIZE_ONLY_NOT_PROFIT_CERTIFICATION")}
    return {"status":"OBSERVED_PAPER_SNAPSHOTS_NOT_STATISTICALLY_ACCEPTED",
            "mode":"PAPER_ONLY", "separate_parallel_simulations":True,
            "shared_live_capital_claim":False,
            "capital_per_profile_inr":float(total),
            "profiles":current,
            "sample_progress":progress,
            "observations":len(series), "last_observed_at":series[-1]["as_of"],
            "warnings":["NO_DEPLOYMENT_OR_AUTOMATIC_ACTIVATION",
                        "SOURCE_MARKS_AND_BROKER_FILLS_REQUIRE_CODEX_PROOF",
                        "PAPER_OBSERVATION_IS_NOT_FINANCIAL_EDGE"]}


def main(argv=None):
    import argparse
    cli=argparse.ArgumentParser(description="Read-only Stage 5 paper observer")
    cli.add_argument("--snapshots", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    opts=cli.parse_args(argv)
    if opts.snapshots.resolve()==opts.output.resolve() or opts.output.exists():
        raise ObservationError("REFUSE_OVERWRITE_OBSERVATION_OR_SOURCE")
    record=json.loads(opts.snapshots.read_text(encoding="utf8"))
    opts.output.write_text(json.dumps(observe(record), indent=2, sort_keys=True)+"\n",
                           encoding="utf8")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
