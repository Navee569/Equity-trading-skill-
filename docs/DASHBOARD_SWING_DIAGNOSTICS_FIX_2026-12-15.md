# Swing dashboard diagnostic count fix — 2026-12-15

The deployed Swing scan completed for 496 official members and staged two paper BUY instructions. The read-only dashboard rejected its successful attempt diagnostic because three collection/count checks had a fixed ceiling of 495. The resulting SOURCE_UNAVAILABLE label was a projection error, not the research result.

The reader now uses a shared 1,000-symbol diagnostic safety ceiling independent of current dated membership. The existing 128,000-byte limit, symlink refusal, strict field checks, timestamp checks and paper-only checks remain enforced. This does not change official universe admission, trading signals, entry gates, risk rules, orders or ledgers.

Regression coverage accepts 496, 500 and 1,000 diagnostic members; rejects over-limit collections/counts, negative and boolean counts, unsafe paper flags and oversized files; and verifies dashboard projection leaves the Swing ledger byte-identical.

Windows validation in C:\Users\prave\Documents\Equity-Trading-Integrated:

- `python -m unittest tests.test_web_dashboard -v`: 26 tests passed.
- `python -m unittest discover -s tests -v`: 1,949 tests run in 572.426 seconds, no failures, 20 skipped.
- `python -m compileall -q india_trader`: passed.
- `python -m india_trader web --help`: passed.
- `docker compose -f compose.yaml -f compose.upstox.yaml config --quiet`: passed.
- `git diff --check`: passed.

Deployment is restricted to rebuilding the validated source and recreating backend with --no-deps. Compare the authoritative Swing ledger hash and staged batch f47175c07c1179feb5184acb1b68d641 before and after; verify other container identities remain unchanged. No staging or execution command is part of this fix.
