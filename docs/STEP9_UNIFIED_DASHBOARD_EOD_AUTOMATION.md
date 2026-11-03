# Step 9 — Unified overnight dashboard and EOD paper automation

## Scope and source reuse

Step 9 extends the **existing React and FastAPI intraday paper dashboard**, existing authenticated settings/market-data/AI provider machinery, existing orchestration queue/leases/retry, and existing Step 8 isolated paper ledgers. There is no replacement dashboard, secondary execution ledger, independent orchestrator, automatic live broker order path or newly invented strategy formula.

Implementation map: `india_trader/overnight_settings.py` (strict persisted opt-in configuration), `overnight_automation.py` (one bounded EOD pass), `overnight_ai.py` (veto-only wrapper around `AICommittee._ask` and its existing AI1–AI4 budgets), existing `overnight_paper.py:monitor_eod`, `orchestrator.py`, `deployment.py`, `web_settings.py`, `web_dashboard.py`, `web_api.py`, `frontend/src/OvernightDesk.tsx`, `frontend/src/OvernightSettings.tsx`, and original `frontend/src/App.tsx` tabs.

## Accounts, permissions and state

- Existing intraday `paper-lifecycle.json` remains untouched and always owns the original intraday dashboard summary. Swing and positional accounts stay at `trader/state/overnight/{strategy}/ledger.json` and reuse Step 8's original `LocalPaperBroker`, `paper_accounting.reconcile`, risk limits, cost schedule, file locks and `_save`.
- UI routes require the exact existing bearer token: `GET /api/overnight/{swing|positional}`, `POST /api/overnight/{strategy}/init`, `POST /api/overnight/{strategy}/cancel`. Creating a paper account requires the explicit phrase `CREATE OVERNIGHT PAPER ACCOUNT` and one-time capital; restarting cannot reset an established account. Cancellation is limited to staged, not settled, paper batches.
- Settings are stored as `trader/settings/overnight_automation.json` with strict validated schema and no permitted credential fields. Default **automation_enabled=false**, `ai_veto_enabled=false`, `monitor_stops=true`. Swing and positional screening each have an explicit enable switch and a canonical NSE equity symbol list (at most 50). Positional has a weekday review setting (Monday–Friday, Friday default).
- UI reuses the existing SSE/overview refresh and mobile navigation. Swing and Positional tabs each show scanner ideas, momentum ranking, regime, pending/reconciled simulated orders, held positions, stops, modeled delivery fees, realized P&L, last EOD equity and portfolio events. Historical backtest stays visibly **NOT_VERIFIED**; no fabricated win rate, backtest profit or drawdown.

## Safe automatic EOD cadence

- The already-existing `orchestrator.step` creates bounded `overnight` worker jobs at most every 900 seconds **only when** overnight entry automation is enabled or a separate overnight account exists with EOD stop monitoring enabled. Existing durable queue, leases, retries and worker health are reused; `deploy worker overnight --event-driven` is now a Compose service.
- On NSE holidays, weekends or before the conservative 18:00 IST completed-session boundary, the overnight worker does not run strategy scans or call AI. It records a WAIT state only.
- With an account initialized, settlement of a previously STAGED batch happens first, never on the originating signal date. Broker/FYERS/NSE completed daily candles are required. Missing/stale/provider-disabled data blocks and leaves the paper batch unchanged. Same-date and intervening-session protections from Step 8 remain intact.
- With open overnight positions and monitoring enabled, `overnight_paper.monitor_eod` validates all EOD broker/NSE closes without calling AI, advances documented high-water/trailing-stop marks, and if an EOD close breached stop stages a **future-session SELL**. It does not simulate an intraday stop at the breached historical price. A staged protective batch takes priority over new entries. Monitoring is possible even when entry automation is disabled, provided the orchestrator is running.
- Then, if screening is enabled and the matching strategy account exists and there are no pending protective orders, swing can screen each completed NSE EOD and positional can screen on the configured weekday. Real validated source logic (`swing_scan.screen_swing`, `positional_scan.screen_positional`) loads that account's existing holdings/capital and uses previous steps' daily market data selection and source quality gates. Result session date must match current EOD. No separate market provider or source strategy recreation is introduced.
- A global entry halt from the original `entry_control` removes all new swing BUYs and positional BUY/increase proposals, preserving independent exits, with no AI calls. No live broker order API is invoked. Persisted session marker plus Step 8 batch fingerprints prevent duplicate staging after restarts.
- AI EOD review is **optional**. If enabled, its new `veto_buys` wrapper uses the original `AICommittee._ask`, analyst/judge schema validators, `RoutedAdapter`, model config, per-agent/per-provider quotas, persisted daily call/token usage and the existing AI4 final judge. AI cannot create a signal, increase quantity, change risk limits or make a trade executable. Every final AI4 decision must reference supplied evidence. A missing/failed/rate-limited AI removes NEW BUYS; exits and monitoring never wait for AI. When no new buys, disabled EOD AI, or market closed, no EOD model calls are made.

## Start and inspect

Use the existing local authenticated dashboard and React UI, do not start a second web server. From its Settings tab, initialize each desired overnight paper account, choose NSE symbols, enable desired EOD screening and optional AI veto, and save. The existing Compose stack includes `overnight` service automatically; `compose.postgres.yaml` overrides its DB connection, and `compose.upstox.yaml` or `compose.fyers.yaml` grants the same read-only analytics secrets as the existing scanner.

For one manual, bounded orchestration pass (paper only):

    python -m india_trader overnight-automation once --root .

For the existing deployment worker's durable queue and restart recovery:

    python -m india_trader deploy worker overnight --event-driven

Read each account using `python -m india_trader overnight-paper overview --strategy swing` or `--strategy positional`. UI shows the same sanitized data through the existing authenticated `/api/overview` and SSE events.

## Explicit non-goals and verification limitations

- This **is** unattended paper-only EOD/weekly screening, staging, and subsequent completed-EOD retrospective settlement; it **is not** real trading, next-open executable fill, real-time broker stop placement or guaranteed risk protection in overnight gaps.
- The illustrative India delivery fees and source price provenance are still not broker contract-note, regulatory-rate, split/dividend or point-in-time verified. Performance is shown only from reconciled paper ledger events. A future Step 10 must evaluate unbiased historical return simulations; backtest charts are not invented here.
- Only Step 8's original fee, holdings and order reconciliation are authoritative. The worker's simple coordination state file (`trader/state/overnight-automation.json`) is a **receipt**, not an accounting ledger.
- Windows local file/permission/provider acceptance remains delegated to Codex under Rule 3. Never mark that passed on the basis of Linux CI alone.
- Do not progress to Step 10 unless all final-HEAD GitHub Python tests, React TypeScript/Vite, Compose checks, API security tests, simulated EOD/monitor/AI failure tests, and frozen repo isolation checks pass.
