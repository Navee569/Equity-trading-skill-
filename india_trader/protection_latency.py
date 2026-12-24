"""F-09: bounded, paper-only protective-monitor latency telemetry.

Timing evidence is observer-only. No quote, trade, order, or risk decision is
made by this module. Monotonic elapsed measurements cannot be confused with
the broker's quote timestamps or with simulated execution.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys

STRATEGIES = ("swing", "positional")
SCHEMA = 1
METRICS = (
    "cycle_total_ms", "position_elapsed_ms", "position_queue_wait_ms",
    "quote_fetch_ms", "quote_source_age_ms", "receipt_to_trigger_ms",
    "trigger_to_intent_ms", "intent_to_fill_ms",
    "trigger_to_fill_ms", "source_event_to_fill_ms", "candle_fetch_ms",
)
MAX_LOG_BYTES = 5_000_000
MAX_RECORD_BYTES = 4096
MAX_READ_ROWS = 50000
MAX_DAYS = 90
TICKER = re.compile(r"[A-Z0-9.-]{1,24}\Z")
STATUSES = frozenset((
    "NO_TRIGGER", "QUOTE_UNAVAILABLE", "QUOTE_UNUSABLE",
    "TRIGGER_DETECTED", "ORDER_PENDING", "ORDER_REUSED",
    "JOURNAL_TRIGGER_PENDING", "BOOK_OBSERVATION_STOP_PENDING", "EVIDENCE_UNAVAILABLE",
    "SIMULATED_FILL", "SESSION_CLOSED", "ERROR",
    # Versioned Gemini monitors emit these observer-only outcomes too.
    "EOD_ONLY_QUOTE_UNAVAILABLE", "EOD_ONLY_MONITORING",
    "WAIT_VERIFIED_10_11_EXIT_WINDOW", "SIMULATED_EOD_EXIT_FILL",
    "EOD_EXIT_PENDING", "SWING_CATASTROPHE_THRESHOLD_MISSING",
    "CROSS_VERSION_EXIT_REQUIRES_REVIEW", "CATASTROPHE_ALREADY_RECORDED_REVIEW",
    "DAILY_CLOSE_ONLY_MONITORING", "DONCHIAN_EXIT_PAPER_FILL",
    "DONCHIAN_EXIT_LIQUIDITY_PENDING", "DONCHIAN_EXIT_EVIDENCE_UNAVAILABLE",
))
MODES = ("LIVE_CLOCK", "REPLAY_CLOCK")
FAILOVERS = ("UPSTOX_TO_FYERS", "NONE_OBSERVED", "NOT_REPORTED")


def _base(root, strategy):
    if strategy not in STRATEGIES:
        raise ValueError("unknown protective-monitor strategy")
    return Path(root) / "trader/state/latency" / (strategy + ".jsonl")


def provider_failover(provider, attempts):
    """A fallback is observed only if provider results explicitly prove it."""
    if provider not in ("UPSTOX", "FYERS"):
        return "NOT_REPORTED"
    if not isinstance(attempts, list):
        return "NOT_REPORTED"
    if provider == "FYERS" and any(
            isinstance(row, dict) and row.get("source") == "UPSTOX"
            and row.get("status") not in ("OK", "SUCCESS")
            for row in attempts):
        return "UPSTOX_TO_FYERS"
    return "NONE_OBSERVED"


def _safe(row):
    """Restrict telemetry to explicitly bounded public fields.

    Never ingest credential, quote depth, price, full order IDs, or AI output.
    """
    if not isinstance(row, dict) or row.get("strategy") not in STRATEGIES or (
            not isinstance(row.get("ticker"), str) or
            not TICKER.fullmatch(row["ticker"])):
        raise ValueError("invalid protected-position identity")
    output = {
        "v": SCHEMA,
        "strategy": row["strategy"], "ticker": row["ticker"],
        "clock_mode": row.get("clock_mode", "REPLAY_CLOCK"),
        "provider": row.get("provider"),
        "failover": row.get("failover", "NOT_REPORTED"),
        "outcome": row.get("outcome", "ERROR"),
        "observation_at": row.get("observation_at"),
        "quote_received_at": row.get("quote_received_at"),
        "trigger_detected_at": row.get("trigger_detected_at"),
        "intent_created_at": row.get("intent_created_at"),
        "modeled_fill_at": row.get("modeled_fill_at"),
        "quote_at": row.get("quote_at"),
        "trigger_source_at": row.get("trigger_source_at"),
        "trigger_source": row.get("trigger_source", "NONE"),
        "paper_only": True, "orders_possible": False,
    }
    if output["clock_mode"] not in MODES or output["failover"] not in FAILOVERS or (
            output["outcome"] not in STATUSES) or output["provider"] not in (
                None, "UPSTOX", "FYERS"):
        raise ValueError("invalid latency telemetry state")
    for key in ("observation_at", "quote_received_at", "trigger_detected_at",
                "intent_created_at", "modeled_fill_at", "quote_at",
                "trigger_source_at"):
        value = output[key]
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > 48:
            raise ValueError("invalid latency event timestamp")
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError("latency timestamp missing timezone")
    if output["trigger_source"] not in ("NONE", "QUOTE", "JOURNAL", "BOOK_OBSERVATION"):
        raise ValueError("invalid trigger evidence")
    for key in METRICS:
        value = row.get(key)
        if value is None:
            output[key] = None
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and (
                math.isfinite(value) and 0 <= value <= 86_400_000):
            output[key] = round(float(value), 3)
        else:
            raise ValueError("invalid duration metric")
    if "cycle_total_ms" in output and output["cycle_total_ms"] is not None:
        output["cycle_over_15s"] = output["cycle_total_ms"] > 15000
    return output


def append_rows(root, strategy, rows):
    """Write at most a bounded sample; errors are handled by monitoring caller."""
    path = _base(root, strategy)
    if not isinstance(rows, list):
        raise ValueError("latency records must be a list")
    if not rows:
        return 0
    if path.is_symlink():
        raise OSError("refuse symlinked latency log")
    data = []
    for row in rows:
        safe = _safe(row)
        if safe["strategy"] != strategy:
            raise ValueError("mixed isolated portfolios")
        encoded = json.dumps(safe, sort_keys=True, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_RECORD_BYTES:
            raise ValueError("latency record oversized")
        data.append(encoded + "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError("refuse symlinked latency log")
    # Best-effort bounded rotation; 1 log per isolated monitor process.
    if path.exists() and path.stat().st_size + sum(len(x) for x in data) > MAX_LOG_BYTES:
        previous = path.with_suffix(".jsonl.1")
        if previous.is_symlink():
            raise OSError("refuse symlinked rotated log")
        os.replace(path, previous)
    with path.open("a", encoding="utf-8") as handle:
        handle.writelines(data)
    return len(data)


def _percentiles(values):
    vals = sorted(values)
    if not vals:
        return {"n": 0, "p50": None, "p95": None, "p99": None}
    def at(p):
        index = (len(vals) - 1) * p
        low = int(index)
        high = min(low + 1, len(vals) - 1)
        return round(vals[low] + (vals[high] - vals[low]) * (index - low), 3)
    return {"n": len(vals), "p50": at(.5), "p95": at(.95), "p99": at(.99)}


def summarize(rows):
    """Group by isolated portfolio, clock mode and observed failover mode."""
    groups = {}
    for item in rows:
        try:
            row = _safe(item)
        except (ValueError, TypeError, OverflowError, KeyError):
            continue
        dimensions = (
            ("all", "all"),
            ("strategy", row["strategy"]),
            ("clock_mode", row["clock_mode"]),
            ("strategy_clock", row["strategy"] + ":" + row["clock_mode"]),
            ("failover", row["failover"]),
            ("strategy_failover", row["strategy"] + ":" + row["failover"]),
        )
        for dimension, name in dimensions:
            group = groups.setdefault((dimension, name), [])
            group.append(row)
    result = []
    for (dimension, name), entries in sorted(groups.items()):
        result.append({
            "dimension": dimension, "name": name, "samples": len(entries),
            "with_trigger": sum(e["trigger_detected_at"] is not None for e in entries),
            "with_intent": sum(e["intent_created_at"] is not None for e in entries),
            "with_modeled_fill": sum(e["modeled_fill_at"] is not None for e in entries),
            "unfilled_or_unavailable": sum(e["outcome"] in (
                "ORDER_PENDING", "ORDER_REUSED", "JOURNAL_TRIGGER_PENDING",
                "EVIDENCE_UNAVAILABLE", "QUOTE_UNAVAILABLE", "QUOTE_UNUSABLE")
                                         for e in entries),
            "metrics_ms": {
                key: _percentiles([e[key] for e in entries if e[key] is not None])
                for key in METRICS
            },
        })
    return result


def report(root, *, strategy=None, days=30, now=None):
    if strategy is not None and strategy not in STRATEGIES:
        raise ValueError("unknown strategy")
    if type(days) is not int or not 1 <= days <= MAX_DAYS:
        raise ValueError("latency report days must be 1..90")
    now = datetime.now(timezone.utc) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("report clock missing timezone")
    cutoff = now.astimezone(timezone.utc) - timedelta(days=days)
    collected = []
    invalid = 0
    truncated = 0
    for name in (STRATEGIES if strategy is None else (strategy,)):
        path = _base(root, name)
        for candidate in (path.with_suffix(".jsonl.1"), path):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            # Bound file read, never load arbitrary large telemetry into memory.
            with candidate.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - MAX_LOG_BYTES))
                if stream.tell():
                    stream.readline()
                    truncated += 1
                for raw in stream:
                    if len(raw) > MAX_RECORD_BYTES:
                        invalid += 1
                        continue
                    try:
                        row = _safe(json.loads(raw))
                        when = datetime.fromisoformat(row["observation_at"])
                        if row["strategy"] != name or not cutoff <= when.astimezone(
                                timezone.utc) <= now.astimezone(timezone.utc):
                            continue
                        collected.append(row)
                    except (ValueError, TypeError, KeyError, OverflowError):
                        invalid += 1
    if len(collected) > MAX_READ_ROWS:
        truncated += len(collected) - MAX_READ_ROWS
        collected = collected[-MAX_READ_ROWS:]
    return {
        "report": "F09_PROTECTIVE_PAPER_LATENCY", "schema": SCHEMA,
        "days": days, "portfolio": strategy or "both",
        "samples": len(collected), "invalid_rows": invalid,
        "truncated_rows": truncated, "paper_only": True,
        "live_measurements": sum(r["clock_mode"] == "LIVE_CLOCK" for r in collected),
        "synthetic_replay_measurements": sum(
            r["clock_mode"] == "REPLAY_CLOCK" for r in collected),
        "groups": summarize(collected),
        "caveat": ("Source quote timestamps, local receive/detection times and "
                   "monotonic processing durations are different clocks. "
                   "Source-event-to-fill wall-clock elapsed is reported only for "
                   "LIVE_CLOCK rows; synthetic replay durations are not live. "
                   "These are PAPER modeled fills, not broker fills."),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader protection-latency")
    parser.add_argument("--root", default=".")
    parser.add_argument("--strategy", choices=STRATEGIES)
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(report(args.root, strategy=args.strategy, days=args.days),
                         allow_nan=False, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError):
        print(json.dumps({"status": "LATENCY_REPORT_UNAVAILABLE",
                          "paper_only": True}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
