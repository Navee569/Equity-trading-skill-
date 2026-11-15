"""F07: derive positional review months ONLY from completed paper batches.

A snapshot's text month labels are not evidence. This module checks the
actual original overnight positional ledger's completed strategy-versioned
batch records before permitting a monthly observation gate. Baseline Clenow
weekly reviews are counted as distinct months *observed*, never mislabelled
as actual monthly rebalances. No account mutations or fabricated reports.
"""
from __future__ import annotations

from datetime import date, datetime, time
import re

from .core import IST
from .strategy_contracts import CANDIDATES, LEGACY

MONTH = re.compile(r"^\d{4}-(0[1-9]|1[012])$")


class MonthlyProofError(ValueError):
    pass


def clock(value):
    try:
        if not isinstance(value, str):
            raise TypeError("requires ISO string")
        at = datetime.fromisoformat(value)
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("timezone required")
        return at.astimezone(IST)
    except (ValueError, TypeError) as exc:
        raise MonthlyProofError("MONTHLY_REVIEW_TIMESTAMP_UNVERIFIED") from exc


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (ValueError, TypeError, AttributeError):
        pass
    raise MonthlyProofError("MONTHLY_REVIEW_SOURCE_DATE_UNVERIFIED")


def derive(state, label, captured_at):
    """Return one immutable first completion receipt per distinct month.

    Only REVIEWED no-action and SETTLED active batch statuses count. Merely
    STAGED or CANCELLED batch proposals never meet the observation milestone.
    """
    if label not in ("baseline", "gemini"):
        raise MonthlyProofError("UNKNOWN_HISTORICAL_OBSERVATION_PROFILE")
    expected = (LEGACY if label == "baseline" else CANDIDATES)["positional"]
    if (not isinstance(state, dict) or
            state.get("account_kind") != "OVERNIGHT_PAPER" or
            state.get("overnight_strategy") != "positional" or
            state.get("active_strategy_version") != expected):
        raise MonthlyProofError("INVALID_POSITIONAL_REVIEW_LEDGER")
    batches = state.get("overnight_batches")
    if not isinstance(batches, list):
        raise MonthlyProofError("MISSING_VERSIONED_OVERNIGHT_BATCH_JOURNAL")
    cutoff = clock(captured_at)
    eligible = {}
    seen_ids = set()
    for batch in batches:
        if not isinstance(batch, dict) or not isinstance(batch.get("id"), str):
            raise MonthlyProofError("CORRUPT_POSITIONAL_REVIEW_BATCH")
        if batch["id"] in seen_ids:
            raise MonthlyProofError("DUPLICATE_POSITIONAL_REVIEW_BATCH_ID")
        seen_ids.add(batch["id"])
        if batch.get("strategy_version") != expected:
            # Legitimate older weekly batches in a candidate ledger are not
            # evidence that the candidate was reviewed or rebalanced.
            continue
        status = batch.get("status")
        if status not in ("REVIEWED", "SETTLED"):
            if status not in ("STAGED", "CANCELLED", "EXPIRED"):
                raise MonthlyProofError("UNKNOWN_POSITIONAL_BATCH_STATE")
            continue
        session = _date(batch.get("source_date"))
        month = session.isoformat()[:7]
        if not MONTH.fullmatch(month):
            raise MonthlyProofError("INVALID_MONTHLY_OBSERVATION_MONTH")
        if label == "gemini" and batch.get("rebalance_month") != month:
            raise MonthlyProofError("GEMINI_MONTHLY_REBALANCE_MONTH_MISMATCH")
        source_at = clock(batch.get("source_generated_at"))
        staged_at = clock(batch.get("staged_at"))
        settled_at = clock(batch.get("settled_at"))
        actions = batch.get("actions")
        if not isinstance(actions, list):
            raise MonthlyProofError("ORIGINAL_POSITIONAL_REVIEW_ACTIONS_MISSING")
        settlement_session=None
        if status=="SETTLED":
            settlement_session=_date(batch.get("settlement_session"))
            if (settlement_session<=session or not actions or
                    settled_at.date()<settlement_session):
                raise MonthlyProofError("UNSETTLED_OR_SAME_DAY_MONTHLY_REBALANCE")
        elif actions or batch.get("settlement_session") is not None:
            raise MonthlyProofError("REVIEWED_WITHOUT_TRUSTWORTHY_NO_ACTION_STATE")
        final_eod = datetime.combine(session, time(18, 0), IST)
        if (session > cutoff.date() or source_at < final_eod or
                source_at > staged_at or staged_at > settled_at or
                settled_at > cutoff):
            raise MonthlyProofError("NONCHRONOLOGICAL_COMPLETED_MONTHLY_REVIEW")
        proof = {
            "month": month,
            "batch_id": batch["id"],
            "source_date": session.isoformat(),
            "source_generated_at": source_at.isoformat(),
            "settled_at": settled_at.isoformat(),
            "status": status,
            "settlement_session": (
                settlement_session.isoformat() if settlement_session else None),
            "action_count":len(actions),
            "strategy_version": expected,
            "source_review_type": (
                "GEMINI_COMPLETED_MONTH_END_MOMENTUM" if label == "gemini"
                else "BASELINE_COMPLETED_CLENOW_WEEKLY_REVIEW_MONTH"),
        }
        if month in eligible:
            if label == "gemini":
                raise MonthlyProofError("DUPLICATE_GEMINI_MONTHLY_REBALANCE")
            # Original Clenow reviews every week. One successful weekly
            # completed review proves this calendar month was OBSERVED.
            if (proof["settled_at"], proof["batch_id"]) < (
                    eligible[month]["settled_at"], eligible[month]["batch_id"]):
                eligible[month] = proof
        else:
            eligible[month] = proof
    return [eligible[k] for k in sorted(eligible)]


