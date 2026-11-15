"""F03: independently recompute SIX historical strategy entry signal streams.

No trade is admitted solely because it appears in a supplied paper journal.
The exact preserved baseline swing/Clenow adapters, Gemini pure strategy
functions, and both ORB implementations are called on source-day slices.
A separate F10-signed local archive is required. A valid dated research signal
is NOT an executable fill: comparisons are allowed only for fills separately
proved by immutable archived Level-1 quotes and contemporaneous ledger data.
No mutation, optimization, live orders or invented EOD-to-morning fills.
"""
from __future__ import annotations

from collections import defaultdict
from bisect import bisect_right
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
import json

from .core import IST
from .gemini_point3_provenance import (
    AuditedArchive, SourceAuditError, clock, day, digest)
from .strategy_contracts import CANDIDATES, LEGACY
from .gemini_stage5_replay import Evidence, ReplayError, compare

HORIZONS = ("intraday", "swing", "positional")
VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
RESEARCH_CLOSE = time(18, 30)


class HistoricalSignalError(ValueError):
    pass


def fail(reason):
    raise HistoricalSignalError(reason)


def _at(session, hours=18, minutes=30):
    return datetime.combine(session, time(hours, minutes), IST)


def _as_date(row):
    if not isinstance(row, dict):
        fail("NONCANONICAL_HISTORICAL_BAR")
    return day(row.get("date"))


def _market_numbers(row):
    try:
        o, h, l, c, v = (
            Decimal(str(row[key])) for key in
            ("open", "high", "low", "close", "volume"))
    except (TypeError, ValueError, ArithmeticError, KeyError) as exc:
        raise HistoricalSignalError("MISSING_HISTORIC_OHLCV") from exc
    if (not all(x.is_finite() for x in (o,h,l,c,v)) or
            min(o,h,l,c) <= 0 or v < 0 or
            l > min(o,c) or h < max(o,c)):
        fail("INVALID_HISTORIC_PRICE_OR_VOLUME")


def _release(record, decision):
    """Availability and adjustment knowledge must PRECEDE each decision.

    Re-adjusting 2005 prices with a 2015 split would be lookahead, even if
    the retrospective 2026 CSV contains convincing data-provider labels.
    """
    if (not isinstance(record, dict) or
            not isinstance(record.get("available_at"), str) or
            not isinstance(record.get("adjustment_known_at"), str)):
        fail("MISSING_ASOF_PUBLICATION_AND_ADJUSTMENT_PROOF")
    if (clock(record["available_at"]) > decision or
            clock(record["adjustment_known_at"]) > decision):
        fail("FUTURE_PRICE_OR_CORPORATE_ACTION_ADJUSTMENT_LEAK")


def _assert_dates(rows):
    if not isinstance(rows, list):
        fail("HISTORICAL_SERIES_IS_NOT_A_LIST")
    last = None
    for row in rows:
        date_of_bar = _as_date(row)
        _market_numbers(row)
        if last is not None and date_of_bar <= last:
            fail("DUPLICATED_OR_UNSORTED_HISTORICAL_BAR")
        last = date_of_bar


