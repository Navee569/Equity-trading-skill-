"""Step 10: adapt Step 7 immutable research archives to an offline replay tape.

No re-fetching or reinterpreting the hashes as point-in-time certification.
Every source may have been downloaded after the historical signal date.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

from .research_history import ResearchArchive, ProvenanceError
from .overnight_backtest import ReplayTape, BacktestError


def archive_tape(archive_dir, universe_id, benchmark_id, stock_ids):
    if not isinstance(stock_ids,dict) or not 1<=len(stock_ids)<=50:
        raise BacktestError("INVALID_ARCHIVE_STOCK_MAP")
    store=ResearchArchive(archive_dir)
    universe=store.read(universe_id)
    benchmark=store.read(benchmark_id)
    if universe["type"]!="OBSERVED_UNIVERSE" or (
       benchmark["type"]!="DAILY_BARS" or benchmark["symbol"]!="^NSEI"):
        raise BacktestError("ARCHIVE_TYPES_INCOMPATIBLE_WITH_TAPE")
    if sorted(stock_ids)!=universe["members"]:
        # Cannot silently shrink an observed index list and call it the same
        # point-in-time universe. Caller must record an explicit CUSTOM_NSE_EQ set.
        raise BacktestError("STOCK_MAP_MUST_EXACTLY_MATCH_OBSERVED_MEMBERS")
    archives={}
    for symbol,identity in sorted(stock_ids.items()):
        record=store.read(identity)
        if record["type"]!="DAILY_BARS" or record["symbol"]!=symbol:
            raise BacktestError("ARCHIVE_SYMBOL_HASH_MISMATCH")
        archives[symbol]=record
    asof=benchmark["as_of"]
    if any(item["as_of"]!=asof for item in archives.values()):
        raise BacktestError("ARCHIVE_CUTOFF_MISMATCH")
    latest=max([benchmark["captured_at"],universe["observed_at"]] +
               [item["captured_at"] for item in archives.values()],
               key=datetime.fromisoformat)
    members=universe["members"]
    tape={
        "schema":1,"market":"NSE_CASH_DELIVERY",
        "price_policy":"RAW_UNVERIFIED",
        "membership_policy":"RETROSPECTIVE_STATIC",
        "source_description":"Step 7 immutable research archive, retrospective EOD data with unverified actions",
        "captured_at":latest,
        "history":{"^NSEI":benchmark["bars"],
                   **{symbol:doc["bars"] for symbol,doc in archives.items()}},
        "membership_events":[{
            "observed_at":latest,
            "effective_date":universe["effective_date"],
            "members":members,
            "source":"Observed Step 7 universe hash " + universe_id[:32],
        }],
    }
    ReplayTape(tape)  # authoritative Step 10 fail-closed schema check
    return tape


def main(argv=None):
    parser=argparse.ArgumentParser(description="Prepare uncertified Step 10 offline tape from Step 7 immutable hashes")
    parser.add_argument("--archive-dir",required=True)
    parser.add_argument("--universe-id",required=True)
    parser.add_argument("--benchmark-id",required=True)
    parser.add_argument("--stocks-json",required=True,
                        help="Local JSON object mapping NSE symbol to archive snapshot hash")
    parser.add_argument("--out",required=True)
    args=parser.parse_args(argv)
    try:
        stock_path=Path(args.stocks_json)
        if not stock_path.is_file() or stock_path.is_symlink() or stock_path.stat().st_size>16000:
            raise BacktestError("STOCK_HASH_MANIFEST_UNAVAILABLE")
        manifest=json.loads(stock_path.read_text(encoding="utf-8"))
        record=archive_tape(args.archive_dir,args.universe_id,args.benchmark_id,manifest)
        from .paper_portfolios import _atomic_bytes
        destination=Path(args.out)
        if destination.is_symlink() or (
                not destination.name.endswith(".tape.json")) or (
                any(part in (".git","settings","secrets") for part in destination.parts)):
            raise BacktestError("UNSAFE_TAPE_OUTPUT")
        if destination.exists():
            raise BacktestError("REFUSE_OVERWRITE_EXISTING_TAPE")
        _atomic_bytes(destination,json.dumps(record,sort_keys=True,
                                            allow_nan=False).encode("utf-8"))
        print(json.dumps({"status":"UNVERIFIED_TAPE_CREATED",
                          "sha256":ReplayTape(record).digest,
                          "members":len(manifest),"orders_possible":False,
                          "point_in_time_independently_verified":False}))
        return 0
    except (ValueError,TypeError,KeyError,OSError,ProvenanceError) as exc:
        print(json.dumps({"status":"ARCHIVE_TAPE_REJECTED",
                          "reason":type(exc).__name__,"orders_possible":False}),
              file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
