# AI providers and paper portfolios

This application is paper-only. AI1–AI3 can independently use Gemini, GroqCloud,
Mistral, Codex CLI, Ollama or LM Studio. AI4 remains the enabled Codex CLI
judge. AI output still passes the Time Machine, entry confirmation, independent
risk review and simulated broker checks before a paper fill.

## Set up an API provider

1. Obtain a key from [Google AI Studio](https://ai.google.dev/gemini-api/docs/api-key),
   [GroqCloud](https://console.groq.com/docs/quickstart), or
   [Mistral Studio](https://console.mistral.ai/).
2. Check the provider's current free tier and model terms. A model appearing in a
   catalog is **not** proof that it is free for your account. Gemini, Groq and
   Mistral model listings do not report account-specific free-model eligibility.
   No paid fallback is configured; confirm your free allowance before enabling a model.
   Check [Gemini billing and free tier](https://ai.google.dev/gemini-api/docs/billing),
   [Groq rate limits](https://console.groq.com/docs/rate-limits), and
   [Mistral usage limits](https://docs.mistral.ai/admin/billing-usage/usage-limits)
   before confirming a model.
3. In **Settings → AI Providers → API keys**, save the key and select **Test
   connection**. Saved keys stay in `trader/secrets/ai/` on the server, outside
   Git. Environment variables `GEMINI_API_KEY`, `GROQ_API_KEY`, and
   `MISTRAL_API_KEY` take priority over dashboard keys. The dashboard never
   reads a saved key back. Rotate by replacing the key, or remove a dashboard
   key with **Remove key**. Remove an environment key from its deployment
   environment separately.
4. In **Settings → AI Committee → Analysts and judge**, choose a provider for
   each analyst, refresh its model list, and select or enter a model ID. Review
   free eligibility, check the confirmation box, choose a supported reasoning
   level, then use **Test selected model**. The test sends only a fixed JSON
   prompt, never live market or portfolio data. Set per-agent timeout, retries,
   daily requests and daily token budget, then save. Restart the AI worker to
   apply the settings.

**Reset to recommended providers** suggests Gemini for AI1, Mistral for AI2
and GroqCloud for AI3. It clears their model choices and free-tier confirmations;
choose current models and test them before relying on the committee. It does not
delete keys, history or the AI4 Codex judge.

Reasoning options are model-specific. The control shows **Not supported / provider
default** when the selected model has no verified mapping. Gemini 3 uses
`thinkingLevel`, Gemini 2.5 Flash uses `thinkingBudget`, and supported Groq
models use `reasoning_effort`. Mistral uses its default reasoning setting and
JSON Schema output. Unsupported choices fail closed.

The AI Debate screen shows **AI Usage Today**, per-agent and per-provider calls,
tokens, failures and rate limits. Remaining requests are shown only when a
provider returns a rate-limit remaining header; otherwise quota is **Unknown**.
The reported count is labeled as provider data and is never inferred from
local calls. A 429 blocks
that provider for at least `Retry-After` or 60 seconds, and never triggers a paid
model switch. API keys are never placed in prompts. External AI providers may
process the timestamped market evidence under their own privacy and retention
terms; read those terms before using their free APIs.

## AI Debate requirement for paper buys

In **Settings → Virtual Portfolio**, use **Enable AI Debate for paper buys**
and select **Save paper settings**. It is on by default. When on, a current
AI4 selection is required before a simulated buy. When off, the paper worker
pauses model reviews and does not use committee decisions for entries: it accepts fresh, verified NSE
scanner handoffs and still requires a valid exit plan, historical replay,
fresh broker candles and quote, and the independent risk checks. Existing
positions continue to receive exit checks in either mode. Running workers pick
up this switch on their next poll; other paper settings still require a worker
restart. A scanner signal or AI vote
does not guarantee a simulated buy.

## Starting capital and a new paper portfolio

Before the first paper ledger exists, set **Starting paper capital** in
**Settings → Virtual Portfolio**. Once the ledger exists, the amount is locked.
The dashboard shows the active portfolio ID, starting capital, cash, reserved
cash, invested cost basis, realized P&L and current value. Current value is
unknown while open positions lack fresh verified marks.

To start over, close all simulated positions and pending orders, choose new
capital, type `START NEW PAPER PORTFOLIO`, then select **Archive old and start
new paper portfolio**. New entries are halted before the transition. The old
ledger (including orders, fills, trades and charges), settings and generated
report are archived under `trader/archive/paper-portfolios/<id>/`; the archive
list remains viewable in Settings. The new paper ledger has a separate ID and
empty holdings and counters. Restart the paper worker so it loads the new
capital, inspect the dashboard, and explicitly resume entries when ready.
The operation refuses to archive an open position or pending order and uses a
request ID to make repeats idempotent.
An interrupted transition is recovered from a local journal before the next
paper worker or dashboard read. New entries remain halted during recovery.
Offline deployment backups include archived paper portfolios and verify their
ledger and settings together. API keys are excluded from backups.

## Validation boundaries

Offline mocked requests exercise provider request formats, JSON/schema checks,
free OpenRouter gating, auth errors, rate limits and paper archive behavior.
On 3 November 2026, each saved API key passed a small structured-response call.
An isolated synthetic two-analyst debate with Gemini and Groq completed one
round and the Codex AI4 judgment, yielding a paper-only MONITOR decision.
The three-analyst live-provider test stopped without a selection because the
available free OpenRouter models did not return a valid full analyst response
under the bounded test settings. This was not a market-data or trading result;
no test decision was written to the active paper ledger or production committee
state. Model availability and free quotas may change.
On 3 November 2026, the key entered in the old OpenRouter field authenticated
against Mistral and listed models. It was moved to the Mistral field and the old
field was cleared. Mistral returned HTTP 429 to short generation calls, so its
model output and a complete three-analyst debate remain unverified. The dashboard
reports `RATE_LIMITED` until a later successful model call.
The saved market fixtures are synthetic and do not supply 100 real timestamped
market-evidence cases per model; model-quality scores are therefore **NOT
TESTED**. Live paper-session acceptance testing remains a separate authorized
step.
