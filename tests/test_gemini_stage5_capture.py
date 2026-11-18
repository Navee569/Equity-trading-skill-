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


def test_f07_real_positional_review_months_are_read_from_completed_batches(tmp_path):
    from datetime import datetime
    from india_trader.core import IST
    from india_trader.gemini_stage5_observer import observe
    manifest,originals=_inputs(tmp_path)
    for label, profile in (("baseline",LEGACY),("gemini",CANDIDATES)):
        path=manifest["accounts"][label]["positional"]
        state=json.loads(open(path).read())
        for idx,month in enumerate(("2026-08","2026-09","2026-10")):
            d=month+"-20"
            state["overnight_batches"].append({
                "id":f"{label}-{month}-completed-review",
                "status":"SETTLED","source_date":d,
                "source_generated_at":d+"T18:00:00+05:30",
                "staged_at":d+"T18:01:00+05:30",
                "settlement_session":month+"-21",
                "settled_at":month+"-21T10:00:00+05:30",
                "actions":[{"side":"BUY","ticker":"TEST.NS",
                            "quantity":1}],
                "strategy_version":profile["positional"],
                **({"rebalance_month":month} if label=="gemini" else {}),
            })
        # An unexecuted proposal in November is not an observed monthly
        # rebalance and must not meet the milestone prematurely.
        state["overnight_batches"].append({
            "id":f"{label}-2026-11-unsettled",
            "status":"STAGED","source_date":"2026-11-14",
            "strategy_version":profile["positional"],
            **({"rebalance_month":"2026-11"} if label=="gemini" else {}),
        })
        open(path,"w").write(json.dumps(state))
    record, hashes=capture(
        manifest,now=datetime(2026,11,14,20,0,tzinfo=IST))
    assert record["monthly_rebalances"]["gemini"]==[
        "2026-08","2026-09","2026-10"]
    assert record["monthly_rebalances"]["baseline"]==[
        "2026-08","2026-09","2026-10"]
    assert record["observations"][0]["profiles"]["gemini"]["positional"][
        "monthly_review_evidence"][0]["source_review_type"]==(
        "GEMINI_COMPLETED_MONTH_END_MOMENTUM")
    result=observe(record)
    assert result["sample_progress"]["gemini"]["positional"]["count"]==3
    assert result["sample_progress"]["gemini"]["positional"]["sample_gate_met"]


def test_f07_reject_batch_claiming_completion_before_source_report(tmp_path):
    from datetime import datetime
    from india_trader.core import IST
    manifest,_=_inputs(tmp_path)
    target=manifest["accounts"]["gemini"]["positional"]
    data=json.loads(open(target).read())
    data["overnight_batches"]=[{
        "id":"forged-completion","strategy_version":CANDIDATES["positional"],
        "source_date":"2026-10-30","rebalance_month":"2026-10",
        "source_generated_at":"2026-10-30T18:30:00+05:30",
        "staged_at":"2026-10-30T18:31:00+05:30",
        "settled_at":"2026-10-30T17:00:00+05:30",
        "status":"SETTLED"}]
    open(target,"w").write(json.dumps(data))
    with pytest.raises(CaptureError,match="UNVERIFIED_PERSISTED_MONTHLY"):
        capture(manifest,now=datetime(2026,11,14,20,0,tzinfo=IST))


def test_f12_journal_export_opt_in_and_same_source_read(tmp_path):
    manifest, originals=_inputs(tmp_path)
    short,_=capture(manifest)
    assert "replay_journals" not in short
    with_raw, hashes=capture(manifest,include_replay_journals=True)
    assert with_raw["source_ledger_sha256"]==hashes
    assert with_raw["replay_journal_captured_at"]==with_raw["captured_at"]
    assert all(with_raw["replay_journals"][label][h]["events"]==[]
               for label in ("baseline","gemini")
               for h in ("intraday","swing","positional"))
    assert all(open(path,"rb").read()==blob for path,blob in originals.items())


