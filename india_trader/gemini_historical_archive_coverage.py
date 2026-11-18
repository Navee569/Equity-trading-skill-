"""F10 strict archival coverage report; never certify authenticity from a hash.

The existing Ed25519 manifest establishes that the trusted reviewer signed
the files. This independent completeness walk checks the days, constituent
prices, surveillance, adjustments and executable microstructure needed for
the requested research scope. A signer cannot manufacture missing history.
"""
from __future__ import annotations

from datetime import timedelta

from .gemini_point3_provenance import clock, day
from .gemini_point3_signal_research import (
    Point3Dataset, HistoricalSignalError, _at)


class HistoricalCoverageError(ValueError):
    pass


def coverage_report(data, *, start=None, end=None, require_all_level1=True):
    if not isinstance(data, Point3Dataset):
        raise HistoricalCoverageError("TRUST_ANCHORED_POINT3_DATASET_REQUIRED")
    dates = list(data.sessions)
    if not dates:
        raise HistoricalCoverageError("MISSING_SIGNED_NSE_CASH_DATES")
    begin = day(start) if start is not None else dates[0]
    finish = day(end) if end is not None else dates[-1]
    if begin > finish:
        raise HistoricalCoverageError("INVALID_HISTORICAL_COVERAGE_WINDOW")
    scoped = [session for session in dates if begin <= session <= finish]
    gaps = {}
    totals = {}
    sample_limit = 20
    required_stock_days = 0

    def missing(kind, key):
        totals[kind] = totals.get(kind, 0) + 1
        if len(gaps.setdefault(kind, [])) < sample_limit:
            gaps[kind].append(key)

    # The signed cash-session calendar has an immutable sessions-only schema.
    # Holidays/exceptional weekday closures must have their OWN retained raw
    # NSE source, independently reviewed and signed under the same F10 key.
    # Never read an unsigned "holidays" field that the archive rejects.
    closure_map = {}
    documents = getattr(data.archive, "documents", None)
    if not isinstance(documents, dict) or "NSE_CLOSURES" not in documents:
        missing("OFFICIAL_NON_TRADING_DAY_REGISTER", begin.isoformat())
    else:
        closures = data.archive.content("NSE_CLOSURES")
        if (set(closures) != {"schema", "kind", "sessions"} or
                closures["schema"] != 1 or
                closures["kind"] != "NSE_CLOSURES" or
                not isinstance(closures["sessions"], dict)):
            raise HistoricalCoverageError("INVALID_SIGNED_NSE_CLOSURES_SCHEMA")
        original_issuer_hashes = {
            part["issuer_raw_sha256"]
            for part in documents["NSE_CLOSURES"]
        }
        for date_text, item in closures["sessions"].items():
            d = day(date_text)
            if (not isinstance(item, dict) or
                    set(item) != {"published_at", "source_packet_sha256",
                                  "reason"} or
                    not isinstance(item["reason"], str) or
                    not item["reason"].strip() or
                    not isinstance(item["source_packet_sha256"], str) or
                    len(item["source_packet_sha256"]) != 64):
                raise HistoricalCoverageError("INVALID_SIGNED_OFFICIAL_CLOSURE")
            if item["source_packet_sha256"] not in original_issuer_hashes:
                raise HistoricalCoverageError(
                    "NSE_CLOSURE_NOT_BOUND_TO_SIGNED_ORIGINAL_ISSUER_BYTES")
            if clock(item["published_at"]) > _at(d, 9, 15):
                raise HistoricalCoverageError("POST_SESSION_NSE_CLOSURE_LOOKAHEAD")
            closure_map[d] = item
        cursor = begin
        signed_sessions = set(dates)
        while cursor <= finish:
            if cursor in signed_sessions and cursor in closure_map:
                raise HistoricalCoverageError("NSE_SESSION_MARKED_OPEN_AND_CLOSED")
            if (cursor.weekday() < 5 and cursor not in signed_sessions
                    and cursor not in closure_map):
                missing("UNACCOUNTED_WEEKDAY_NSE_SESSION", cursor.isoformat())
            cursor += timedelta(days=1)
    if not scoped or begin > dates[-1] or finish < dates[0]:
        missing("REQUESTED_SESSION_ENDPOINTS_NOT_COVERED",
                begin.isoformat() + ".." + finish.isoformat())
    daily_dates = {
        ticker: {day(row["date"]) for row in rows}
        for ticker, rows in data.daily.items()
    }
    for session in scoped:
        stamp = session.isoformat()
        # As-of membership is determined at the opening, not after closing.
        try:
            members = data.members_at(_at(session, 9, 15))
        except HistoricalSignalError:
            missing("NO_ASOF_NIFTY500_MEMBERSHIP", stamp)
            continue
        required_stock_days += len(members)
        if not 495 <= len(members) <= 510:
            missing("NOT_500_ASOF_CONSTITUENTS", stamp)
        for ticker in ("^NIFTY500", "^NSEI", "^INDIAVIX"):
            if session not in daily_dates.get(ticker, set()):
                missing("INDEX_OR_VIX_DAILY_BAR", stamp + ":" + ticker)
        recorded_eligibility = data.eligibility.get(stamp)
        recorded_adjustments = data.adjustments.get(stamp)
        historical_intraday = data.five_min.get(stamp)
        historical_level1 = data.level1.get(stamp)
        for ticker in members:
            item = stamp + ":" + ticker
            if session not in daily_dates.get(ticker, set()):
                missing("NIFTY500_CONSTITUENT_DAILY_OHLCV", item)
            if (not isinstance(recorded_eligibility, dict) or
                    ticker not in recorded_eligibility):
                missing("EXPLICIT_DATED_ELIGIBILITY", item)
            if (not isinstance(recorded_adjustments, dict) or
                    ticker not in recorded_adjustments):
                missing("CORPORATE_ADJUSTMENT_OR_NONE_DECLARATION", item)
            if (not isinstance(historical_intraday, dict) or
                    not historical_intraday.get(ticker)):
                missing("FIVE_MINUTE_INTRADAY_ARCHIVE", item)
            if (require_all_level1 and (
                    not isinstance(historical_level1, dict) or
                    not historical_level1.get(ticker))):
                missing("ORIGINAL_EXECUTABLE_LEVEL1_ARCHIVE", item)
    required = (
        "OFFICIAL_NON_TRADING_DAY_REGISTER",
        "UNACCOUNTED_WEEKDAY_NSE_SESSION",
        "REQUESTED_SESSION_ENDPOINTS_NOT_COVERED",
        "NO_ASOF_NIFTY500_MEMBERSHIP",
        "NOT_500_ASOF_CONSTITUENTS",
        "INDEX_OR_VIX_DAILY_BAR",
        "NIFTY500_CONSTITUENT_DAILY_OHLCV",
        "EXPLICIT_DATED_ELIGIBILITY",
        "CORPORATE_ADJUSTMENT_OR_NONE_DECLARATION",
        "FIVE_MINUTE_INTRADAY_ARCHIVE",
    ) + (("ORIGINAL_EXECUTABLE_LEVEL1_ARCHIVE",) if require_all_level1 else ())
    complete = bool(scoped) and not any(totals.get(kind, 0) for kind in required)
    return {
        "status": ("SIGNED_ARCHIVE_COVERAGE_STRUCTURALLY_COMPLETE"
                   if complete else "INCOMPLETE_SIGNED_HISTORICAL_COVERAGE"),
        "range_start": begin.isoformat(),
        "range_end": finish.isoformat(),
        "signed_cash_sessions_examined": len(scoped),
        "asof_stock_day_observations_required": required_stock_days,
        "missing_counts": totals,
        "missing_examples": gaps,
        "verified_archive_identity_sha256": data.archive.identity,
        "signed_review_is_not_original_exchange_authenticity": True,
        "historical_publisher_authenticity_certified": False,
        "complete_trading_coverage_requires_independent_issuer_review": True,
        "no_synthetic_market_records_inserted": True,
    }
