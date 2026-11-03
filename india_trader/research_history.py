"""Content-addressed, research-only daily data and membership provenance.

Extends Day Trader INDIA's validated daily provider without a new fetcher,
scheduler, paper ledger or trading API. A saved hash proves byte integrity,
NOT historical availability, source independence or corporate-action validity.
"""
from __future__ import annotations

from datetime import date, datetime, time
import hashlib
import json
import math
import os
from pathlib import Path
import re

import pandas as pd

from .core import DataError, IST, symbol as normalize_symbol


SCHEMA_VERSION = 1
MAX_SNAPSHOT_BYTES = 4_000_000
MAX_BARS = 800
MAX_MEMBERS = 5000
_ALLOWED_INDEX = {"^NSEI"}
_ALLOWED_MEMBERSHIP = {"NSE_EQ", "NIFTY_50", "NIFTY_200", "NIFTY_500", "CUSTOM_NSE_EQ"}
_ALLOWED_ACTIONS = {"SPLIT", "BONUS", "CASH_DIVIDEND"}
_SOURCE_FIELDS = ("recent_provider", "history_provider", "recent_bars",
                  "verified_overlap", "primary_error_category", "latest_date",
                  "bars", "corporate_actions_verified")


class ProvenanceError(DataError):
    """A research artifact cannot be represented or safely verified."""


def _clock(at=None):
    if at is None:
        at = datetime.now(IST)
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ProvenanceError("OBSERVED_AT_REQUIRES_TIMEZONE")
    return at.astimezone(IST)


def _date(day):
    if isinstance(day, datetime):
        raise ProvenanceError("SESSION_DATE_MUST_NOT_HAVE_TIME")
    if isinstance(day, date):
        return day
    if isinstance(day, str):
        try:
            parsed = date.fromisoformat(day)
            if parsed.isoformat() != day:
                raise ValueError("not ISO canonical")
            return parsed
        except ValueError as exc:
            raise ProvenanceError("INVALID_SESSION_DATE") from exc
    raise ProvenanceError("INVALID_SESSION_DATE")


def _name(raw, *, benchmark=False):
    if benchmark and raw in _ALLOWED_INDEX:
        return raw
    if not isinstance(raw, str):
        raise ProvenanceError("INVALID_NSE_EQUITY_SYMBOL")
    try:
        value = normalize_symbol(raw, "NSE")
    except (ValueError, AttributeError, TypeError) as exc:
        raise ProvenanceError("INVALID_NSE_EQUITY_SYMBOL") from exc
    return value


