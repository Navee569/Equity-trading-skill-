# F-08 — Active protective-risk paper notifications

Scope: existing opt-in Web Push worker. **PAPER ONLY; no broker order API.**

## Evidence and delivery

The every-30-second notifications worker now reads each isolated, reconciled
Swing and Positional paper ledger. Pending STOP_OR_TRAIL, TARGET and TARGET_T1
SELL instructions generate **unfilled risk**, never a fabricated execution.
The watcher also reports unresolved per-ticker EOD protective guards and
recent independent protective-monitor data errors without awaiting the dashboard.

Only validated ledgers generate fill-resolution notifications. Account
mismatch, missing/corrupt ledgers, cancelled SELLs and missing orders do not
justify a "filled" notification. A complete, reconciled SIMULATED_FILL of
the specific protective order is required for "paper SELL filled" text.
Recovery from other warnings is labeled "warning cleared", **not a sale**.

Events are immutable identifiers derived from strategy/order/risk identity
and the escalation phase. The operations database tracks risk episodes and
the existing Web Push delivery and retry tables record service acceptance.
No strategy settings, fills, orders, risk checks or stop logic are modified.

## Operator notification policy

- Initial unfilled-risk alert on the next notifications cycle (normally
  at most 30 seconds after the durable protective intent is observed).
- Escalation after two minutes continuously unresolved.
- Critical reminder after ten minutes; then hourly reminders until verified
  recovery. Status loss, cancellation or unreadable account evidence raises a
  distinct critical attention alert.
- Successful push-service *acceptance* is deduplicated per subscribed device
  across restarts; failed pushes retry using the existing capped backoff.
  At most ten send attempts are made per cycle, with protective risk prioritized
  before informational AI/scanner messages.
- For a reconciled fully FILLED paper SELL, a separate recovery message is
  available for 24 hours, subject to subscription creation and retries.
  A partial fill remains an unresolved risk until fully filled.

## Setup and operational caveats

A user must **enable browser push and subscribe a device in Settings**,
grant notification permission, and keep the existing notifications worker
running in Docker. The app must have its VAPID key and Web Push dependencies.
Without an opted-in push device, there is no external delivery: the dashboard
remains the fallback, and no claim of operator notification should be made.

The worker records acceptance by a push service, **not** delivery to or
acknowledgment by a human. Browser/OS network and permission behavior are
outside application control. Test physical phone notifications before relying
on unattended risk warnings. Do not put broker credentials or tokens in
notification bodies, logs, or payloads.

F-08 acceptance tests replay a real isolated paper ledger, missing top-of-book
quantity, persistent pending risk, retry/backoff, deduplication, escalation,
partial/cancelled/unverifiable orders, full reconciled simulated SELL fill,
resolution, account isolation, and EOD/data warnings using synthetic inputs.

Operational acceptance remains pending until push subscription, Google Cloud
VM notifications-worker health, actual browser delivery, and integration timing
are validated by the user/Codex. This is not a guarantee of a modeled or real
protective fill.