class Point3Dataset:
    """Seven signed, raw archived source kinds; strictly local and read-only."""

    def __init__(self, archive: AuditedArchive):
        self.archive = archive
        source = {
            kind: archive.content(kind)
            for kind in (
                "MEMBERSHIP","NSE_CALENDAR","DAILY_OHLCV",
                "NSE_ELIGIBILITY","CORPORATE_ADJUSTMENTS",
                "FIVE_MINUTE_OHLCV","EXECUTABLE_LEVEL1")
        }
        self.source = source
        membership = source["MEMBERSHIP"].get("events")
        if not isinstance(membership, list) or not membership:
            fail("MISSING_NIFTY500_HISTORICAL_MEMBERSHIP_EVENTS")
        self.membership = []
        last = None
        for event in membership:
            if not isinstance(event, dict) or set(event) != {
                    "observed_at", "effective_date", "members",
                    "original_source_sha256"}:
                fail("NONCANONICAL_NIFTY500_MEMBERSHIP_EVENT")
            observed = clock(event["observed_at"])
            effective = day(event["effective_date"])
            members = event["members"]
            if (last is not None and observed <= last or
                    not isinstance(members, list) or
                    len(members) < 495 or len(members) > 510 or
                    members != sorted(set(members)) or
                    any(not isinstance(t, str) or not t.endswith(".NS")
                        for t in members)):
                fail("INCOMPLETE_OR_FUTURE_NIFTY500_MEMBERSHIP")
            last = observed
            self.membership.append((observed,effective,tuple(members)))
        days = source["NSE_CALENDAR"].get("sessions")
        if not isinstance(days, list) or len(days) < 2:
            fail("MISSING_OFFICIAL_NSE_CASH_SESSION_CALENDAR")
        self.sessions = []
        last_session = None
        self.kind = {}
        for entry in days:
            if not isinstance(entry, dict) or set(entry) != {
                    "date","kind","published_at"}:
                fail("BAD_HISTORICAL_SESSION_PROOF")
            d = day(entry["date"])
            published = clock(entry["published_at"])
            if (last_session is not None and d <= last_session or
                    entry["kind"] not in ("NORMAL", "SPECIAL") or
                    published > _at(d, 9, 15)):
                fail("UNSORTED_OR_RETROSPECTIVE_NSE_CALENDAR")
            self.sessions.append(d)
            self.kind[d] = entry["kind"]
            last_session = d
        self.trading_sessions = tuple(self.sessions)
        daily = source["DAILY_OHLCV"].get("series")
        if not isinstance(daily, dict) or any(
                token not in daily for token in
                ("^NIFTY500","^NSEI","^INDIAVIX")):
            fail("BOTH_STRATEGY_BENCHMARK_AND_VIX_SERIES_REQUIRED")
        self.daily = {}
        self._dates = {}
        self._cache_day = None
        self._daily_cache = {}
        for ticker, rows in daily.items():
            if ticker not in ("^NIFTY500","^NSEI","^INDIAVIX") and (
                    not ticker.endswith(".NS")):
                fail("NON_NSE_HISTORICAL_STOCK")
            _assert_dates(rows)
            self.daily[ticker] = rows
            self._dates[ticker] = tuple(_as_date(x) for x in rows)
        self.eligibility = source["NSE_ELIGIBILITY"].get("sessions")
        self.adjustments = source["CORPORATE_ADJUSTMENTS"].get("sessions")
        self.five_min = source["FIVE_MINUTE_OHLCV"].get("sessions")
        self.level1 = source["EXECUTABLE_LEVEL1"].get("sessions")
        if any(not isinstance(x, dict) for x in
               (self.eligibility, self.adjustments,
                self.five_min, self.level1)):
            fail("MISSING_NSE_SURVEILLANCE_CORPORATE_OR_MICROSTRUCTURE_ARCHIVES")
        # A signed calendar can include historical indicator warmup days
        # for which PIT index membership was not archived. Reject only if
        # an actual selected research/BUY day lacks ex-ante membership.
        self._verify_five_min_and_level1()

    def _validated_membership_against_calendar(self):
        # Never use the final 2026 constituent list for 2005 or otherwise
        # fill missing historical membership with retrospective data.
        for d in self.sessions:
            if self.kind[d] == "NORMAL":
                self.members_at(_at(d,18,30))

    def members_at(self, moment):
        matched = [members for seen, effective, members in self.membership
                   if seen <= moment and effective <= moment.date()]
        if not matched:
            fail("NO_POINT_IN_TIME_NIFTY500_MEMBERSHIP")
        return matched[-1]

    def bars(self, ticker, cutoff, decision, *, need_current=True):
        rows = self.daily.get(ticker)
        if rows is None:
            fail("MISSING_HISTORICAL_STOCK_OR_INDEX_SERIES")
        if decision.date() != self._cache_day:
            self._cache_day = decision.date()
            self._daily_cache.clear()
        key = (ticker,cutoff,decision)
        if key in self._daily_cache:
            return deepcopy(self._daily_cache[key])
        boundary = bisect_right(self._dates[ticker],cutoff)
        if boundary == 0 or (need_current and
                             self._dates[ticker][boundary-1] != cutoff):
            fail("MISSING_COMPLETED_ASOF_BAR_FOR_RESEARCH_DECISION")
        # The identical 400 completed candles are sufficient for the exact
        # pinned 260-bar swing and 252-session Clenow/momentum strategies;
        # this avoids scanning 20 years of earlier prices for every symbol
        # on every 18:30 historical research pass.
        result = []
        for item in rows[max(0,boundary-400):boundary]:
            _release(item, decision)
            result.append({key:item[key] for key in (
                "date","open","high","low","close","volume")})
        self._daily_cache[key]=result
        return deepcopy(result)

    def source_provider(self, ticker, cutoff):
        rows=self.daily.get(ticker)
        if rows is None:
            fail("NO_DATED_SOURCE_PROVIDER_FOR_STRATEGY")
        boundary=bisect_right(self._dates[ticker],cutoff)
        if boundary==0:
            fail("NO_DATED_SOURCE_PROVIDER_FOR_STRATEGY")
        provider=rows[boundary-1].get("provider")
        if provider not in ("UPSTOX","FYERS","NSE"):
            fail("UNVERIFIED_OR_UNSUPPORTED_DAILY_FEED_PROVIDER")
        return provider

    def current_members_and_bars(self, d, decision):
        members = self.members_at(decision)
        histories = {ticker: self.bars(ticker,d,decision) for ticker in members}
        return members, histories

    def eligibility_at(self, d, member, decision):
        e = self.eligibility.get(d.isoformat(), {}).get(member)
        adj = self.adjustments.get(d.isoformat(), {}).get(member)
        if (not isinstance(e, dict) or not isinstance(adj, dict) or
                e.get("as_of") != d.isoformat() or
                adj.get("as_of") != d.isoformat() or
                adj.get("adjustment_verified") is not True):
            fail("MISSING_DATED_NSE_ELIGIBILITY_OR_CORPORATE_ACTION_PROOF")
        for item in (e,adj):
            _release(item, decision)
        if e.get("adjusted_prices_verified") is not True:
            fail("CORPORATE_ACTION_ADJUSTMENT_NOT_VERIFIED_AT_SOURCE")
        return deepcopy(e)

    def historical_sector(self, ticker, d, decision):
        """A previously held symbol remains sellable after index removal."""
        for prior in reversed([session for session in self.sessions
                               if session <= d]):
            e=self.eligibility.get(prior.isoformat(),{}).get(ticker)
            if isinstance(e,dict) and isinstance(e.get("sector"),str):
                _release(e,decision)
                return e["sector"]
        fail("DELISTED_HOLDING_HISTORICAL_SECTOR_UNKNOWN")

    def nightly_context(self, d, decision):
        members, histories = self.current_members_and_bars(d,decision)
        eligibility = {ticker:self.eligibility_at(d,ticker,decision)
                       for ticker in members}
        index = self.bars("^NIFTY500",d,decision)
        nifty50 = self.bars("^NSEI",d,decision)
        vix = self.bars("^INDIAVIX",d,decision)
        return members, histories, eligibility, index, nifty50, vix

    def _verify_five_min_and_level1(self):
        for date_text, stocks in self.five_min.items():
            d=day(date_text)
            if d not in self.kind or not isinstance(stocks, dict):
                fail("FIVE_MINUTE_ARCHIVE_DATE_NOT_IN_NSE_CALENDAR")
            for ticker, bars in stocks.items():
                if not isinstance(bars, list):
                    fail("BAD_FIVE_MINUTE_SOURCE_DATA")
                prev = None
                for bar in bars:
                    instant = clock(bar.get("timestamp"))
                    _market_numbers(bar)
                    if (instant.date()!=d or (prev is not None and
                        instant<=prev) or instant.minute%5!=0):
                        fail("OUT_OF_ORDER_OR_OFF_SESSION_5M_BAR")
                    _release(bar,instant+timedelta(minutes=5))
                    prev=instant
        for date_text, stocks in self.level1.items():
            d=day(date_text)
            if d not in self.kind or not isinstance(stocks,dict):
                fail("LEVEL1_SESSION_DATE_NOT_VERIFIED")
            for ticker, quotes in stocks.items():
                if not isinstance(quotes,list):
                    fail("INVALID_LEVEL1_QUOTE_ARCHIVE")
                prev=None
                for quote in quotes:
                    observed=clock(quote.get("time"))
                    if (observed.date()!=d or
                            prev is not None and observed<=prev or
                            quote.get("provider") not in ("UPSTOX","FYERS","NSE_ARCHIVED_LEVEL1") or
                            Decimal(str(quote.get("bid",0)))<=0 or
                            Decimal(str(quote.get("ask",0)))<
                            Decimal(str(quote.get("bid",0))) or
                            type(quote.get("ask_size")) is not int or
                            quote["ask_size"]<1 or
                            type(quote.get("bid_size")) is not int or
                            quote["bid_size"]<1):
                        fail("STALE_OR_UNEXECUTABLE_ARCHIVED_LEVEL1")
                    _release(quote, observed)
                    prev=observed

    def intraday_history(self, ticker, session, decision):
        date_text=session.isoformat()
        bars=self.five_min.get(date_text,{}).get(ticker)
        if not isinstance(bars,list) or len(bars)<4:
            fail("MISSING_SESSION_INTRADAY_FIVE_MINUTE_BAR_SEQUENCE")
        # ATR must warm up using independently signed preceding sessions.
        before = [d for d in self.sessions if d < session]
        prior=[]
        for d in before[-3:]:
            prior.extend(self.five_min.get(d.isoformat(),{}).get(ticker,[]))
        return [dict(x) for x in prior + bars
                if clock(x["timestamp"])+timedelta(minutes=5) <= decision]

    def archived_quotes(self, ticker, session):
        return deepcopy(self.level1.get(session.isoformat(),{}).get(ticker,[]))


