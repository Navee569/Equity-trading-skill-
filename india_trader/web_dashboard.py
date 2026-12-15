"""Read-only, sanitized dashboard projection of the local paper components."""
from __future__ import annotations

from datetime import datetime, time
import os
from pathlib import Path

from .core import IST
from .market_engine import _read_state as read_market_state
from .market_scanner import session as verified_nse_session, trading_day
from .paper_accounting import report as paper_report
from .paper_lifecycle import _state as read_paper_state, load_config as load_paper_config
from .entry_control import control_path, read_control
from .stream_cache import read_snapshot as read_stream_snapshot, fresh_quote as fresh_stream_quote
from .live_pnl import project as live_pnl_project
from .stream_latency import read_latency
from .full_rotation_cache import read_rotation_snapshot, fresh_research_quotes, RESEARCH_QUOTE_MAX_AGE_SECONDS
from .nifty500_universe import nifty500_status
from .market_data_manager import provider_token_status
from .web_settings import load_settings
from .intraday_decisions import recent as recent_decisions, path_for as decision_path, TERMINAL
from .sector_risk import SectorResolver


def _clock(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(IST) if at.tzinfo else None
    except (TypeError, ValueError):
        return None


def _age(value, now):
    at = _clock(value)
    return round((now - at).total_seconds()) if at else None


def _json_state(path, limit=5_000_000):
    import json
    path = Path(path)
    if not path.is_file():
        return None
    if path.stat().st_size > limit:
        raise ValueError("state file too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("orders_possible") is not False:
        raise ValueError("state is not paper-only")
    return doc


# Bound diagnostics independently of the current dated index membership.
# The official Nifty 500 list can contain more than 495 securities.
MAX_RESEARCH_DIAGNOSTIC_SYMBOLS = 1_000


def _research_attempt(path):
    """Read only the writer's bounded diagnostics, including pre-flag records."""
    import json
    path = Path(path)
    if not path.is_file():
        return None
    if path.is_symlink() or path.stat().st_size > 128_000:
        raise ValueError("invalid research-attempt file")
    doc = json.loads(path.read_text(encoding="utf-8"))
    fields = {"requested_session", "attempted_at", "status", "as_of", "reason",
              "benchmark_error_category", "benchmark_provider_attempts", "universe_coverage"}
    optional = {"error_category", "skipped", "rank_universe_exclusions", "source_quality_count"}
    if (not isinstance(doc, dict) or not fields <= set(doc) or
            set(doc) - fields - optional - {"mode", "paper_only", "orders_possible"} or
            doc.get("orders_possible", False) is not False or
            doc.get("paper_only", True) is not True or doc.get("mode", "PAPER_ONLY") != "PAPER_ONLY" or
            not isinstance(doc.get("status"), str) or len(doc["status"]) > 100 or
            not isinstance(doc.get("benchmark_provider_attempts"), list) or
            doc.get("universe_coverage") is not None and not isinstance(doc.get("universe_coverage"), dict) or
            doc.get("error_category") is not None and
            (not isinstance(doc.get("error_category"), str) or len(doc["error_category"]) > 100) or
            "skipped" in doc and (not isinstance(doc["skipped"], list) or len(doc["skipped"]) > MAX_RESEARCH_DIAGNOSTIC_SYMBOLS) or
            "rank_universe_exclusions" in doc and
            (not isinstance(doc["rank_universe_exclusions"], dict) or
             len(doc["rank_universe_exclusions"]) > MAX_RESEARCH_DIAGNOSTIC_SYMBOLS) or
            "source_quality_count" in doc and
            (type(doc["source_quality_count"]) is not int or
             not 0 <= doc["source_quality_count"] <= MAX_RESEARCH_DIAGNOSTIC_SYMBOLS) or
            _clock(doc.get("attempted_at")) is None):
        raise ValueError("invalid research-attempt diagnostics")
    from datetime import date
    date.fromisoformat(doc["requested_session"])
    if doc["as_of"] is not None:
        date.fromisoformat(doc["as_of"])
    return doc


def snapshot(root, now=None):
    root = Path(root)
    from .paper_portfolios import recover_transition
    recover_transition(root)
    live_snapshot = now is None
    now = datetime.now(IST) if now is None else now.astimezone(IST)
    day = now.date().isoformat()
    open_day, calendar_reason = trading_day(now.date(), now=now, root=root)
    active_window = verified_nse_session(now.date(), now=now, root=root)
    market_open = bool(active_window and active_window[0] <= now.time() < active_window[1])
    market_status = ("OPEN" if market_open else
                     "UNVERIFIED" if calendar_reason ==
                     "live NSE cash-session status not verified" else "CLOSED")
    session_label = (f"{active_window[0].strftime('%H:%M')}–"
                     f"{active_window[1].strftime('%H:%M')} IST"
                     if active_window else "Unverified / closed")
    errors = []
    try:
        engine = read_market_state(root / "trader/state/market-engine.json")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        engine = {}
        errors.append("scanner state: " + type(exc).__name__)
    try:
        committee = _json_state(root / "trader/state/ai-committee.json") or {}
        if committee.get("day") != day:
            committee = {}
    except (OSError, ValueError, TypeError) as exc:
        committee = {}
        errors.append("AI state: " + type(exc).__name__)
    config = {}  # An absent/invalid paper account must not crash the dashboard.
    try:
        ledger_started = (root / "trader/state/paper-lifecycle.json").is_file()
        config = load_paper_config(root / "trader/settings/paper_lifecycle.json"
                                   if (root / "trader/settings/paper_lifecycle.json").is_file()
                                   else root / "examples/paper_lifecycle_config.json")
        paper = read_paper_state(root / "trader/state/paper-lifecycle.json", config)
        account = paper_report(paper, now=now,
                               max_mark_age_seconds=config["max_quote_age_seconds"])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        paper, account, ledger_started = {}, None, False
        errors.append("paper account: " + type(exc).__name__)
    # Actual deployed paper contract, not a guessed candidate version.
    live_intraday_contract = None
    if ledger_started and isinstance(paper, dict):
        try:
            from .strategy_contracts import summary as strategy_summary
            live_intraday_contract = strategy_summary(paper)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append("paper strategy contract: " + type(exc).__name__)
    settings = {}
    for kind in ("ai", "paper", "market", "notifications", "overnight", "strategies"):
        try:
            settings[kind] = load_settings(root, kind)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            settings[kind] = None
            errors.append(kind + " settings: " + type(exc).__name__)
    candidates = engine.get("candidates") or {}
    if not isinstance(candidates, dict):
        candidates = {}
    candidate_rows = []
    for ticker, row in candidates.items():
        if not isinstance(row, dict):
            continue
        candidate_rows.append({"ticker": ticker, "status": row.get("status"),
                               "setup": row.get("setup"), "metrics": row.get("metrics"),
                               "checks": row.get("checks") or [],
                               "feed_details": row.get("feed_details") or [],
                               "last_verified_at": row.get("last_verified_at"),
                               "five_minute_status": row.get("five_minute_status"),
                               "five_minute_reason": row.get("five_minute_reason"),
                               "breakout_level": row.get("breakout_level"),
                               "five_minute_last_close": row.get("five_minute_last_close"),
                               "distance_pct": row.get("distance_pct"),
                               "trigger_at": row.get("trigger_at"),
                               "five_minute_provider": row.get("five_minute_provider"),
                               "one_minute_provider": row.get("one_minute_provider"),
                               "quote_provider": row.get("quote_provider")})
    candidate_rows.sort(key=lambda row: row.get("last_verified_at") or "", reverse=True)
    debate_enabled = (settings.get("paper") or {}).get("ai_debate_enabled", True)
    decisions = [row for row in committee.get("decisions", []) if isinstance(row, dict)] if debate_enabled else []
    decisions.sort(key=lambda row: row.get("decided_at") or "", reverse=True)
    try:
        decision_history = recent_decisions(decision_path(root / "trader/state/paper-lifecycle.json"))
    except (OSError, ValueError, UnicodeError):
        decision_history = []
        errors.append("paper decision history unavailable")
    latest_decision = {}
    for item in decision_history:
        sid = item.get("signal_id")
        if isinstance(sid, str) and (sid not in latest_decision or
                                      latest_decision[sid].get("status") not in TERMINAL and
                                      not (latest_decision[sid].get("status") == "SECTOR_BLOCKED" and
                                           latest_decision[sid].get("reason") == "SECTOR_NOT_MAPPED")):
            latest_decision[sid] = item
    cached_sectors = SectorResolver(root / "trader/state/sector-classification.json")._cached(now)
    sector_map = cached_sectors[0] if cached_sectors else {}
    sector_coverage = {"status": "CURRENT" if cached_sectors else "UNAVAILABLE_OR_STALE",
                       "mapped_count": len(sector_map),
                       "unmapped_signals": [row.get("ticker") for row in engine.get("signals", [])
                                            if isinstance(row, dict) and
                                            row.get("ticker", "")[:-3] not in sector_map]}
    signals = [row for row in engine.get("signals", []) if isinstance(row, dict)]
    signals.sort(key=lambda row: row.get("recorded_at") or "", reverse=True)
    signals = [dict(row, display_status=(
        latest_decision[row["id"]]["status"] if row.get("id") in latest_decision else
        "EXPIRED_HANDOFF" if _age(row.get("trigger_at"), now) is not None and
        _age(row.get("trigger_at"), now) >= 300 else
        "PAPER_CHECK_PENDING" if not debate_enabled and
        row.get("status") == "AWAITING_AI_REVIEW" else row.get("status")),
        paper_reason=latest_decision.get(row.get("id"), {}).get("reason"))
        for row in signals]
    live_provider = next((row for row in candidate_rows
                          if row.get("quote_provider") in ("UPSTOX", "FYERS") and
                          _age(row.get("last_verified_at"), now) is not None and
                          0 <= _age(row.get("last_verified_at"), now) <= 120), None)
    paper_positions = []
    marks = paper.get("last_marks") or {}
    for position in paper.get("positions", []):
        if not isinstance(position, dict):
            continue
        mark = marks.get(position.get("ticker")) or {}
        age = _age(mark.get("at"), now)
        max_mark_age = config["max_quote_age_seconds"] if account else 30
        paper_positions.append({**position, "mark_price_inr": mark.get("price_inr")
                                if age is not None and 0 <= age <= max_mark_age else None,
                                "mark_at": mark.get("at"),
                                "mark_fresh": age is not None and 0 <= age <= max_mark_age})
    today = next((row for row in (account or {}).get("daily", [])
                  if row["date"] == day), None)
    last_paper = paper.get("last_cycle") or {}
    equity_age = _age(last_paper.get("at"), now)
    portfolio_value = (None if not ledger_started else
                       paper.get("cash_inr") if not paper_positions else
                       last_paper.get("marked_equity_inr") if equity_age is not None and
                       0 <= equity_age <= (config["max_quote_age_seconds"] if account else 30) and
                       last_paper.get("valuation_status") == "FRESH_BROKER_MARK"
                       else None)
    engine_last = engine.get("last_cycle") or {}
    ai_last = committee.get("last_run") or {}
    scanner_age = _age(engine_last.get("at"), now)
    ai_age = _age(ai_last.get("at"), now)
    paper_age = _age(last_paper.get("at"), now)
    def health(age, has_state):
        if not has_state:
            return "NOT_STARTED"
        if market_open and (age is None or age < 0 or age > 120):
            return "STALE"
        return "RUNNING" if market_open else "IDLE_MARKET_CLOSED"
    stream = read_stream_snapshot(root / "trader/state/market-stream-quotes.json")
    feed_clock = (lambda: datetime.now(IST)) if live_snapshot else now
    stream_age = _age(stream.get("updated_at"), feed_clock() if live_snapshot else now) if stream else None
    latency = read_latency(root / "trader/state/market-stream-latency.json", now=feed_clock)
    rotation = read_rotation_snapshot(root / "trader/state/market-full-rotation.json", now=feed_clock)
    feed_now = datetime.now(IST) if live_snapshot else now
    recent_rotation_quotes = fresh_research_quotes(rotation, feed_now)
    nifty500_source = nifty500_status(root, now=now)
    depth_status = (stream.get("status") if stream_age is not None and
                     0 <= stream_age <= 60 else "STALE" if stream else "UNAVAILABLE")
    stream_status = rotation["status"] if rotation is not None else depth_status
    stream_path = root / "trader/state/market-stream-quotes.json"
    depth_quotes = (sum(fresh_stream_quote(stream_path, ticker, feed_now, snapshot=stream)
                         is not None for ticker in stream["quotes"])
                     if depth_status == "CONNECTED" else 0)
    stream_quotes = len(recent_rotation_quotes) if rotation is not None else depth_quotes
    protected_pinned = (rotation["pinned"][:rotation["protected"]]
                        if rotation is not None else [])
    protected_live_depth = (sum(
        fresh_stream_quote(stream_path, ticker, feed_now, snapshot=stream) is not None
        for ticker in protected_pinned)
        if depth_status == "CONNECTED" else 0)
    credentials = provider_token_status(root, now=now, compose_dir="/run/secrets")
    from .ai_credentials import status as ai_key_status
    from .paper_portfolios import list_portfolios
    try:
        portfolio_list = list_portfolios(root)
    except (OSError, ValueError, TypeError):
        portfolio_list = {"active": None, "archived": []}
    coordination = "NOT_STARTED"
    if os.environ.get("DAY_TRADER_DATABASE_URL") or (root / "trader/state/operations.sqlite3").is_file():
        try:
            from .orchestrator import health as orchestration_health
            orchestration_health(root, now)
            coordination = "RUNNING"
        except (OSError, ValueError):
            coordination = "STALE"
    overnight_projection = {}
    from .overnight_paper import _path as overnight_path, overview as overnight_overview
    last_overnight = None
    try:
        last_overnight = _json_state(root / "trader/state/overnight-automation.json", 2_000_000)
    except (OSError, ValueError, TypeError) as exc:
        errors.append("overnight automation state: " + type(exc).__name__)
    for strategy in ("swing", "positional"):
        if not overnight_path(root, strategy).is_file():
            overnight_projection[strategy] = {"status": "NOT_INITIALIZED",
                "strategy": strategy, "paper_only": True,"orders_possible": False,
                "account": None, "research": None, "backtest": {"status":"NOT_VERIFIED"}}
            continue
        try:
            overnight_account = overnight_overview(root, strategy)
            try:
                saved = _json_state(root / "trader/state/overnight/research" / (strategy + ".json"),
                                    2_000_000) or {}
            except (OSError, ValueError, TypeError, KeyError) as exc:
                errors.append(strategy + " research: " + type(exc).__name__)
                saved = {"status": "SOURCE_UNAVAILABLE"}
            swing_attempt = None
            if strategy == "swing":
                try:
                    swing_attempt = _research_attempt(
                        root / "trader/state/overnight/research/swing-latest-attempt.json")
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    errors.append("swing latest research attempt: " + type(exc).__name__)
                    swing_attempt = {"status": "SOURCE_UNAVAILABLE"}
            original_ranks = saved.get("ranked")
            if isinstance(original_ranks, list):
                ranks = original_ranks[:30]
                rank_count = len(original_ranks)
            elif type(original_ranks) is int and original_ranks >= 0:
                # Step 5 stores the count; only explicit per-signal ranks
                # can be displayed. Never fabricate a full ranking.
                rank_count = original_ranks
                ranks = [
                    {"ticker": row.get("ticker"), "rank": row.get("momentum_rank"),
                     "momentum_score": row.get("momentum_score")}
                    for row in (saved.get("signals") or [])
                    if isinstance(row, dict) and isinstance(row.get("ticker"), str)
                    and type(row.get("momentum_rank")) is int
                ][:30]
            else:
                ranks, rank_count = [], 0
            from .gemini_operational_review import research_funnel
            research = {
                "screening_funnel": research_funnel(saved,strategy,now=now),
                "status": saved.get("status", "NOT_RUN"),
                "as_of": saved.get("as_of"),
                "universe_coverage": saved.get("universe_coverage"),
                "regime": saved.get("regime"),
                "ranked": ranks,
                "ranked_count": rank_count,
                "signals": (saved.get("signals") or [])[:30] if strategy == "swing" else
                           (saved.get("proposals") or [])[:30],
                "watchlist": (saved.get("watchlist") or [])[:30],
                "skipped": (saved.get("skipped") or [])[:30],
                "source_quality": saved.get("source_quality") or {},
                "ai_calls": saved.get("ai_calls", 0),
                "backtest_ready": False,
            }
            backtest = {"status":"NOT_VERIFIED",
                "acceptance":"NOT_ACCEPTED",
                "reason":"Run offline walk-forward against a local tape; history not independently certified"}
            backtest_path = root / "trader/state/overnight/backtests" / (strategy + ".json")
            if backtest_path.is_file():
                try:
                    import re
                    archived = _json_state(backtest_path, 2_000_000)
                    if archived is None or archived.get("schema") != 1 or (
                        archived.get("strategy") != strategy) or (
                        archived.get("acceptance") != "NOT_ACCEPTED") or (
                        archived.get("backtest_ready") is not False) or (
                        archived.get("paper_only") is not True) or (
                        not isinstance(archived.get("source_sha256"), str)) or (
                        re.fullmatch(r"[0-9a-f]{64}", archived["source_sha256"]) is None):
                        raise ValueError("INVALID_UNCERTIFIED_RESEARCH_REPORT")
                    folds = archived.get("walk_forward")
                    oos=archived.get("oos")
                    if archived.get("status") not in (
                            "REPLAY_COMPLETE_UNCERTIFIED","REPLAY_BLOCKED") or (
                            not isinstance(folds,list) or not 2<=len(folds)<=6) or (
                            not isinstance(oos,dict)) or (
                            not isinstance(archived.get("acceptance_blockers"),list)):
                        raise ValueError("INVALID_WALK_FORWARD_REPORT")
                    metric_fields=("return_pct","max_drawdown_pct","modeled_fees_inr",
                                   "nifty_reference_return_pct",
                                   "excess_vs_nifty_pct_points","simulated_fills")
                    import math
                    for item in folds:
                        if not isinstance(item,dict) or not isinstance(item.get("metrics"),dict):
                            raise ValueError("INVALID_FOLD_METRICS")
                        for name in metric_fields:
                            value=item["metrics"].get(name)
                            if isinstance(value,bool) or not isinstance(value,(int,float)) or (
                                    not math.isfinite(value)):
                                raise ValueError("INVALID_FOLD_METRICS")
                    curve=[{"session":point.get("session"),
                            "equity_inr":point.get("equity_inr")}
                           for fold in folds for point in (
                               fold.get("equity_curve") or [])[:120]
                           if isinstance(point,dict)
                           and isinstance(point.get("equity_inr"),(int,float))
                           and not isinstance(point.get("equity_inr"),bool)
                           and math.isfinite(point["equity_inr"]) and point["equity_inr"]>=0
                           and isinstance(point.get("session"),str)]
                    backtest = {"status":archived.get("status"),
                        "acceptance":"NOT_ACCEPTED",
                        "source_sha256":archived["source_sha256"],
                        "reason":"Retrospective research only: price, constituents, and corporate actions are not independently PIT-certified",
                        "oos":oos,"curve":curve[:720],
                        "folds":[{
                            "status":item.get("status"),
                            "start_session":item.get("start_session"),
                            "end_session":item.get("end_session"),
                            "metrics":item.get("metrics"),
                            "completed_sessions":item.get("completed_sessions"),
                            "expected_sessions":item.get("expected_sessions")} for item in folds
                            if isinstance(item,dict)],
                        "acceptance_blockers":(archived.get("acceptance_blockers") or [])[:40],
                        "price_policy":archived.get("price_policy"),
                        "membership_policy":archived.get("membership_policy")}
                except (OSError,ValueError,TypeError,KeyError) as exc:
                    errors.append(strategy+" backtest: "+type(exc).__name__)
            overnight_projection[strategy] = {
                "status": "ACTIVE", "strategy": strategy, "paper_only": True,
                "orders_possible": False, "account": overnight_account,
                "research": research, "last_research_attempt": swing_attempt,
                "backtest": backtest,
            }
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(strategy + " overnight account: " + type(exc).__name__)
            overnight_projection[strategy] = {
                "status":"LEDGER_UNAVAILABLE","strategy":strategy,
                "paper_only":True,"orders_possible":False,
                "account":None,"research":None,"backtest":{"status":"NOT_VERIFIED"}}
    # One read-only snapshot covers ALL three separate paper portfolios;
    # only actual Full-depth quotes fresh in this verified NSE session count.
    # Never save these marks to an order ledger or imply an executable sell.
    live_pnl = {
        "intraday": live_pnl_project(
            "intraday", paper.get("positions") or [],
            cash=paper.get("cash_inr"),
            realized=paper.get("realized_pnl_inr"),
            cache_path=stream_path, cache=stream, now=now,
            market_open=market_open, initialized=ledger_started,
            max_quote_age_seconds=(config.get("max_quote_age_seconds", 30)
                                   if isinstance(config, dict) else 30)),
    }
    for strategy in ("swing", "positional"):
        view = overnight_projection[strategy]
        details = (view.get("account") or {}).get("accounting") or {}
        balance = details.get("balance") or {}
        live_pnl[strategy] = live_pnl_project(
            strategy, details.get("open_positions", []),
            cash=balance.get("cash_inr"),
            realized=details.get("realized_pnl_inr"),
            cache_path=stream_path, cache=stream, now=now,
            market_open=market_open,
            initialized=view.get("status") == "ACTIVE")
    from .gemini_operational_review import (
        position_exit_rows, cancellations as paper_cancellations,
        intraday_funnel)
    operational_positions = position_exit_rows({
        "trading":{"positions":paper_positions},
        "overnight":overnight_projection,
    })
    operational_cancellations = {
        "intraday":(paper_cancellations(paper,"intraday") if ledger_started else
                    {"status":"NOT_INITIALIZED","horizon":"intraday"}),
        **{horizon:(
            ((overnight_projection.get(horizon) or {}).get("account") or {})
                .get("cancellation_diagnostics") or
            {"status":"NOT_INITIALIZED","horizon":horizon})
           for horizon in ("swing","positional")},
    }
    return {"as_of": now.isoformat(), "paper_only": True,
            "operational_review":{
                "paper_only":True,
                "exit_policies":operational_positions,
                "cancellations":operational_cancellations,
                "provenance":"CURRENT_ORIGINAL_PAPER_STATES_AND_SAVED_EOD_REPORTS",
                "historical_executions_independently_certified":False,
            },
            "live_pnl": live_pnl,
            "overnight": overnight_projection,
            "overnight_automation": (last_overnight or {}).get("last_cycle"),
            "market": {"status": market_status, "reason": calendar_reason if not open_day else None,
                       "timezone": "Asia/Kolkata", "session": session_label},
            "summary": {"portfolio_value_inr": portfolio_value,
                        "ledger_started": ledger_started,
                        "portfolio_id": (portfolio_list.get("active") or {}).get("id"),
                        "starting_capital_inr": paper.get("initial_capital_inr", config.get("initial_capital_inr") if 'config' in locals() else None),
                        "cash_inr": paper.get("cash_inr"),
                        "reserved_cash_inr": ((account or {}).get("balance") or {}).get("reserved_inr"),
                        "available_cash_inr": ((account or {}).get("balance") or {}).get("available_cash_inr"),
                        "invested_inr": sum(float(p.get("cost_basis_inr", 0)) for p in paper_positions),
                        "today_realized_pnl_inr": today["realized_net_pnl_inr"] if today else 0.0,
                        "total_realized_pnl_inr": paper.get("realized_pnl_inr", 0.0),
                        "unrealized_pnl_inr": (account or {}).get("unrealized_pnl_inr"),
                        "unrealized_status": (account or {}).get("valuation_status", "UNAVAILABLE"),
                        "open_positions": len(paper_positions)},
            "scanner": {"status": engine_last.get("status", "NOT_STARTED"),
                        "screening_funnel": intraday_funnel(
                            engine.get("premarket"),now=now),
                        "updated_at": engine_last.get("at"),
                        "coverage": engine_last.get("coverage") or {},
                        "premarket": engine.get("premarket") or
                        {"status": "NOT_RUN", "watchlist": []},
                        "candidates": candidate_rows[:50], "signals": signals[:30]},
            "committee": {"status": ai_last.get("status", "NOT_STARTED") if debate_enabled else "DISABLED",
                          "updated_at": ai_last.get("at"),
                          "analyst_count": sum(bool(x.get("enabled")) for x in
                                               (settings.get("ai") or {}).get("analysts", [])),
                          "agents": (settings.get("ai") or {}).get("analysts", []) +
                                    ([(settings["ai"]["judge"])] if settings.get("ai") else []),
                          "decisions": decisions[:30],
                          "last_reason": ai_last.get("reason"),
                          "usage": committee.get("usage") or {}},
            "ai_providers": ai_key_status(root),
            "paper_portfolios": portfolio_list,
            "trading": {"strategy_contracts": live_intraday_contract,
                        "positions": paper_positions,
                        "decision_history": decision_history[-100:][::-1],
                        "sector_coverage": sector_coverage,
                        "orders": (paper.get("orders") or [])[-30:],
                        "trades": (paper.get("trades") or [])[-30:],
                        "daily": (account or {}).get("daily", [])[-14:],
                        "balance": (account or {}).get("balance"),
                        "last_cycle": last_paper,
                        "no_order_reason": next((
                            "The verified signal expired before a fresh paper entry passed its checks."
                            for row in last_paper.get("entry_wait", [])
                            if isinstance(row, dict) and row.get("reason") == "SIGNAL_EXPIRED"
                        ), None)},
            "providers": {"active": live_provider.get("quote_provider") if live_provider else None,
                          "stream_status": stream_status,
                          "stream_provider": stream.get("provider") if stream else None,
                          "stream_quotes": stream_quotes,
                          "stream_latency": latency,
                          "nifty500_source": nifty500_source,
                          "full_rotation": ({
                              "status": rotation["status"],
                              "provider": rotation["provider"],
                              "universe": rotation["universe"],
                              "page": rotation["page"], "pages": rotation["pages"],
                              "requested": len(rotation["active"]),
                              "observed": rotation["received_this_page"],
                              "fresh_within_10s": len(recent_rotation_quotes),
                              "quote_freshness_seconds": RESEARCH_QUOTE_MAX_AGE_SECONDS,
                              "protected": rotation["protected"],
                              "protected_live_depth": protected_live_depth,
                              "protected_overflow": rotation["protected_overflow"],
                              "unprotected_outside_index": rotation.get(
                                  "unprotected_outside_index", 0),
                              "entry_watches": rotation["entry_watches"],
                              "rotating_capacity": rotation["rotating_capacity"],
                              "last_switch_at": rotation["last_switch_at"],
                              "screen": rotation.get("screen"),
                              "updated_at": rotation["updated_at"],
                              "paper_only": True, "orders_possible": False
                          } if rotation else None),
                          "upstox_configured": credentials["upstox"]["configured"],
                          "upstox_source": credentials["upstox"]["source"],
                          "upstox_status": credentials["upstox"]["status"],
                          "upstox_expiry_at": credentials["upstox"]["expiry_at"],
                          "upstox_auth_status": credentials["upstox"]["auth_status"],
                          "fyers_configured": credentials["fyers"]["configured"],
                          "fyers_source": credentials["fyers"]["source"],
                          "fyers_status": credentials["fyers"]["status"],
                          "fyers_expiry_at": credentials["fyers"]["expiry_at"],
                          "fyers_auth_status": credentials["fyers"]["auth_status"],
                          "entry_data_available": any(credentials[name]["eligible_for_probe"]
                                                      for name in ("upstox", "fyers")),
                          "yahoo_research_available": True},
            "settings": settings,
            "entry_control": read_control(control_path(root / "trader/state/paper-lifecycle.json")),
            "health": {"scanner": health(scanner_age, bool(engine_last)),
                       "committee": health(ai_age, bool(ai_last)) if debate_enabled else "DISABLED",
                       "paper": health(paper_age, bool(last_paper)),
                       "orchestrator": coordination,
                       "errors": errors}}
