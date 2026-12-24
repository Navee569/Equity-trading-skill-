"""Official-source-only RBI/Budget calendar refresh for paper ORB entries.

Network I/O happens ONLY in this isolated updater, NEVER in the trade/exit
decision loop. RBI schedule discovery uses the RBI monetary-policy index and
verifies a matching annual RBI press release. Budget discovery requires a
specific official PIB or India Budget announcement URL supplied by operator;
unknown dates block the conservative budget-season entry window.

Neither HTML nor a cached unsigned document proves publication authenticity
without TLS and independent operator checks. Source bytes and publisher URL
are recorded for QA; unavailable sources FAIL CLOSED on new BUYs, not SELLs.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
import argparse
import json
import os
import re
import time

from .core import IST

SOURCE_FILE = Path("trader/state/intraday-official-macro-calendar.json")
RBI_INDEX = "https://www.rbi.org.in/Scripts/AnnualPolicy.aspx"
RBI_HOSTS = frozenset(("www.rbi.org.in","rbi.org.in"))
BUDGET_HOSTS = frozenset((
    "www.pib.gov.in","pib.gov.in","www.indiabudget.gov.in","indiabudget.gov.in"))
ALL_HOSTS = RBI_HOSTS | BUDGET_HOSTS
MAX_HTML_BYTES = 2_000_000
MONTHS = {name:i for i,name in enumerate((
    "january","february","march","april","may","june","july","august",
    "september","october","november","december"),1)}
DATE_LINE = re.compile(
    r"(?i)\b("+ "|".join(MONTHS) + r")\s+"
    r"(\d{1,2})(?:\s*(?:,|and|&|through|to|-)\s*"
    r"(\d{1,2}))?(?:\s*(?:,|and|&|through|to|-)\s*"
    r"(\d{1,2}))?\s*,?\s*(20\d{2})\b")
TITLE = re.compile(
    r"(?i)Meeting Schedule of the Monetary Policy Committee for (20\d{2})[-–](?:20)?(\d{2})")
BUDGET_ANNOUNCEMENT = re.compile(
    r"(?i)(?:union\s+budget|budget\s+presentation|budget\s+speech)"
    r"[\s\S]{0,220}?(?:"+ "|".join(MONTHS) + r")"
    r"\s+\d{1,2},?\s*20\d{2}")
BUDGET_DATE = re.compile(
    r"(?i)\b("+ "|".join(MONTHS) + r")\s+(\d{1,2}),?\s*(20\d{2})")
HASH = re.compile(r"^[0-9a-f]{64}$")


class OfficialMacroError(ValueError):
    pass


def refuse(reason):
    raise OfficialMacroError(reason)


def _url(url,allowed):
    parsed=urlsplit(url)
    if (parsed.scheme!="https" or parsed.hostname not in allowed or
            parsed.username or parsed.password or parsed.port not in (None,443) or
            parsed.fragment or not parsed.path):
        refuse("OFFICIAL_MACRO_SOURCE_HOST_NOT_TRUSTED")
    return url


class _NoUnsafeRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        _url(newurl,ALL_HOSTS)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def fetch(url,*,allowed):
    _url(url,allowed)
    opener=build_opener(_NoUnsafeRedirect())
    try:
        with opener.open(Request(url,headers={
                "User-Agent":"Nifty500-Paper-MacroCalendar/1.0",
                "Accept":"text/html"}),timeout=15) as response:
            actual=response.geturl()
            _url(actual,allowed)
            typ=response.headers.get_content_type()
            if typ not in ("text/html","text/plain"):
                refuse("OFFICIAL_MACRO_SOURCE_NOT_HTML")
            raw=response.read(MAX_HTML_BYTES+1)
    except (OSError,TimeoutError,ValueError) as exc:
        raise OfficialMacroError("OFFICIAL_MACRO_PUBLICATION_FETCH_UNAVAILABLE") from exc
    if not 500<len(raw)<=MAX_HTML_BYTES:
        refuse("OFFICIAL_MACRO_PUBLICATION_EMPTY_OR_OVERSIZED")
    return raw,actual


class Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
        self.anchors=[]
        self.href=None
        self.link=[]
        self.ignored=0
    def handle_starttag(self,tag,attrs):
        if tag in ("script","style","noscript"):
            self.ignored+=1
            return
        if self.ignored:
            return
        if tag=="a":
            self.href=dict(attrs).get("href")
            self.link=[]
        if tag in ("p","div","tr","li","br","h1","h2","h3"):
            self.parts.append("\n")
    def handle_data(self,text):
        if self.ignored:
            return
        self.parts.append(text)
        if self.href is not None:
            self.link.append(text)
    def handle_endtag(self,tag):
        if tag in ("script","style","noscript"):
            self.ignored=max(0,self.ignored-1)
            return
        if self.ignored:
            return
        if tag=="a" and self.href is not None:
            self.anchors.append((self.href," ".join(self.link)))
            self.href=None
            self.link=[]
    @property
    def text(self):
        return re.sub(r"\s+"," "," ".join(self.parts))


def extract_rbi_schedule(raw,source_url,*,now):
    _url(source_url,RBI_HOSTS)
    page=Plain()
    page.feed(raw.decode("utf8",errors="replace"))
    years=TITLE.search(page.text)
    if years is None or int(years[2])!=(int(years[1])+1)%100:
        refuse("RBI_ANNUAL_POLICY_RELEASE_TITLE_NOT_VERIFIED")
    fiscal=int(years[1])
    # RBI's annual bulletin can include older/current resolutions. Match
    # only month-day dates in the year range of the specific release; require
    # exactly six distinct bi-monthly meeting groups.
    results=[]
    text=page.text
    for hit in DATE_LINE.finditer(text):
        month=MONTHS[hit[1].lower()]
        end=int(hit[3] or hit[2])
        beginning=int(hit[2])
        middle=int(hit[4]) if hit[4] else None
        yr=int(hit[5])
        if yr not in (fiscal,fiscal+1) or not (
                1<=beginning<=end<=31):
            continue
        nums=list(range(beginning,end+1)) if middle is None else [
            beginning,end,middle]
        if len(nums)<3 or len(nums)>5:
            continue
        try:
            meetings=[date(yr,month,number) for number in nums]
        except ValueError:
            continue
        if min(meetings)<date(fiscal,4,1) or max(meetings)>date(
                fiscal+1,3,31):
            continue
        if not results or meetings!=results[-1]:
            results.append(meetings)
    if (len(results)!=6 or
            [x[0].month for x in results]!=[4,6,8,10,12,2] or
            any(not all((x[i+1]-x[i]).days==1
                        for i in range(len(x)-1)) for x in results) or
            any(results[i][-1]>=results[i+1][0]
                for i in range(len(results)-1))):
        refuse("RBI_OFFICIAL_SIX_MPC_MEETINGS_NOT_DERIVED")
    dates=sorted({d.isoformat() for group in results for d in group})
    return {
        "fiscal_year":fiscal, "source_url":source_url,
        "source_sha256":sha256(raw).hexdigest(),
        "observed_at":now.isoformat(),
        "published_through":dates[-1], "meeting_dates":dates,
    }


def discover_rbi(*,now,archive_root=None):
    raw,actual=fetch(RBI_INDEX,allowed=RBI_HOSTS)
    index=Plain();index.feed(raw.decode("utf8",errors="replace"))
    options=[]
    for href,title in index.anchors:
        match=TITLE.search(title)
        if match and int(match[2])==(int(match[1])+1)%100:
            url=urljoin(actual,href)
            if urlsplit(url).hostname in RBI_HOSTS:
                options.append((int(match[1]),url))
    # The official AnnualPolicy page can publish the complete schedule inline
    # under a title row, without an anchor to an annual release. Parse only
    # the immediately following table; unrelated resolutions elsewhere on
    # this index must never contribute dates to the six-meeting proof.
    text=raw.decode("utf8",errors="replace")
    inline=[]
    for title in TITLE.finditer(text):
        following=re.match(
            r"\s*</b>\s*</td>\s*</tr>\s*<tr>\s*<td[^>]*>\s*(<table\b[\s\S]*?</table>)",
            text[title.end():],re.I)
        if following is None:
            continue
        scoped=(title.group(0)+following[1]).encode("utf8")
        candidate=extract_rbi_schedule(scoped,actual,now=now)
        candidate["source_sha256"]=sha256(raw).hexdigest()
        inline.append(candidate)
    if inline:
        newest=max(inline,key=lambda row:row["fiscal_year"])
        if not options or newest["fiscal_year"]>=max(options)[0]:
            if archive_root is not None:
                from .macro_schedule_review import archive_original
                archive_original(archive_root,raw)
                newest['original_source_archived']=True
            return newest
    if not options:
        refuse("RBI_OFFICIAL_NEW_ANNUAL_SCHEDULE_NOT_PUBLISHED")
    _,url=max(options)
    raw,actual=fetch(url,allowed=RBI_HOSTS)
    result=extract_rbi_schedule(raw,actual,now=now)
    if archive_root is not None:
        from .macro_schedule_review import archive_original
        archive_original(archive_root,raw)
        result['original_source_archived']=True
    return result


def extract_budget(raw,url,*,now):
    _url(url,BUDGET_HOSTS)
    page=Plain();page.feed(raw.decode("utf8",errors="replace"))
    matches=BUDGET_ANNOUNCEMENT.findall(page.text)
    if not matches:
        refuse("BUDGET_OFFICIAL_PRESENTATION_ANNOUNCEMENT_NOT_FOUND")
    dates=[]
    for fragment in BUDGET_ANNOUNCEMENT.finditer(page.text):
        date_match=BUDGET_DATE.search(fragment.group(0))
        if date_match:
            candidate=date(int(date_match[3]),
                           MONTHS[date_match[1].lower()],int(date_match[2]))
            if date(candidate.year,1,15)<=candidate<=date(
                    candidate.year,2,15):
                dates.append(candidate)
    if len(set(dates))!=1:
        refuse("BUDGET_OFFICIAL_DATE_AMBIGUOUS")
    budget_date=dates[0]
    return {
        "budget_year":budget_date.year,
        "published_budget_date":budget_date.isoformat(),
        "official_source_url":url,
        "official_sha256":sha256(raw).hexdigest(),
        "reviewed_at":now.isoformat(),
        "source_type":"PUBLISHED_GOVERNMENT_PRESENTATION_ANNOUNCEMENT",
        "reviewed_by_operator":False,
    }


def _read_existing(path):
    if not path.is_file():
        return {}
    if path.is_symlink() or path.stat().st_size>65000:
        refuse("OLD_MACRO_CACHE_SYMLINKED_OR_OVERSIZED")
    try:
        old=json.loads(path.read_text(encoding="utf8"))
    except (ValueError,OSError) as exc:
        raise OfficialMacroError("OLD_MACRO_CACHE_UNREADABLE") from exc
    if not isinstance(old,dict) or old.get("schema")!=1:
        refuse("OLD_MACRO_CACHE_SCHEMA_INVALID")
    return old


def refresh(root,*,now=None,budget_url=None,fetcher=None,review_rbi_change=None):
    """Atomic refresh; source failure does not erase a previously valid cache."""
    from .macro_schedule_review import (schedule_fingerprint,pending_review,review_path,
        atomic_bytes,json_bytes,archive_revision)
    clock=now or datetime.now(IST)
    if clock.tzinfo is None or clock.utcoffset() is None:
        refuse("OFFICIAL_MACRO_REFRESH_CLOCK_REQUIRED")
    clock=clock.astimezone(IST)
    candidate=discover_rbi(now=clock,archive_root=root) if fetcher is None else fetcher(clock)
    if not isinstance(candidate,dict) or not candidate.get("meeting_dates"):
        refuse("OFFICIAL_RBI_SCHEDULE_MISSING")
    path=Path(root)/SOURCE_FILE
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.is_symlink() or any(x.is_symlink() for x in path.parents):
        refuse("OFFICIAL_MACRO_CACHE_SYMLINK_TARGET")
    prior=_read_existing(path)
    schedules=dict(prior.get("rbi_schedules",{}))
    key=str(candidate["fiscal_year"])
    candidate_fingerprint=schedule_fingerprint(candidate,clock)
    previous_fingerprint=(schedule_fingerprint(schedules[key],clock) if key in schedules else None)
    changed=previous_fingerprint is not None and previous_fingerprint!=candidate_fingerprint
    marker=pending_review(root,candidate['fiscal_year'],clock)
    if changed:
        marker={'schema':1,'mode':'PAPER_ONLY','kind':'RBI_MEETING_DATE_CHANGE_REVIEW',
                'fiscal_year':candidate['fiscal_year'],'detected_at':clock.isoformat(),
                'previous_fingerprint':previous_fingerprint,
                'candidate_fingerprint':candidate_fingerprint,'candidate':candidate}
        atomic_bytes(review_path(root,candidate['fiscal_year']),json_bytes(marker))
    if review_rbi_change is not None and review_rbi_change!=candidate_fingerprint:
        refuse('RBI_REVIEW_FINGERPRINT_DOES_NOT_MATCH_FRESH_PUBLICATION')
    if (changed or marker is not None) and review_rbi_change!=candidate_fingerprint:
        archive_revision(root,prior,candidate,clock)
        refuse('RBI_PUBLISHED_MEETING_SCHEDULE_CHANGED_REQUIRES_REVIEW')
    archive_revision(root,prior,candidate,clock,reviewed=review_rbi_change==candidate_fingerprint)
    schedules[key]=candidate
    budgets=dict(prior.get("budget_dates",{}))
    if budget_url:
        raw,url=fetch(budget_url,allowed=BUDGET_HOSTS)
        budget=extract_budget(raw,url,now=clock)
        bkey=str(budget["budget_year"])
        if bkey in budgets and budgets[bkey].get(
                "official_sha256")!=budget["official_sha256"]:
            refuse("BUDGET_PUBLISHED_DATE_CHANGED_REQUIRES_REVIEW")
        budgets[bkey]=budget
    output={
        "schema":1,"mode":"PAPER_ONLY",
        "rbi_schedules":schedules,"budget_dates":budgets,
        "refreshed_at":clock.isoformat(),
    }
    payload=json_bytes(output)
    atomic_bytes(path,payload)
    if marker is not None and review_rbi_change==candidate_fingerprint:
        try:
            review_path(root,candidate['fiscal_year']).unlink(missing_ok=True)
        except OSError as exc:
            raise OfficialMacroError('RBI_REVIEW_MARKER_CLEAR_UNAVAILABLE') from exc
    return {"status":"OFFICIAL_PAPER_MACRO_CACHE_UPDATED",
            "rbi_years":sorted(schedules),
            "budget_years":sorted(budgets),
            "source_sha256":sha256(payload).hexdigest(),
            "rbi_schedule_fingerprint":candidate_fingerprint}


def main(argv=None):
    parser=argparse.ArgumentParser(
        description="Paper-only bounded official RBI/Budget source updater")
    parser.add_argument("command",choices=("once","run"))
    parser.add_argument("--root",default=".")
    parser.add_argument("--budget-url",default=os.getenv(
        "DAY_TRADER_OFFICIAL_BUDGET_ANNOUNCEMENT_URL"))
    parser.add_argument("--review-rbi-change",help="Exact meeting-date fingerprint reviewed against a fresh official publication")
    parser.add_argument("--interval-hours",type=int,default=24)
    args=parser.parse_args(argv)
    if not 6<=args.interval_hours<=168:
        refuse("INVALID_MACRO_SOURCE_REFRESH_CADENCE")
    if args.review_rbi_change and args.command!="once":
        refuse("RBI_CHANGE_REVIEW_MUST_BE_ONE_SHOT")
    while True:
        try:
            result=refresh(args.root,budget_url=args.budget_url,review_rbi_change=args.review_rbi_change)
        except OfficialMacroError as exc:
            result={"status":"MACRO_SOURCE_REFRESH_BLOCKED",
                    "reason":str(exc),"no_entry_authorization":True}
        print(json.dumps(result,sort_keys=True),flush=True)
        if args.command=="once":
            return 0 if result["status"]=="OFFICIAL_PAPER_MACRO_CACHE_UPDATED" else 2
        time.sleep(args.interval_hours*3600)


if __name__=="__main__":
    raise SystemExit(main())
