# A8: unattended Codex CLI validation

This stage tests the paper committee's Codex CLI boundary on the saved synthetic
snapshot in `tests/fixtures/a6_saved_sessions.json`. It does not start a live
market session or authorize an order.

## What is implemented

- The adapter checks `codex login status` for a local ChatGPT login before
  `codex exec` and rejects API-key or logged-out modes.
- Each call uses a read-only sandbox, an ephemeral session, a temporary working
  directory, a JSON output schema, a bounded timeout, and a restricted
  environment without broker tokens or API keys.
- CLI usage-limit and failed-turn events fail closed. Timeouts and malformed or
  schema-invalid JSON also fail closed. The local schema check covers the
  object, array, string, integer, number, boolean, null, enum, required, and
  additional-properties forms used by the paper committee.
- The runtime directory is resolved to an absolute path before passing it to
  both the child process and `--cd`. A real probe exposed the prior relative
  path error on Windows.

## Checks executed on 2026-11-02

| Check | Result | Scope |
| --- | --- | --- |
| `codex --version` | PASS, `codex-cli 0.164.0` | Real installed CLI |
| `codex login status` | PASS, ChatGPT login reported | Real installed CLI; no token printed |
| `codex exec --help` | PASS, required unattended flags present | Real installed CLI; no model call |
| `python -m unittest discover -s tests -v` | PASS, 399 tests; 9 optional skips | Offline suite, including seven A8 checks |
| `python -m compileall -q india_trader` | PASS | Local code |
| `python -m india_trader ai-committee check` | PASS, `WAIT_ENGINE`, zero decisions, orders impossible | Local paper-only CLI smoke check |
| `python -m tests.a8_live_codex_probe` | PASS, exact saved-snapshot JSON; 5 bars, `orders_possible: false`; usage from Codex event | Real authenticated, read-only CLI call |

The first real probe exposed a relative `--cd` path error, which is fixed. A
subsequent probe exited while initializing the CLI's in-process app-server
client with `Access is denied (os error 5)`. Narrow write access to the Codex
state and log folders did not resolve it. Automatic approval review rejected
copying the private `auth.json` into a temporary repository folder because
that could expose a credential. No credential was copied. After the user
explicitly approved temporary write access to the CLI's own profile, the same
read-only probe passed. Its final JSON matched the expected synthetic result,
and the CLI reported 16,873 input tokens and 29 output tokens through its
`turn.completed` event.

Login state and the normal unattended response were checked with the real CLI.
Usage-limit, timeout, and schema-invalid **failure handling** are covered by
mocked subprocess tests using the saved snapshot. A real usage limit or timeout
was not induced, and no claim is made that those fault cases were tested
against the remote service.

To repeat the bounded live check from an ordinary local terminal with normal
access to the Codex profile, use `python -m tests.a8_live_codex_probe` in the
repository. The script prints only the synthetic check result, usage counts,
and bounded failure categories. It does not print credentials or place orders.

Official OpenAI documentation: [Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[CLI commands and login status](https://learn.chatgpt.com/docs/developer-commands?surface=cli).
