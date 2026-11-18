"""Point 7: version, risk and comparison dashboard source-contract regressions.

No broker/network/Docker calls. All F11 observations are synthetic fixtures
used to validate fail-closed display plumbing, NOT claims of real returns.
Codex is responsible for executing the tests.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import importlib.util
import json
from pathlib import Path

import pytest

from india_trader.core import IST
from india_trader.gemini_dashboard_review import latest_review
from india_trader.strategy_contracts import LEGACY, CANDIDATES

VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
HORIZONS = ("intraday", "swing", "positional")
ALLOCATION = {"intraday": 30000, "swing": 35000, "positional": 35000}
TIMESTAMP = "2026-11-15T10:00:00+05:30"
NAME = "20261115T100000000000"


def fixture(directory, *, timestamp=TIMESTAMP):
    directory.mkdir(parents=True, exist_ok=True)
    original = {
        "mode": "PAPER_ONLY",
        "captured_at": timestamp,
        "capital_inr": 100000,
        "sleeves_inr": dict(ALLOCATION),
        "study_identity_sha256": "c" * 64,
        "observations": [{
            "as_of": timestamp,
            "profiles": {
                label: {
                    h: {
                        "mode": "PAPER_ONLY",
                        "orders_possible": False,
                        "active_strategy_version": versions[h],
                        "cash_inr": ALLOCATION[h],
                        "positions": [], "trades": [], "last_marks": {},
                        **({"monthly_review_evidence": []}
                           if h=="positional" else {}),
                    } for h in HORIZONS
                } for label, versions in VERSIONS.items()
            },
        }],
        "private_credential_that_must_not_be_returned": "SUPER-SECRET-TEST",
        "replay_journals": {"orders": [{"token": "PRIVATE-ORDER-DETAIL"}]},
    }
    profiles = {
        label: {
            h: {
                "cash_inr": ALLOCATION[h],
                "marked_equity_inr": ALLOCATION[h],
                "open_positions": 0,
                "completed_flat_to_flat_trades_with_proof": 0,
                "completed_positional_review_months": [] if h=="positional" else None,
                "closed_trades": 0,
                "legacy_closed_trades_excluded_from_candidate_sample": 0,
                "suspicious_sub_two_minute_exit_details": [],
                "unverifiable_holding_period_trades": [],
                "unverifiable_closed_trade_completion": [],
            } for h in HORIZONS
        } for label in VERSIONS
    }
    sample = {
        label: {
            h: {
                "count": 0, "target": target,
                "sample_gate_met": False,
                "observation_basis": ("COMPLETED_MONTHLY_BATCHES"
                                      if h == "positional" else
                                      "COMPLETE_FLAT_TO_FLAT_POSITION_CYCLES"),
            }
            for h, target in (("intraday", 100), ("swing", 40),
                              ("positional", 3))
        } for label in VERSIONS
    }
    summary = {
        "mode": "PAPER_ONLY",
        "status": "OBSERVED_PAPER_SNAPSHOTS_NOT_STATISTICALLY_ACCEPTED",
        "separate_parallel_simulations": True,
        "shared_live_capital_claim": False,
        "last_observed_at": timestamp,
        "observations": 1,
        "study_identity_sha256": original["study_identity_sha256"],
        "profiles": profiles,
        "sample_progress": sample,
        "marked_equity_comparison": {
            "mode": "PAPER_ONLY",
            "comparison": "TWO_SEPARATELY_FUNDED_RESEARCH_SIMULATIONS",
            "net_outperformance_NOT_CLAIMED": True,
            "equal_paper_capital_per_profile_inr": 100000,
            "by_horizon": {
                h: {
                    "baseline_marked_equity_inr": ALLOCATION[h],
                    "gemini_marked_equity_inr": ALLOCATION[h],
                    "gemini_minus_baseline_inr": 0,
                    "marked_equity_is_not_a_verified_fill_or_a_profit_claim":
                        True,
                } for h in HORIZONS
            },
        },
    }
    capture_file = directory / ("f11-capture-" + NAME + ".json")
    report_file = directory / ("f11-summary-" + NAME + ".json")
    save(capture_file, original)
    summary["source_capture_sha256"] = sha256(
        capture_file.read_bytes()).hexdigest()
    save(report_file, summary)
    return capture_file, report_file


def save(path, data):
    Path(path).write_text(json.dumps(data,sort_keys=True),encoding="utf8")


def latest(directory, *, at="2026-11-15T12:00:00+05:30"):
    return latest_review(now=datetime.fromisoformat(at),reports_dir=directory)


def test_missing_configuration_fails_without_fabricating_market_returns(monkeypatch):
    monkeypatch.delenv("DAY_TRADER_GEMINI_REVIEW_DIR",raising=False)
    result=latest_review(now=datetime.fromisoformat(TIMESTAMP))
    assert result["status"]=="NOT_CONFIGURED"
    assert result["comparison"] is None
    assert result["profiles"] is None
    assert result["versions"]["gemini"]["swing"]["observed"] is None
    assert result["provenance"]["profitable_edge_certified"] is False


def test_no_reports_still_shows_expected_unobserved_strategy_versions(tmp_path):
    result=latest(tmp_path)
    assert result["status"]=="NO_OBSERVATIONS"
    assert result["versions"]["baseline"]["positional"]["expected"] == (
        LEGACY["positional"])
    assert result["versions"]["gemini"]["intraday"]["matched"] is None


def test_valid_report_shows_six_versions_and_sample_gates_without_alpha_claim(
        tmp_path):
    fixture(tmp_path)
    response=latest(tmp_path)
    assert response["status"]=="OBSERVATIONS_RECORDED_UNVERIFIED"
    assert response["observations"]==1
    assert response["provenance"]["source_capture_hash_verified"] is True
    assert response["provenance"]["broker_executions_independently_verified"] is False
    assert response["provenance"]["market_marks_independently_verified"] is False
    assert response["comparison"]["outperformance_certified"] is False
    assert response["comparison"]["by_horizon"]["swing"][
        "gemini_minus_baseline_inr"]==0
    assert all(response["versions"][label][h]["matched"] is True
               for label in VERSIONS for h in HORIZONS)
    assert response["profiles"]["gemini"]["swing"]["sample_target"]==40
    assert response["profiles"]["gemini"]["positional"]["sample_target"]==3
    assert "SUPER-SECRET-TEST" not in json.dumps(response)
    assert "PRIVATE-ORDER-DETAIL" not in json.dumps(response)
    assert "replay_journals" not in json.dumps(response)


def test_stale_report_is_visibly_labeled_stale_but_does_not_invent_new_marks(
        tmp_path):
    fixture(tmp_path)
    response=latest(tmp_path,at="2026-11-18T18:00:00+05:30")
    assert response["status"]=="STALE_OBSERVATION"
    assert response["comparison"]["outperformance_certified"] is False


def test_changed_capture_bytes_rejects_previously_valid_summary(tmp_path):
    capture,_=fixture(tmp_path)
    doc=json.loads(capture.read_text())
    doc["private_credential_that_must_not_be_returned"]="MODIFIED"
    save(capture,doc)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_forged_strategy_version_rejected_after_rehash(tmp_path):
    capture,summary=fixture(tmp_path)
    captured=json.loads(capture.read_text())
    captured["observations"][0]["profiles"]["gemini"]["swing"][
        "active_strategy_version"]="fake-profitable-override"
    save(capture,captured)
    report=json.loads(summary.read_text())
    report["source_capture_sha256"]=sha256(capture.read_bytes()).hexdigest()
    save(summary,report)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_sample_milestone_cannot_claim_trades_not_in_observation(tmp_path):
    _,file=fixture(tmp_path)
    data=json.loads(file.read_text())
    data["sample_progress"]["gemini"]["swing"]["count"]=40
    data["sample_progress"]["gemini"]["swing"]["sample_gate_met"]=True
    save(file,data)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_unsafe_oversold_risk_or_fake_sample_gate_cannot_be_reported(tmp_path):
    _,file=fixture(tmp_path)
    data=json.loads(file.read_text())
    data["sample_progress"]["gemini"]["swing"]["count"]=0
    data["sample_progress"]["gemini"]["swing"]["sample_gate_met"]=True
    save(file,data)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_forged_marked_equity_delta_rejected(tmp_path):
    _,file=fixture(tmp_path)
    data=json.loads(file.read_text())
    data["marked_equity_comparison"]["by_horizon"]["swing"][
        "gemini_minus_baseline_inr"]=100000
    save(file,data)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_malformed_closed_trade_source_fails_closed(tmp_path):
    capture,summary=fixture(tmp_path)
    original=json.loads(capture.read_text())
    original["observations"][0]["profiles"]["gemini"]["swing"][
        "trades"]=[None]
    save(capture,original)
    report=json.loads(summary.read_text())
    report["source_capture_sha256"]=sha256(capture.read_bytes()).hexdigest()
    save(summary,report)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_wrong_starting_capital_rejected(tmp_path):
    _,file=fixture(tmp_path)
    data=json.loads(file.read_text())
    data["marked_equity_comparison"]["equal_paper_capital_per_profile_inr"]=90000
    save(file,data)
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_symlinked_capture_must_not_leak_arbitrary_files(tmp_path):
    capture,_=fixture(tmp_path)
    original=capture.read_bytes()
    capture.unlink()
    other=tmp_path/"different-source.json"
    other.write_bytes(original)
    try:
        capture.symlink_to(other)
    except (OSError,NotImplementedError):
        pytest.skip("filesystem symlinks not supported")
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


def test_newest_bad_report_does_not_silently_fallback_to_older_good_one(tmp_path):
    fixture(tmp_path)
    latest_path=tmp_path/"f11-summary-20261116T100000000000.json"
    latest_path.write_text('{"status":"FORGED_SUCCESS"}',encoding="utf8")
    assert latest(tmp_path)["status"]=="SOURCE_UNAVAILABLE"


@pytest.mark.skipif(
    importlib.util.find_spec("fastapi") is None or
    importlib.util.find_spec("httpx") is None,
    reason="optional web requirements not installed",
)
def test_comparison_endpoint_requires_bearer_and_exposes_no_private_journal(
        tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from india_trader.web_api import create_app
    import india_trader.gemini_dashboard_review as review_module
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            at = datetime.fromisoformat(TIMESTAMP)
            return at.astimezone(tz) if tz is not None else at.replace(tzinfo=None)
    monkeypatch.setattr(review_module, "datetime", FixtureClock)
    fixture(tmp_path)
    monkeypatch.setenv("DAY_TRADER_GEMINI_REVIEW_DIR",str(tmp_path))
    token="long-local-paper-dashboard-access-key-for-test"
    app=create_app(root=tmp_path,token=token,
                   frontend_dist=tmp_path/"nonexistent-dist")
    with TestClient(app) as client:
        denied=client.get("/api/strategy-comparison")
        assert denied.status_code==401
        result=client.get("/api/strategy-comparison",headers={
            "Authorization":"Bearer "+token})
        assert result.status_code==200
        assert result.json()["status"]=="OBSERVATIONS_RECORDED_UNVERIFIED"
        assert "SUPER-SECRET-TEST" not in result.text
        assert "PRIVATE-ORDER-DETAIL" not in result.text
        assert "replay_journals" not in result.text
