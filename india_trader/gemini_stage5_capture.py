"""Read-only Stage 5 snapshot from six explicitly separate paper ledgers.

No credentials, network, broker APIs, activation or ledger modifications.
Operator runs this on a system with the six baseline/Gemini paper ledgers.
"""
from __future__ import annotations
from pathlib import Path
from datetime import datetime
import hashlib
import json
import os
import stat
from .core import IST
from .strategy_contracts import LEGACY, CANDIDATES
from .gemini_stage5_observer import observe
from .gemini_stage5_monthly_proof import derive, MonthlyProofError

VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
HORIZONS = ("intraday", "swing", "positional")


class CaptureError(ValueError):
    pass


def _read(path):
    path = Path(path).expanduser()
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise CaptureError("ABSOLUTE_NON_SYMLINK_LEDGER_PATH_REQUIRED")
    try:
        before = path.stat()
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 8000000:
            raise CaptureError("MISSING_OR_OVERSIZED_PAPER_LEDGER")
        data = path.read_bytes()
        after = path.stat()
        if (len(data) != before.st_size or before.st_size != after.st_size or
                before.st_mtime_ns != after.st_mtime_ns or
                before.st_ino != after.st_ino):
            raise CaptureError("PAPER_LEDGER_CHANGED_DURING_CAPTURE")
        doc = json.loads(data.decode("utf8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise CaptureError("INVALID_OR_MUTATING_LEDGER_SOURCE") from exc
    if not isinstance(doc, dict):
        raise CaptureError("INVALID_PAPER_LEDGER_MAPPING")
    return doc, hashlib.sha256(data).hexdigest()


def capture(manifest, *, previous=None, now=None,
            include_replay_journals=False):
    if (not isinstance(manifest, dict) or
            set(manifest) != {"mode","capital_inr","sleeves_inr","accounts"} or
            manifest["mode"] != "PAPER_ONLY"):
        raise CaptureError("INVALID_SIX_ACCOUNT_CAPTURE_MANIFEST")
    accounts=manifest["accounts"]
    if not isinstance(accounts,dict) or set(accounts)!=set(VERSIONS):
        raise CaptureError("BASELINE_AND_GEMINI_REQUIRED")
    files=[]
    for label in VERSIONS:
        if not isinstance(accounts[label],dict) or set(accounts[label])!=set(HORIZONS):
            raise CaptureError("THREE_SLEEVES_PER_PROFILE_REQUIRED")
        files.extend(accounts[label][h] for h in HORIZONS)
    if any(not isinstance(s,str) or not s for s in files):
        raise CaptureError("SIX_UNIQUE_LEDGER_PATHS_REQUIRED")
    # Same paper ledger can otherwise be referenced via /../, /./ or a
    # hard-link, silently double-counting its cash as separate capital.
    try:
        canonical=[Path(p).expanduser().resolve(strict=True) for p in files]
        signatures=[(p.stat().st_dev,p.stat().st_ino) for p in canonical]
    except (OSError,ValueError,TypeError) as exc:
        raise CaptureError("SIX_UNIQUE_LEDGER_PATHS_REQUIRED") from exc
    if len(set(canonical)) != 6 or len(set(signatures)) != 6:
        raise CaptureError("SIX_UNIQUE_LEDGER_PATHS_REQUIRED")
    clock=now or datetime.now(IST)
    if clock.tzinfo is None or clock.utcoffset() is None:
        raise CaptureError("TIMEZONE_AWARE_CAPTURE_CLOCK_REQUIRED")
    at=clock.astimezone(IST).isoformat()
    sanitized, hashes={}, {}
    journals = {"baseline":{},"gemini":{}}
    months = {"baseline":[],"gemini":[]}
    keep=("cash_inr","initial_capital_inr","positions","trades","last_marks")
    for label, names in VERSIONS.items():
        sanitized[label]={}
        hashes[label]={}
        for horizon in HORIZONS:
            original,digest=_read(accounts[label][horizon])
            if (original.get("mode") != "PAPER_ONLY" or
                    original.get("orders_possible") is not False or
                    original.get("active_strategy_version") != names[horizon] or
                    (horizon=="intraday" and
                     original.get("account_kind")=="OVERNIGHT_PAPER") or
                    (horizon!="intraday" and
                     (original.get("account_kind")!="OVERNIGHT_PAPER" or
                      original.get("overnight_strategy")!=horizon)) or
                    any(k not in original for k in keep)):
                raise CaptureError("WRONG_ACTIVE_PROFILE_OR_PAPER_LEDGER")
            sanitized[label][horizon] = {k:original[k] for k in keep} | {
                "mode":"PAPER_ONLY", "orders_possible":False,
                "active_strategy_version":names[horizon]}
            hashes[label][horizon]=digest
            if horizon == "positional":
                try:
                    proof=derive(original,label,at)
                except MonthlyProofError as exc:
                    raise CaptureError(
                        "UNVERIFIED_PERSISTED_MONTHLY_BATCH_JOURNAL") from exc
                sanitized[label][horizon]["monthly_review_evidence"]=proof
                months[label]=[item["month"] for item in proof]
            if include_replay_journals:
                # F12: original paper event indices must be preserved from
                # the SAME ledger read as balances and month history.
                if (not isinstance(original.get("orders"),list) or
                        not isinstance(original.get("events"),list)):
                    raise CaptureError("REPLAY_SOURCE_ORDERS_EVENTS_MISSING")
                journals[label][horizon] = {
                    **{k:original[k] for k in keep},
                    "mode":"PAPER_ONLY", "orders_possible":False,
                    "active_strategy_version":names[horizon],
                    "orders":original["orders"], "events":original["events"],
                    "source_ledger_sha256":digest,
                }
    entries=[{"as_of":at,"profiles":sanitized}]
    if previous is not None:
        if (not isinstance(previous,dict) or
                previous.get("mode")!="PAPER_ONLY" or
                previous.get("capital_inr")!=manifest["capital_inr"] or
                previous.get("sleeves_inr")!=manifest["sleeves_inr"] or
                not isinstance(previous.get("observations"),list)):
            raise CaptureError("INCOMPATIBLE_PREVIOUS_CAPTURE")
        entries=previous["observations"]+entries
    record={"mode":"PAPER_ONLY","capital_inr":manifest["capital_inr"],
            "sleeves_inr":manifest["sleeves_inr"],
            "captured_at":at,"observations":entries,
            "monthly_rebalances":months,
            "source_ledger_sha256":hashes}
    if include_replay_journals:
        record["replay_journals"]=journals
        record["replay_journal_captured_at"]=at
    observe(record)
    return record,hashes


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description="Read-only Stage5 paper capture")
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--previous",type=Path)
    parser.add_argument(
        "--include-replay-journals",action="store_true",
        help="Explicitly capture source orders and fills for offline F12 bridge")
    args=parser.parse_args(argv)
    source=[p.resolve() for p in (args.manifest,args.previous) if p is not None]
    if args.output.resolve() in source or args.output.exists():
        raise CaptureError("REFUSE_OVERWRITE_SOURCE_OR_EXISTING_CAPTURE")
    if (not args.manifest.is_file() or args.manifest.is_symlink() or
            args.previous is not None and
            (not args.previous.is_file() or args.previous.is_symlink())):
        raise CaptureError("INPUT_MANIFEST_OR_PREVIOUS_CAPTURE_UNAVAILABLE")
    manifest=json.loads(args.manifest.read_text(encoding="utf8"))
    previous=(json.loads(args.previous.read_text(encoding="utf8"))
              if args.previous else None)
    data, hashes=capture(
        manifest,previous=previous,
        include_replay_journals=args.include_replay_journals)
    fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as file:
        file.write(json.dumps(data,indent=2,sort_keys=True)+"\n")
    print(json.dumps({"status":"READ_ONLY_SNAPSHOT_CREATED",
                      "output":str(args.output),
                      "ledger_sha256":hashes},sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