class _HistoricalReadOnlyFeed:
    """Reuse upstream Step 5/6 formulas, never ask a real network provider."""

    def __init__(self,dataset,as_of,decision):
        self.dataset=dataset
        self.as_of=as_of
        self.decision=decision

    def fetch_daily(self,ticker,end_day=None):
        end_day=end_day or self.as_of
        if end_day > self.as_of:
            fail("BASELINE_ADAPTER_FUTURE_DAILY_REQUEST")
        return {
            "provider":self.dataset.source_provider(ticker,end_day),
            "source":"F10_EXTERNAL_REVIEWER_SIGNED_HISTORICAL_SOURCE",
            "bars":self.dataset.bars(ticker,end_day,self.decision),
            "entry_ready":False,"orders_possible":False,
        }

    def fetch_daily_history(self,ticker,cutoff):
        return self.fetch_daily(ticker,cutoff)


def _explicit_sleeves(spec):
    if (not isinstance(spec, dict) or
            set(spec) != {"mode", "capital_inr", "sleeves"} or
            spec["mode"] != "PAPER_ONLY" or
            not isinstance(spec["sleeves"], dict) or
            set(spec["sleeves"]) != set(HORIZONS)):
        fail("EXPLICIT_SAME_CAPITAL_AND_THREE_PAPER_SLEEVES_REQUIRED")
    from .gemini_costs_stage5 import D, rup
    capital = rup(D(spec["capital_inr"]))
    sleeves = {h:rup(D(spec["sleeves"][h])) for h in HORIZONS}
    if (not 1000 <= capital <= 100000000 or
            any(amount < 1000 for amount in sleeves.values()) or
            sum(sleeves.values()) != capital):
        fail("PAPER_CAPITAL_SLEEVES_MUST_BE_VALID_AND_SUM_TO_CAPITAL")
    return sleeves


class IncrementalPastFillState:
    """One verified timeline per profile, not a whole-ledger pass each day.

    Every historical BUY/SELL from all three sleeves is applied in actual
    timestamp order, with exactly the same versioned Stage5 cost engine.
    When there is no trade tape, explicit capital is still necessary:
    signals are research-only and NO executed inventory is invented.
    """

    def __init__(self, evidence=None, sleeves=None):
        from .gemini_costs_stage5 import rup, D
        self.sleeves = (
            {h:rup(D(evidence.sleeves[h])) for h in HORIZONS}
            if evidence is not None else sleeves)
        if self.sleeves is None:
            fail("MISSING_EXPLICIT_HISTORICAL_PAPER_CAPITAL")
        self.data = {}
        for label in VERSIONS:
            events=(evidence.validated_fills(label)
                    if evidence is not None else [])
            self.data[label]={
                "events":events, "offset":0, "latest":None,
                "cash":dict(self.sleeves),
                "shares":defaultdict(int),
                "basis":defaultdict(Decimal),
                "fee_book":[],
            }

    def state_until(self,label,horizon,until):
        from .gemini_costs_stage5 import rup, apply_fill, D
        record=self.data[label]
        if record["latest"] is not None and until<record["latest"]:
            fail("HISTORICAL_POSITION_QUERY_MOVED_BACKWARD_IN_TIME")
        events=record["events"]
        while record["offset"]<len(events):
            row=events[record["offset"]]
            when=clock(row["timestamp"])
            if when>=until:
                break
            record["offset"]+=1
            qty=row["quantity"]
            key=(row["horizon"],row["ticker"])
            original={name:row[name] for name in (
                "fill_id","order_id","ticker","product","side",
                "timestamp","quantity","price_inr")}
            book, fees, posted=apply_fill(
                record["fee_book"],original,
                counterfactual=when.date()<date(2026,3,1))
            if not posted:
                fail("DUPLICATE_FEE_BOOK_FILL_IN_HISTORICAL_PORTFOLIO")
            record["fee_book"]=book
            gross=rup(D(row["price_inr"])*qty)
            charge=D(fees["total_inr"])
            sleeve=row["horizon"]
            if row["side"]=="BUY":
                record["shares"][key]+=qty
                record["basis"][key]+=gross
                record["cash"][sleeve]=rup(
                    record["cash"][sleeve]-gross-charge)
            else:
                old=record["shares"][key]
                if old<qty:
                    fail("HISTORICAL_STOCK_SOLD_WITHOUT_PRIOR_INVENTORY")
                allocated=rup(record["basis"][key]*qty/old)
                record["shares"][key]-=qty
                record["basis"][key]-=allocated
                record["cash"][sleeve]=rup(
                    record["cash"][sleeve]+gross-charge)
        record["latest"]=until
        holdings={
            ticker:qty for (h,ticker),qty in record["shares"].items()
            if h==horizon and qty>0}
        prices={
            ticker:record["basis"][(horizon,ticker)]/qty
            for ticker,qty in holdings.items()}
        return holdings, record["cash"][horizon], prices


