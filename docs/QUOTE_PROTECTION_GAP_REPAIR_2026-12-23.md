# Quote failures and protective observation — local source repair

Status: source implementation prepared; regression, deployment and operational
validation intentionally deferred by the user. No claim that production is fixed.

## What the original records establish

Read-only inspection of retained 23 December provider events found:

- 510 failed quote validations had last-trade ages above 30 seconds. SHYAMMETL
  reached 198.1 seconds; PRIVISCL reached 114.7 seconds. These establish old LTTs,
  not measured API/network latency or an all-day stream disconnect.
- Four additional quote failures were BROKER_MARKET_STATUS_UNVERIFIED. No matching
  provider market-status failure record retained the response/reason. The separate
  session watcher logged OPEN_VERIFIED near the two affected time windows. The
  exact original cause of those four failures cannot be certified retrospectively.
- The previous adapter discarded the separate V3 response timestamp and returned
  only last_trade_time as time. A genuinely old trade is still ineligible for fills.

The documented Upstox distinction is explicit: the full-response timestamp dates
response generation; last_trade_time dates the most recent trade. A response time
is not a substitute trade time or a guarantee of executable liquidity.

Official reference:
https://upstox.com/developer/api-documentation/get-full-market-quote-v3/

## Source changes

1. Preserve V3 response timestamp separately as book_at; time remains the actual
   last-trade time. Missing/naive/malformed book timestamps never become local-clock
   substitutes. Reject a response timestamp that predates its trade reference.
2. Bound the individual Upstox quote HTTP timeout to five seconds, reducing a slow
   request's ability to occupy the shared protection loop. This is not a promise
   that every provider request or a whole portfolio cycle completes in five seconds.
3. Recompute cached open-status readiness against current independent session
   proof. A recent negative entry must not suppress recovered proof for a further
   15 seconds. Requery the provider when a cached negative result is still unusable.
   Never convert calendar-only, closed or stale proof into execution permission.
4. Validate newly received market status at response time, not cycle-start time.
   Explicitly log market-not-open versus session-proof-unavailable rejection.
5. After failed REST/status validation, perform one bounded re-read of the real
   stream cache. A genuinely new, fresh, validated stream trade can recover the
   request. The rejected quote and its timestamp are never reused or refreshed.
6. Preserve legacy aggregate diagnostic codes for compatibility and add precise
   validation reasons, source/checked times, age and sanitized failure chains.
   Keep credentials, headers and provider exception payloads out of diagnostics.
7. Provide a separate observation-only protective book path. It checks authenticated
   source identity, response time, same-session chronology, positive bid/ask and
   quantities, price consistency and published monitoring hours. Reuse the exact
   cached broker response where valid; enforce age again on every read. Respect
   provider cooldowns rather than repeatedly probing an unavailable endpoint.
8. A genuine current bid through a stored protective stop may latch a pending,
   reconciled paper SELL intent while LTT is stale. Reuse independently validated
   historical trade peaks where applicable; never ratchet from the stale LTP or
   book midpoint. No live-price mark or ledger high is changed by this path.
   Preserve existing Gemini catastrophe-only and positional EOD-only policies;
   do not introduce profit targets, eligibility changes or new risk thresholds.
9. Persist the trigger's book provider, bid, ask, stop, snapshot time and original
   trade time with the pending intent. Repeated cycles reuse the order. Journal
   replay and independent book observation failures remain separate so one need
   not suppress the other. Keep pending exits visible on journal-reuse cycles.
10. Explicitly reject observation-only book objects at the paper broker fill
    boundary, even if another caller changes their time. Every eventual fill must
    independently pass the existing fresh-trade, session, completed-bar, depth,
    volume participation, quantity consumption and duplicate-fill checks.
11. Label telemetry BOOK_OBSERVATION rather than claiming a trade/journal fill.
    Provider audit failure is visible and does not discard an otherwise valid
    observation-only stop intent whose source facts are saved in its order.

## Preservation and remaining limits

No production ledger, staged trade, Docker container, volume or account setting was
modified. No commit, push or deployment was made. Points 1–3's uncommitted changes
remain present. No unit/regression cases were executed for this repair.

New deferred cases cover the timestamp distinction, malformed/expired snapshots,
identity and book guards, independent session-cache recovery, response-time checks,
authenticated stream recovery, pending-stop idempotency, original peak/mark
preservation, journal failure isolation, broker observation-only rejection, safe
error serialization and subsequent execution using fresh independent evidence.

A stale last trade, missing current book or unavailable session proof remains a
real data restriction, not a software condition to waive. Observation-only data
cannot certify a fill, historical execution, profitability or continuous coverage.
The 23 December records are not rewritten; no missing bid history is fabricated.

Later validation must execute the focused cases and affected regression suite,
then verify genuine broker timestamps, stop intents, fresh-data resumption,
partial fills, per-ticker protection coverage and account reconciliation during a
market session. The four original session failures remain unproven in exact cause.

Release validation update (24 December): the user subsequently authorized regression tests, commit and deployment. Focused tests now ran; see POINT6_MACRO_REPAIR_VALIDATION_2026-12-24.md for exact results and the independently reproduced existing full-suite failures. Earlier NOT RUN/deployment-deferred statements above record the earlier state. The four genuine valuation evidence gates remain OPEN.
