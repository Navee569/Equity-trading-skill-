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
from copy import deepcopy
from .core import IST
from .strategy_contracts import LEGACY, CANDIDATES
from .gemini_stage5_observer import observe
from .gemini_stage5_monthly_proof import derive, MonthlyProofError
from .private_files import write_private_json_new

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


def _observed_sectors(positions, root, clock):
    """Current observation labels only; never rewrite entry-time evidence."""
    rows = deepcopy(positions)
    missing = [p for p in rows if not isinstance(p.get("sector"), str) or len(p["sector"]) < 2]
    if not missing:
        return rows
    from .nifty500_universe import current_nifty500_master, STATE_PATH, OFFICIAL_URLS
    try:
        doc, digest = _read(Path(root) / STATE_PATH)
        members = current_nifty500_master(root, now=clock)
        fetched = datetime.fromisoformat(doc["fetched_at"])
        industries = doc["industry_names"]
        if (doc.get("source") not in OFFICIAL_URLS or doc.get("constituents") != members or
                fetched.tzinfo is None or fetched.utcoffset() is None or
                fetched.astimezone(IST).date() != clock.astimezone(IST).date() or fetched > clock or
                not isinstance(industries, dict) or set(industries) != set(members) or
                any(not isinstance(v, str) or not 2 <= len(v) <= 100 or
                    any(ord(c) < 32 for c in v) for v in industries.values())):
            raise CaptureError("CURRENT_OBSERVATION_SECTOR_SOURCE_INVALID")
        for position in missing:
            ticker = position.get("ticker")
            if ticker not in industries:
                raise CaptureError("CURRENT_OBSERVATION_SECTOR_NOT_MAPPED")
            position["sector"] = industries[ticker]
            position["sector_observation_provenance"] = {
                "scope": "CURRENT_OFFICIAL_INDUSTRY_NOT_HISTORICAL_ENTRY_SECTOR",
                "source": doc["source"], "source_cache_sha256": digest,
                "source_fetched_at": doc["fetched_at"], "observed_at": clock.isoformat(),
                "historical_entry_sector_verified": False,
            }
        return rows
    except (OSError, ValueError, TypeError, KeyError) as exc:
        if isinstance(exc, CaptureError):
            raise
        raise CaptureError("CURRENT_OBSERVATION_SECTOR_UNAVAILABLE") from exc


def capture(manifest, *, previous=None, now=None,
            include_replay_journals=False, classification_roots=None):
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
            if classification_roots is not None:
                if not isinstance(classification_roots, dict) or set(classification_roots) != set(VERSIONS):
                    raise CaptureError("TWO_EXPLICIT_OBSERVATION_CLASSIFICATION_ROOTS_REQUIRED")
                sanitized[label][horizon]["positions"] = _observed_sectors(
                    original["positions"], classification_roots[label], clock)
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
    write_private_json_new(args.output,data)
    print(json.dumps({"status":"READ_ONLY_SNAPSHOT_CREATED",
                      "output":str(args.output),
                      "ledger_sha256":hashes},sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
