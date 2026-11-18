"""Isolated historical, signed effective-dated tariff scenarios.

The live-paper 2026 immutable fee policy remains unchanged. Historical
2005–2026 fills may be repriced ONLY against a separately reviewer-signed
source archive that names the actual dated brokerage/transaction tariffs.
This is still a tariff MODEL until independent original account notes
and tax-base review establish per-paisa charges.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal
import re

from .gemini_costs_stage5 import (
    D, rup, REQUIRED, _checked_fill, _prior, _calc, CostEvidenceError)


class HistoricalTariffError(ValueError):
    pass


RATE_FIELDS = frozenset((
    "exchange_bps", "sebi_bps", "ipft_bps", "gst_pct",
    "dp_sell_inr", "brokerage_cap_inr", "intraday_brokerage_bps",
    "delivery_brokerage_pct_cap", "intraday_stt_sell_bps",
    "delivery_stt_bps", "intraday_stamp_buy_bps",
    "delivery_stamp_buy_bps",
))
META_FIELDS=frozenset((
    "policy", "effective_from", "effective_through", "broker",
    "original_contract_note_or_official_tariff_sha256",
    "published_at", "tax_base_evidence", "source_locator",
))


def parsed_schedule_source(doc):
    if (not isinstance(doc,dict) or set(doc)!={"schema","kind","schedules"}
            or doc["schema"]!=1 or
            doc["kind"]!="BROKER_TARIFF_HISTORY" or
            not isinstance(doc["schedules"],list) or
            not doc["schedules"]):
        raise HistoricalTariffError("SIGNED_HISTORICAL_ACCOUNT_TARIFF_HISTORY_REQUIRED")
    from .gemini_point3_provenance import clock
    result=[]
    last_end=None
    names=set()
    for raw in doc["schedules"]:
        if not isinstance(raw,dict) or set(raw)!=RATE_FIELDS|META_FIELDS:
            raise HistoricalTariffError("INCOMPLETE_HISTORICAL_TARIFF_COMPONENT_RATES")
        try:
            start=date.fromisoformat(raw["effective_from"])
            end=date.fromisoformat(raw["effective_through"])
        except (ValueError,TypeError) as exc:
            raise HistoricalTariffError("INVALID_HISTORICAL_POLICY_EFFECTIVE_DATE") from exc
        if (start>end or last_end is not None and start <= last_end or
                not isinstance(raw["policy"],str) or
                not re.fullmatch(r"[A-Za-z0-9_.:-]{5,100}",raw["policy"]) or
                raw["policy"] in names or
                raw["broker"]!="UPSTOX" or
                not isinstance(raw["source_locator"],str) or
                len(raw["source_locator"])<12 or
                not isinstance(raw["original_contract_note_or_official_tariff_sha256"],str) or
                not re.fullmatch(r"[0-9a-f]{64}",
                                 raw["original_contract_note_or_official_tariff_sha256"]) or
                raw["tax_base_evidence"] not in (
                    "GST_FULL_COMPONENT_TAX_BASE_REVIEWED",
                    "HISTORICAL_INDIRECT_TAX_COMPONENT_BASE_REVIEWED") or
                clock(raw["published_at"]).date() > start):
            raise HistoricalTariffError("UNREVIEWED_OR_LOOKAHEAD_OR_OVERLAPPING_TARIFF")
        for name in RATE_FIELDS:
            rate=D(raw[name])
            if rate<0 or rate>1000:
                raise HistoricalTariffError("INVALID_SIGNED_HISTORICAL_RATE_"+name)
        names.add(raw["policy"])
        result.append({**raw,"_from":start,"_through":end})
        last_end=end
    # Calendar gaps are not allowed even on non-trading days: an unsourced
    # effective tariff transition might otherwise be silently skipped.
    for before,after in zip(result,result[1:]):
        if (after["_from"]-before["_through"]).days!=1:
            raise HistoricalTariffError("MISSING_EFFECTIVE_DATED_BROKER_TARIFF_INTERVAL")
    return result


def policy_at(policies, timestamp):
    from .gemini_costs_stage5 import _time
    when=_time(timestamp).date()
    match=[p for p in policies if p["_from"]<=when<=p["_through"]]
    if len(match)!=1:
        raise HistoricalTariffError("NO_UNAMBIGUOUS_HISTORICAL_TARIFF_FOR_EXECUTION_DAY")
    return match[0]


def apply_historical_fill(history,fill,policies):
    if not isinstance(history,list) or not policies:
        raise HistoricalTariffError("HISTORICAL_FEE_SCHEDULE_HISTORY_REQUIRED")
    _checked_fill(fill,counterfactual=True)
    policy=policy_at(policies,fill["timestamp"])
    if not isinstance(fill,dict) or set(fill)!=REQUIRED:
        raise HistoricalTariffError("NONCANONICAL_HISTORICAL_PAPER_FILL")
    # Check all earlier rows against their own policy, never revalue prior
    # fills when rates change on a newer date.
    for prior in history:
        source=policy_at(policies,prior["timestamp"])
        if prior.get("cost_policy_version")!=source["policy"]:
            raise HistoricalTariffError("HISTORICAL_FEE_BOOK_VERSION_REWRITTEN")
    kind,previous,dp_paid=_prior(history,fill)
    if kind=="DUPLICATE":
        record=next(x for x in history if x["fill_id"]==fill["fill_id"])
        return deepcopy(history),deepcopy(record["charges"]),False
    fee=_calc(fill,previous,dp_paid,policy)
    result=deepcopy(history)+[{
        **deepcopy(fill),
        "cost_policy_version":policy["policy"],
        "cost_scenario":"SIGNED_DATED_BROKER_TARIFF_COUNTERFACTUAL",
        "original_tariff_source_sha256":
            policy["original_contract_note_or_official_tariff_sha256"],
        "original_tax_base_evidence":policy["tax_base_evidence"],
        "historical_actual_account_charge_reconciled":False,
        "charges":fee,
    }]
    return result,fee,True


def source_for_archive(archive):
    if "BROKER_TARIFF_HISTORY" not in archive.documents:
        return None
    documents=archive.documents["BROKER_TARIFF_HISTORY"]
    # Each independently signed partition must point directly to its
    # original broker or exchange raw issuer bytes, not a self-nominated
    # 64-hex receipt printed inside normalized research JSON.
    for record in documents:
        original=record["issuer_raw_sha256"]
        doc=record["payload"]
        if (not isinstance(doc,dict) or doc.get("schema")!=1 or
                doc.get("kind")!="BROKER_TARIFF_HISTORY" or
                not isinstance(doc.get("schedules"),list) or
                not doc["schedules"]):
            raise HistoricalTariffError("TARIFF_PARTITION_NOT_ORIGINAL_SOURCE_BOUND")
        for item in doc["schedules"]:
            if (not isinstance(item,dict) or
                    item.get(
                        "original_contract_note_or_official_tariff_sha256")
                    != original):
                raise HistoricalTariffError("DATE_POLICY_NOT_BOUND_TO_EXACT_ISSUER_RAW_FILE")
    return parsed_schedule_source(archive.content("BROKER_TARIFF_HISTORY"))
