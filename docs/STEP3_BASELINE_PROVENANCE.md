# Step 3 — Baseline provenance and repository isolation

- Destination: `Navee569/Equity-trading-skill-` (private).
- Original source: `Navee569/Day-Trader-INDIA`.
- Original pinned commit: `fafa3548f607df01ef90622afd7fef79cd669aef`.
- Original pinned Git tree SHA: `43e220a9a6ebe9803ab1a49cced11109851c816b`.
- Destination `main` was imported as an independent snapshot; previous source-repository Git history was not copied.
- Destination `main` has exactly the source commit's Git tree. No application code was modified.
- Development branch: `development/source-reuse-integration`.
- Do not modify the original Day-Trader-INDIA repository.
- Future third-party strategy sources must be imported only after their pinned revisions and MIT notices are preserved.
- The application remains **paper-trading only**. No live broker order submission has been authorized.
- Windows-local verification is delegated to Codex under Rule 3 and is not counted as a passed test.

## Step 3 acceptance gates

1. New repository is private, writable by `Navee569`, and independent of the original.
2. `main` Git tree SHA equals `43e220a9a6ebe9803ab1a49cced11109851c816b`.
3. `development/source-reuse-integration` exists; integration changes are made here only.
4. Original repository `main` and pinned commit remain unchanged by this import.
5. No secrets, `.env`, paper-trading state, or broker credentials copied.

The original upstream MIT attribution is retained in `UPSTREAM_LICENSE.txt`.
