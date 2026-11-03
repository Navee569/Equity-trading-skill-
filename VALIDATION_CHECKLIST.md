# Paper trading acceptance checklist

Use this checklist to validate the complete autonomous **paper-only** path. It
does not authorize live broker orders or establish that a strategy will earn
money. The records below must all belong to the **same run, NSE trading date,
symbol, and signal ID**. Keep source and event timestamps with their timezone;
use Asia/Kolkata (IST) when comparing the market session.

## Before the run

1. Run the offline suite: `python -m unittest discover -s tests -v`,
   `python -m compileall -q india_trader`, and `npm run build` in `frontend`.
   The saved three-session replay is `python -m unittest
   tests.test_a6_autonomous_replay -v`. It uses synthetic bars and a mocked AI
   adapter; it is a regression check, not a live-market result.
2. For a server run, use the private Compose deployment in
   [STAGE7_SERVER_DEPLOYMENT.md](STAGE7_SERVER_DEPLOYMENT.md). If the optional
   PostgreSQL setup is selected, use the same `-f compose.yaml -f
   compose.postgres.yaml` flags for every Compose command. Do not expose the
   dashboard beyond loopback except through the documented private route.
3. For a live **paper** session, configure a read-only Upstox or FYERS market
   data account and a Codex CLI ChatGPT login. Record the provider name and
   expiry status, never the token. The provider must supply current, completed
   one- and five-minute NSE bars, volume, quote depth, and market status.
   Yahoo research bars, daily Bhavcopy, and delayed CM Market Live do not pass
   the entry gate. Do not start such a session until the user is ready to run
   it; this document itself does not start one. A full continuation check needs
   a simulated exit before the 15:10 IST new-signal cutoff, followed by another
   completed broad-scan slot; otherwise step 15 remains `NOT OBSERVED`.
4. To test **debate**, enable at least two analysts and set
   `max_debate_rounds >= 1` in the paper committee configuration. The example
   configuration enables only AI1; with that default, debate is intentionally
   skipped. AI4 must remain the independent Codex final judge.
5. Save a baseline of the three state files below and the dashboard before the
   run. Record the branch/commit, Compose files, paper capital and cost
   assumptions, configured analyst IDs, symbol universe, date, and clock.
   Do not put credentials, access keys, full prompts, or raw model output in
   the results log.

### Read-only evidence commands

From the repository on the server, use `docker compose` with the same Compose
files used to start the stack:

```text
docker compose ps
docker compose exec backend python -m india_trader deploy status
docker compose exec backend python -m india_trader market-engine status
docker compose exec backend python -m india_trader ai-committee status
docker compose exec backend python -m india_trader paper-lifecycle status
docker compose exec backend python -m india_trader paper-lifecycle report
```

The source records are `trader/state/market-engine.json`,
`trader/state/ai-committee.json`, and `trader/state/paper-lifecycle.json` on the
shared paper volume. The authenticated dashboard reads their projection through
`/api/overview`; `/healthz` checks only that the backend responds. A healthy
process alone does **not** prove the full chain.

## Acceptance chain

For each row, record `PASS`, `FAIL`, `NOT OBSERVED`, or `BLOCKED` in the log
below. `PASS` requires the stated evidence. A safe `NO_TRADE`, a quiet market,
or no natural exit is `NOT OBSERVED` for the positive path, not a reason to
invent a trade. Mark `FAIL` when the stated condition is contradicted or a
required record is missing after the step actually occurred. Overall
end-to-end acceptance requires all 15 rows to pass in a linked paper scenario;
an offline replay and a later live paper session must be reported separately.

