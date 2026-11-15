"""F12: connect read-only six-ledger capture to strict historical tape builder.

The normal snapshot is compact by design. Original submitted orders and
SIMULATED_FILL events only enter the opt-in snapshot's replay_journals;
an operator supplies separately archived historical Nifty500 membership,
NSE sessions, adjusted close marks and executable Level-1 quote receipts.
The bridge never makes up fills, dates, sectors, bids or asks, and never
reads/writes any original account. Source authenticity remains F10's audit.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from hashlib import sha256
import argparse
import json
import os

from .gemini_stage5_evidence_builder import assemble, EvidenceBuildError
from .gemini_stage5_observer import observe
from .gemini_stage5_replay import Evidence, _digest
from .strategy_contracts import CANDIDATES, LEGACY
from .gemini_stage5_capture import CaptureError

HORIZONS=("intraday","swing","positional")
VERSIONS={"baseline":LEGACY,"gemini":CANDIDATES}


class CaptureBridgeError(ValueError):
    pass


def _fail(message):
    raise CaptureBridgeError(message)


def prepare(capture, market):
    """Return a complete Stage5 builder input from EXACT captured journals.

    market must contain actual archived proof, not just EOD paper balances:
      schema, mode, captured_at, capture_sha256, source_ledger_sha256,
      sessions, membership_snapshots, order_evidence
    plus optional signed trading_calendar. Hashes here bind two local input
    files; they are NOT themselves independent-source authenticity.
    """
    if (not isinstance(capture,dict) or
            capture.get("mode")!="PAPER_ONLY" or
            "replay_journals" not in capture or
            capture.get("replay_journal_captured_at") !=
            capture.get("captured_at")):
        _fail("F12_EXPLICIT_REPLAY_JOURNAL_CAPTURE_REQUIRED")
    if not isinstance(market,dict):
        _fail("F12_EXTERNAL_ARCHIVED_MARKET_PROOF_REQUIRED")
    required={
        "schema","mode","captured_at","capture_sha256",
        "source_ledger_sha256","sessions","membership_snapshots",
        "order_evidence",
    }
    optional={"trading_calendar"}
    if (not required<=set(market)<=required|optional or
            market["schema"]!=1 or market["mode"]!="PAPER_ONLY" or
            market["captured_at"]!=capture["captured_at"] or
            market["capture_sha256"]!=_digest(capture) or
            market["source_ledger_sha256"] !=
            capture.get("source_ledger_sha256")):
        _fail("F12_MARKET_EVIDENCE_DOES_NOT_BIND_CAPTURED_LEDGERS")
    if (not isinstance(capture.get("observations"),list) or
            not capture["observations"] or
            capture["observations"][-1].get("as_of") !=
            capture["captured_at"]):
        _fail("F12_MISSING_ATOMIC_LATEST_PAPER_SNAPSHOT")
    try:
        # Verifies capital, timing, strategy identities, review provenance
        # and that ALL six accounts are isolated paper simulations.
        observed=observe(capture)
    except (ValueError,TypeError,KeyError) as exc:
        raise CaptureBridgeError("F12_CAPTURE_FAILED_OBSERVER_VALIDATION") from exc
    if observed.get("separate_parallel_simulations") is not True:
        _fail("F12_SIX_ISOLATED_PAPER_ACCOUNTS_REQUIRED")
    last=capture["observations"][-1]["profiles"]
    source=capture["replay_journals"]
    hashes=capture["source_ledger_sha256"]
    if (not isinstance(source,dict) or set(source)!=set(VERSIONS) or
            not isinstance(hashes,dict) or set(hashes)!=set(VERSIONS) or
            not isinstance(market["order_evidence"],dict) or
            set(market["order_evidence"])!=set(VERSIONS)):
        _fail("F12_INCOMPLETE_SIX_ACCOUNT_SOURCE_JOURNALS")
    accounts={}
    for label, versions in VERSIONS.items():
        if (not isinstance(source[label],dict) or
                set(source[label])!=set(HORIZONS) or
                not isinstance(hashes[label],dict) or
                set(hashes[label])!=set(HORIZONS) or
                not isinstance(market["order_evidence"][label],dict) or
                set(market["order_evidence"][label])!=set(HORIZONS)):
            _fail("F12_INCOMPLETE_THREE_STRATEGY_SLEEVES")
        accounts[label]={}
        for horizon in HORIZONS:
            state=source[label][horizon]
            snapshot=last[label][horizon]
            expected_sha=hashes[label][horizon]
            if (not isinstance(state,dict) or
                    not isinstance(expected_sha,str) or
                    len(expected_sha)!=64 or
                    state.get("source_ledger_sha256")!=expected_sha or
                    state.get("mode")!="PAPER_ONLY" or
                    state.get("orders_possible") is not False or
                    state.get("active_strategy_version")!=versions[horizon] or
                    state.get("initial_capital_inr")!=
                    capture["sleeves_inr"][horizon]):
                _fail("F12_ORIGINAL_LEDGER_SHA_OR_VERSION_DISAGREES")
            # The compact observation and full journal export must have
            # come from the SAME in-memory original ledger snapshot.
            for key in ("cash_inr","initial_capital_inr","positions",
                        "trades","last_marks"):
                if state.get(key)!=snapshot.get(key):
                    _fail("F12_JOURNAL_AND_OBSERVATION_SNAPSHOT_MISMATCH")
            if (not isinstance(state.get("orders"),list) or
                    not isinstance(state.get("events"),list)):
                _fail("F12_REQUIRED_ORIGINAL_ORDER_FILL_EVENTS_MISSING")
            # Never pass raw account settings/secrets into the Stage5 tape.
            accounts[label][horizon]={
                "mode":"PAPER_ONLY","orders_possible":False,
                "initial_capital_inr":state["initial_capital_inr"],
                "active_strategy_version":versions[horizon],
                "orders":deepcopy(state["orders"]),
                "events":deepcopy(state["events"]),
            }
    return {
        "schema":1,"mode":"PAPER_ONLY",
        "capital_inr":capture["capital_inr"],
        "sleeves":deepcopy(capture["sleeves_inr"]),
        "captured_at":capture["captured_at"],
        "sessions":deepcopy(market["sessions"]),
        "membership_snapshots":deepcopy(market["membership_snapshots"]),
        "accounts":accounts,
        "order_evidence":deepcopy(market["order_evidence"]),
        **({"trading_calendar":deepcopy(market["trading_calendar"])}
           if "trading_calendar" in market else {}),
    }


def build(capture, market):
    """Produce strict, internally reconciled Stage5 tape, not synthetic fills."""
    source=prepare(capture,market)
    try:
        tape=assemble(source)
    except (EvidenceBuildError,ValueError,TypeError,KeyError) as exc:
        raise CaptureBridgeError(
            "F12_ORIGINAL_ORDER_EVENT_OR_LEVEL1_EVIDENCE_INCOMPLETE") from exc
    validation=Evidence(tape)
    fill_counts={label:len(validation.validated_fills(label))
                 for label in VERSIONS}
    return tape, {
        "status":"SOURCE_JOURNALS_TO_REPLAY_TAPE_ASSEMBLED",
        "paper_only":True,
        "source_capture_sha256":market["capture_sha256"],
        "tape_sha256":_digest(tape),
        "archived_fill_counts":fill_counts,
        "external_source_audit_required":True,
        "does_not_create_or_route_orders":True,
    }


def main(argv=None):
    parser=argparse.ArgumentParser(
        description="Bridge F12 real paper order journals and archived quote proof")
    parser.add_argument("--capture",type=Path,required=True)
    parser.add_argument("--market-evidence",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args(argv)
    if (args.capture.resolve()==args.market_evidence.resolve() or
            args.output.resolve() in (
                args.capture.resolve(),args.market_evidence.resolve()) or
            args.output.exists() or
            not args.capture.is_file() or args.capture.is_symlink() or
            not args.market_evidence.is_file() or
            args.market_evidence.is_symlink()):
        _fail("REFUSE_MISSING_OR_OVERWRITTEN_CAPTURE_OR_MARKET_SOURCE")
    captured=json.loads(args.capture.read_text(encoding="utf8"))
    market=json.loads(args.market_evidence.read_text(encoding="utf8"))
    tape,result=build(captured,market)
    fd=os.open(args.output,os.O_EXCL|os.O_CREAT|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as writer:
        writer.write(json.dumps(tape,indent=2,sort_keys=True)+"\n")
    result["output"]=str(args.output)
    print(json.dumps(result,indent=2,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
