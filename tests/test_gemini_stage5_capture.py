"""Stage 5 local-only paper snapshot capture tests, delegated to Codex."""
import json
from copy import deepcopy
import pytest
from india_trader.gemini_stage5_capture import capture, CaptureError
from india_trader.strategy_contracts import LEGACY, CANDIDATES


def _inputs(tmp_path):
    allocation={"intraday":30000,"swing":35000,"positional":35000}
    files={}
    originals={}
    for label, versions in (("baseline",LEGACY),("gemini",CANDIDATES)):
        files[label]={}
        for horizon,version in versions.items():
            source=tmp_path/(label+"-"+horizon+".json")
            ledger={
                "mode":"PAPER_ONLY","orders_possible":False,
                "active_strategy_version":version,
                "account_kind":"INTRADAY_PAPER" if horizon=="intraday"
                               else "OVERNIGHT_PAPER",
                "overnight_strategy":horizon if horizon!="intraday" else None,
                "cash_inr":allocation[horizon],
                "initial_capital_inr":allocation[horizon],
                "positions":[],"trades":[],"last_marks":{},
                "orders":[],"events":[],"overnight_batches":[],
                "other_private_setting":"SHOULD_NOT_BE_IN_OUTPUT",
            }
            source.write_text(json.dumps(ledger))
            files[label][horizon]=str(source)
            originals[str(source)]=source.read_bytes()
    return {"mode":"PAPER_ONLY","capital_inr":100000,
            "sleeves_inr":allocation,"accounts":files}, originals


def test_captures_original_ledgers_without_modification(tmp_path):
    manifest,originals=_inputs(tmp_path)
    record,hashes=capture(manifest)
    assert len(hashes)==2
    assert len(record["observations"])==1
    assert record["mode"]=="PAPER_ONLY"
    assert "other_private_setting" not in json.dumps(record)
    for path,data in originals.items():
        assert open(path,"rb").read()==data


def test_reject_one_ledger_used_for_two_profiles(tmp_path):
    manifest,_=_inputs(tmp_path)
    manifest["accounts"]["gemini"]["swing"]=manifest["accounts"]["baseline"]["swing"]
    with pytest.raises(CaptureError,match="SIX_UNIQUE_LEDGER_PATHS"):
        capture(manifest)


def test_append_later_capture_preserves_previous_observation(tmp_path):
    manifest,_=_inputs(tmp_path)
    from datetime import datetime
    from india_trader.core import IST
    before=datetime(2026,11,13,12,0,tzinfo=IST)
    after=datetime(2026,11,14,12,0,tzinfo=IST)
    first,_=capture(manifest,now=before)
    second,_=capture(manifest,previous=first,now=after)
    assert len(second["observations"])==2
    assert second["observations"][0]==first["observations"][0]


def test_read_only_capture_rejects_changed_active_profile(tmp_path):
    manifest,_=_inputs(tmp_path)
    target=manifest["accounts"]["gemini"]["swing"]
    doc=json.loads(open(target).read())
    doc["active_strategy_version"]=LEGACY["swing"]
    open(target,"w").write(json.dumps(doc))
    with pytest.raises(CaptureError,match="WRONG_ACTIVE_PROFILE"):
        capture(manifest)