def _stock_inventory(tape, label, horizon, until):
    if not isinstance(tape, IncrementalPastFillState):
        fail("PAPER_POSITION_STATE_MUST_USE_EXPLICIT_INCREMENTAL_SLEEVES")
    return tape.state_until(label,horizon,until)


def _month_end(session, following):
    return following is None or session.month!=following.month


def _weekly_end(session, following):
    return following is None or session.isocalendar()[:2]!=following.isocalendar()[:2]


def _baseline_swing(data,as_of,decision,members,tape,label):
    from .swing_scan import screen_swing
    held, cash, _ = _stock_inventory(tape,label,"swing",decision)
    feed=_HistoricalReadOnlyFeed(data,as_of,decision)
    def fetch(ticker,cutoff):
        return feed.fetch_daily_history(ticker,cutoff)
    marked_equity=cash+sum(
        (Decimal(str(data.bars(ticker,as_of,decision)[-1]["close"]))*qty
         for ticker,qty in held.items()),Decimal(0))
    report=screen_swing(
        symbols=members, manager=feed, history_fetcher=fetch,
        now=decision, as_of=as_of,
        capital=float(max(Decimal(1000),marked_equity)),
        risk_pct=1.0,max_signals=30,held_tickers=list(held))
    if report.get("status") not in ("SCANNED","RISK_OFF"):
        fail("PRESERVED_BASELINE_SWING_ADAPTER_UNVERIFIED")
    return [
        {"ticker":row["ticker"],"signal_session":as_of.isoformat(),
         "setup":row.get("setup"),
         "signal_source":"PINNED_MOMENTUM_SWING_INDIA",
         "entry_reference":row.get("entry"),
         "initial_stop_reference":row.get("stop"),
         "target_t1_reference":row.get("t1"),
         "target_t2_reference":row.get("t2"),
         "rank":row.get("momentum_rank")}
        for row in report["signals"]]


def _baseline_positional(data,as_of,decision,members,tape,label,week_count):
    from .positional_scan import screen_positional
    held, cash, book=_stock_inventory(tape,label,"positional",decision)
    feed=_HistoricalReadOnlyFeed(data,as_of,decision)
    snapshot={
        "cash":float(max(Decimal(0),cash)),
        "positions":{ticker:{"shares":qty,
                             "entry_price":float(book[ticker])}
                     for ticker,qty in held.items()},
        "week_count":week_count,
    }
    marked_equity=cash+sum(
        (Decimal(str(data.bars(ticker,as_of,decision)[-1]["close"]))*qty
         for ticker,qty in held.items()),Decimal(0))
    # Existing positions that later left the index still require exit
    # research. The BUY audit below nevertheless rejects non-members.
    research_members=sorted(set(members)|set(held))
    report=screen_positional(
        symbols=research_members,manager=feed,
        history_fetcher=feed.fetch_daily_history,
        now=decision,as_of=as_of,
        capital=max(1000.,float(marked_equity)),
        paper_snapshot=snapshot)
    if report.get("status") not in ("SCANNED","RISK_OFF"):
        fail("PRESERVED_BASELINE_CLENOW_ADAPTER_UNVERIFIED")
    output=[]
    for row in report.get("proposals",[]):
        delta=row.get("change_shares")
        if type(delta) is not int or delta==0:
            continue
        side="BUY" if delta>0 else "SELL"
        if side=="BUY" and row["ticker"] not in members:
            # Retired constituents are always sellable, never newly bought.
            continue
        output.append({
            "ticker":row["ticker"],"signal_session":as_of.isoformat(),
            "side":side,"setup":row.get("action"),
            "signal_source":"PINNED_CLENOW_WEEKLY",
            "entry_reference":row.get("reference_close"),
            "quantity":abs(delta),
        })
    return output


def _gemini_swing(data,as_of,decision,members,histories,elig,
                  index,vix,tape,label):
    from .swing_donchian import screen
    held, cash, _=_stock_inventory(tape,label,"swing",decision)
    marked_equity=cash+sum(
        (Decimal(str(data.bars(ticker,as_of,decision)[-1]["close"]))*qty
         for ticker,qty in held.items()),Decimal(0))
    regime=screen(as_of,list(members),histories,index,vix,elig,
                  list(held),max(1000.,float(marked_equity)),decision)
    if regime.get("status") not in ("SCANNED","RISK_OFF","DRAWDOWN_PAUSED"):
        fail("GEMINI_DONCHIAN_COMPLETE_SESSION_RESEARCH_BLOCKED")
    return [
        {"ticker":row["ticker"],"signal_session":as_of.isoformat(),
         "setup":"DONCHIAN_BREAKOUT",
         "signal_source":"STAGE3_EXACT_DONCHIAN_RULE",
         "entry_reference":row.get("reference_close"),
         "atr14":row.get("atr14"),
         "stop_reference":row.get("stop"),
         "rank":row.get("rank")}
        for row in regime.get("signals",[])]


def _gemini_positional(data,as_of,decision,members,histories,elig,
                       index,tape,label):
    from .positional_momentum import report
    held, cash, book = _stock_inventory(tape,label,"positional",decision)
    positions=[]
    for ticker,qty in sorted(held.items()):
        bars=data.bars(ticker,as_of,decision)
        positions.append({
            "ticker":ticker,"quantity":qty,
            "sector":(elig[ticker]["sector"] if ticker in elig else
                      data.historical_sector(ticker,as_of,decision)),
            "verified_close":bars[-1]["close"],
            "strategy_version":CANDIDATES["positional"],
        })
    outcome=report(as_of,list(members),histories,index,elig,positions,
                   float(max(Decimal(0),cash)),decision)
    return [
        {"ticker":row["ticker"],"signal_session":as_of.isoformat(),
         "side":"BUY" if row["change_shares"]>0 else "SELL",
         "setup":row["action"],
         "signal_source":"STAGE2_EXACT_MONTHLY_MOMENTUM",
         "entry_reference":row["reference_close"],
         "quantity":abs(row["change_shares"])}
        for row in outcome.get("proposals",[])
        if type(row.get("change_shares")) is int and
        row["change_shares"] != 0]


