# Eligibility evidence credential repair â€” 19 November 2026

Scope: the existing read-only Upstox Analytics credential for Gemini Swing/
Positional daily eligibility evidence. Trading signals, thresholds, portfolios,
risk rules and PAPER_ONLY are unchanged.

## Root cause and correction

Production terminal evidence showed that `universe` had the mounted secret but
`positional_evidence` did not. Default credential resolution did not inspect
`/run/secrets` in either process. Consequently the evidence builder's Nifty 500
benchmark request reported `UPSTOX: NOT_CONFIGURED` before an audit could exist.

- `compose.upstox.yaml` now grants the existing `upstox_analytics_token` secret
  to `positional_evidence`.
- Before source collection, the builder uses `provider_credentials.resolve_credentials`
  with its actual root, attempt clock and `/run/secrets`, following the overnight
  worker's refresh pattern. It clears previously resolved values, so rotation,
  removal and configured expiry are honored on subsequent attempts.
- The resolved credential reaches MarketDataManager through the worker's private
  process environment, and is passed explicitly to both Upstox evidence collectors.
- Immutable audits, source reconciliation and missing-data exclusions remain intact.
  Credentials are never included in the audit or diagnostic output.

## Regression coverage

`tests/test_positional_eligibility_credentials.py` covers missing mounts, stale
process values, mounted-secret access by all three clients, dashboard-root
resolution, expiry, rotation/removal across failed retries, absent external NSE
reports, explicit missing-sector exclusion and a valid immutable dated audit.
Synthetic source fixtures prove behavior only; they do not certify real inputs.
The Compose deployment test's expected worker list includes the new secret consumer.

## Validation commands (native Windows)

Run from the proper Git checkout, using the configured Python 3.11 interpreter:

```
python -m pytest -q tests/test_positional_eligibility_credentials.py tests/test_stage2_official_source_evidence.py tests/test_provider_credentials.py tests/test_nifty500_upstox_only.py tests/test_deployment.py
python -m unittest discover -s tests -v
python -m compileall -q india_trader
python -m india_trader.positional_eligibility_auto --help
docker compose -f compose.yaml -f compose.upstox.yaml config --quiet
```

Final full native unittest result: 1,746 tests ran in 295.714 seconds,
OK, 19 skipped. The initial run found one obsolete Compose worker-list
expectation; it was updated and the entire suite rerun successfully.

Focused result: 49 passed, 1 skipped, 9 subtests passed. Compile, CLI help and
Compose validation passed. Compose resolves the token mount to
`/run/secrets/upstox_analytics_token` for this read-only service.

## Genuine production-source preflight

Authenticated to `equity-trading-server`; its saved SSH address was stale.
The working tree was clean at detached `2f775a64572aa808c6a4e3e59d588b3752d627d5`.
The existing secret was used privately; no new credential was created or copied
into source. On 19 November, for the completed 18 November session:

- Official current Nifty 500 membership: 495 members.
- Upstox Nifty 500 benchmark: 516 daily bars, latest 18 November.
- Exact-date NSE REG1 surveillance: 495 members.
- NSE corporate-action report: 495 member records.
- NSE circuit-history collection: 126 dated sessions, 495 members; 229 members
  remain unverified and must not be cleared as zero circuit hits.
- Upstox corporate-action collection: 495 members, zero missing.
- Upstox sector collection: 454 members verified, 41 unavailable. No official
  Industry field is substituted for a missing company sector; those members
  remain explicitly excluded.

These are genuine source checks, not a declaration that every member is eligible.
Missing historical performance inputs, contract notes and forward monthly
observations remain separate evidence gaps.

## Selective rollout and preservation

Verified copies of all three production paper ledgers, container identities and
volume mounts were saved outside the checkout at:
`/home/navinaveen569/eligibility-evidence-repair-20261119T025004Z`.
No ledger restore, volume removal or checkpoint deletion is part of this repair.

After the final local gate, deploy the exact integrated-branch fix commit and run:

```
docker compose -f compose.yaml -f compose.upstox.yaml build positional_evidence
docker compose -f compose.yaml -f compose.upstox.yaml up -d --no-deps -t 15 positional_evidence
docker compose -f compose.yaml -f compose.upstox.yaml exec -T positional_evidence python -m india_trader.positional_eligibility_auto once --as-of 2026-11-18
```

Verify the credential is available without displaying it, the dated audit reloads
through the normal validator, and every other container ID is unchanged. Record
actual deployment results separately. The scheduled loop intentionally waits for
17:00 IST; the explicit once command can validate the already completed prior day.

A pre-existing unhealthy `committee` worker is an independent operational issue,
not fixed or restarted by this scoped credential repair.
