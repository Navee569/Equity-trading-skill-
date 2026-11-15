"""Read-only, note-backed F01 broker fee / IPFT verification.

Use original Upstox account contract notes and their executed-fill details,
not paper orders. A comparison of a public tariff to fictitious paper fills
is NOT brokerage reconciliation. No legacy rows or paper account mutated.

The broker contract note may report IPFT embedded in exchange charges.
Such an observation is not a separate IPFT attestation; explicit components
are mandatory for 'MATCH'. Never silently convert unknown IPFT to zero.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from pathlib import Path
from decimal import Decimal
import argparse
import json
import os
import re
import stat

from .core import IST
from .gemini_costs_stage5 import (
    POLICY, SCHEDULE, D, rup, apply_fill, reconcile_contract_note, book_digest,
    CostEvidenceError,
)

REQUIRED_CHARGES = frozenset((
    "brokerage_inr", "stt_inr", "exchange_inr", "sebi_inr",
    "ipft_inr", "stamp_inr", "dp_inr", "gst_inr"))
FULL_SHA = re.compile(r"^[a-f0-9]{64}$")
MAX_NOTE_BYTES = 8_000_000
MAX_EVIDENCE_BYTES = 1_000_000


class ContractNoteAuditError(ValueError):
    pass


def reject(why):
    raise ContractNoteAuditError(why)


def private_file(path,maximum):
    path=Path(path).expanduser().absolute()
    if any(part.is_symlink() for part in (path,*path.parents)):
        reject("CONTRACT_NOTE_SYMLINK_SOURCE_REJECTED")
    try:
        before=path.stat()
        if not stat.S_ISREG(before.st_mode) or not 0<before.st_size<=maximum:
            reject("CONTRACT_NOTE_SOURCE_MISSING_OR_OVERSIZED")
        raw=path.read_bytes()
        after=path.stat()
        if (len(raw)!=before.st_size or
                (before.st_ino,before.st_mtime_ns,before.st_size)!=
                (after.st_ino,after.st_mtime_ns,after.st_size)):
            reject("CONTRACT_NOTE_CHANGED_DURING_READ")
    except OSError as exc:
        raise ContractNoteAuditError("CONTRACT_NOTE_UNREADABLE") from exc
    return raw


def _date_clock(value):
    try:
        at=datetime.fromisoformat(value)
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("timezone required")
        return at.astimezone(IST)
    except (TypeError,ValueError) as exc:
        raise ContractNoteAuditError("CONTRACT_NOTE_TIME_NOT_VERIFIED") from exc


def _validate(evidence,raw_note,note_path,now):
    if (not isinstance(evidence,dict) or set(evidence)!={
            "schema","broker","account_reference_sha256","note_number",
            "note_date","original_contract_note_sha256",
            "original_contract_note_filename","source_type",
            "operator_transcribed_from_original","verified_at",
            "fills","charges","reported_total_fees_inr",
            "ipft_disclosure"}):
        reject("CONTRACT_NOTE_EVIDENCE_SCHEMA_MISMATCH")
    if (evidence["schema"]!=1 or evidence["broker"]!="UPSTOX" or
            evidence["source_type"]!="ORIGINAL_BROKER_ISSUED_CONTRACT_NOTE" or
            evidence["operator_transcribed_from_original"] is not True or
            not isinstance(evidence["account_reference_sha256"],str) or
            not FULL_SHA.fullmatch(evidence["account_reference_sha256"]) or
            not isinstance(evidence["original_contract_note_sha256"],str) or
            not FULL_SHA.fullmatch(evidence["original_contract_note_sha256"]) or
            evidence["original_contract_note_sha256"]!=sha256(raw_note).hexdigest() or
            evidence["original_contract_note_filename"]!=note_path.name or
            not isinstance(evidence["note_number"],str) or
            not evidence["note_number"].strip() or
            evidence["ipft_disclosure"] not in (
                "EXPLICIT_SEPARATE_COMPONENT",
                "INCLUDED_IN_EXCHANGE_FEE",
                "NOT_DISCLOSED") or
            not isinstance(evidence["fills"],list) or
            not evidence["fills"] or
            not isinstance(evidence["charges"],dict)):
        reject("UNTRUSTED_OR_INCOMPLETE_ACCOUNT_NOTE_RECEIPT")
    when=_date_clock(evidence["verified_at"])
    if when>now or when.date()<datetime.fromisoformat(
            evidence["note_date"]+"T00:00:00+05:30").date():
        reject("CONTRACT_NOTE_VERIFICATION_CHRONOLOGY_INVALID")
    if (set(evidence["charges"])!=REQUIRED_CHARGES or
            evidence["ipft_disclosure"]!="EXPLICIT_SEPARATE_COMPONENT"):
        reject("IPFT_NOT_INDEPENDENTLY_ITEMIZED_IN_CONTRACT_NOTE")
    if (rup(D(evidence["reported_total_fees_inr"])) < 0 or
            any(rup(D(value)) < 0 for value in evidence["charges"].values())):
        reject("NEGATIVE_BROKER_NOTE_CHARGES")
    if len(evidence["fills"])>20000:
        reject("OVERSIZED_ACCOUNT_NOTE_FILL_SET")
    note_day=datetime.fromisoformat(
        evidence["note_date"]+"T00:00:00+05:30").date()
    seen=set()
    for row in evidence["fills"]:
        if (not isinstance(row,dict) or set(row)!={
                "fill_id","order_id","ticker","product",
                "side","timestamp","quantity","price_inr"}):
            reject("CONTRACT_NOTE_FILL_SCHEMA_MISMATCH")
        if row["fill_id"] in seen:
            reject("DUPLICATED_ACCOUNT_CONTRACT_NOTE_FILL_ID")
        seen.add(row["fill_id"])
        if _date_clock(row["timestamp"]).date()!=note_day:
            reject("CROSS_DATE_BROKER_CONTRACT_NOTE_FILL")
    return when


def audit(original_contract_note,evidence_path,*,now=None,tolerance_inr="0.01"):
    """Reprice independent actual broker fills with the immutable 2026 schedule.

    Note text is NOT parsed magically from a PDF or self-certified as issued;
    operator transcription is individually matched to original private note
    and must be independently checked by Codex/finance reviewer. Output
    distinguishes source checksum validation from account authenticity.
    """
    note=Path(original_contract_note).expanduser().absolute()
    source_bytes=private_file(note,MAX_NOTE_BYTES)
    evidence_bytes=private_file(evidence_path,MAX_EVIDENCE_BYTES)
    try:
        evidence=json.loads(evidence_bytes)
    except (ValueError,UnicodeError) as exc:
        raise ContractNoteAuditError("UNREADABLE_FEE_EVIDENCE") from exc
    at=now or datetime.now(IST)
    if at.tzinfo is None or at.utcoffset() is None:
        reject("ACCOUNT_NOTE_AUDIT_CLOCK_REQUIRED")
    _validate(evidence,source_bytes,note,at.astimezone(IST))
    book=[]
    for record in sorted(evidence["fills"],key=lambda x:(
            x["timestamp"],x["order_id"],x["fill_id"])):
        try:
            book,_,added=apply_fill(book,record)
        except CostEvidenceError as exc:
            raise ContractNoteAuditError(
                "BROKER_NOTE_FILL_CANNOT_BE_MODELED_WITH_VERSIONED_TARIFF") from exc
        if not added:
            reject("NONUNIQUE_BROKER_NOTE_FILL")
    receipt={"total_fees_inr":evidence["reported_total_fees_inr"],
             "components":evidence["charges"]}
    # Independent fee-rate sensitivity only. NSE cash IPFT has been
    # described as INR 0.01 per crore of traded value by an Indian broker;
    # that is 0.00001 basis points. This is NOT proof of Upstox's tariff,
    # nor authority to change the existing immutable Stage5 policy.
    indicative_schedule={**SCHEDULE,"ipft_bps":"0.00001"}
    indicative=[]
    for fill in sorted(evidence["fills"],key=lambda x:(
            x["timestamp"],x["order_id"],x["fill_id"])):
        indicative,_,_=apply_fill(
            indicative,fill,schedule=indicative_schedule)
    try:
        model=reconcile_contract_note(book,receipt,tolerance_inr=tolerance_inr)
        sensitivity=reconcile_contract_note(
            indicative,receipt,tolerance_inr=tolerance_inr)
    except CostEvidenceError as exc:
        raise ContractNoteAuditError("ACCOUNT_NOTE_COMPONENTS_DISAGREE") from exc
    return {
        "status":(
            "ACCOUNT_NOTE_ITEMIZED_FEES_MATCH_PUBLIC_MODEL"
            if model["status"]=="MATCH" else
            "ACCOUNT_NOTE_CHARGES_DIFFER_FROM_PUBLIC_MODEL"),
        "mode":"READ_ONLY_PAPER_FEE_AUDIT",
        "original_note_sha256":sha256(source_bytes).hexdigest(),
        "itemized_transcription_sha256":sha256(evidence_bytes).hexdigest(),
        "account_reference_sha256":evidence["account_reference_sha256"],
        "note_number_sha256":sha256(evidence["note_number"].encode()).hexdigest(),
        "contract_note_date":evidence["note_date"],
        "charge_model":POLICY,
        "model_comparison":model,
        "nse_cash_ipft_0_01_rupee_per_crore_sensitivity":{
            "ipft_bps":"0.00001",
            "not_an_account_specific_upstox_tariff":True,
            "published_source_type":"SECONDARY_BROKER_DISCLOSURE",
            "comparison":sensitivity,
        },
        "fill_count":len(book),"fee_book_sha256":book_digest(book),
        "original_broker_note_authenticity_independently_confirmed":False,
        "data_transcription_requires_human_or_independent_OCR_review":True,
        "actual_paper_ledger_repriced":False,
        "account_specific_tariff_safe_to_activate_for_NEW_orders":False,
        "ipft_status":"EXPLICIT_BROKER_NOTE_COMPONENT_COMPARED",
    }


def main(argv=None):
    p=argparse.ArgumentParser(description="F01 original-contract-note-only read-only fee audit")
    p.add_argument("--original-note",required=True)
    p.add_argument("--itemized-receipt",required=True)
    p.add_argument("--output",required=True)
    args=p.parse_args(argv)
    output=Path(args.output).expanduser().absolute()
    if (output.exists() or output.is_symlink() or any(
            parent.is_symlink() for parent in output.parents) or
            output in (Path(args.original_note).expanduser().absolute(),
                       Path(args.itemized_receipt).expanduser().absolute())):
        reject("REFUSE_OVERWRITE_OR_SYMLINK_AUDIT_OUTPUT")
    report=audit(args.original_note,args.itemized_receipt)
    fd=os.open(output,os.O_EXCL|os.O_CREAT|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as file:
        file.write(json.dumps(report,indent=2,sort_keys=True,allow_nan=False)+"\n")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