def _baseline_intraday(data,session,members):
    from .market_scanner import orb_hit
    output=[]
    for ticker in members:
        rows=data.five_min.get(session.isoformat(),{}).get(ticker)
        if not isinstance(rows,list):
            fail("BASELINE_ORB_REQUIRES_COMPLETE_HISTORICAL_FIVE_MIN_CHART")
        bars=[{
            "start":clock(row["timestamp"]).replace(tzinfo=None),
            "c":float(row["close"]),"h":float(row["high"]),
            "l":float(row["low"]),"v":float(row["volume"]),
        } for row in rows]
        if len(bars)<4:
            continue
        hit=orb_hit(bars,3)
        if hit is not None:
            output.append({
                "ticker":ticker,
                "signal_session":session.isoformat(),
                "signal_at":hit["_t"].replace(tzinfo=IST).isoformat(),
                "setup":"ORIGINAL_FIRST_15M_ORB",
                "signal_source":"PINNED_MARKET_SCANNER_ORB_HIT",
                "independent_gate_status":"PRICE_BREAKOUT_ONLY_NOT_FINAL_ENTRY",
                "entry_reference":hit["price"],
                "or_high":hit["or_high"],
                "or_low":hit["or_low"],
            })
    return output


def _gemini_intraday(data,session,previous,members):
    from .orb_gemini import (
        benchmark,daily_candidate,first_signal,ORBGeminiError)
    previous_decision=_at(previous)
    if tuple(members)!=tuple(data.members_at(_at(session,9,15))):
        fail("ORB_NIGHTLY_PIT_MEMBERSHIP_CHANGED_BEFORE_MARKET_OPEN")
    for asset in ("^NIFTY500","^INDIAVIX"):
        if data.source_provider(asset,previous)!="UPSTOX":
            fail("STAGE4_PREMARKET_SOURCE_MUST_NOT_BE_FAKE_UPSTOX")
    market=benchmark(previous,
                     {"provider":"UPSTOX","bars":
                      data.bars("^NIFTY500",previous,previous_decision)},
                     {"provider":"UPSTOX","bars":
                      data.bars("^INDIAVIX",previous,previous_decision)})
    selections=[]
    for ticker in members:
        proof=data.eligibility_at(previous,ticker,previous_decision)
        if type(proof.get("future_event_clear")) is not bool:
            fail("MISSING_DATED_NSE_CORPORATE_EVENT_CLEARANCE_STATUS")
        event={"clear":proof["future_event_clear"]}
        if data.source_provider(ticker,previous)!="UPSTOX":
            fail("STAGE4_DAILY_STOCK_SOURCE_NOT_ARCHIVED_UPSTOX")
        try:
            selected=daily_candidate(
                ticker, {"provider":"UPSTOX","bars":
                         data.bars(ticker,previous,previous_decision)},
                previous, proof,event,
                expected_sessions=market["last_51_sessions"])
        except ORBGeminiError as exc:
            # A verified eligibility/price rejection is an expected
            # exclusion, not grounds to skip all 500 overnight screens.
            # Missing or unaligned history still fails closed.
            reason=str(exc)
            if reason=="ORB_STOCK_PRICE_TREND_OR_LIQUIDITY_EXCLUSION":
                continue
            if reason=="ORB_FUTURE_EVENTS_UNVERIFIED_OR_BLOCKED" and (
                    proof["future_event_clear"] is False):
                continue
            if reason=="ORB_DATED_NSE_ELIGIBILITY_UNVERIFIED" and (
                    proof.get("surveillance_verified") is True and
                    proof.get("circuit_history_verified") is True and
                    proof.get("adjusted_prices_verified") is True and
                    (proof.get("asm_stage") != 0 or
                     proof.get("gsm_stage") != 0 or
                     proof.get("t2t") is True or
                     proof.get("circuit_hits_5") != 0 or
                     proof.get("circuit_hits_120", 0) >= 6)):
                continue
            raise
        selections.append(selected)
    selections.sort(key=lambda x:(
        -float(x["prior_day_relative_volume"]), x["ticker"]))
    result=[]
    for chosen in selections[:25]:
        ticker=chosen["ticker"]
        probe=_at(session,13,35)
        bars=data.intraday_history(ticker,session,probe)
        try:
            signal=first_signal(
                bars,probe,session_normal=True,previously_signalled=False)
        except ORBGeminiError as exc:
            if str(exc) in (
                    "ORB_NO_QUALIFIED_FRESH_BREAKOUT",
                    "ORB_COMPLETED_SESSION_5M_BAR_GAP"):
                continue
            raise
        result.append({
            "ticker":ticker,"signal_session":session.isoformat(),
            "signal_at":signal["trigger_at"],
            "valid_until":signal["expires_at"],
            "setup":"VOLUME_QUALIFIED_5M_ORB",
            "signal_source":"STAGE4_EXACT_FIRST_SIGNAL",
            "independent_gate_status":"FIRST_SIGNAL_ONLY_NOT_FINAL_QUOTE_OR_MACRO",
            "previous_close":chosen["prev_close"],
            "session_open_price":signal["session_open_price"],
            "entry_reference":signal["signal_close"],
            "stop_inr":signal["stop_inr"],
            "atr14_5m":signal["atr14_5m"],
            "or_high":signal["or_high"],
            "or_low":signal["or_low"],
        })
    return result


