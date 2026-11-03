"""One read-only, unattended Codex CLI call on the saved synthetic snapshot."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from india_trader.ai_provider import AIProviderError, CodexCLIAdapter
from tests.a8_snapshot import SCHEMA, SPEC, prompt_and_expected


def main():
    prompt, expected = prompt_and_expected()
    runtime = Path("trader/state/a8-codex-runtime")
    observed = {}

    def run(command, **options):
        result = subprocess.run(command, **options)
        if command[1:2] == ["exec"]:
            diagnostic = ((result.stderr or "") + " " + (result.stdout or "")).lower()
            observed["exit_code"] = result.returncode
            observed["diagnostic_flags"] = [marker for marker in
                ("access is denied", "permission denied", "network", "connect",
                 "authentication", "not logged in", "model", "config", "schema",
                 "usage limit", "rate limit", "quota", "error sending request",
                 "unknown option", "unexpected argument", "sandbox")
                if marker in diagnostic]
            observed["event_types"] = []
            for line in (result.stdout or "").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and isinstance(event.get("type"), str):
                    observed["event_types"].append(event["type"])
        return result

    adapter = CodexCLIAdapter(runtime, run=run)
    try:
        result = adapter.invoke(SPEC, prompt, SCHEMA, 2000)
    except AIProviderError as exc:
        print(json.dumps({"status": "FAIL", "category": exc.category,
                          "snapshot": "SYNTHETIC_OFFLINE_FIXTURE", **observed}))
        return 2
    actual = result["answer"]
    passed = actual == expected
    print(json.dumps({"status": "PASS" if passed else "FAIL",
                      "snapshot": "SYNTHETIC_OFFLINE_FIXTURE",
                      "expected": expected, "actual": actual,
                      "usage_source": result["usage"]["source"],
                      "input_tokens": result["usage"]["input_tokens"],
                      "output_tokens": result["usage"]["output_tokens"]}, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
