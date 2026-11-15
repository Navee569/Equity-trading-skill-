"""Independent signed account/source/holdout review of historical net results.

A modelled replay or self-labelled JSON flag is insufficient. This checker
requires an external trusted Ed25519 reviewer to sign the precise original
source archive, every stress fee book and independent preregistration claims.
The certificate is not an NSE/Upstox signature. Reviewer source/authenticity
checks remain a necessary human/third-party evidence obligation.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import os
import re

from .gemini_point3_provenance import (
    canonical, clock, digest, _verify_signature)
from .gemini_historical_net_acceptance import POLICY, STRESS


class IndependentStudyReviewError(ValueError):
    pass


def refuse(code):
    raise IndependentStudyReviewError(code)


def _read(path, max_bytes):
    path=Path(path).expanduser().absolute()
    if (not path.is_file() or
            any(p.is_symlink() for p in (path,*path.parents)) or
            not 0<path.stat().st_size<=max_bytes):
        refuse("UNSAFE_INDEPENDENT_REVIEW_SOURCE_PATH")
    try:
        return json.loads(path.read_bytes()),path
    except (ValueError,UnicodeError) as exc:
        raise IndependentStudyReviewError("INDEPENDENT_SOURCE_INVALID_JSON") from exc


def verified_independent_study(research, certificate_path, trust_store_path):
    if not isinstance(research,dict) or research.get("mode")!="PAPER_ONLY":
        refuse("PAPER_ONLY_ORIGINAL_RESEARCH_REQUIRED")
    cert, source_path=_read(certificate_path,512*1024)
    trust,trust_path=_read(trust_store_path,64*1024)
    if (source_path==trust_path or
            trust_path.parent==source_path.parent or
            not isinstance(cert,dict) or
            set(cert)!={"schema","mode","evidence","attestation"} or
            cert["schema"]!=1 or cert["mode"]!="PAPER_ONLY"):
        refuse("INDEPENDENT_REVIEW_TRUST_ANCHOR_MUST_BE_SEPARATE")
    payload={k:v for k,v in cert.items() if k!="attestation"}
    try:
        reviewer=_verify_signature(payload,cert["attestation"],trust)
    except (Exception,) as exc:
        raise IndependentStudyReviewError("INDEPENDENT_REVIEWER_SIGNATURE_INVALID") from exc
    e=cert["evidence"]
    expected={
        "research_sha256","archive_identity_sha256",
        "all_original_issuer_publications_reviewer_checked",
        "reviewed_raw_issuer_receipt_sha256",
        "dated_broker_tariffs_and_account_fee_notes_reconciled",
        "original_account_contract_note_sha256",
        "full_scenario_fee_book_sha256",
        "holdout_protocol_independently_preregistered_before_access",
        "reference_policy_id","policy_registered_at","source_reviewed_at",
    }
    if not isinstance(e,dict) or set(e)!=expected:
        refuse("INCOMPLETE_OR_NONCANONICAL_INDEPENDENT_ACCEPTANCE_CERTIFICATE")
    archive=research.get("source_audit") or {}
    comp=research.get("baseline_vs_gemini_fill_comparison") or {}
    signatures=archive.get("original_issuer_receipt_sha256")
    if (not isinstance(signatures,dict) or
            not isinstance(e["reviewed_raw_issuer_receipt_sha256"],dict) or
            signatures!=e["reviewed_raw_issuer_receipt_sha256"] or
            not isinstance(archive.get("archive_identity_sha256"),str) or
            e["archive_identity_sha256"]!=archive["archive_identity_sha256"] or
            e["research_sha256"]!=digest(research) or
            e["reference_policy_id"]!=POLICY["id"] or
            e["all_original_issuer_publications_reviewer_checked"] is not True or
            e["dated_broker_tariffs_and_account_fee_notes_reconciled"] is not True or
            e["holdout_protocol_independently_preregistered_before_access"]
                is not True):
        refuse("REVIEWER_ATTESTATION_NOT_BOUND_TO_COMPLETE_ACTUAL_SOURCE")
    orig=e["original_account_contract_note_sha256"]
    if (not isinstance(orig,list) or not orig or
            len(set(orig))!=len(orig) or
            any(not isinstance(h,str) or
                not re.fullmatch(r"[0-9a-f]{64}",h) for h in orig)):
        refuse("ORIGINAL_ACCOUNT_NOTES_MISSING_FROM_ACCOUNT_FEE_AUDIT")
    if not signatures.get("BROKER_TARIFF_HISTORY"):
        refuse("CERTIFICATION_REQUIRES_SIGNED_ORIGINAL_HISTORICAL_TARIFF_FILES")
    digests={}
    try:
        for stress in STRESS:
            digests[stress]={
                profile:comp["scenario_results"][stress][profile][
                    "fee_book_digest"]
                for profile in ("baseline","gemini")}
    except (KeyError,TypeError) as exc:
        raise IndependentStudyReviewError(
            "ALL_HISTORICAL_SLIPPAGE_FEE_BOOKS_MUST_BE_ACCOUNTED_FOR") from exc
    if e["full_scenario_fee_book_sha256"]!=digests:
        refuse("CERTIFIED_FEES_NOT_THE_SAME_AS_EXECUTED_REPLAY_SCENARIOS")
    registered=clock(e["policy_registered_at"])
    reviewed=clock(e["source_reviewed_at"])
    signed=clock(cert["attestation"]["signed_at"])
    if registered>reviewed or reviewed>signed:
        refuse("SOURCE_REVIEW_OR_HOLDOUT_PREREGISTRATION_LOOKAHEAD")
    return {
        "independent_fee_tariffs_verified":True,
        "issuer_authenticity_verified":True,
        "independent_policy_preregistration_verified":True,
        "reviewer":reviewer,
        "certificate_sha256":sha256(source_path.read_bytes()).hexdigest(),
        "reviewer_is_not_exchange_or_broker":True,
        "raw_note_evidence_must_be_audited_by_reviewer":True,
    }