def independently_generate(data, tape=None, *, sleeves=None,
                           start=None, end=None):
    """Produce dated source signals for all six profiles, no fills fabricated.

    Baseline uses the preserved vendored strategy adapters. Day-level stock
    eligibility and indexes are reloaded from F10-verified archived sources
    before each decision. Every output row is tagged with source file SHA
    identities, strategy version and data cutoff, not future returns.
    """
    if not isinstance(data,Point3Dataset):
        fail("F10_SIGNED_HISTORICAL_DATASET_REQUIRED")
    if not isinstance(tape,IncrementalPastFillState):
        if tape is not None and isinstance(tape,Evidence):
            tape=IncrementalPastFillState(tape)
        elif tape is None and sleeves is not None:
            tape=IncrementalPastFillState(sleeves=sleeves)
        else:
            fail("EXPLICIT_PAPER_TAPE_OR_CAPITAL_REQUIRED_FOR_SIGNAL_RESEARCH")
    signals={profile:{h:[] for h in HORIZONS} for profile in VERSIONS}
    rejections=[]
    weekly_reviews=0
    history=data.sessions
    first=day(start) if start is not None else history[0]
    last=day(end) if end is not None else history[-1]
    if first>last or first not in history or last not in history:
        fail("EXPLICIT_RESEARCH_WINDOW_NOT_IN_SIGNED_NSE_CALENDAR")
    indices=[i for i,d in enumerate(history) if first<=d<=last]
    if len(indices)<2:
        fail("INSUFFICIENT_TWO_HISTORICALLY_VERIFIED_RESEARCH_SESSIONS")
    for i in indices:
        session=history[i]
        if data.kind[session]!="NORMAL":
            # Special sessions require their true opening/closing clocks,
            # not an invalid substitution of ordinary 09:15–15:30 bars.
            rejections.append({"session":session.isoformat(),
                               "reason":"SPECIAL_SESSION_WINDOW_UNSUPPORTED"})
            continue
        decision=_at(session)
        following=history[i+1] if i+1<len(history) else None
        previous=history[i-1] if i else None
        if previous is not None and data.kind[previous]!="NORMAL":
            rejections.append({
                "session":session.isoformat(),
                "reason":"PREVIOUS_SPECIAL_SESSION_ORB_WARMUP_REQUIRES_REAL_CALENDAR",
            })
            previous=None
        members,histories,elig,index,nifty50,vix=data.nightly_context(
            session,decision)
        for label in VERSIONS:
            if label=="baseline":
                swing=_baseline_swing(
                    data,session,decision,members,tape,label)
                pos=(_baseline_positional(
                    data,session,decision,members,tape,label,weekly_reviews)
                     if _weekly_end(session,following) else [])
                # The original broad scanner admits only constituents
                # actually known at TODAY'S open, not tomorrow's universe
                # or an obsolete prior-month stock list.
                intra=(_baseline_intraday(
                    data,session,data.members_at(_at(session,9,15)))
                       if previous else [])
            else:
                swing=_gemini_swing(
                    data,session,decision,members,histories,elig,index,vix,
                    tape,label)
                pos=(_gemini_positional(
                    data,session,decision,members,histories,elig,index,
                    tape,label)
                     if _month_end(session,following) else [])
                intra=(_gemini_intraday(
                    data,session,previous,data.members_at(_at(previous)))
                       if previous else [])
            for horizon,rows in (
                    ("swing",swing),("positional",pos),("intraday",intra)):
                for row in rows:
                    row.setdefault("side","BUY")
                    row["strategy_version"]=VERSIONS[label][horizon]
                    row["horizon"]=horizon
                    row["profile"]=label
                    row["data_cutoff"]=(
                        session.isoformat() if horizon!="intraday"
                        else previous.isoformat())
                    row["asof_decision_at"]=(
                        decision.isoformat() if horizon!="intraday"
                        else row["signal_at"])
                    row["market_data_audit_sha256"]=data.archive.identity
                    signals[label][horizon].append(row)
        if _weekly_end(session,following):
            weekly_reviews+=1
    return {"status":"SIX_STRATEGY_SIGNALS_INDEPENDENTLY_RECOMPUTED",
            "mode":"PAPER_ONLY",
            "research_window":{"start":first.isoformat(),
                               "end":last.isoformat(),
                               "sessions":len(indices)},
            "data_identity_sha256":data.archive.identity,
            "signals":signals,
            "incomplete_session_reasons":rejections,
            "fills_are_not_synthesized":True,
            "source_signature_verified":True,
            "claim_of_historical_execution":False}


def _verify_one_archived_quote(data,row):
    when=clock(row["quote_at"])
    ticker=row["ticker"]
    exact=[q for q in data.archived_quotes(ticker,when.date())
           if clock(q["time"])==when and
           Decimal(str(q["bid"]))==Decimal(str(row["bid_inr"])) and
           Decimal(str(q["ask"]))==Decimal(str(row["ask_inr"])) and
           q["provider"]==row["quote_provider"]]
    if len(exact)!=1:
        fail("F10_ARCHIVED_QUOTE_SOURCE_CANNOT_PROVE_REPLAY_FILL")
    # Caller independently cross-checks packet digest, without trusting a
    # free-form 64-hex field inside the paper tape.
    q=exact[0]
    packet=q.get("source_packet")
    if (not isinstance(packet,dict) or
            digest(packet)!=row["quote_source_sha256"]):
        fail("F10_ORIGINAL_LEVEL1_PACKET_SHA_DOES_NOT_MATCH_PAPER_FILL")
    # The signed packet and its normalized quote must agree numerically.
    # Otherwise an unrelated genuine packet could be paired with invented
    # executable bid/ask prices.
    if (packet.get("time")!=q["time"] or
            packet.get("provider")!=q["provider"] or
            Decimal(str(packet.get("bid_inr")))!=Decimal(str(q["bid"])) or
            Decimal(str(packet.get("ask_inr")))!=Decimal(str(q["ask"]))):
        fail("F10_SIGNED_PACKET_BID_ASK_DOES_NOT_MATCH_NORMALIZED_BOOK")
    return q


