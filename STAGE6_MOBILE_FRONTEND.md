# Stage 6 — Mobile dashboard for the local paper desk

This working copy uses the `codex/stage2-provider-integration` branch. The original `Day-Trader-INDIA` checkout is unchanged. Stage 6 was checked before the later Stage 7 branch commit.

The responsive React and TypeScript frontend has five screens: Dashboard, Market Scanner, AI Debate, Trading, and Settings. It reads the scanner, committee, and autonomous paper ledger through a FastAPI service. The service requires a strong local access key for every data and settings request, serves updates every five seconds, and binds to loopback only. Optional Web Push notifications can reach a subscribed browser after its dashboard tab closes while the server and notification worker run. The market, AI, and paper workers remain separate foreground processes; closing the dashboard does not stop them.

The Dashboard shows the paper account, realized P&L, open positions, recent results, market session, active verified feed, and process freshness. Scanner shows coverage, candidate metrics, sources, and verified handoffs. AI Debate shows the four agent configurations, decisions, analyst arguments, risks, and expiry. Trading shows positions, fresh marks, virtual order states, closed trades, and daily cash/cost summaries. Settings validates and saves local scanner, AI, paper, and notification preferences. It lets each browser opt in to or out of background alerts, shows the notification worker status, and accepts Upstox Analytics or FYERS non-trading app data credentials. The initial paper capital is locked once its ledger exists. Saved credential values are never read back; only configured status and source are shown. Worker settings take effect after the corresponding process is restarted.

## Local setup

```text
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-web.txt
cd frontend
npm install
npm run build
cd ..
.venv\Scripts\python -m india_trader web serve
```

Open `http://127.0.0.1:8765` on this computer. The access key is generated at `trader/state/ui-access-token.txt`; the server prints only the file path. The file and saved settings are in ignored local directories. Do not share this key or publish this local server. [Stage 7](STAGE7_SERVER_DEPLOYMENT.md) adds the private deployment path. The UI has no live order route.

The frontend is a viewer and configuration surface. To generate new scanner/committee/paper events, separately run the relevant Stage 3–5 processes with a supported fresh read-only data provider during a normal market session. Missing or stale feeds produce empty or unavailable states; the UI does not invent prices, decisions, or P&L.

## Market-data credentials in Settings

After opening the authenticated dashboard, enter an [Upstox Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/) in **Settings → Data access**, or enter a FYERS non-trading app ID and its current data access token. [FYERS says](https://fyers.in/api-docs/v3/api/authentication/individual-app) access tokens expire daily at 6:30 AM; replace the saved token after renewal. Save each provider separately. Fields clear after a successful save; the app never displays stored values. The status says **configured**, which does not prove the token works or that market data is live. The scanner and paper monitor read changes on their next cycle; an active market socket reconnects when its token changes. No live-order connector or route is present.

Dashboard credentials are written atomically to owner-readable files under ignored `trader/secrets`; they are excluded from the repository and backup archive. Existing process environment values and mounted Compose secret files remain supported and take priority over dashboard values. Settings shows that source and lets you remove a dashboard-saved value, but it cannot remove an external environment or Compose secret. Protect the dashboard access key and the computer or private server. Never paste a token into chat, commit it, or include it in a screenshot. A provider token can still fail, expire or have insufficient permissions; the app blocks new paper entries unless fresh broker candles, quotes and market status pass their independent checks.

## Background paper alerts

Install the current `requirements-web.txt` and run `python -m india_trader deploy notifications` in another terminal while the local dashboard server stays open. In Settings, select **Enable background alerts on this browser** and grant browser permission. A [secure browser context](https://developer.mozilla.org/en-US/docs/Web/API/PushManager/subscribe) is required; localhost is accepted for local development, and the Stage 7 private phone route needs HTTPS. On iPhone or iPad, [add the HTTPS dashboard to the Home Screen](https://webkit.org/blog/13878/) and open that installed app before enabling push. The server creates a VAPID key only on opt-in, stores the private key under ignored `trader/state`, and keeps up to eight browser subscriptions in the existing operations database. The API accepts only authenticated subscriptions to known browser push services. No broker credential enters the browser or a push message.

The worker checks saved paper fills, scanner handoffs, AI selections and paper exit-data warnings every 30 seconds. It sends recent events once per registered browser, retries transient failures and removes expired subscriptions. Messages are labelled paper research; they do not trigger trades. You can disable alerts separately on each browser. The server and worker must remain online, and the device must permit push delivery. A stopped server, denied browser permission, disconnected phone or unavailable push service can delay or prevent delivery; events older than ten minutes are not sent as fresh alerts. After restoring to a new host without its VAPID private key, enable alerts again on each browser.

## Validation

At the Stage 6 checkpoint the local React build, 290 Python tests, syntax compilation and a loopback API smoke check passed; desktop and 390-pixel phone layouts were inspected. The later background-alert work passed offline subscription, event-selection, retry and deduplication checks, Python compilation, the frontend production build and a no-send worker smoke check. The current credential-setup work passed storage, priority, rotation and fail-closed tests; the full suite ran 332 tests, with seven optional web API checks skipped by the default Windows Python because the web packages are not installed there. A separate local virtual environment has the web packages, but its test client stalls even on a minimal FastAPI app, so the new credential API test has not completed in that environment. Browser permission, an actual push service, Upstox/FYERS login, remote phone delivery and the Linux container stack have not been validated end to end.
