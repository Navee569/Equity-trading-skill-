# NSE next-session crosscheck: annual, date-specific, NSE circulars

Scope: authenticated dashboard **display only**. F-07 audit remediation adds
an explicit, strongly visible `execution_authorization` status: 
`NOT_AUTHORIZED_BY_CALENDAR` for both regular and special sessions.
A verified timing is **never** an order authorization. No changes to Intraday
ORB, Swing, Positional, paper broker, risk, market-hours eligibility or order
APIs.

## Reliable sources and limitations

1. **NSE Circulars RSS**, via
   https://archives.nseindia.com/content/RSS/Circulars.xml
   A frequently updated official exchange headline feed, not a
   machine-readable signed trading calendar. Poll hourly, inspect recent
   official schedule-relevant headlines, link to source documents, and
   show a review warning. It cannot safely infer amended session hours
   from a headline alone. Stale/unreachable means provisional.
2. **Upstox date-specific NSE market timings**, via
   https://api.upstox.com/v2/market/timings/{YYYY-MM-DD}
   Validate exchange identity, millisecond timestamps and IST dates,
   detect later session changes, weekend special openings and closures.
3. **Annual Upstox holiday calendar**, existing two-hour cache.
   NSE-specific open/close exceptions and annual holiday entries remain.
4. **Pinned official Muhurat 2026 circular**, NSE/CMTR/76941:
   https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf
   Cash continuous hours 14:20-15:30 IST for non-CAS securities.
   A conflicting date-specific Upstox time is flagged, not silently
   substituted over the circular.
5. **Fallback**: never invent later-year holidays or assume weekends
   cannot hold a special cash session. Fetch the currently applicable
   year's official/provider calendars dynamically.

## Status meaning

- **VERIFIED**: recent annual/date-specific provider evidence is
  consistent, with recent NSE headline feed checked and no *new relevant*
  headline requiring manual review. This is **not** proof that all past
  circular amendments have been reviewed or that any individual stock
  is currently tradeable.
- **PROVISIONAL**: stale or unavailable exchange-source check, conflicting
  dates/hours, or recent relevant NSE circular titles requiring review.
- **UNAVAILABLE**: no reliable upcoming cash session identified.

The official RSS feed may cover only recent posts; the application does
not download or interpret circular PDFs. Review linked new circulars
before relying on special-session hours. NSE announcements may change
after the last poll, and source/API downtime can delay detection.
No guarantee of instant or exhaustive official circular coverage.

## Operation

- Authenticated GET /api/market/next-session with optional refresh=true.
- Annual calendar refreshed every ~2 hours; per-date timings and official
  RSS cached for ~1 hour, failures throttled for ~15 minutes.
- Date checks cover the upcoming candidate and nearby weekends, with a
  bounded 7-day lookahead. HTTP requests capped at 4 seconds and 320 KiB.
- 15-minute UI refresh; 30-second countdown update; source links, status,
  timestamps and circular review list in the mobile-friendly banner.
- Feature only displays expected sessions. Even if a special day is
  shown, execution eligibility is unchanged. Enabling paper trading for
  that special day is a separate development and validation change.
- `execution_authorization` explicitly marks schedule evidence as
  `NOT_AUTHORIZED_BY_CALENDAR` and gives a reason for a special session,
  regular session, or unavailable schedule. Both `paper_execution_granted_by_calendar`
  and `live_execution_granted_by_calendar` are always false.
- The session identifies its reference timing basis: 2026 Muhurat is
  `NON_CAS_REFERENCE` (15:30 IST non-CAS continuous close; 15:15 CAS).
  Other sessions use `GENERIC_NSE_CASH_REFERENCE`. No instrument-specific
  eligibility is verified by the calendar API, including future-year sessions.
- The banner renders the execution warning next to the date/time; the
  crosscheck pill now says `Schedule cross-checked (display only)`, not
  an implied trading approval.
- Cache writes contain public schedule data, never credentials.

## Regression and acceptance

Full Python unittest suite, Python syntax, frontend build, SQLite and
PostgreSQL Docker Compose config, and auth/read-only regression.

Includes 2028, official Muhurat, unexpected closures, weekend sessions,
provider timing disagreements, malformed/corrupt responses, RSS alerts,
feed outage, no duplicate polling and no trading permissions.

**Deferred**: live provider and NSE RSS connectivity from the user's
Google Cloud VM and consolidated runtime acceptance of all strategies.
