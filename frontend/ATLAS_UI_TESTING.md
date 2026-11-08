# ATLAS UI — responsive validation matrix

The market-data engine, risk gates, paper accounting, and protected SELL workers have not
changed as part of this UI restyle. The interface is read-only unless a user explicitly
interacts with settings or paper account controls.

## Automated CI

- Linux: full Python test suite, read-only preflight, TypeScript + Vite compilation,
  SQLite and PostgreSQL Compose configuration.
- Windows runner: same full Python regression suite plus Python compilation, doctor,
  and production frontend build. Windows symlink-only tests skip if privileges are absent.
- Chromium: production frontend served by the real authenticated FastAPI backend.
  Tests cover login, Dashboard, Trading, Swing, Positional, Settings, More-menu
  navigation and absence of whole-page horizontal overflow at 320, 375, 430, 768,
  820, 1024, 1280 and 1920 CSS-pixel viewports.

These are *simulation/DOM* checks, not proof that a live Upstox stream, FYERS fallback,
NSE special-session exchange authorization, Windows task scheduling, Android Chrome,
iOS Safari or performance under thousands of live feeds works end-to-end.

## Manual device checks

Use Windows Chrome/Edge at 100%, 125% and 150% scaling, and Android Chrome
on a narrow phone. On Dashboard confirm: session summary and expandable official
evidence, indicative live P&L state, four status lanes, and paper risk warnings.
On mobile the bottom navigation always shows Dashboard, Trading, Swing,
Positional and More; Settings and optionally AI Studio belong in More. Verify
that tapping and Escape close More and that a tablet's layout is not cramped.

Refresh the app after building frontend/dist. The existing one-click launcher
does not replace a previously running dashboard process bound to port 8765.
Stop the old dashboard and worker windows, then restart. Reconcile displayed
indicative P&L with saved paper ledgers, not with prices from an unverified source.
