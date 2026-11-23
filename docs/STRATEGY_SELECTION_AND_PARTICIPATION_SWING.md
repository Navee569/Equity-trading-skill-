# Strategy choices and Four-Stock Participation Swing

Status: paper-only application feature. No real order connector, deployment, capital reset, or automatic selection of a different strategy is introduced.

## Using the dashboard

Open **Settings → Strategies**. Each of Intraday, Swing and Positional has its own enable switch and strategy selector. Press **Save strategy choices**. Running workers built from this source read the preferences on their next cycle; saving the setting does not start a stopped worker or initialize a missing account.

| Desk | Choices |
| --- | --- |
| Intraday | Legacy Intraday ORB; Gemini Intraday ORB |
| Swing | Legacy Momentum Swing; Gemini Donchian Swing; Four-Stock Participation Swing |
| Positional | Legacy Clenow Positional; Gemini Monthly Momentum |

Switching off stops new BUYs and cancels unfilled BUY remainders. Protective SELLs continue. Switching strategy changes **future BUYs only**. Existing shares, their original risk/exit policy, pending SELLs, cash, fees and history are preserved. Inherited holdings count towards the new strategy's concentration and risk limits; excess inherited exposure prevents new entries rather than forcing liquidation.

The overnight settings screen uses the same effective enable state. Its save/preset controls also update these switches. Settings and ledgers remain specific to their data root; one independent paper worker/account cannot select another account's strategy.

Before the first explicit save, existing profile configuration and automation preferences remain authoritative. Merely viewing the dashboard does not activate the new strategy or rewrite a ledger.

## Four-Stock Participation Swing v1

Version: `swing-four-stock-participation-v1`. Signal, risk, fee and exit metadata are pinned on orders, fills and holdings; another selected profile cannot convert these holdings into Legacy or Gemini exits.

The implementation follows the selected `A400000n4`, setting `2` research specification. The account's existing capital is used; the research's ₹4,00,000 starting amount is not imposed on an existing account.

### Completed-session research

- Read the official current Nifty 500 cohort, verified daily provider histories, dated adjusted-price evidence, sector records and the Nifty 500 benchmark. Missing required evidence or an unexplained price-data failure blocks the peer scan. A dated audit that positively identifies an unresolved corporate action, with matching security identity and both provider/exchange source hashes, makes that security explicitly ineligible for ranking and new BUYs; it does not set its adjustment flag to true or stop the remaining verified peers. An affected existing holding keeps the account review gate closed. Verified recovered exchange price histories are used for features instead of the original raw provider history. Unknown sectors are explicitly excluded from the ranking universe, as in the research. Young or illiquid names fail the normal eligibility rules.
- Require 260 positive-volume observations, price at least ₹50, prior 20-observation median turnover at least ₹5 crore, prior 20-observation mean volume at least 100,000 shares, and no gap over 11 calendar days in the required history.
- A peer is eligible above its EMA50 and no more than 25% above it. Its score is the equally weighted percentile rank of its 20- and 126-observation returns among eligible peers.
- Enter only from the top 20%, with both returns positive and positive 20-observation signed-volume pressure. The Nifty 500 must close above SMA200 and at least 50% of valid peers must be above EMA50.
- Rank with completed data only. New entries are prepared for the first normal session of a new ISO week, using the last completed session before it. Held names and five-session cooldowns are respected.

### Executable paper entry and risk

The historical study used a daily opening-price proxy. The application cannot claim an execution at an already-passed opening print. It uses fresh verified bid/ask quotes and a completed minute bar **09:16–09:20 IST** in the frozen next weekly session. Entry prices and outcomes can therefore differ from the historical study. An unavailable quote, calendar proof, minute bar, depth, or risk allowance never becomes a fabricated fill.

