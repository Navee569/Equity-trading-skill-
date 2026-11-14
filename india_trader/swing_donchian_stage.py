"""Strict, source-replayable Stage-3 Donchian paper research admission."""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from .core import IST, symbol
from .strategy_contracts import CANDIDATES, stamp
from .swing_donchian import SOURCE_REVISION, MAX_HOLDINGS


class DonchianStageError(ValueError):
    pass


def admit(report, state, clock, *, root):
    profile = CANDIDATES["swing"]
    if (not isinstance(report, dict) or
            report.get("strategy") != "SWING_DONCHIAN" or
            report.get("strategy_version") != profile or
            report.get("upstream_revision") != SOURCE_REVISION or
            state.get("active_strategy_version") != profile or
            state.get("account_kind") != "OVERNIGHT_PAPER" or
            report.get("mode") != "PAPER_RESEARCH_ONLY" or
            report.get("orders_possible") is not False or
            report.get("entry_ready") is not False or
            report.get("backtest_ready") is not False or
            report.get("status") not in ("SCANNED",)):
        raise DonchianStageError("UNTRUSTED_DONCHIAN_RESEARCH")
    from .overnight_paper import _date, _stamp
    source_day = _date(report.get("as_of"))
    created = _stamp(report.get("generated_at"))
    if (created > clock or
            created < datetime.combine(source_day, time(18, 0), IST) or
            (clock.date() - source_day).days > 7):
        raise DonchianStageError("DONCHIAN_SOURCE_NOT_FINAL")
    regime = report.get("regime")
    if (not isinstance(regime, dict) or regime.get("state") != "RISK-ON"
            or regime.get("as_of") != source_day.isoformat() or
            regime.get("benchmark") != "NIFTY500" or
            not 0 < float(regime.get("vix", 0)) <= 28 or
            report.get("drawdown_paused") is not False or
            state.get("swing_drawdown_paused") is True):
        raise DonchianStageError("DONCHIAN_REGIME_OR_DRAWDOWN_REJECTED")
    cover = report.get("universe_coverage") or {}
    if (not isinstance(cover, dict) or
            not 495 <= cover.get("total", 0) <= 510 or
            cover.get("valid") != cover["total"] or
            cover.get("complete") is not True or
            cover.get("paper_staging_eligible") is not True):
        raise DonchianStageError("FULL_VERIFIED_NIFTY500_REQUIRED")
    rows = report.get("signals")
    if not isinstance(rows, list) or len(rows) > 30:
        raise DonchianStageError("INVALID_DONCHIAN_PROPOSAL_BATCH")
    if any(p.get("strategy_version") == profile for p in state["positions"]):
        # Existing holdings can coexist; new entries are subject to five
        # positions and cash/sector gates at their actual execution.
        pass
    held = {p["ticker"] for p in state["positions"]}
    source_quality = report.get("source_quality")
    if not isinstance(source_quality, dict):
        raise DonchianStageError("MISSING_DONCHIAN_PROVENANCE")
    event_proof = report.get("scheduled_event_proof")
    if (not isinstance(event_proof, dict) or
            event_proof.get("as_of") != source_day.isoformat() or
            event_proof.get("paper_only") is not True or
            not isinstance(event_proof.get("sources"), dict) or
            set(event_proof["sources"]) != {
                "board", "calendar", "nse_actions"}):
        raise DonchianStageError("NSE_FUTURE_EVENTS_SOURCE_PROOF_REQUIRED")
    from .swing_entry_session import first_session
    if event_proof.get("entry_day") != first_session(
            source_day, now=clock, root=root).isoformat():
        raise DonchianStageError("NSE_EVENT_ENTRY_SESSION_MISMATCH")
    for source in event_proof["sources"].values():
        if (not isinstance(source, dict) or not isinstance(
                source.get("sha256"), str) or
                len(source["sha256"]) != 64):
            raise DonchianStageError("NSE_EVENT_SOURCE_SHA_MISSING")
    captured = _stamp(event_proof.get("captured_at"))
    if captured < datetime.combine(source_day, time(18, 0), IST) or captured > clock:
        raise DonchianStageError("NSE_EVENT_PROOF_NOT_FINAL")
    seen, actions = set(), []
    for item in rows:
        if not isinstance(item, dict):
            raise DonchianStageError("MALFORMED_DONCHIAN_ACTION")
        ticker = symbol(item.get("ticker"), "NSE")
        if (ticker != item.get("ticker") or ticker in seen or ticker in held or
                item.get("setup") != "DONCHIAN_BREAKOUT" or
                item.get("as_of") != source_day.isoformat() or
                item.get("target") is not None or
                item.get("target_free") is not True or
                item.get("requires_next_session_validation") is not True or
                item.get("orders_possible") is not False or
                item.get("entry_ready") is not False):
            raise DonchianStageError("INVALID_OR_DUPLICATE_DONCHIAN_ENTRY")
        seen.add(ticker)
        meta = source_quality.get(ticker) or {}
        if (meta.get("latest_date") != source_day.isoformat() or
                meta.get("provider") not in ("UPSTOX", "FYERS", "NSE") or
                meta.get("corporate_actions_verified") is not True or
                meta.get("surveillance_verified") is not True or
                meta.get("circuit_history_verified") is not True or
                meta.get("nse_future_event_clear") is not True or
                meta.get("nse_board_calendar_sha256") !=
                event_proof["sources"]["board"]["sha256"] or
                meta.get("nse_event_calendar_sha256") !=
                event_proof["sources"]["calendar"]["sha256"]):
            raise DonchianStageError("DONCHIAN_SOURCE_NOT_VERIFIED")
        reference = Decimal(str(item["reference_close"]))
        atr = Decimal(str(item["atr14"]))
        stop = Decimal(str(item["stop"]))
        score = Decimal(str(item["rank_score"]))
        sector = item.get("sector")
        if (not reference.is_finite() or not atr.is_finite() or
                not stop.is_finite() or not score.is_finite() or
                reference < 100 or atr <= 0 or
                abs(reference - 2 * atr - stop) > Decimal(".001") or
                not 0 < (reference - stop) / reference <= Decimal(".10") or
                not isinstance(sector, str) or len(sector) < 2):
            raise DonchianStageError("INVALID_DONCHIAN_ATR_RISK_OR_SECTOR")
        stamp(item, "swing", source=report)
        plan = {
            "ticker": ticker, "side": "BUY", "quantity": 1,
            "reference_close": float(reference),
            "signal_close": float(reference), "stop": float(stop),
            "atr14": float(atr), "rank_score": float(score),
            "target": None, "t1": None, "sector": sector,
            "source_action": "DONCHIAN_BREAKOUT",
            "source_date": source_day.isoformat(),
            "execution_window": "09:20-09:25",
            "expected_held_shares": 0, "target_free": True,
            "strategy_version": profile,
        }
        stamp(plan, "swing", source=report)
        actions.append(plan)
    actions.sort(key=lambda row: (-row["rank_score"], row["ticker"]))
    return source_day, created, actions
