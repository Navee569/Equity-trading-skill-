"""Dated and provenance-labelled positional eligibility inputs.

NSE Nifty 500 membership and daily OHLC alone do not establish current
ASM/GSM/T2T, circuit-hit history or split/bonus price adjustment. Never
invent positive safety flags: a missing verified snapshot blocks new entries.
A separate ingest job may populate the explicit bounded source document.
"""
from __future__ import annotations
from datetime import date, datetime, time
import hashlib
import json
from pathlib import Path

from .core import IST


class EligibilityError(ValueError):
    pass



def audit_path(root, as_of, members=None):
    """Select immutable evidence for this exact membership, retaining old audits."""
    folder = Path(root) / "trader/state/overnight/eligibility"
    canonical = folder / (as_of.isoformat() + ".json")
    if members is None:
        # Historical recovery is bound to its recorded audit, not today's
        # membership or credentials. Live callers pass their verified members.
        if any(p.is_symlink() for p in (canonical, *canonical.parents)):
            raise EligibilityError("ELIGIBILITY_AUDIT_SYMLINK")
        return canonical
    digest = hashlib.sha256("\n".join(sorted(members)).encode()).hexdigest()
    version = folder / "membership" / digest / canonical.name
    if any(p.is_symlink() for p in (canonical, version, *version.parents)):
        raise EligibilityError("ELIGIBILITY_AUDIT_SYMLINK")
    if version.is_file():
        return version
    if canonical.is_file():
        if canonical.stat().st_size > 2_000_000:
            raise EligibilityError("ELIGIBILITY_AUDIT_OVERSIZED")
        record = json.loads(canonical.read_bytes())
        if record.get("universe_sha256") != digest:
            return version
    return canonical


def recovery_folder(root, destination, as_of, record=None):
    """Keep overlays bound to the immutable membership revision they describe."""
    if record is None:
        path = audit_path(root, as_of)
        record = json.loads(path.read_bytes()) if path.is_file() else {}
    folder = Path(root) / destination / as_of.isoformat()
    if record.get("membership_revision") is True:
        digest = record["universe_sha256"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise EligibilityError("INVALID_ELIGIBILITY_MEMBERSHIP_DIGEST")
        folder = folder / "membership" / digest
    if any(p.is_symlink() for p in (folder, *folder.parents)):
        raise EligibilityError("ELIGIBILITY_RECOVERY_SYMLINK")
    return folder


def load(root, as_of, members, *, now=None):
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise EligibilityError("INVALID_ELIGIBILITY_DATE")
    path = audit_path(root, as_of, members)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise EligibilityError("DATED_EXCHANGE_ELIGIBILITY_EVIDENCE_UNAVAILABLE")
    try:
        raw = path.read_bytes()
        record = json.loads(raw)
        if (not isinstance(record, dict) or record.get("schema") != 1 or
                record.get("as_of") != as_of.isoformat() or
                record.get("benchmark") != "NIFTY500" or
                record.get("orders_possible") is not False or
                record.get("source_kind") != "DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT"):
            raise EligibilityError("INVALID_ELIGIBILITY_SNAPSHOT_SCHEMA")
        stamp = datetime.fromisoformat(record["captured_at"])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise EligibilityError("NAIVE_ELIGIBILITY_AUDIT_TIME")
        created = stamp.astimezone(IST)
        clock = datetime.now(IST) if now is None else now.astimezone(IST)
        if not datetime.combine(as_of, time(17, 0), IST) <= created <= clock:
            raise EligibilityError("ELIGIBILITY_NOT_FINAL_OR_FUTURE_DATED")
        names = list(sorted(members))
        digest = hashlib.sha256("\n".join(names).encode()).hexdigest()
        if record.get("universe_sha256") != digest:
            raise EligibilityError("ELIGIBILITY_MEMBERSHIP_FINGERPRINT_MISMATCH")
        source = record.get("source")
        if (not isinstance(source, dict) or
                any(not isinstance(source.get(k), str) or len(source[k]) < 8
                    for k in ("sector", "surveillance", "circuit", "adjustments"))):
            raise EligibilityError("ELIGIBILITY_AUDIT_SOURCES_MISSING")
        items = record.get("stocks")
        if not isinstance(items, dict) or not items or not set(items) <= set(names):
            raise EligibilityError("ELIGIBILITY_STOCK_RECORDS_INVALID")
        from .positional_sector_recovery import apply, RecoveryError
        from .positional_evidence_recovery import EvidenceRecoveryError
        try:
            items = apply(root, record, raw, now=clock)
            from .positional_evidence_recovery import apply as apply_sources
            return apply_sources(root, record, raw, items, now=clock)
        except (RecoveryError, EvidenceRecoveryError) as exc:
            raise EligibilityError(str(exc)) from exc
    except (KeyError, TypeError, UnicodeError, ValueError, OSError) as exc:
        if isinstance(exc, EligibilityError):
            raise
        raise EligibilityError("DATED_EXCHANGE_ELIGIBILITY_EVIDENCE_UNAVAILABLE") from exc


def inspect(root, as_of, members, *, now=None):
    try:
        items = load(root, as_of, members, now=now)
        from .positional_sector_recovery import quality
        missing = sorted(set(members) - set(items))
        return {"status": "PARTIAL" if missing else "COMPLETE",
                "available": len(items), "missing": len(missing),
                "missing_sample": missing[:20], "paper_only": True,
                "evidence_quality": quality(items)}
    except EligibilityError as exc:
        return {"status": "UNAVAILABLE", "reason": str(exc),
                "available": 0, "missing": len(members), "paper_only": True}