def audit_replayed_buy_signals(data, generated, evidence):
    """Audit historical BUY research signals without overclaiming execution.

    A matched candlestick pre-qualification does not prove the rest of the
    original live strategy's 1m, committee, risk and final bid/ask gates.
    Missing required proof stays UNVERIFIED and cannot certify alpha.
    """
    if not isinstance(evidence,Evidence):
        fail("ACTUAL_REPLAY_EVIDENCE_REQUIRED")
    matched=[]
    incomplete=[]
    for label in VERSIONS:
        for row in evidence.validated_fills(label):
            archive_quote=_verify_one_archived_quote(data,row)
            if row["side"]=="SELL":
                continue
            horizon=row["horizon"]
            date_of_signal=row["signal_session"]
            candidates=[
                signal for signal in generated["signals"][label][horizon]
                if signal["ticker"]==row["ticker"] and
                signal.get("side")=="BUY" and
                signal["signal_session"]==date_of_signal]
            if len(candidates)!=1:
                fail("ARCHIVED_BUY_NOT_GENERATED_BY_PRESERVED_STRATEGY")
            candidate=candidates[0]
            at=clock(row["timestamp"])
            if (horizon=="intraday" and (
                    at < clock(candidate["signal_at"]) or
                    ("valid_until" in candidate and
                     at > clock(candidate["valid_until"]))) ):
                fail("HISTORICAL_ORB_FILL_PRECEDES_QUALIFIED_BREAKOUT")
            if horizon in ("swing","positional"):
                decision=clock(row["decision_at"])
                signal_day=day(candidate["signal_session"])
                if decision.date()<=signal_day:
                    fail("OVERNIGHT_BUY_NOT_AFTER_COMPLETED_RESEARCH_DAY")
            external_quote_hash=row["quote_source_sha256"]
            metadata={
                "profile":label,"horizon":horizon,
                "ticker":row["ticker"],"fill_id":row["fill_id"],
                "signal_session":candidate["signal_session"],
                "signal_source":candidate["signal_source"],
                "external_quote_sha256":external_quote_hash,
                "source_signature_verified":True,
            }
            if horizon=="intraday":
                # Archive packet proves the level-1 book, not the complete
                # timing of the original market engine, baseline AI vote,
                # additional 1m candle, all macro blackout statuses or
                # actual cash-reservation permission.
                if (label=="gemini" and
                        archive_quote.get("entry_ready") is True and
                        archive_quote.get("provider") in ("UPSTOX","FYERS")):
                    # Only signed broker quote-readiness status may authorize
                    # the exact original spread, entry-clock and gap checks.
                    # Never synthesize entry_ready=True from an L1 bid/ask.
                    from .orb_gemini import entry_quote
                    try:
                        entry_quote({
                            "time":archive_quote["time"],
                            "ticker":row["ticker"],
                            "provider":archive_quote["provider"],
                            "entry_ready":archive_quote["entry_ready"],
                            "bid":archive_quote["bid"],
                            "ask":archive_quote["ask"],
                            "price":row["price_inr"],
                        },now=at,expected=row["ticker"],
                        previous_close=candidate["previous_close"],
                        opening_price=candidate["session_open_price"],
                        verified_normal=True)
                    except ValueError as exc:
                        raise HistoricalSignalError(
                            "ARCHIVED_GEMINI_ORB_BUY_FAILED_ORIGINAL_QUOTE_GATE") from exc
                from .gemini_historical_buy_gate_audit import check_entry_trace
                gate_evidence=check_entry_trace(
                    data,row,candidate,archive_quote,label=label)
                if gate_evidence["status"]==(
                        "SIGNED_ORIGINAL_DECISION_CHAIN_NUMERICALLY_RECHECKED"):
                    matched.append({
                        **metadata,
                        "status":"SOURCE_SIGNAL_LEVEL1_AND_SIGNED_ENTRY_GATES_MATCHED",
                        "original_entry_proof":gate_evidence,
                        "full_order_execution_independently_verified":False,
                    })
                else:
                    incomplete.append({
                        **metadata,
                        "reason":gate_evidence["status"],
                        "baseline_ai_or_gemini_macro_1min_risk_still_missing":True,
                        "full_order_execution_independently_verified":False,
                    })
                continue
            # Full overnight historical permission requires a separate
            # actual signed execution-time risk and decision receipt. A
            # research signal/quote is NOT authority to approve an entry.
            from .gemini_historical_overnight_buy_audit import (
                check_overnight_entry_trace)
            checked=check_overnight_entry_trace(
                data,row,candidate,archive_quote,label=label)
            if checked["status"]==(
                    "SIGNED_ORIGINAL_OVERNIGHT_DECISION_AND_RISK_RECHECKED"):
                matched.append({
                    **metadata,
                    "status":"SOURCE_SIGNAL_LEVEL1_AND_SIGNED_ENTRY_GATES_MATCHED",
                    "original_entry_proof":checked,
                    "full_order_execution_independently_verified":False,
                })
            else:
                incomplete.append({
                    **metadata,
                    "reason":checked["status"],
                    "original_overnight_risk_and_decision_trace_missing":True,
                    "full_order_execution_independently_verified":False,
                })
    return {
        "matched_source_signals":matched,
        "not_fully_independent_entry_proof":incomplete,
        "full_order_execution_independently_verified":False,
        "independently_source_audited_original_entry_gate_count":sum(
            x.get("status")==
            "SOURCE_SIGNAL_LEVEL1_AND_SIGNED_ENTRY_GATES_MATCHED"
            for x in matched),
        "unverified_entry_gate_count":len(incomplete),
    }

def validate_replay_against_signed_sources(data, evidence):
    """F10: a self-labelled PIT or adjusted price cannot pass as source-audited.

    Every observed EOD mark, membership event, TRI observation and session
    date in the replay must match the EXTERNALLY signed raw archive.
    This is checked BEFORE any net-return or Sharpe calculation.
    """
    if not isinstance(evidence,Evidence):
        fail("F10_REPLAY_PROVENANCE_REQUIRES_VALIDATED_TAPE")
    tape=evidence.tape
    source_events={
        (seen.isoformat(), eff.isoformat()): (set(members),sha)
        for seen,eff,members,sha in [
            (seen,eff,members,
             next((item["original_source_sha256"] for item in
                   data.source["MEMBERSHIP"]["events"]
                   if clock(item["observed_at"])==seen and
                   day(item["effective_date"])==eff),None))
            for seen,eff,members in data.membership]
    }
    for entry in tape["membership_snapshots"]:
        key=(clock(entry["observed_at"]).isoformat(),entry["effective_date"])
        verified=source_events.get(key)
        if (verified is None or set(entry["members"])!=verified[0] or
                entry["source_sha256"]!=verified[1]):
            fail("F10_POINT_IN_TIME_MEMBERSHIP_DOES_NOT_MATCH_SIGNED_ARCHIVE")
    for item in tape["sessions"]:
        session=day(item["date"])
        if session not in data.sessions or data.kind[session]!="NORMAL":
            fail("F10_NSE_CASH_SESSION_NOT_IN_SIGNED_CALENDAR")
        decision=_at(session)
        index=data.bars("^NIFTY500",session,decision)[-1]
        tri=index.get("total_return_index")
        if tri is None:
            # The nightly research bars ordinarily hold OHLCV, while the
            # performance comparator requires NSE's Total Return Index.
            # A ticker price index is NOT an acceptable substitute.
            original=data.daily["^NIFTY500"]
            candidate=next((r for r in original
                            if r["date"]==session.isoformat()),None)
            tri=candidate.get("tri_close_inr") if candidate else None
        if (tri is None or
                Decimal(str(item["nifty500_tri"]))!=Decimal(str(tri))):
            fail("F10_NIFTY500_TOTAL_RETURN_INDEX_SOURCE_MISMATCH")
        for ticker,mark in item["marks"].items():
            original=next((r for r in data.daily.get(ticker,[])
                           if r["date"]==session.isoformat()),None)
            if (original is None or
                    original.get("source_packet_sha256") != mark.get(
                        "source_sha256") or
                    Decimal(str(original["close"])) !=
                    Decimal(str(mark["close_inr"])) or
                    data.adjustments.get(session.isoformat(),{}).get(
                        ticker,{}).get("adjustment_verified") is not True):
                fail("F10_ADJUSTED_EOD_MARK_DOES_NOT_MATCH_SIGNED_RAW_SOURCE")
    expected=[d.isoformat() for d in data.sessions
              if data.kind[d]=="NORMAL"]
    requested_calendar=tape.get("trading_calendar")
    if requested_calendar is not None:
        if (requested_calendar.get("source_sha256") !=
                data.archive.receipt("NSE_CALENDAR")["sha256"] or
                requested_calendar.get("sessions") != expected or
                requested_calendar.get("verified_from") != expected[0] or
                requested_calendar.get("verified_through") != expected[-1]):
            fail("F10_REPLAY_CALENDAR_DISAGREES_WITH_SIGNED_OFFICIAL_SOURCE")
    return {
        "status":"PAPER_TAPE_VALUES_MATCH_TRUSTED_SIGNED_HISTORICAL_FILES",
        "source_signature_sha256":data.archive.identity,
        "observed_session_count":len(tape["sessions"]),
        "matched_membership_event_count":len(tape["membership_snapshots"]),
        "auditor_is_not_exchange":True,
    }


