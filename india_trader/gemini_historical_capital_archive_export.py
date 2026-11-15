"""Build unsigned capital-event archive candidates from original paper journals.

The output is not trusted until an independent reviewer checks the original
issuer bytes and signs the F10 manifest using an external trust anchor.
No broker/network calls, synthetic order fills, account writes or signing key.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from hashlib import sha256
import json
import os

from .core import IST
from .gemini_point3_provenance import canonical, digest, safe_path, clock
from .gemini_stage5_replay import HORIZONS, VERSIONS


class CapitalExportError(ValueError):
    pass


def deny(code):
    raise CapitalExportError(code)


def _paper_state(root, rel, label, horizon):
    path = safe_path(root, rel)
    raw = path.read_bytes()
    try:
        state = json.loads(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise CapitalExportError("ORIGINAL_PAPER_LEDGER_INVALID_JSON") from exc
    if (not isinstance(state,dict) or state.get("mode")!="PAPER_ONLY" or
            state.get("orders_possible") is not False or
            state.get("active_strategy_version") != VERSIONS[label][horizon] or
            not isinstance(state.get("orders"),list) or
            not isinstance(state.get("events"),list)):
        deny("NOT_AN_ACTUAL_INDEPENDENT_PAPER_PROFILE_LEDGER")
    orders={}
    for row in state["orders"]:
        if (not isinstance(row,dict) or not isinstance(row.get("id"),str)
                or row["id"] in orders):
            deny("DUPLICATE_OR_MALFORMED_ORIGINAL_ORDER")
        orders[row["id"]]=row
    return state,orders,sha256(raw).hexdigest()


def _original_to_event(label,horizon,source_hash,index,event,order):
    kind=event.get("kind")
    side=order.get("side")
    derived={}
    if kind=="SUBMITTED" and side=="BUY":
        frozen=event.get("stage5_original_order_reservation")
        if (not isinstance(frozen,dict) or digest(frozen) != event.get(
                "stage5_original_order_reservation_sha256")):
            deny("ORIGINAL_BUY_SUBMISSION_RESERVATION_NOT_CAPTURED")
        if frozen.get("max_fill_price_inr") is None or frozen.get("sector") is None:
            deny("ORIGINAL_BUY_SUBMISSION_PRICE_OR_SECTOR_UNKNOWN")
        derived={
            "kind":"PLACE","quantity":event.get("quantity"),
            "sector":frozen["sector"],
            "limit_price_inr":frozen["max_fill_price_inr"],
            "reserve_inr":frozen["reserved_inr"],
        }
    elif kind=="CANCELLED" and side=="BUY":
        frozen=event.get("stage5_original_cancelled_reservation")
        if (not isinstance(frozen,dict) or digest(frozen) != event.get(
                "stage5_original_cancelled_reservation_sha256")):
            deny("ORIGINAL_CANCELLATION_RELEASE_NOT_CAPTURED")
        derived={
            "kind":"CANCEL", "reason":frozen["reason"],
            "released_inr":frozen["released_inr"],
        }
    elif kind=="SIMULATED_FILL":
        if side=="BUY":
            snap=event.get("stage5_reservation_snapshot")
            if (not isinstance(snap,dict) or digest(snap) != event.get(
                    "stage5_reservation_snapshot_sha256")):
                deny("ORIGINAL_BUY_FILL_RESERVATION_NOT_CAPTURED")
            derived={
                "kind":"BUY_FILL",
                "fill_id":label+"|"+horizon+"|"+order["id"]+"|"+str(index),
                "quantity":event.get("quantity"),
                "remaining_reserved_inr":snap["own_remaining_after_fill_inr"],
            }
        elif side=="SELL":
            snap=event.get("stage5_original_pre_sell_policy")
            if (not isinstance(snap,dict) or digest(snap) != event.get(
                    "stage5_original_pre_sell_policy_sha256")):
                deny("ORIGINAL_PRESELL_POLICY_CONTEXT_NOT_CAPTURED")
            derived={
                "kind":"SELL_FILL",
                "fill_id":label+"|"+horizon+"|"+order["id"]+"|"+str(index),
                "quantity":event.get("quantity"),
            }
        else:
            deny("UNKNOWN_ORIGINAL_PAPER_ORDER_SIDE")
    elif kind=="AMENDED" and side=="BUY":
        frozen=event.get("stage5_original_amended_reservation")
        if (not isinstance(frozen,dict) or digest(frozen) != event.get(
                "stage5_original_amended_reservation_sha256") or
                frozen.get("order_id") != order["id"]):
            deny("ORIGINAL_BUY_AMEND_REQUIRES_EXPLICIT_SNAPSHOT")
        derived={
            "kind":"AMEND",
            "quantity_remaining":frozen["remaining_quantity"],
            "limit_price_inr":frozen["max_fill_price_inr"],
            "reserve_inr":frozen["reserved_inr"],
        }
    elif kind=="EXPIRED" and side=="BUY":
        frozen=event.get("stage5_original_cancelled_reservation")
        if (not isinstance(frozen,dict) or digest(frozen) != event.get(
                "stage5_original_cancelled_reservation_sha256")):
            deny("ORIGINAL_BUY_EXPIRY_REQUIRES_EXPLICIT_RELEASE_SNAPSHOT")
        derived={
            "kind":"EXPIRE", "reason":frozen["reason"],
            "released_inr":frozen["released_inr"],
        }
    elif kind=="REJECTED" and side=="BUY":
        reasons=event.get("reasons")
        if (not isinstance(reasons,list) or not reasons or
                any(not isinstance(x,str) or not x for x in reasons) or
                order.get("reserved_inr") not in (0,0.0,"0","0.00")):
            deny("REJECTED_PAPER_BUY_WITH_UNVERIFIED_ZERO_RESERVATION")
        derived={"kind":"REJECT","reason":";".join(reasons),
                 "released_inr":0}
    else:
        # Informational ENTRY_INVALIDATED and non-reserving SELL SUBMITTED
        # events are not booked BUY cash events.
        return None
    return {
        "at":event["at"],"profile":label,"horizon":horizon,
        "ticker":event["ticker"],
        "order_id":label+"|"+horizon+"|"+order["id"],
        "original_packet_sha256":source_hash,
        "source_event_index":index,
        "source_event_sha256":digest(event),
        **derived,
    }


def export_candidates(root, spec):
    """Return six unsigned normalized source documents and raw receipt hashes.

    A cross-ledger same-second ordering cannot be independently determined
    from six separate account files. Reject ambiguity instead of sorting to
    produce an invented causal sequence.
    """
    root=Path(root).expanduser().absolute().resolve()
    if (not isinstance(spec,dict) or set(spec)!={"schema","mode","accounts"} or
            spec["schema"]!=1 or spec["mode"]!="PAPER_ONLY" or
            not isinstance(spec["accounts"],dict) or
            set(spec["accounts"])!=set(VERSIONS)):
        deny("SIX_ORIGINAL_PAPER_JOURNAL_PATHS_REQUIRED")
    # Reject cross-account source reuse before opening any of the files.
    all_paths=[]
    for label in VERSIONS:
        account=spec["accounts"][label]
        if not isinstance(account,dict) or set(account)!=set(HORIZONS):
            deny("THREE_ACTUAL_ORIGINAL_LEDGER_PATHS_PER_PROFILE_REQUIRED")
        all_paths.extend(account[horizon] for horizon in HORIZONS)
    if len(set(all_paths))!=len(all_paths):
        deny("SAME_PAPER_LEDGER_REUSED_FOR_TWO_PROFILES")
    candidates={}
    timeline={}
    used_paths=set()
    for label in VERSIONS:
        account=spec["accounts"][label]
        if not isinstance(account,dict) or set(account)!=set(HORIZONS):
            deny("THREE_ACTUAL_ORIGINAL_LEDGER_PATHS_PER_PROFILE_REQUIRED")
        timeline[label]=[]
        for horizon in HORIZONS:
            rel=account[horizon]
            if rel in used_paths:
                deny("SAME_PAPER_LEDGER_REUSED_FOR_TWO_PROFILES")
            used_paths.add(rel)
            state,orders,original_hash=_paper_state(root,rel,label,horizon)
            raw_rows=[]
            previous_time=None
            for index,event in enumerate(state["events"]):
                if not isinstance(event,dict) or not isinstance(event.get("at"),str):
                    deny("INVALID_ORIGINAL_SOURCE_EVENT_TIMESTAMP")
                current=clock(event["at"])
                if previous_time is not None and current<previous_time:
                    deny("ORIGINAL_PAPER_JOURNAL_OUT_OF_ORDER")
                previous_time=current
                order=orders.get(event.get("order_id"))
                if order is None:
                    if event.get("kind")=="ENTRY_INVALIDATED":
                        continue
                    deny("ORIGINAL_EVENT_HAS_NO_PAPER_ORDER")
                normalized=_original_to_event(
                    label,horizon,original_hash,index,event,order)
                if normalized is not None:
                    raw_rows.append(normalized)
                    timeline[label].append((current,horizon,index,normalized))
            candidates[(label,horizon)]={
                "original_raw_path":rel,
                "original_raw_sha256":original_hash,
                "raw_rows":raw_rows,
            }
    output={}
    for label in VERSIONS:
        records=sorted(timeline[label],key=lambda x:(x[0],x[1],x[2]))
        by_instant=defaultdict(set)
        for at,horizon,_,_ in records:
            by_instant[at].add(horizon)
        if any(len(sleeves)>1 for sleeves in by_instant.values()):
            deny("CROSS_SLEEVE_SAME_TIMESTAMP_SOURCE_ORDER_UNPROVABLE")
        previous_hash="0"*64
        for seq,(_,horizon,_,row) in enumerate(records,1):
            row["seq"]=seq
            row["event_id"]=label+"|"+str(seq)
            row["previous_event_sha256"]=previous_hash
            previous_hash=digest(row)
    for (label,horizon), details in candidates.items():
        sessions={}
        for event in details["raw_rows"]:
            day=clock(event["at"]).date().isoformat()
            sessions.setdefault(day,{}).setdefault(
                label+"|"+horizon,[]).append(event)
        output[(label,horizon)]={
            "raw_source_sha256":details["original_raw_sha256"],
            "raw_source_path":details["original_raw_path"],
            "normalized":{
                "schema":1,"kind":"CAPITAL_EVENT_TRACE","sessions":sessions,
            },
        }
    return output


def main(argv=None):
    parser=argparse.ArgumentParser(
        description="Prepare unsigned original paper reservation archives")
    parser.add_argument("--root",required=True)
    parser.add_argument("--spec",required=True)
    parser.add_argument("--output-dir",required=True)
    args=parser.parse_args(argv)
    root=Path(args.root).expanduser().absolute().resolve()
    spec_path=Path(args.spec).expanduser().absolute()
    if not spec_path.is_file() or spec_path.is_symlink():
        deny("SIX_ACCOUNT_SOURCE_MANIFEST_MISSING_OR_SYMLINKED")
    spec=json.loads(spec_path.read_text(encoding="utf8"))
    candidates=export_candidates(root,spec)
    destination=Path(args.output_dir).expanduser().absolute()
    if destination.exists() or root == destination:
        deny("OUTPUT_EXISTS_OR_WOULD_REPLACE_SOURCE_ARCHIVE")
    # Refuse partial creation if a file cannot be written. The caller
    # chooses a NEW private path; nothing in source ledgers is touched.
    destination.mkdir(mode=0o700,parents=False)
    summary={}
    for (label,horizon),item in sorted(candidates.items()):
        path=destination/(label+"-"+horizon+"-capital.json")
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,"wb") as writer:
            writer.write(canonical(item["normalized"]))
        summary[label+"|"+horizon]={
            "path":str(path),
            "normalized_sha256":sha256(path.read_bytes()).hexdigest(),
            "original_raw_sha256":item["raw_source_sha256"],
            "original_raw_path":item["raw_source_path"],
        }
    print(json.dumps({
        "status":"UNSIGNED_ORIGINAL_PAPER_TRACE_CANDIDATES_REVIEW_REQUIRED",
        "files":summary,
        "signed_or_independently_authenticated":False,
    },sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