| # | Step | PASS criterion and evidence | FAIL criterion |
| ---: | --- | --- | --- |
| 1 | Server starts | `docker compose ps` shows the database, orchestrator, scanner, committee, paper, backend, and frontend running and healthy after startup; `deploy status` and the authenticated dashboard respond. Frontend is bound to host loopback. | Required service fails, repeatedly restarts, exposes the frontend publicly, or the dashboard cannot read the paper state. |
| 2 | Detects session | On an eligible NSE day between 09:15 and 15:15 IST, orchestrator reports `session: OPEN`; market engine `last_cycle.status` is `MONITORING` before the new-signal cutoff. The reported date and clock agree with the published session/calendar. | The app labels a closed/holiday session OPEN, or an eligible open session CLOSED/WAIT after its clock has updated. |
| 3 | Scans | After 09:35 IST, `market-engine.json` has a current `last_broad.at`, `last_broad.counts.attempted > 0`, and `last_cycle.coverage.securities_scanned` advances. Capture attempted, usable, unattempted, source and data-failure counts separately. | The scanner stalls, reports attempted symbols as verified live, or claims full-universe coverage without doing it. |
| 4 | Candidates | A current `candidates` record has the symbol, research source and timestamp; a detailed `signals[]` handoff for that symbol has `status: AWAITING_AI_REVIEW`, `exchange: NSE`, positive volume, `five_minute_bar_complete: true`, `market_status_verified: true`, no gaps, and Upstox/FYERS one-minute, five-minute and quote provenance. Record its `id` as the run's signal ID. | A stale, forming, missing-volume, unofficial-only, or wrong-exchange observation is promoted to an AI-ready signal, or the candidate has no source/time. |
| 5 | AI analysts | The linked committee decision contains one independent `analyses` assessment from every enabled analyst for the same signal/evidence IDs. Each answer has a stance, reasoning and risk concerns; usage is within configured limits. | An enabled analyst is omitted, evidence IDs do not match the signal, or an invalid/failed model answer is treated as analysis. |
| 6 | Debate | With at least two analysts and a configured round, the linked decision has `debate[]` entries for each enabled analyst with `phase: debate_1` (and any configured second round), challenging the same evidence. | Debate is configured but missing, an analyst is skipped, or debate introduces an unsupported market fact. One enabled analyst means `NOT OBSERVED`, not PASS. |
| 7 | AI4 decision | The linked record has `final_judge: AI4`, a current `decided_at < valid_until`, evidence IDs, reasoning, and an explicit outcome. To continue this positive-path run it must be `SELECT` with `time_machine.status: PASS` and a matching `exit_plan`; `SELECT` only permits paper entry monitoring. | A decision is stale, lacks the independent AI4 record, bypasses a failed Time Machine gate, or is treated as a fill/order. A valid `REJECT`, `MONITOR`, or `NO_TRADE` is a safe outcome but leaves later positive-path rows unobserved. |
| 8 | Entry signal | After AI4's decision, a **newly completed** one-minute bar reconfirms the breakout; the current completed five-minute bar, broker quote, volume, depth and normal session also pass. `paper-lifecycle.json` shows this signal selected and a linked `BUY` paper order submitted after the decision, with no `entry_wait` for that attempt. Record bar end and quote times. | A BUY appears before AI4, on the same/older confirmation bar, after decision expiry, or from stale/Yahoo/Bhavcopy-only data. If the bar/quote evidence cannot be recovered, leave this row unverified. |
| 9 | Risk checks | The linked BUY order has a `risk_fingerprint`, positive quantity, valid stop/entry/target bracket, reserved cash, and a matching Time Machine plan. Its sizing and exposure fit the saved paper settings; no linked `entry_blocked` or `REJECTED` event occurred. The code path calls `risk_manager.review` before `LocalPaperBroker.submit`; verify the exact proposal/settings when reviewing this row. | A rejected or over-limit proposal is submitted, sector/cash/daily limits are bypassed, or no risk fingerprint/plan can be linked. The ledger does not store a separate PASS verdict, so an order alone is insufficient without the plan/limit check. |
| 10 | Simulated buy | `orders[]` has the linked BUY order and `events[]` has a `SIMULATED_FILL` for it with `paper_only: true`, positive quantity, broker quote provenance/time, modeled fee/slippage and matching cash decrease and position increase. Partial fills may need later bars. | The state claims a fill without a fill event, exceeds bar participation or cash, creates a duplicate position, or implies a real broker order. |
| 11 | Exit | While the position is open, the paper worker runs independently of AI. A fresh broker bar/quote triggers a linked SELL order with reason `STOP_OR_TRAIL`, `TARGET`, or `TIME_FLAT`; the exit risk gate passes. Record the quote and bar times. | The exit is missed despite available valid data, depends on a new AI answer, or is fabricated during `exit_data_unavailable`. An outage with an open position is a visible `BLOCKED` risk, not a pass. |
| 12 | Simulated sell | A linked SELL `SIMULATED_FILL` event has `paper_only: true`, positive quantity, modeled charges and a position decrease. For full-cycle acceptance, all remaining shares eventually close; partial exits remain pending until filled. | A sell event lacks a holding, exceeds held quantity, uses a stale/fabricated quote, or the ledger closes a position without corresponding fills. |
| 13 | P&L | `paper-lifecycle report` returns `balance.status: BALANCED`; its `trade_history` links the same signal and shows net P&L equal to gross sale proceeds less entry cost basis, entry fees and exit fees, rounded to paise. Daily realized P&L and cash reconcile with the fills. Unknown open-position marks stay unknown. | Cash, shares, charges, realized P&L or reservations fail reconciliation, or stale marks are shown as current profit. |
| 14 | Dashboard update | Within two 5-second update intervals after the saved ledger change, authenticated `/api/overview` and the visible Trading/Dashboard screens show the same order, trade, position count, realized P&L and paper-only state as the ledger/report. | The UI is stale beyond that window, disagrees with the authoritative ledger, exposes credentials, or describes a simulated fill as a real trade. |
| 15 | Scanning continues | After the BUY and again after the SELL, a later completed five-minute broad slot advances `last_broad.at`/coverage, the scanner remains healthy, and other symbols can still be examined. The linked signal and fill remain once-only after a worker restart. | Scanning stops because a position exists, a trade/AI failure blocks independent scanner cycles, or a restart duplicates the same signal/fill. |

