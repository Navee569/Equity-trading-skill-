"""Stage 5: convert actual paper fill journals and archived Level-1 evidence.

Do not generate a historical order, choose a trading signal, invent a quote,
or authorize a broker fill here. This is ONLY an evidence preparation layer
for gemini_stage5_replay, which audits the resulting chronological ledger.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import argparse
import hashlib
import json
import os

from .gemini_stage5_replay import Evidence, ReplayError
from .strategy_contracts import LEGACY, CANDIDATES
from .core import IST

HORIZONS=("intraday","swing","positional")
VERSIONS={"baseline":LEGACY, "gemini":CANDIDATES}


class EvidenceBuildError(ValueError):
    pass


def _time(raw):
    try:
        obj=datetime.fromisoformat(raw)
        if obj.tzinfo is not None and obj.utcoffset() is not None:
            return obj.astimezone(IST)
    except (ValueError,TypeError):
        pass
    raise EvidenceBuildError("UNVERIFIED_OR_NAIVE_TIMESTAMP")


def _hash_doc(doc):
    data=json.dumps(doc,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf8")
    return hashlib.sha256(data).hexdigest()


def _event_fills(state, label, horizon, receipts):
    if (not isinstance(state,dict) or state.get("mode")!="PAPER_ONLY" or
            state.get("orders_possible") is not False or
            state.get("active_strategy_version")!=VERSIONS[label][horizon] or
            not isinstance(state.get("orders"),list) or
            not isinstance(state.get("events"),list) or
            not isinstance(receipts,dict)):
        raise EvidenceBuildError("INCONSISTENT_SIX_PAPER_LEDGER_SNAPSHOT")
    orders={}
    for order in state["orders"]:
        if not isinstance(order,dict) or not isinstance(order.get("id"),str) or (
                order["id"] in orders):
            raise EvidenceBuildError("DUPLICATE_OR_INVALID_ORDER_ID")
        orders[order["id"]]=order
    result=[]
    used=set()
    for index,event in enumerate(state["events"]):
        if not isinstance(event,dict) or event.get("kind")!="SIMULATED_FILL":
            continue
        order=orders.get(event.get("order_id"))
        if order is None:
            raise EvidenceBuildError("FILL_WITH_NO_ORIGINAL_PAPER_ORDER")
        if order.get("side") not in ("BUY","SELL") or (
                order.get("ticker")!=event.get("ticker")):
            raise EvidenceBuildError("FILL_ORDER_IDENTITY_MISMATCH")
        version=order.get("strategy_version",LEGACY[horizon])
        if version!=VERSIONS[label][horizon]:
            # Old-version protective fills in a switched account may exist.
            # Do not attribute them to the new strategy; a full fair replay
            # needs all exposure nonetheless and must be built separately.
            raise EvidenceBuildError("MIXED_HISTORICAL_PROFILE_EXPOSURE")
        timestamp=_time(event["at"])
        order_key=order["id"]
        proof=receipts.get(order_key)
        if not isinstance(proof,dict):
            raise EvidenceBuildError("MISSING_ORDER_SOURCE_AND_LEVEL1_RECEIPT")
        if (not isinstance(proof.get("fills"),list) or
                proof.get("order_id")!=order_key or
                proof.get("strategy_version")!=version):
            raise EvidenceBuildError("RECEIPT_ORDER_OR_VERSION_DISAGREES")
        receipts_for_event=[
            r for r in proof["fills"] if isinstance(r,dict) and
            r.get("event_index")==index and r.get("fill_at")==event["at"]]
        if len(receipts_for_event)!=1:
            raise EvidenceBuildError("NO_EXACT_MATCHING_ARCHIVED_EXECUTION_QUOTE")
        archive=receipts_for_event[0]
        token=(order_key,index)
        if token in used:
            raise EvidenceBuildError("DUPLICATE_SOURCE_FILL_RECEIPT")
        used.add(token)
        if not all(k in archive for k in (
                "quote_at","bid_inr","ask_inr","quote_provider",
                "archive_source_sha256","archive_locator",
                "archive_packet")):
            raise EvidenceBuildError("INCOMPLETE_EXCHANGE_QUOTE_ARCHIVE")
        if (not isinstance(archive["archive_locator"],str) or
                len(archive["archive_locator"])<4 or
                len(archive["archive_source_sha256"])!=64 or
                not isinstance(archive["archive_packet"],dict) or
                _hash_doc(archive["archive_packet"])!=
                archive["archive_source_sha256"]):
            raise EvidenceBuildError("INVALID_OR_UNMATCHED_QUOTE_ARCHIVE_CONTENT_HASH")
        packet=archive["archive_packet"]
        for packet_key, field in (("time","quote_at"),("provider","quote_provider"),
                                  ("bid_inr","bid_inr"),("ask_inr","ask_inr")):
            if str(packet.get(packet_key))!=str(archive[field]):
                raise EvidenceBuildError("ARCHIVED_PACKET_DOES_NOT_MATCH_LEVEL1_FIELDS")
        observed = event.get("stage5_quote_observation")
        if observed is not None:
            if (not isinstance(observed,dict) or
                    _hash_doc(observed)!=event.get(
                        "stage5_quote_observation_sha256") or
                    str(observed.get("bid_inr"))!=str(archive["bid_inr"]) or
                    str(observed.get("ask_inr"))!=str(archive["ask_inr"]) or
                    observed.get("time")!=archive["quote_at"]):
                raise EvidenceBuildError("PAPER_FILL_L1_TELEMETRY_DISAGREES_WITH_ARCHIVE")
        quote_at=_time(archive["quote_at"])
        if not 0 <= (timestamp-quote_at).total_seconds() <= 15:
            raise EvidenceBuildError("STALE_OR_FUTURE_EXECUTION_QUOTE")
        if (event.get("quote_provider")!=archive["quote_provider"] or
                event.get("quote_at")!=archive["quote_at"]):
            raise EvidenceBuildError("BROKER_JOURNAL_DOES_NOT_MATCH_QUOTE_ARCHIVE")
        if (not isinstance(proof.get("signal_session"),str) or
                not isinstance(proof.get("sector"),str)):
            raise EvidenceBuildError("MISSING_DATED_STRATEGY_SIGNAL_OR_SECTOR")
        decision=_time(proof["decision_at"])
        signal=_time(proof["signal_at"])
        if not signal<=decision<=timestamp:
            raise EvidenceBuildError("LOOKAHEAD_STRATEGY_DECISION")
        reservation = None
        source_reservation_sha256 = None
        if order["side"] == "BUY":
            original_reservation = event.get("stage5_reservation_snapshot")
            source_reservation_sha256 = event.get(
                "stage5_reservation_snapshot_sha256")
            if (not isinstance(original_reservation, dict) or
                    not isinstance(source_reservation_sha256, str) or
                    _hash_doc(original_reservation) != source_reservation_sha256):
                # Historical orders without contemporaneous cash evidence
                # cannot borrow a later end-of-session reservation value.
                raise EvidenceBuildError("MISSING_ATOMIC_BUY_RESERVATION_EVIDENCE")
            if (original_reservation.get("order_id") != order_key or
                    original_reservation.get("as_of") != event["at"] or
                    original_reservation.get("source") !=
                    "PAPER_LEDGER_ATOMIC_PRE_FILL"):
                raise EvidenceBuildError("RESERVATION_PROOF_SOURCE_MISMATCH")
            reservation = {
                **original_reservation,
                "order_id": label+"|"+horizon+"|"+order_key,
            }
        result.append({
            "mode":"PAPER_ONLY", "fill_id":label+"|"+horizon+"|"+
                       order_key+"|"+str(index),
            "order_id":label+"|"+horizon+"|"+order_key,
            "ticker":order["ticker"],
            "product":"I" if horizon=="intraday" else "D",
            "side":order["side"],"timestamp":event["at"],
            "quantity":event["quantity"],"price_inr":event["fill_price_inr"],
            "horizon":horizon,"strategy_version":version,
            "decision_at":proof["decision_at"],
            "signal_at":proof["signal_at"],
            "signal_session":proof["signal_session"],
            "sector":proof["sector"],
            "quote_at":archive["quote_at"],
            "bid_inr":archive["bid_inr"],
            "ask_inr":archive["ask_inr"],
            "quote_provider":archive["quote_provider"],
            "quote_source_sha256":archive["archive_source_sha256"],
            "execution_evidence":"EXECUTABLE_LEVEL1_ARCHIVED",
            **({"reservation_at_fill":reservation,
                "reservation_source_sha256":source_reservation_sha256,
                "reservation_original_order_id":order_key}
               if reservation is not None else {}),
        })
    unused = [(order_id,row["event_index"]) for order_id,proof in receipts.items()
              if isinstance(proof,dict) and isinstance(proof.get("fills"),list)
              for row in proof["fills"]
              if isinstance(row,dict) and (order_id,row.get("event_index")) not in used]
    if unused:
        raise EvidenceBuildError("ARCHIVED_FILL_PROOF_HAS_NO_ACTUAL_PAPER_FILL")
    return result


def assemble(manifest):
    """Return validated replay tape from raw six-account snapshots and L1 archive.

    The caller supplies actual PIT membership and audited daily close marks,
    not retrospective today-constituent snapshots. This module verifies
    structure, not the external authenticity of human-provided source URLs.
    """
    required={"schema","mode","capital_inr","sleeves",
              "captured_at","sessions","membership_snapshots",
              "accounts","order_evidence"}
    optional={"trading_calendar"}
    if (not isinstance(manifest,dict) or
            not required <= set(manifest) <= required | optional or
            manifest["schema"]!=1 or manifest["mode"]!="PAPER_ONLY"):
        raise EvidenceBuildError("INVALID_ACTUAL_SNAPSHOT_BUILD_MANIFEST")
    if (not isinstance(manifest["accounts"],dict) or
            set(manifest["accounts"])!=set(VERSIONS) or
            not isinstance(manifest["order_evidence"],dict) or
            set(manifest["order_evidence"])!=set(VERSIONS)):
        raise EvidenceBuildError("ALL_BASELINE_AND_GEMINI_PAPER_INPUTS_REQUIRED")
    profiles={}
    for label in VERSIONS:
        account=manifest["accounts"][label]
        receipts=manifest["order_evidence"][label]
        if (not isinstance(account,dict) or set(account)!=set(HORIZONS) or
                not isinstance(receipts,dict) or set(receipts)!=set(HORIZONS)):
            raise EvidenceBuildError("MISSING_THREE_HORIZON_PAPER_ACCOUNTS")
        combined=[]
        for horizon in HORIZONS:
            state=account[horizon]
            if float(state.get("initial_capital_inr",-1))!=float(
                    manifest["sleeves"][horizon]):
                raise EvidenceBuildError("CAPITAL_ALLOCATION_OR_SNAPSHOT_MISMATCH")
            combined.extend(_event_fills(state,label,horizon,receipts[horizon]))
        profiles[label]=combined
    result={
        "schema":1,"mode":"PAPER_ONLY",
        "capital_inr":manifest["capital_inr"],
        "sleeves":manifest["sleeves"],
        "captured_at":manifest["captured_at"],
        "sessions":manifest["sessions"],
        "membership_policy":"POINT_IN_TIME_OBSERVED",
        "price_policy":"CORPORATE_ACTION_ADJUSTMENT_AUDITED",
        "membership_snapshots":manifest["membership_snapshots"],
        "profiles":profiles,
        **({"trading_calendar":manifest["trading_calendar"]}
           if "trading_calendar" in manifest else {}),
    }
    verified=Evidence(result)
    verified.validated_fills("baseline")
    verified.validated_fills("gemini")
    # The builder proves internal consistency only: verified source-day
    # provenance still requires independent archival/contract-note audit.
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description="Prepare strict six-paper-ledger replay")
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    opts=parser.parse_args(argv)
    if (not opts.manifest.is_file() or opts.manifest.is_symlink() or
            opts.manifest.resolve()==opts.output.resolve() or
            opts.output.exists()):
        raise EvidenceBuildError("REFUSE_MISSING_SOURCE_OR_OVERWRITE")
    data=json.loads(opts.manifest.read_text(encoding="utf8"))
    result=assemble(data)
    fd=os.open(opts.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as writer:
        writer.write(json.dumps(result,indent=2,sort_keys=True)+"\n")
    print(json.dumps({"status":"PAPER_EVIDENCE_TAPE_BUILT_NOT_EXTERNALLY_CERTIFIED",
                      "sha256":_hash_doc(result),
                      "fills":{k:len(v) for k,v in result["profiles"].items()}},
                     sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
