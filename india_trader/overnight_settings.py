"""Verified paper-only Swing / Positional defaults for the overnight worker.

New installations use automatic after-close NIFTY 500-only research with NO AI.
Enabling automation never creates paper accounts or opens live orders.
Existing persisted user choices remain authoritative.
"""
from __future__ import annotations
from pathlib import Path
import json
import re

class OvernightSettingsError(ValueError):
    pass

DEFAULT={
 "mode":"PAPER_ONLY",
 "automation_enabled":True,
 "universe_enabled":True,
 "swing":{"enabled":True,"symbols":["RELIANCE.NS","TCS.NS"]},
 "positional":{"enabled":True,"symbols":["RELIANCE.NS","TCS.NS"],
               "review_weekday":4},
 "ai_veto_enabled":False,
 "monitor_stops":True,
 "swing_entry_model":"NEXT_COMPLETED_SESSION_CLOSE",
 "positional_entry_model":"NEXT_COMPLETED_SESSION_CLOSE",
 "max_report_candidates":5,
}

def validate(raw):
    from .swing_scan import _universe
    # Existing saved settings predate one or both optional execution-model
    # selections. Missing keys retain the historical next-close behavior.
    optional={"universe_enabled","swing_entry_model","positional_entry_model"}
    if (not isinstance(raw,dict) or not set(raw)<=set(DEFAULT) or
            not set(DEFAULT)-set(raw)<=optional or
            raw.get("mode")!="PAPER_ONLY"):
        raise OvernightSettingsError("INVALID_OVERNIGHT_SETTINGS_SCHEMA")
    raw={**DEFAULT, **raw}
    allowed=("NEXT_COMPLETED_SESSION_CLOSE","NEXT_SESSION_INTRADAY_PAPER")
    if raw["swing_entry_model"] not in allowed:
        raise OvernightSettingsError("INVALID_SWING_ENTRY_MODEL")
    if raw["positional_entry_model"] not in allowed:
        raise OvernightSettingsError("INVALID_POSITIONAL_ENTRY_MODEL")
    for key in ("automation_enabled","universe_enabled","ai_veto_enabled","monitor_stops"):
        if type(raw[key]) is not bool:
            raise OvernightSettingsError("INVALID_OVERNIGHT_SWITCH")
    if type(raw["max_report_candidates"]) is not int or not 1<=raw["max_report_candidates"]<=5:
        raise OvernightSettingsError("INVALID_AI_EOD_CANDIDATE_LIMIT")
    for key in ("swing","positional"):
        section=raw[key]
        expected={"enabled","symbols"}|({"review_weekday"} if key=="positional" else set())
        if not isinstance(section,dict) or set(section)!=expected or type(section["enabled"]) is not bool:
            raise OvernightSettingsError("INVALID_STRATEGY_AUTOMATION_SETTINGS")
        members=section["symbols"]
        if not isinstance(members,list) or not 1<=len(members)<=50:
            raise OvernightSettingsError("INVALID_SYMBOL_UNIVERSE_SIZE")
        try:
            clean=_universe(members)
        except (TypeError,ValueError) as exc:
            raise OvernightSettingsError("INVALID_NSE_EQUITY_SYMBOLS") from exc
        if clean!=members:
            raise OvernightSettingsError("UNIVERSE_MUST_BE_CANONICAL")
        if key=="positional" and (type(section["review_weekday"]) is not int or
                                  not 0<=section["review_weekday"]<=4):
            raise OvernightSettingsError("INVALID_WEEKLY_REVIEW_DAY")
    return raw


def load(root):
    path=Path(root)/"trader/settings/overnight_automation.json"
    if not path.is_file():
        return json.loads(json.dumps(DEFAULT))
    if path.stat().st_size>16000 or path.is_symlink():
        raise OvernightSettingsError("INVALID_OVERNIGHT_SETTINGS_FILE")
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise OvernightSettingsError("INVALID_OVERNIGHT_SETTINGS_FILE") from exc
