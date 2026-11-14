"""Stage 5: non-destructive fee reconciliation for existing paper ledgers.

No paper balances, cost_policy_version, historical events, strategy settings
or broker state are changed. Produces a deterministic *hypothetical* 2026
Upstox fee comparison, suitable for later operator contract-note review.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import argparse
import hashlib
import json
import os
import stat

from .gemini_costs_stage5 import (
    POLICY, CostEvidenceError, D, rup, apply_fill, book_digest)
from .strategy_contracts import LEGACY, CANDIDATES

HORIZONS = ("intraday", "swing", "positional")
FEE_KEYS = ("brokerage_inr", "stt_inr", "exchange_inr", "sebi_inr",
            "ipft_inr", "stamp_inr", "dp_inr", "gst_inr", "total_inr")


class FeeReconciliationError(ValueError):
    pass


def _read_private_json(path):
    source=Path(path).expanduser()
    if not source.is_absolute() or any(p.is_symlink() for p in (source,*source.parents)):
        raise FeeReconciliationError("ABSOLUTE_NON_SYMLINK_SOURCE_REQUIRED")
    try:
        before=source.stat()
        if not stat.S_ISREG(before.st_mode) or not 0<before.st_size<=8000000:
            raise FeeReconciliationError("INVALID_LEDGER_FILE_SIZE_OR_TYPE")
        raw=source.read_bytes()
        after=source.stat()
        if (len(raw)!=before.st_size or
                (before.st_mtime_ns,before.st_ino,before.st_size)!=
                (after.st_mtime_ns,after.st_ino,after.st_size)):
            raise FeeReconciliationError("LEDGER_CHANGED_DURING_READ")
        value=json.loads(raw.decode("utf8"))
    except (OSError,ValueError,UnicodeError) as exc:
        raise FeeReconciliationError("LEDGER_FILE_INVALID_OR_UNREADABLE") from exc
    return value,hashlib.sha256(raw).hexdigest()


def _replay_one(state, horizon):
    if (not isinstance(state,dict) or state.get("mode")!="PAPER_ONLY" or
            state.get("orders_possible") is not False or
            not isinstance(state.get("orders"),list) or
            not isinstance(state.get("events"),list)):
        raise FeeReconciliationError("NON_PAPER_OR_INCOMPLETE_ACCOUNT")
    if horizon=="intraday":
        if state.get("account_kind")=="OVERNIGHT_PAPER":
            raise FeeReconciliationError("CROSS_HORIZON_LEDGER")
    elif (state.get("account_kind")!="OVERNIGHT_PAPER" or
          state.get("overnight_strategy")!=horizon):
        raise FeeReconciliationError("CROSS_HORIZON_LEDGER")
    versions={LEGACY[horizon],CANDIDATES[horizon]}
    orders={}
    for order in state["orders"]:
        if (not isinstance(order,dict) or
                not isinstance(order.get("id"),str) or
                order["id"] in orders):
            raise FeeReconciliationError("INVALID_OR_DUPLICATE_ORDER")
        orders[order["id"]]=order
    stream=[]
    for index,event in enumerate(state["events"]):
        if not isinstance(event,dict) or event.get("kind")!="SIMULATED_FILL":
            continue
        order=orders.get(event.get("order_id"))
        if order is None or order.get("strategy_version",LEGACY[horizon]) not in versions:
            raise FeeReconciliationError("UNLINKED_OR_UNKNOWN_VERSIONED_FILL")
        if (event.get("ticker")!=order.get("ticker") or
                order.get("side") not in ("BUY","SELL") or
                not isinstance(event.get("at"),str)):
            raise FeeReconciliationError("FILL_IDENTITY_OR_CLOCK_MISMATCH")
        fill={
            "fill_id":horizon+"|"+str(index)+"|"+event["order_id"],
            "order_id":horizon+"|"+order["id"],
            "ticker":order["ticker"],
            "product":"I" if horizon=="intraday" else "D",
            "side":order["side"],"timestamp":event["at"],
            "quantity":event["quantity"],
            "price_inr":event["fill_price_inr"],
        }
        try:
            # Validate old effective date inside the same cost engine.
            from datetime import datetime
            when=datetime.fromisoformat(event["at"])
            if when.tzinfo is None or when.utcoffset() is None:
                raise ValueError("naive timestamp")
        except (ValueError,TypeError) as exc:
            raise FeeReconciliationError("UNVERIFIED_EVENT_TIMESTAMP") from exc
        stream.append({"fill":fill,
                       "legacy_fee_inr":event.get("fee_inr"),
                       "legacy_components":event.get("charges",{}),
                       "cost_policy_version":event.get("cost_policy_version",
                           "historical-record-cost-policy-unlabelled"),
                       "historical_order_version":order.get("strategy_version",
                           LEGACY[horizon])})
    return stream


def compare_ledgers(states):
    if not isinstance(states,dict) or set(states)!=set(HORIZONS):
        raise FeeReconciliationError("THREE_PAPER_HORIZON_LEDGERS_REQUIRED")
    streams=[]
    for horizon in HORIZONS:
        streams.extend(_replay_one(states[horizon],horizon))
    streams.sort(key=lambda r:(
        r["fill"]["timestamp"],
        0 if r["fill"]["side"]=="SELL" else 1,
        r["fill"]["order_id"],r["fill"]["fill_id"]))
    book=[]
    original=Decimal(0)
    per_horizon={}
    for horizon in HORIZONS:
        per_horizon[horizon]={"original_fees_inr":Decimal(0),
                             "counterfactual_fees_inr":Decimal(0),
                             "fills":0}
    for event in streams:
        fill=event["fill"]
        horizon=fill["order_id"].split("|",1)[0]
        previous=D(event["legacy_fee_inr"])
        if previous<0:
            raise FeeReconciliationError("INVALID_BOOKED_HISTORICAL_FEE")
        from datetime import datetime
        is_older=datetime.fromisoformat(fill["timestamp"]).date()<date(2026,3,1)
        book, components, added=apply_fill(book,fill,counterfactual=is_older)
        if not added:
            raise FeeReconciliationError("DUPLICATE_HISTORICAL_FILL_ID")
        new=D(components["total_inr"])
        original+=previous
        record=per_horizon[horizon]
        record["original_fees_inr"]+=previous
        record["counterfactual_fees_inr"]+=new
        record["fills"]+=1
    count=sum(p["fills"] for p in per_horizon.values())
    if count!=len(book):
        raise FeeReconciliationError("FEE_REPLAY_MISSING_FILL")
    new_total=sum((D(item["charges"]["total_inr"]) for item in book),Decimal(0))
    return {"status":"READ_ONLY_HISTORICAL_FEE_COMPARISON_NOT_REBOOKED",
            "mode":"PAPER_ONLY", "cost_policy_comparator":POLICY,
            "tariff_basis":"AS_IF_2026_03_PUBLIC_SCHEDULE",
            "account_contract_note_verified":False,
            "historical_ledger_policy_preserved":True,
            "historical_total_fees_inr":float(rup(original)),
            "counterfactual_total_fees_inr":float(rup(new_total)),
            "difference_inr":float(rup(new_total-original)),
            "by_horizon":{h:{k:float(rup(v)) if k!="fills" else v
                             for k,v in p.items()}
                          for h,p in per_horizon.items()},
            "fill_count":len(book),
            "fee_book_sha256":book_digest(book),
            "warnings":["PAST_LEDGER_WAS_NOT_MUTATED",
                        "ACCOUNT_SPECIFIC_UPSTOX_TARIFF_NOT_RECONCILED",
                        "HISTORICAL_2026_TARIFF_COUNTERFACTUAL_ON_OLDER_TRADES"]}


def main(argv=None):
    parser=argparse.ArgumentParser(description="Read-only old-vs-versioned 2026 fees")
    parser.add_argument("--manifest",type=Path,required=True,
                        help="private mapping of intraday/swing/positional ledger file paths")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args(argv)
    if not args.manifest.is_file() or args.manifest.is_symlink():
        raise FeeReconciliationError("INVALID_MANIFEST_FILE")
    manifest=json.loads(args.manifest.read_text(encoding="utf8"))
    if not isinstance(manifest,dict) or set(manifest)!=set(HORIZONS):
        raise FeeReconciliationError("THREE_LEDGER_PATH_MANIFEST_REQUIRED")
    locations=[str(Path(x).resolve()) for x in manifest.values()]
    if (len(set(locations))!=3 or args.output.exists() or
            args.output.resolve() in [args.manifest.resolve(),*map(Path,locations)]):
        raise FeeReconciliationError("REFUSE_SHARED_LEDGER_OR_OVERWRITE")
    states={}
    fingerprints={}
    for key,path in manifest.items():
        states[key],fingerprints[key]=_read_private_json(path)
    comparison=compare_ledgers(states)
    comparison["original_ledger_sha256"]=fingerprints
    fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as writer:
        writer.write(json.dumps(comparison,indent=2,sort_keys=True)+"\n")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