def evaluate(archive,*,paper_tape=None,portfolio_spec=None,
             start=None,end=None):
    data=Point3Dataset(archive)
    evidence=Evidence(paper_tape) if paper_tape is not None else None
    if evidence is not None and portfolio_spec is not None:
        fail("REFUSE_TWO_CONFLICTING_HISTORICAL_CAPITAL_SOURCES")
    sleeves=(_explicit_sleeves(portfolio_spec)
             if evidence is None else None)
    source_to_tape=(
        validate_replay_against_signed_sources(data,evidence)
        if evidence is not None else None)
    generated=independently_generate(
        data, IncrementalPastFillState(evidence) if evidence else None,
        sleeves=sleeves, start=start, end=end)
    matched=(audit_replayed_buy_signals(data,generated,evidence)
             if evidence is not None else [])
    from .gemini_point3_exit_audit import audit_sell_causality
    exit_audit=(audit_sell_causality(data,generated,evidence)
                if evidence is not None else None)
    from .gemini_historical_archive_coverage import coverage_report
    from .gemini_historical_shared_capital_audit import audit_shared_capital
    coverage = coverage_report(data, start=start, end=end,
                               require_all_level1=evidence is not None)
    capital = (audit_shared_capital(data, evidence)
               if evidence is not None else None)
    # A real archived fill book is necessary for P&L. A research signal is
    # NEVER converted to a fictitious buy/sell at the next day's open.
    from .gemini_historical_tariffs import source_for_archive
    from .gemini_historical_regime_review import snapshot as historical_regimes
    result={
        "schema":1,"mode":"PAPER_ONLY",
        "strategy_specific_regime_evidence": historical_regimes(data),
        "source_audit":archive.audit_summary(),
        "historical_source_coverage": coverage,
        "independent_shared_capital_audit": capital,
        "tape_to_source_cross_checks":source_to_tape,
        "signal_research":generated,
        "independently_matched_archived_buy_fills":matched,
        "independent_sell_causality":exit_audit,
        "baseline_vs_gemini_fill_comparison":(
            compare(paper_tape, signed_historical_tariffs=source_for_archive(
                archive)) if evidence is not None else None),
        "comparison_readiness":(
            "NO_EXECUTION_TAPE_PROVIDED_SIGNALS_ONLY_NO_RETURNS"
            if evidence is None else
            "DESCRIPTIVE_PAPER_FILLS_INCOMPLETE_ENTRY_OR_EXIT_CAUSALITY"
            if (exit_audit["unverified"] or
                matched["not_fully_independent_entry_proof"] or
                not capital["fully_reconstructed"] or
                coverage["status"] !=
                "SIGNED_ARCHIVE_COVERAGE_STRUCTURALLY_COMPLETE") else
            "SOURCE_MATCHED_PAPER_ACTIONS_NOT_INDEPENDENT_ALPHA_PROOF"),
        "no_hypothetical_or_fabricated_fills":True,
    }
    if evidence is not None:
        from .gemini_historical_net_acceptance import assess
        # With no original account historical tariff certificates, this
        # calculation is descriptive, NEVER certified after-cost alpha.
        result["independent_net_profitability"] = assess(result)
    else:
        result["independent_net_profitability"] = None
    return result


def main(argv=None):
    import argparse
    cli=argparse.ArgumentParser(
        description="F03/F10 independently recompute historical strategies")
    cli.add_argument("--archive-root",required=True)
    cli.add_argument("--manifest",required=True)
    cli.add_argument("--trusted-reviewers",required=True)
    cli.add_argument("--paper-tape",type=Path)
    cli.add_argument("--portfolio-spec",type=Path)
    cli.add_argument("--start",help="First independently verified NSE session")
    cli.add_argument("--end",help="Last independently verified NSE session")
    cli.add_argument("--output",type=Path,required=True)
    args=cli.parse_args(argv)
    if args.output.exists() or (
            args.paper_tape is not None and
            args.output.resolve()==args.paper_tape.resolve()):
        fail("REFUSE_OVERWRITE_HISTORICAL_RESEARCH_OR_TAPE")
    archive=AuditedArchive(
        args.archive_root,args.manifest,args.trusted_reviewers)
    raw=(json.loads(args.paper_tape.read_text(encoding="utf8"))
         if args.paper_tape is not None else None)
    spec=(json.loads(args.portfolio_spec.read_text(encoding="utf8"))
          if args.portfolio_spec is not None else None)
    report=evaluate(
        archive,paper_tape=raw,portfolio_spec=spec,
        start=args.start,end=args.end)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(
        json.dumps(report,indent=2,sort_keys=True)+"\n",encoding="utf8")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
