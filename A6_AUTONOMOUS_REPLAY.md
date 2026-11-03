# A6 autonomous replay validation

Run `python -m unittest tests.test_a6_autonomous_replay -v` from the repository
root. The test reads only `tests/fixtures/a6_saved_sessions.json` and
`tests/fixtures/a6_time_machine_history.json`. Both are **synthetic saved
fixtures**, not exchange history or evidence of trading performance.

The replay covers three separate NSE dates: a breakout that reaches its paper
target, a breakout that reaches its paper stop, and a flat session with no
verified entry. It invokes the existing market engine, AI committee with a
mocked AI adapter, Time Machine, paper lifecycle, and accounting reconciler.
No network, broker token, live model, or order endpoint is used.

At each simulated clock time, the feed returns only completed one- and
five-minute bars and quotes timestamped at or before that time. The Time
Machine receives the saved chart but excludes future bars and uses only prior
full sessions for its scenario pool. The test verifies a fresh AI4 selection
before a paper buy, two simulated exits, no paper fill on the flat day,
nonzero modeled fees and slippage on every fill, and net P&L equal to gross
trade P&L less entry and exit charges. It also reconciles the final ledger.

This is a deterministic integration regression, not a calibrated strategy
backtest. Actual provider coverage, live feed behavior, and performance on
real historical NSE sessions remain unverified.