def test_f12_ledger_alias_cannot_double_count_one_account(tmp_path):
    manifest,_=_inputs(tmp_path)
    same=manifest["accounts"]["baseline"]["swing"]
    manifest["accounts"]["gemini"]["swing"]=str(
        (tmp_path/"sub"/".."/(tmp_path/same).name))
    with pytest.raises(CaptureError,match="SIX_UNIQUE_LEDGER_PATHS"):
        capture(manifest)


def test_f12_hardlink_cannot_double_count_one_account(tmp_path):
    import os
    manifest,_=_inputs(tmp_path)
    primary=manifest["accounts"]["baseline"]["swing"]
    alias=tmp_path/"new-hardlink-ledger.json"
    os.link(primary,alias)
    manifest["accounts"]["gemini"]["swing"]=str(alias)
    with pytest.raises(CaptureError,match="SIX_UNIQUE_LEDGER_PATHS"):
        capture(manifest)


def test_current_sector_projection_preserves_original_entry_and_journal(tmp_path, monkeypatch):
    from datetime import datetime
    from india_trader.core import IST
    from india_trader.nifty500_universe import STATE_PATH, OFFICIAL_URLS
    import india_trader.nifty500_universe as index
    manifest, _ = _inputs(tmp_path)
    path = manifest['accounts']['baseline']['swing']
    original = json.loads(open(path).read())
    original['positions'] = [{'ticker': 'TEST.NS', 'quantity': 1, 'strategy_version': LEGACY['swing']}]
    original['last_marks'] = {'TEST.NS': {'price_inr': 100}}
    open(path, 'w').write(json.dumps(original))
    before = open(path, 'rb').read()
    now = datetime(2026, 11, 18, 12, 0, tzinfo=IST)
    roots = {label: tmp_path / label for label in ('baseline', 'gemini')}
    cache = roots['baseline'] / STATE_PATH
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({'source': OFFICIAL_URLS[0], 'fetched_at': now.isoformat(), 'constituents': {'TEST.NS': 'INE000A01010'}, 'industry_names': {'TEST.NS': 'Verified test industry'}}))
    monkeypatch.setattr(index, 'current_nifty500_master', lambda *a, **k: {'TEST.NS': 'INE000A01010'})
    record, _ = capture(manifest, now=now, classification_roots=roots, include_replay_journals=True)
    position = record['observations'][0]['profiles']['baseline']['swing']['positions'][0]
    assert position['sector'] == 'Verified test industry'
    assert position['sector_observation_provenance']['historical_entry_sector_verified'] is False
    assert 'sector' not in record['replay_journals']['baseline']['swing']['positions'][0]
    assert open(path, 'rb').read() == before
    cache_doc = json.loads(cache.read_text())
    cache_doc['fetched_at'] = '2026-11-17T12:00:00+05:30'
    cache.write_text(json.dumps(cache_doc))
    with pytest.raises(CaptureError, match='SECTOR_SOURCE_INVALID'):
        capture(manifest, now=now, classification_roots=roots)


def test_missing_sector_still_refused_without_explicit_observation_source(tmp_path):
    from india_trader.gemini_stage5_observer import ObservationError
    manifest, _ = _inputs(tmp_path)
    path = manifest['accounts']['baseline']['swing']
    doc = json.loads(open(path).read())
    doc['positions'] = [{'ticker': 'TEST.NS', 'quantity': 1, 'strategy_version': LEGACY['swing']}]
    doc['last_marks'] = {'TEST.NS': {'price_inr': 100}}
    open(path, 'w').write(json.dumps(doc))
    with pytest.raises(ObservationError, match='UNKNOWN_SECTOR'):
        capture(manifest)
    with pytest.raises(CaptureError):
        capture(manifest, classification_roots={label: tmp_path / label for label in ('baseline', 'gemini')})