- Gap within −3% to +3% of signal close; spread no more than 0.5%.
- Initial stop is 90% of signal close. Actual entry-to-stop distance must be 7%–13%.
- Up to four names, 25% per name, 40% per sector, two names per sector, 90% gross exposure and a 10% cash buffer.
- Nominal known-stop risk, including modeled adverse stop slippage and entry/exit fees: 2.5% per name and 10% overall. Gaps can exceed nominal risk.
- Order quantity is capped at 1% of the known prior 20-observation mean daily volume. The shared broker also enforces current minute-volume participation, fresh displayed book quantity, reservations, whole shares and cash.
- The broker checks risk again for every partial fill. Remaining BUY reservations count towards projected exposure and risk. Partial fees are incremental per order; exit fee/DP allowances are not multiplied per slice.
- Expiry stays tied to the originally staged entry session. A later calendar outage cannot postpone a missed entry into another day. Repeated cycles or a restart cannot duplicate a completed order or reuse consumed quote depth.

### Exits

A stop breach can trigger an independent market-hours paper SELL. There is no invented profit target, T1 or T2. The 10% trailing level advances from the highest **completed daily close**, not an intraday quote peak; Legacy's 8% quote trail is not applied to these holdings.

Ordinary decisions queue a future normal-session SELL after two index closes below SMA200, two breadth readings below 35%, or two weak peer ranks below the median at a weekly review after at least ten elapsed sessions. The holding limit queues an exit for the opening after 35 elapsed normal sessions. A queued ordinary exit cannot borrow future SELL proceeds to fund a BUY. Stop protection remains independent of entry preferences and AI.

The existing corroborated NSE/Upstox split/bonus normalization worker supports the new holding identity and its completed-close high-water field. Exact share-count events preserve cash, original fills and fees. Unsupported or uncorroborated corporate actions still require review.

## Storage and integration

`trader/settings/strategies.json` is an account-root setting with `mode: PAPER_ONLY` and exactly three objects (`intraday`, `swing`, `positional`), each containing boolean `enabled` and a horizon-valid `strategy_version`. The authenticated `PUT /api/settings/strategies` endpoint rejects unknown fields, cross-horizon strategies and non-paper mode. It uses the existing exclusive-temporary-file/atomic-replace settings writer.

The scanner, overnight research/settlement and market-hours entry workers read these preferences. A final broker BUY guard rejects disabled or stale strategy versions. Existing paper exits inherit the holding's original contract; stopping entries does not disable exits. Missing/corrupt entry preferences fail closed for BUYs while protective SELL handling continues.

The selected strategy is a paper-research candidate, not a certified return product. The earlier five-year result was sensitive to capital and costs. Historical point-in-time constituents, issuer/share continuity, session classification, executable ticks/quotes, account-specific fee/IPFT evidence and forward operational observations retain their original limitations. Local unit tests and source-math parity do not certify future profitability.

## Validation

Native Windows commands from the integrated checkout:

```powershell
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m unittest discover -s tests -v
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m pytest tests -q
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m compileall -q india_trader
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend test
```

The focused regression file is `tests/test_participation_and_strategy_controls.py`. It covers profile selection, account isolation, paper-only/authentication checks, staging, quote/depth entry, partial fills and restart, expiry, preserved holdings/SELLs across switches, source gaps, completed-close trails, corporate normalization and protective SELLs with disabled or corrupt BUY settings. Existing cross-stage suites remain required.

Private local validation records are retained under `trader/strategy-controls-implementation-20261123/`: source-signal parity at four genuine dated cutoffs, native browser UI checks with a disposable data root, screenshots, and command logs. These records are not original account observations or contract notes.

The corporate-action exclusion policy is reported as `PARTICIPATION_DOCUMENTED_CORPORATE_EXCLUSIONS_V1`. Reports distinguish all source records checked, rank input histories, explicit exclusions and actual source failures. This changes the eligible ranking cohort relative to a prior all-or-nothing run; earlier backtest figures do not certify this updated handling. Momentum thresholds, position limits, costs and exit rules are unchanged. Provider outages and new unsupported cases remain possible and cannot be promised never to occur.