def validate(proofs, label, observed_at):
    """Validate carried-forward batch receipts; never accept bare strings."""
    expected = (LEGACY if label == "baseline" else CANDIDATES)["positional"]
    if not isinstance(proofs, list):
        raise MonthlyProofError("MISSING_COMPLETED_MONTHLY_REVIEW_PROOFS")
    observed = clock(observed_at)
    prev_month = None
    seen_batches = set()
    for proof in proofs:
        if not isinstance(proof, dict) or set(proof) != {
                "month","batch_id","source_date","source_generated_at",
                "settled_at","status","settlement_session","action_count",
                "strategy_version","source_review_type"}:
            raise MonthlyProofError("MALFORMED_MONTHLY_REVIEW_PROOF")
        session = _date(proof["source_date"])
        month = session.isoformat()[:7]
        if (not MONTH.fullmatch(month) or proof["month"] != month or
                prev_month is not None and month <= prev_month or
                not isinstance(proof["batch_id"], str) or
                proof["batch_id"] in seen_batches or
                len(proof["batch_id"]) < 8 or
                proof["status"] not in ("REVIEWED","SETTLED") or
                proof["strategy_version"] != expected or
                proof["source_review_type"] != (
                    "GEMINI_COMPLETED_MONTH_END_MOMENTUM"
                    if label=="gemini" else
                    "BASELINE_COMPLETED_CLENOW_WEEKLY_REVIEW_MONTH")):
            raise MonthlyProofError("UNVERIFIED_OR_DUPLICATE_MONTHLY_REVIEW")
        source_at = clock(proof["source_generated_at"])
        settled_at = clock(proof["settled_at"])
        if (type(proof["action_count"]) is not int or
                proof["action_count"]<0):
            raise MonthlyProofError("UNVERIFIED_MONTHLY_ACTION_COUNT")
        if proof["status"]=="SETTLED":
            settled_session=_date(proof["settlement_session"])
            if (settled_session<=session or
                    proof["action_count"]==0 or
                    settled_at.date()<settled_session):
                raise MonthlyProofError("MONTHLY_SETTLEMENT_NOT_AFTER_SOURCE")
        elif (proof["action_count"] != 0 or
              proof["settlement_session"] is not None):
            raise MonthlyProofError("REVIEW_ONLY_WITH_NONEMPTY_ACTIONS")
        if (source_at < datetime.combine(session,time(18),IST) or
                settled_at < source_at or settled_at > observed):
            raise MonthlyProofError("FUTURE_OR_PRE_EOD_MONTHLY_REVIEW")
        seen_batches.add(proof["batch_id"])
        prev_month = month
    return [p["month"] for p in proofs]