def _positive(value, label, *, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProvenanceError("INVALID_" + label.upper())
    x = float(value)
    if not math.isfinite(x) or x < 0 or (x == 0 and not zero):
        raise ProvenanceError("INVALID_" + label.upper())
    return x


def _canonical(data):
    try:
        body = json.dumps(data, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProvenanceError("INVALID_NONCANONICAL_RESEARCH_DATA") from exc
    if len(body) > MAX_SNAPSHOT_BYTES:
        raise ProvenanceError("ARCHIVE_PAYLOAD_TOO_LARGE")
    return body


def _source_quality(source_quality):
    if not isinstance(source_quality, dict):
        raise ProvenanceError("INVALID_SOURCE_QUALITY")
    # Explicit allowlist: no accidental credentials, API tokens or response dumps.
    safe = {key: source_quality[key] for key in _SOURCE_FIELDS if key in source_quality}
    _canonical(safe)
    return safe


def _daily_records(frame, cutoff):
    """Read Step 5 validated normalized bars without duplicating their rules."""
    if not isinstance(frame, pd.DataFrame) or list(frame.columns) != [
            "open", "high", "low", "close", "volume"]:
        raise ProvenanceError("INVALID_NORMALIZED_DAILY_FRAME")
    if len(frame) > MAX_BARS or not len(frame) or not isinstance(frame.index, pd.DatetimeIndex):
        raise ProvenanceError("INVALID_DAILY_HISTORY_LENGTH_OR_INDEX")
    records = []
    for at, row in frame.iterrows():
        if at.tzinfo is not None or at.time() != datetime.min.time():
            raise ProvenanceError("DAILY_INDEX_MUST_BE_DATE_ONLY")
        item = {"date": at.date().isoformat()}
        for field in ("open", "high", "low", "close"):
            item[field] = _positive(row[field], field)
        item["volume"] = _positive(row["volume"], "volume", zero=True)
        records.append(item)
    from .swing_scan import _validated_rows
    try:
        checked = _validated_rows(records, cutoff)
    except DataError as exc:
        raise ProvenanceError("FAILED_DAILY_SOURCE_VALIDATION") from exc
    if len(checked) != len(frame):
        raise ProvenanceError("DAILY_DATA_LENGTH_MISMATCH")
    return records



def _validate_stored_record(record):
    """A self-hashed JSON is NOT authorized to assert verified claims."""
    if record.get("backtest_ready") is not False or record.get("orders_possible") is not False:
        raise ProvenanceError("UNTRUSTED_SNAPSHOT_CLAIMS")
    kind = record.get("type")
    if kind == "DAILY_BARS":
        if record.get("corporate_actions_verified") is not False or (
                record.get("historically_point_in_time_verified") is not False) or (
                record.get("source_observed_prior_to_decision") is not False) or (
                record.get("adjustment_policy") != "UNVERIFIED_RAW_OR_MIXED"):
            raise ProvenanceError("UNTRUSTED_SNAPSHOT_CLAIMS")
        session = _date(record.get("as_of"))
        observed_text = record.get("captured_at")
        if not isinstance(observed_text, str):
            raise ProvenanceError("INVALID_RECORDED_CAPTURE_TIME")
        try:
            observed = _clock(datetime.fromisoformat(observed_text))
        except (TypeError, ValueError) as exc:
            raise ProvenanceError("INVALID_RECORDED_CAPTURE_TIME") from exc
        if observed.isoformat() != observed_text or observed.date() < session or (
                observed.date() == session and observed.time() < time(18, 0)):
            raise ProvenanceError("INVALID_RECORDED_CAPTURE_TIME")
        _name(record.get("symbol"), benchmark=True)
        if not isinstance(record.get("bars"), list):
            raise ProvenanceError("INVALID_RECORDED_DAILY_BARS")
        from .swing_scan import _validated_rows
        try:
            verified = _validated_rows(record["bars"], session)
        except DataError as exc:
            raise ProvenanceError("INVALID_RECORDED_DAILY_BARS") from exc
        if verified.index[-1].date() != session:
            raise ProvenanceError("INVALID_RECORDED_DAILY_CUTOFF")
        if record.get("source_quality") != _source_quality(record.get("source_quality")):
            raise ProvenanceError("INVALID_RECORDED_SOURCE_QUALITY")
    elif kind == "OBSERVED_UNIVERSE":
        if record.get("membership_independently_verified") is not False:
            raise ProvenanceError("UNTRUSTED_SNAPSHOT_CLAIMS")
        if record.get("universe_kind") not in _ALLOWED_MEMBERSHIP:
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
        observed_text = record.get("observed_at")
        if not isinstance(observed_text, str):
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
        try:
            observed = _clock(datetime.fromisoformat(observed_text))
        except (TypeError, ValueError) as exc:
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE") from exc
        if observed.isoformat() != observed_text or _date(
                record.get("effective_date")) > observed.date():
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
        members = record.get("members")
        if not isinstance(members, list) or not 1 <= len(members) <= MAX_MEMBERS:
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
        normalized = [_name(member) for member in members]
        if normalized != sorted(set(normalized)) or members != normalized:
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
        source = record.get("source")
        if not isinstance(source, str) or not 4 <= len(source) <= 300:
            raise ProvenanceError("INVALID_RECORDED_UNIVERSE")
    elif kind == "CORPORATE_ACTION":
        if record.get("independently_verified") is not False or (
                record.get("applied_to_ohlcv") is not False):
            raise ProvenanceError("UNTRUSTED_SNAPSHOT_CLAIMS")
        _name(record.get("symbol"))
        if record.get("action") not in _ALLOWED_ACTIONS:
            raise ProvenanceError("INVALID_RECORDED_ACTION")
        source = record.get("source")
        if not isinstance(source, str) or not 4 <= len(source) <= 300:
            raise ProvenanceError("INVALID_RECORDED_ACTION")
        observed_text = record.get("observed_at")
        if not isinstance(observed_text, str):
            raise ProvenanceError("INVALID_RECORDED_ACTION")
        try:
            observed = _clock(datetime.fromisoformat(observed_text))
        except (TypeError, ValueError) as exc:
            raise ProvenanceError("INVALID_RECORDED_ACTION") from exc
        if observed.isoformat() != observed_text or _date(
                record.get("ex_date")) > observed.date():
            raise ProvenanceError("INVALID_RECORDED_ACTION")
        if record["action"] == "CASH_DIVIDEND":
            if record.get("ratio") is not None:
                raise ProvenanceError("INVALID_RECORDED_ACTION")
            _positive(record.get("dividend_cash"), "dividend_cash")
        else:
            ratio = record.get("ratio")
            if not isinstance(ratio, list) or len(ratio) != 2 or (
                    record.get("dividend_cash") is not None):
                raise ProvenanceError("INVALID_RECORDED_ACTION")
            _positive(ratio[0], "ratio_numerator")
            _positive(ratio[1], "ratio_denominator")
    else:
        raise ProvenanceError("ARCHIVE_UNRECOGNIZED_SCHEMA")



class ResearchArchive:
    """Append-only content-addressed research data, no Git state or order APIs."""

    def __init__(self, root):
        self.root = Path(root)

    def _write(self, document):
        payload = _canonical(document)
        digest = hashlib.sha256(payload).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / (digest + ".json")
        try:
            with path.open("xb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
        except FileExistsError:
            # Identical capture is idempotent. Existing corruption must fail.
            if path.is_symlink() or path.read_bytes() != payload:
                raise ProvenanceError("ARCHIVE_HASH_COLLISION_OR_CORRUPTION")
        return digest

    def read(self, snapshot_id):
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[a-f0-9]{64}", snapshot_id):
            raise ProvenanceError("INVALID_SNAPSHOT_IDENTIFIER")
        path = self.root / (snapshot_id + ".json")
        if path.is_symlink():
            raise ProvenanceError("UNSAFE_ARCHIVE_SYMLINK")
        try:
            if not path.is_file() or path.stat().st_size > MAX_SNAPSHOT_BYTES:
                raise ProvenanceError("ARCHIVE_MISSING_OR_TOO_LARGE")
            content = path.read_bytes()
        except OSError as exc:
            raise ProvenanceError("ARCHIVE_READ_FAILED") from exc
        if hashlib.sha256(content).hexdigest() != snapshot_id:
            raise ProvenanceError("ARCHIVE_DIGEST_MISMATCH")
        try:
            record = json.loads(content)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProvenanceError("ARCHIVE_INVALID_JSON") from exc
        if not isinstance(record, dict) or record.get("schema") != SCHEMA_VERSION or (
                record.get("type") not in ("DAILY_BARS", "OBSERVED_UNIVERSE", "CORPORATE_ACTION")):
            raise ProvenanceError("ARCHIVE_UNRECOGNIZED_SCHEMA")
        if _canonical(record) != content:
            raise ProvenanceError("ARCHIVE_NONCANONICAL_DATA")
        _validate_stored_record(record)
        return record

    def capture_daily(self, ticker, frame, as_of, source_quality, *,
                      observed_at=None, benchmark=False):
        observed = _clock(observed_at)
        session = _date(as_of)
        name = _name(ticker, benchmark=benchmark)
        if observed.date() < session:
            raise ProvenanceError("CAPTURE_CANNOT_PREDATE_HISTORY")
        if observed.date() == session and observed.time() < time(18, 0):
            raise ProvenanceError("CURRENT_SESSION_EOD_NOT_FINAL")
        records = _daily_records(frame, session)
        if records[-1]["date"] != session.isoformat():
            raise ProvenanceError("HISTORY_MUST_END_AT_DECISION_DATE")
        quality = _source_quality(source_quality)
        data = {
            "schema": SCHEMA_VERSION, "type": "DAILY_BARS",
            "symbol": name, "as_of": session.isoformat(),
            "captured_at": observed.isoformat(), "bars": records,
            "source_quality": quality,
            "adjustment_policy": "UNVERIFIED_RAW_OR_MIXED",
            "corporate_actions_verified": False,
            "historically_point_in_time_verified": False,
            "source_observed_prior_to_decision": False,
            "backtest_ready": False, "orders_possible": False,
        }
        identity = self._write(data)
        return {"snapshot_id": identity, "kind": "DAILY_BARS",
                "captured_at": observed.isoformat(), "as_of": session.isoformat(),
                "bars": len(records), "backtest_ready": False}

    def capture_screen_context(self, tickers, benchmark_frame, decision_date, *,
                               observed_at=None, universe_source):
        """Record the observed (NOT historical/PIT-certified) universe and Nifty."""
        observed = _clock(observed_at)
        session = _date(decision_date)
        if observed.date() == session and observed.time() < time(18, 0):
            raise ProvenanceError("CURRENT_SESSION_EOD_NOT_FINAL")
        if not isinstance(universe_source, str) or len(universe_source) < 4:
            raise ProvenanceError("MISSING_UNIVERSE_SOURCE")
        # Static constituent lists captured today must never masquerade as
        # historical membership as known on an earlier signal date.
        membership = self.capture_universe(
            tickers, universe_kind="CUSTOM_NSE_EQ",
            effective_date=observed.date(), source=universe_source,
            observed_at=observed)
        quality = {"recent_provider": "YAHOO", "history_provider": "YAHOO",
                   "recent_bars": 0, "verified_overlap": 0,
                   "latest_date": session.isoformat(), "bars": len(benchmark_frame),
                   "corporate_actions_verified": False}
        benchmark = self.capture_daily("^NSEI", benchmark_frame, session,
                                       quality, observed_at=observed,
                                       benchmark=True)
        return {"universe": membership["snapshot_id"],
                "benchmark": benchmark["snapshot_id"], "stocks": {},
                "membership_point_in_time_verified": False,
                "corporate_actions_verified": False, "backtest_ready": False}

    def capture_universe(self, members, *, universe_kind, effective_date,
                         source, observed_at=None):
        observed = _clock(observed_at)
        effective = _date(effective_date)
        if effective > observed.date():
            raise ProvenanceError("FUTURE_MEMBERSHIP_EFFECTIVE_DATE")
        if universe_kind not in _ALLOWED_MEMBERSHIP:
            raise ProvenanceError("UNRECOGNIZED_UNIVERSE_CLASS")
        if not isinstance(source, str) or not 4 <= len(source) <= 300:
            raise ProvenanceError("MISSING_UNIVERSE_SOURCE")
        if not isinstance(members, (list, tuple)) or not 1 <= len(members) <= MAX_MEMBERS:
            raise ProvenanceError("INVALID_UNIVERSE_MEMBERS")
        names = [_name(item) for item in members]
        if len(names) != len(set(names)):
            raise ProvenanceError("DUPLICATE_UNIVERSE_MEMBER")
        data = {
            "schema": SCHEMA_VERSION, "type": "OBSERVED_UNIVERSE",
            "universe_kind": universe_kind, "source": source,
            "observed_at": observed.isoformat(),
            "effective_date": effective.isoformat(),
            "members": sorted(names), "membership_independently_verified": False,
            "backtest_ready": False, "orders_possible": False,
        }
        identity = self._write(data)
        return {"snapshot_id": identity, "kind": "OBSERVED_UNIVERSE",
                "observed_at": observed.isoformat(), "effective_date": effective.isoformat(),
                "members": len(names), "backtest_ready": False}

    def members_known_at(self, snapshot_id, decision_at):
        """Never use a present-day static universe to assert past membership."""
        record = self.read(snapshot_id)
        if record["type"] != "OBSERVED_UNIVERSE":
            raise ProvenanceError("ARCHIVE_NOT_UNIVERSE")
        decision = _clock(decision_at)
        recorded = _clock(datetime.fromisoformat(record["observed_at"]))
        if recorded > decision:
            raise ProvenanceError("LOOKAHEAD_MEMBERSHIP_SNAPSHOT")
        if _date(record["effective_date"]) > decision.date():
            raise ProvenanceError("UNIVERSE_NOT_YET_EFFECTIVE")
        return tuple(record["members"])

    def capture_corporate_action(self, ticker, *, action, ex_date,
                                 source, observed_at=None, ratio=None,
                                 dividend_cash=None):
        observed = _clock(observed_at)
        effective = _date(ex_date)
        name = _name(ticker)
        if action not in _ALLOWED_ACTIONS:
            raise ProvenanceError("UNSUPPORTED_CORPORATE_ACTION")
        if effective > observed.date():
            raise ProvenanceError("FUTURE_CORPORATE_ACTION_NOT_OBSERVED")
        if not isinstance(source, str) or not 4 <= len(source) <= 300:
            raise ProvenanceError("MISSING_ACTION_EVIDENCE")
        if action == "CASH_DIVIDEND":
            if ratio is not None:
                raise ProvenanceError("DIVIDEND_CANNOT_HAVE_SPLIT_RATIO")
            cash = _positive(dividend_cash, "dividend_cash")
            value = None
        else:
            if dividend_cash is not None or not isinstance(ratio, (tuple, list)) or len(ratio) != 2:
                raise ProvenanceError("INVALID_SPLIT_OR_BONUS_RATIO")
            numerator = _positive(ratio[0], "ratio_numerator")
            denominator = _positive(ratio[1], "ratio_denominator")
            value = [numerator, denominator]
            cash = None
        data = {"schema": SCHEMA_VERSION, "type": "CORPORATE_ACTION",
                "symbol": name, "action": action, "ex_date": effective.isoformat(),
                "source": source, "observed_at": observed.isoformat(),
                "ratio": value, "dividend_cash": cash,
                "independently_verified": False, "applied_to_ohlcv": False,
                "backtest_ready": False, "orders_possible": False}
        identity = self._write(data)
        return {"snapshot_id": identity, "kind": "CORPORATE_ACTION",
                "observed_at": observed.isoformat(), "independently_verified": False}

    def describe(self, snapshot_id):
        """Bounded read-only receipt with all unverified claims clearly shown."""
        record = self.read(snapshot_id)
        info = {"snapshot_id": snapshot_id, "type": record["type"],
                "hash_verified": True, "backtest_ready": False,
                "orders_possible": False}
        if record["type"] == "DAILY_BARS":
            info.update({"symbol": record["symbol"], "as_of": record["as_of"],
                         "captured_at": record["captured_at"],
                         "bars": len(record["bars"]),
                         "corporate_actions_verified": False,
                         "historically_point_in_time_verified": False})
        elif record["type"] == "OBSERVED_UNIVERSE":
            info.update({"kind": record["universe_kind"],
                         "observed_at": record["observed_at"],
                         "effective_date": record["effective_date"],
                         "members": len(record["members"]),
                         "membership_independently_verified": False})
        else:
            info.update({"symbol": record["symbol"], "action": record["action"],
                         "ex_date": record["ex_date"],
                         "independently_verified": False,
                         "applied_to_ohlcv": False})
        return info

    def require_backtest_ready(self, *identifiers):
        """No v1 snapshot can certify point-in-time prices or membership.

        A hash is self-checking, not a trusted signature. Even a perfectly
        hashed, caller-created JSON with backtest_ready=true must fail.
        A later validated corporate-action/member source can add an audited
        approval mechanism; never trust arbitrary stored boolean flags.
        """
        if not identifiers:
            raise ProvenanceError("NO_BACKTEST_INPUT_SNAPSHOTS")
        for identifier in identifiers:
            self.read(identifier)
        raise ProvenanceError("POINT_IN_TIME_BACKTEST_NOT_VERIFIED")


def main(argv=None):
    """Verify one saved artifact's bytes/schema without networking or writes."""
    import argparse
    import sys
    parser = argparse.ArgumentParser(
        prog="python -m india_trader research-archive",
        description="Read-only verification of an immutable research snapshot")
    parser.add_argument("--archive-dir", required=True)
    parser.add_argument("--snapshot-id", required=True)
    args = parser.parse_args(argv)
    try:
        receipt = ResearchArchive(args.archive_dir).describe(args.snapshot_id)
        print(json.dumps({"status": "VERIFIED", **receipt}, sort_keys=True,
                         allow_nan=False))
        return 0
    except (ProvenanceError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"status": "REJECTED", "hash_verified": False,
                          "orders_possible": False,
                          "reason": type(exc).__name__}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
