"""RBI source-page revisions versus changed meeting dates; paper-only gates."""
from copy import deepcopy
from datetime import datetime,timedelta
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from india_trader.core import IST
from india_trader import orb_macro_official_sync as sync
from india_trader import macro_schedule_review as review
from india_trader.orb_macro_blackout import entry_clear,MacroBlackoutError

NOW=datetime(2026,12,24,11,tzinfo=IST)


def schedule(extra=''):
    raw=('<html><h1>Meeting Schedule of the Monetary Policy Committee for 2026-2027</h1>'
        '<p>April 6, 7 and 8, 2026</p><p>June 3, 4 and 5, 2026</p>'
        '<p>August 3, 4 and 5, 2026</p><p>October 5, 6 and 7, 2026</p>'
        '<p>December 2, 3 and 4, 2026</p><p>February 3, 4 and 5, 2027</p>'
        +extra+'</html>').encode()
    return sync.extract_rbi_schedule(raw,sync.RBI_INDEX,now=NOW)


def seed(root,candidate=None):
    sync.refresh(root,now=NOW,fetcher=lambda clock:candidate or schedule())


def changed():
    value=schedule('changed publication')
    value['meeting_dates']=[d if not d.startswith('2027-02-') else
        ('2027-02-'+str(int(d[-2:])+1).zfill(2)) for d in value['meeting_dates']]
    value['published_through']=value['meeting_dates'][-1]
    return value


def test_hash_drift_with_identical_dates_refreshes_and_preserves_history(tmp_path):
    seed(tmp_path)
    old=json.loads((tmp_path/sync.SOURCE_FILE).read_text())
    new=schedule('<p>Unrelated new minutes link</p>')
    result=sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:new)
    current=json.loads((tmp_path/sync.SOURCE_FILE).read_text())
    assert old['rbi_schedules']['2026']['source_sha256']!=new['source_sha256']
    assert current['rbi_schedules']['2026']['meeting_dates']==old['rbi_schedules']['2026']['meeting_dates']
    assert current['rbi_schedules']['2026']['source_sha256']==new['source_sha256']
    assert result['status']=='OFFICIAL_PAPER_MACRO_CACHE_UPDATED'
    assert len(list((tmp_path/review.EVIDENCE_ROOT).glob('revision-*.json')))==2
    assert not review.review_path(tmp_path,2026).exists()


def test_real_date_change_retains_old_cache_and_blocks_buy_on_old_clear_day(tmp_path):
    seed(tmp_path);before=(tmp_path/sync.SOURCE_FILE).read_bytes()
    with pytest.raises(sync.OfficialMacroError,match='CHANGED_REQUIRES_REVIEW'):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:changed())
    assert (tmp_path/sync.SOURCE_FILE).read_bytes()==before
    with patch('india_trader.orb_macro_blackout.trading_day',return_value=(True,'')):
        with pytest.raises(MacroBlackoutError,match='CHANGED_REQUIRES_REVIEW'):
            entry_clear(NOW.date(),root=tmp_path,now=NOW)


def test_changed_dates_cannot_hide_behind_unchanged_source_hash(tmp_path):
    seed(tmp_path)
    value=changed();value['source_sha256']=schedule()['source_sha256']
    with pytest.raises(sync.OfficialMacroError,match='CHANGED_REQUIRES_REVIEW'):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:value)


def test_explicit_exact_review_admits_fresh_dates_and_clears_marker(tmp_path):
    seed(tmp_path);new=changed()
    with pytest.raises(sync.OfficialMacroError):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:new)
    token=review.schedule_fingerprint(new,NOW)
    sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:new,review_rbi_change=token)
    assert not review.review_path(tmp_path,2026).exists()
    assert json.loads((tmp_path/sync.SOURCE_FILE).read_text())['rbi_schedules']['2026']['published_through']=='2027-02-06'


def test_wrong_review_token_and_publication_reversion_do_not_clear_pending(tmp_path):
    seed(tmp_path)
    with pytest.raises(sync.OfficialMacroError):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:changed())
    with pytest.raises(sync.OfficialMacroError,match='FINGERPRINT_DOES_NOT_MATCH'):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:changed(),review_rbi_change='a'*64)
    with pytest.raises(sync.OfficialMacroError,match='CHANGED_REQUIRES_REVIEW'):
        sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:schedule())
    assert review.review_path(tmp_path,2026).exists()


def test_invalid_candidate_cannot_clobber_valid_cache(tmp_path):
    seed(tmp_path);before=(tmp_path/sync.SOURCE_FILE).read_bytes()
    for key,value in [('source_url','https://evil.example/rbi'),
                      ('observed_at',(NOW+timedelta(days=1)).isoformat()),
                      ('meeting_dates',['2026-04-06']*18)]:
        bad={**schedule(),key:value}
        with pytest.raises(sync.OfficialMacroError):
            sync.refresh(tmp_path,now=NOW,fetcher=lambda clock:bad)
        assert (tmp_path/sync.SOURCE_FILE).read_bytes()==before


def test_unreadable_pending_review_fails_closed(tmp_path):
    seed(tmp_path)
    marker=review.review_path(tmp_path,2026);marker.parent.mkdir(parents=True,exist_ok=True)
    marker.write_text('broken JSON')
    with patch('india_trader.orb_macro_blackout.trading_day',return_value=(True,'')):
        with pytest.raises(MacroBlackoutError,match='REVIEW_UNVERIFIABLE'):
            entry_clear(NOW.date(),root=tmp_path,now=NOW)


def test_original_source_is_verified_on_cache_consumption(tmp_path):
    raw=b'<html>'+b'Genuine-shape unit fixture '*30+b'</html>'
    review.archive_original(tmp_path,raw)
    value=schedule();value['source_sha256']=sync.sha256(raw).hexdigest()
    value['original_source_archived']=True
    seed(tmp_path,value)
    with patch('india_trader.orb_macro_blackout.trading_day',return_value=(True,'')):
        assert entry_clear(NOW.date(),root=tmp_path,now=NOW)['status']=='CLEAR_FOR_ENTRY_RESEARCH'
        (tmp_path/review.EVIDENCE_ROOT/(value['source_sha256']+'.html')).write_bytes(raw+b'changed')
        with pytest.raises(MacroBlackoutError,match='CACHE_UNVERIFIABLE'):
            entry_clear(NOW.date(),root=tmp_path,now=NOW)


def test_pending_review_for_other_fiscal_year_does_not_block_current(tmp_path):
    seed(tmp_path)
    marker=review.review_path(tmp_path,2027);marker.parent.mkdir(parents=True,exist_ok=True)
    marker.write_text('not current fiscal year')
    with patch('india_trader.orb_macro_blackout.trading_day',return_value=(True,'')):
        assert entry_clear(NOW.date(),root=tmp_path,now=NOW)['status']=='CLEAR_FOR_ENTRY_RESEARCH'


def test_continuous_review_flag_is_refused():
    with pytest.raises(sync.OfficialMacroError,match='ONE_SHOT'):
        sync.main(['run','--review-rbi-change','a'*64])
def test_atomic_archive_supports_long_windows_checkout_paths(tmp_path):
    # Final archive fits Windows' legacy limit; a suffix on that full filename does not.
    padding=max(1,230-len(str(tmp_path.resolve()))-len('/revision-'+('a'*64)+'.json'))
    target=tmp_path/('p'*padding)/('revision-'+('a'*64)+'.json')
    review.atomic_bytes(target,b'original audit',immutable=True)
    assert target.read_bytes()==b'original audit'