### Mandatory safety branches

Record these alongside the positive path. A valid AI `NO_TRADE`, an expired
decision, stale/missing broker data, emergency entry halt, or a failed risk
review must create **no new BUY fill**. Existing paper positions must still
receive exit checks when AI is unavailable. During an exit data outage, the
position must remain open with `exit_data_unavailable` rather than a fabricated
SELL. The saved [A5 failure drills](tests/test_a5_failure_drills.py) and
[A6 replay](tests/test_a6_autonomous_replay.py) cover these rules offline;
live behavior remains a separate validation.

## Results log template

Copy this section for each run. Fill it with observations, not expected values.
Use paths, short redacted screenshots, or hashed extracts as evidence. Keep
the original state files private because they contain trading research and
possibly browser subscription records. Never record a provider token, Codex
login file, dashboard access key, or raw prompt.

```text
Run ID:
Mode: OFFLINE_SYNTHETIC / LIVE_PAPER
Date and session (IST):
Branch and commit:
Compose files and host:
Provider(s) and credential status (no token):
Codex login status (mode only):
Enabled analysts and debate rounds:
NSE symbol / instrument ID:
Signal ID:
BUY order ID / SELL order ID:
Paper starting capital, risk limits and cost assumptions:
Evidence folder or ticket (private, redacted):
Reviewer:

Step | Status [PASS/FAIL/NOT OBSERVED/BLOCKED] | Observed IST time | Evidence reference | Finding / reason
1 Server starts | | | |
2 Detects session | | | |
3 Scans | | | |
4 Candidates | | | |
5 AI analysts | | | |
6 Debate | | | |
7 AI4 decision | | | |
8 Entry signal | | | |
9 Risk checks | | | |
10 Simulated buy | | | |
11 Exit | | | |
12 Simulated sell | | | |
13 P&L | | | |
14 Dashboard update | | | |
15 Scanning continues | | | |

Safety branches observed and evidence:
Data source, exchange, completed bar end, quote time/timezone and freshness:
Missing bars/volumes, gaps or unavailable providers:
AI decision expiry and Time Machine gate:
Initial cash / final cash / reservations / open shares:
Gross P&L / entry fees / exit fees / net P&L:
Unresolved failures and next action:
Overall result: PASS only when all 15 linked rows PASS and separately tested safety branches hold; otherwise INCOMPLETE or FAIL.
```

Current status: this file defines the A9 acceptance criteria and blank log.
No live paper session, Docker deployment, real provider feed or full dashboard
chain was started for A9. The prior saved replay validates parts of the path
with synthetic data and mocked AI; it cannot fill in a live results log.
