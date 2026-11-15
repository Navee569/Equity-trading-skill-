"""F10: local, independently trust-anchored historical source verification.

Historical integrity is not established by a SHA256 *printed inside its own*
input. This module verifies the original archival bytes against a separately
Ed25519-signed manifest and an EXTERNAL, pre-trusted auditor public key.
A valid signature proves the trusted reviewer's attestation, not that an
exchange actually issued every historical market value. The source-specific
review remains the auditor's responsibility. No network or broker actions.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import argparse
import base64
import json
import re

from .core import IST


class SourceAuditError(ValueError):
    pass


KINDS = frozenset((
    "MEMBERSHIP", "NSE_CALENDAR", "DAILY_OHLCV", "NSE_ELIGIBILITY",
    "CORPORATE_ADJUSTMENTS", "FIVE_MINUTE_OHLCV", "EXECUTABLE_LEVEL1",
    # Optional eighth source: independently reviewed contemporaneous AI,
    # 1m candle, macro, and final pre-fill risk decision receipts.
    "ENTRY_DECISION_TRACE",
    # Signed original decision packets for per-fill SELL provenance and
    # chronological cross-sleeve order/reservation journal receipts.
    "EXIT_DECISION_TRACE", "CAPITAL_EVENT_TRACE", "NSE_CLOSURES",
    "BROKER_TARIFF_HISTORY",
))
OPTIONAL_KINDS = frozenset((
    "ENTRY_DECISION_TRACE", "EXIT_DECISION_TRACE",
    "CAPITAL_EVENT_TRACE", "NSE_CLOSURES",
    "BROKER_TARIFF_HISTORY"))
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
POLICY = "EXTERNALLY_TRUST_ANCHORED_ED25519_V1"
MAX_DOC_BYTES = 300 * 1024 * 1024


def canonical(doc):
    try:
        return json.dumps(doc, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SourceAuditError("NONCANONICAL_SIGNED_MARKET_DATA") from exc


def digest(doc):
    return sha256(canonical(doc)).hexdigest()


def clock(text):
    if not isinstance(text, str):
        raise SourceAuditError("MISSING_DATED_SOURCE_TIMESTAMP")
    try:
        instant = datetime.fromisoformat(text)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("time zone required")
        return instant.astimezone(IST)
    except ValueError as exc:
        raise SourceAuditError("INVALID_OR_NAIVE_SOURCE_TIMESTAMP") from exc


def day(text):
    try:
        result = date.fromisoformat(text)
        if result.isoformat() == text:
            return result
    except (TypeError, ValueError, AttributeError):
        pass
    raise SourceAuditError("NONCANONICAL_MARKET_DAY")


def safe_path(root: Path, relative: str) -> Path:
    if (not isinstance(relative, str) or not relative or
            "\\" in relative or relative.startswith("/") or
            any(part in ("", ".", "..") for part in relative.split("/"))):
        raise SourceAuditError("UNSAFE_ARCHIVE_RELATIVE_PATH")
    requested = root.joinpath(*relative.split("/"))
    if any(item.is_symlink() for item in (requested, *requested.parents)):
        raise SourceAuditError("SYMLINKED_ORIGINAL_SOURCE_REJECTED")
    real = requested.resolve()
    if root != real and root not in real.parents:
        raise SourceAuditError("ARCHIVE_PATH_ESCAPES_SOURCE_ROOT")
    if not real.is_file():
        raise SourceAuditError("MISSING_ORIGINAL_MARKET_SOURCE_FILE")
    return real


def _parse_original(path):
    if not path.is_file() or path.stat().st_size > MAX_DOC_BYTES:
        raise SourceAuditError("OVERSIZE_OR_MISSING_MARKET_ARCHIVE")
    raw = path.read_bytes()
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("original document must be an object")
    except (ValueError, UnicodeError) as exc:
        raise SourceAuditError("INVALID_ORIGINAL_ARCHIVE_JSON") from exc
    return raw, obj


def _verify_signature(payload, attestation, trust_store):
    if (not isinstance(trust_store, dict) or
            set(trust_store) != {"schema", "reviewers"} or
            trust_store["schema"] != 1 or
            not isinstance(trust_store["reviewers"], dict)):
        raise SourceAuditError("INVALID_EXTERNAL_REVIEWER_TRUST_STORE")
    if (not isinstance(attestation, dict) or
            set(attestation) != {"reviewer", "signed_at", "signature_base64"}):
        raise SourceAuditError("INCOMPLETE_REVIEWER_SIGNATURE")
    reviewer = attestation["reviewer"]
    if not isinstance(reviewer, str) or reviewer not in trust_store["reviewers"]:
        raise SourceAuditError("REVIEWER_NOT_IN_INDEPENDENT_TRUST_STORE")
    trusted_hex = trust_store["reviewers"][reviewer]
    if (not isinstance(trusted_hex, str) or
            not re.fullmatch(r"[0-9a-f]{64}", trusted_hex)):
        raise SourceAuditError("INVALID_EXTERNAL_ED25519_PUBLIC_KEY")
    clock(attestation["signed_at"])
    try:
        signature = base64.b64decode(attestation["signature_base64"],
                                     validate=True)
        if len(signature) != 64:
            raise ValueError("wrong signature size")
        # Optional off-line audit dependency. If unavailable, FAIL closed:
        # no unsigned or unverified archival tape may be marked trustworthy.
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
        Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(trusted_hex)).verify(signature, canonical(payload))
    except (ImportError, ValueError, TypeError) as exc:
        raise SourceAuditError("ED25519_VERIFICATION_UNAVAILABLE_OR_INVALID") from exc
    except Exception as exc:
        raise SourceAuditError("EXTERNAL_REVIEWER_SIGNATURE_INVALID") from exc
    return reviewer


class AuditedArchive:
    """No free-form internet claims: verify signed provenance and raw bytes.

    The trust-store path must be outside the source root; it cannot be an
    unsigned key bundled with its own data. The manifest contains only
    normalized source references, while the actual JSON bytes stay on disk.
    """

    def __init__(self, root, manifest_path, independent_trust_path):
        root = Path(root).expanduser().absolute()
        manifest_path = Path(manifest_path).expanduser().absolute()
        trust_path = Path(independent_trust_path).expanduser().absolute()
        if (not root.is_dir() or
                any(p.is_symlink() for p in (
                    root, *root.parents, manifest_path, *manifest_path.parents,
                    trust_path, *trust_path.parents))):
            raise SourceAuditError("SOURCE_ROOT_OR_TRUST_PATH_UNSAFE")
        self.root = root.resolve()
        self.manifest_path = manifest_path
        if self.root == trust_path or self.root in trust_path.parents:
            raise SourceAuditError("TRUST_ANCHOR_MUST_BE_OUTSIDE_SOURCE_ARCHIVE")
        raw_manifest, manifest = _parse_original(manifest_path)
        _, trust = _parse_original(trust_path)
        if (set(manifest) != {"schema", "mode", "dataset", "documents",
                              "attestation"} or
                manifest["schema"] != 1 or
                manifest["mode"] != "PAPER_ONLY" or
                not isinstance(manifest["dataset"], str) or
                not isinstance(manifest["documents"], list)):
            raise SourceAuditError("UNSUPPORTED_SIGNED_ARCHIVE_MANIFEST")
        payload = {key: deepcopy(value) for key, value in manifest.items()
                   if key != "attestation"}
        self.reviewer = _verify_signature(payload, manifest["attestation"],
                                          trust)
        self.manifest_digest = sha256(raw_manifest).hexdigest()
        signed_at = clock(manifest["attestation"]["signed_at"])
        self.documents = {kind: [] for kind in KINDS}
        seen_paths = set()
        for receipt in manifest["documents"]:
            expected = {
                "kind", "path", "sha256", "publisher", "source_locator",
                "published_at", "retrieved_at", "covered_through",
                "original_format", "review_note",
                "original_raw_path", "original_raw_sha256",
            }
            if not isinstance(receipt, dict) or set(receipt) != expected:
                raise SourceAuditError("MISSING_ARCHIVAL_SOURCE_METADATA")
            kind = receipt["kind"]
            if kind not in KINDS:
                raise SourceAuditError("UNKNOWN_ARCHIVAL_SOURCE_KIND")
            if receipt["path"] in seen_paths:
                raise SourceAuditError("DUPLICATE_ORIGINAL_SOURCE_FILE")
            seen_paths.add(receipt["path"])
            if (not isinstance(receipt["sha256"], str) or
                    not HASH_RE.fullmatch(receipt["sha256"]) or
                    not isinstance(receipt["publisher"], str) or
                    len(receipt["publisher"]) < 3 or
                    not isinstance(receipt["source_locator"], str) or
                    len(receipt["source_locator"]) < 6 or
                    not isinstance(receipt["review_note"], str) or
                    len(receipt["review_note"].strip()) < 12 or
                    receipt["original_format"] != "NORMALIZED_JSON_WITH_RAW_RECEIPT" or
                    not isinstance(receipt["original_raw_sha256"], str) or
                    not HASH_RE.fullmatch(receipt["original_raw_sha256"]) or
                    receipt["original_raw_path"] == receipt["path"]):
                raise SourceAuditError("ARCHIVE_SOURCE_IDENTITY_UNVERIFIABLE")
            published = clock(receipt["published_at"])
            retrieved = clock(receipt["retrieved_at"])
            covered = day(receipt["covered_through"])
            # Official calendars, membership announcements and future
            # effective tariffs are legitimately published before their
            # coverage dates. Price/quote/decision data cannot be.
            announced_forward = kind in (
                "NSE_CALENDAR", "NSE_CLOSURES",
                "MEMBERSHIP", "BROKER_TARIFF_HISTORY")
            if (published > retrieved or retrieved > signed_at or
                    (covered > published.date() and not announced_forward)):
                raise SourceAuditError("SOURCE_PUBLICATION_OR_COVERAGE_LOOKAHEAD")
            # F10 requires BOTH the normalized research data and original
            # independently archived issuer packet. The reviewer signs both
            # digests; missing originals cannot be represented by a printed
            # 64-hex placeholder or a self-certifying derived CSV.
            raw_source_path = safe_path(
                self.root, receipt["original_raw_path"])
            if raw_source_path.stat().st_size > MAX_DOC_BYTES:
                raise SourceAuditError("OVERSIZE_EXCHANGE_OR_BROKER_RAW_RECEIPT")
            if (sha256(raw_source_path.read_bytes()).hexdigest() !=
                    receipt["original_raw_sha256"]):
                raise SourceAuditError("RAW_EXCHANGE_RECEIPT_SHA_DISAGREES")
            path = safe_path(self.root, receipt["path"])
            raw, doc = _parse_original(path)
            if sha256(raw).hexdigest() != receipt["sha256"]:
                raise SourceAuditError("SIGNED_SOURCE_HASH_DISAGREES_WITH_ORIGINAL_BYTES")
            if doc.get("schema") != 1 or doc.get("kind") != kind:
                raise SourceAuditError("DOCUMENT_KIND_DISAGREES_WITH_SIGNED_MANIFEST")
            self.documents[kind].append({
                "receipt": deepcopy(receipt),
                "payload": doc,
                "original_sha256": sha256(raw).hexdigest(),
                "issuer_raw_sha256": receipt["original_raw_sha256"]})
        if any(not rows for kind,rows in self.documents.items()
               if kind not in OPTIONAL_KINDS):
            raise SourceAuditError("INCOMPLETE_SEVEN_SOURCE_TYPE_ARCHIVE")
        # Keep seven-source backwards compatibility in the documented
        # collection: an absent optional eighth source is not an empty
        # pseudo-resource visible in archived reports.
        for optional in OPTIONAL_KINDS:
            if not self.documents[optional]:
                del self.documents[optional]
        if len(self.documents["NSE_CALENDAR"]) != 1:
            raise SourceAuditError("CALENDAR_MUST_USE_ONE_IMMUTABLE_ANCHOR")
        self.signed_at = signed_at
        self.dataset = manifest["dataset"]
        self.identity = digest({
            "manifest_sha256": self.manifest_digest,
            "trusted_reviewer": self.reviewer,
            "sources": {name: [{
                            "normalized_sha256": row["original_sha256"],
                            "issuer_raw_sha256": row["issuer_raw_sha256"],
                        } for row in records]
                        for name, records in sorted(self.documents.items())},
        })

    def content(self, kind, *, as_of=None):
        if kind not in self.documents or not self.documents[kind]:
            raise SourceAuditError("MISSING_REQUIRED_ARCHIVE_SOURCE_KIND")
        docs = self.documents[kind]
        if as_of is not None:
            dt = clock(as_of) if isinstance(as_of, str) else as_of
            if not isinstance(dt, datetime) or dt.tzinfo is None:
                raise SourceAuditError("INVALID_SOURCE_ASOF_CLOCK")
            for one in docs:
                if clock(one["receipt"]["published_at"]) > dt:
                    raise SourceAuditError("ORIGINAL_SOURCE_NOT_PUBLIC_AT_DECISION")
        if len(docs) == 1:
            return deepcopy(docs[0]["payload"])
        # F10: hundreds of immutable source chunks can be signed separately:
        # large Nifty500 archives must not need one unbounded 2+ GB JSON
        # file. Merge only the expected data shape, rejecting duplicates.
        field = ("events" if kind == "MEMBERSHIP" else
                 "sessions" if kind == "NSE_CALENDAR" else
                 "series" if kind == "DAILY_OHLCV" else
                 "schedules" if kind == "BROKER_TARIFF_HISTORY" else
                 "sessions")
        combined = {"schema":1,"kind":kind,
                    field: [] if kind in ("MEMBERSHIP","NSE_CALENDAR",
                                       "BROKER_TARIFF_HISTORY") else {}}
        for item in docs:
            obj = item["payload"]
            if set(obj) != {"schema","kind",field}:
                raise SourceAuditError("INCOMPATIBLE_PARTITIONED_SOURCE_SCHEMA")
            values = obj[field]
            if isinstance(combined[field], list):
                if not isinstance(values, list):
                    raise SourceAuditError("MALFORMED_PARTITIONED_SOURCE_LIST")
                combined[field].extend(deepcopy(values))
            else:
                if not isinstance(values, dict):
                    raise SourceAuditError("MALFORMED_PARTITIONED_SOURCE_MAP")
                for key, value in values.items():
                    if kind == "DAILY_OHLCV":
                        if key in combined[field]:
                            raise SourceAuditError("DUPLICATE_ARCHIVED_DAILY_TICKER")
                        combined[field][key] = deepcopy(value)
                    elif kind == "NSE_CLOSURES":
                        for session, record in value.items():
                            if session in combined[field] or not isinstance(record, dict):
                                raise SourceAuditError("DUPLICATE_OR_MALFORMED_SIGNED_NSE_CLOSURE")
                            combined[field][session] = deepcopy(record)
                    elif kind in ("NSE_ELIGIBILITY","CORPORATE_ADJUSTMENTS",
                                  "FIVE_MINUTE_OHLCV","EXECUTABLE_LEVEL1",
                                  "ENTRY_DECISION_TRACE",
                                  "EXIT_DECISION_TRACE",
                                  "CAPITAL_EVENT_TRACE"):
                        if not isinstance(value, dict):
                            raise SourceAuditError("MALFORMED_DATED_SOURCE_PARTITION")
                        dest=combined[field].setdefault(key,{})
                        for ticker, history in value.items():
                            if ticker in dest:
                                raise SourceAuditError("DUPLICATE_DATED_STOCK_ARCHIVE")
                            dest[ticker]=deepcopy(history)
                    else:
                        raise SourceAuditError("UNSUPPORTED_PARTITIONED_SOURCE")
        return combined

    def receipt(self, kind):
        if kind not in self.documents or not self.documents[kind]:
            raise SourceAuditError("MISSING_REQUIRED_ARCHIVE_SOURCE_KIND")
        if len(self.documents[kind]) != 1:
            raise SourceAuditError("PARTITIONED_SOURCE_HAS_NO_SINGLE_FILE_RECEIPT")
        return deepcopy(self.documents[kind][0]["receipt"])

    def audit_summary(self):
        return {
            "status": "EXTERNAL_REVIEWER_SIGNATURE_AND_SOURCE_BYTES_VERIFIED",
            "policy": POLICY,
            "paper_only": True,
            "trusted_reviewer": self.reviewer,
            "manifest_sha256": self.manifest_digest,
            "archive_identity_sha256": self.identity,
            "source_sha256": {
                kind: [item["original_sha256"] for item in records]
                for kind, records in sorted(self.documents.items())},
            "original_issuer_receipt_sha256": {
                kind: [item["issuer_raw_sha256"] for item in records]
                for kind, records in sorted(self.documents.items())},
            "limitations": [
                "REVIEWER_SIGNATURE_IS_NOT_AN_EXCHANGE_SIGNATURE",
                "REVIEWER_MUST_INDEPENDENTLY_CONFIRM_PUBLICATION_TIMES_AND_ADJUSTMENTS",
                "SIGNED_ARCHIVE_IS_NOT_BROKER_TRADE_EXECUTION_PROOF",
            ],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="F10 offline archived source audit")
    parser.add_argument("--root", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--trusted-reviewers", required=True)
    args = parser.parse_args(argv)
    archive = AuditedArchive(args.root, args.manifest, args.trusted_reviewers)
    print(json.dumps(archive.audit_summary(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
