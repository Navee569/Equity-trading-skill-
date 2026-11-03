"""Small, synthetic saved snapshot for the unattended Codex contract checks."""
from __future__ import annotations

import json
from pathlib import Path


FIXTURE = Path(__file__).resolve().parent / "fixtures/a6_saved_sessions.json"
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "ticker": {"type": "string"},
        "bars_seen": {"type": "integer"},
        "orders_possible": {"type": "boolean", "enum": [False]},
    },
    "required": ["ticker", "bars_seen", "orders_possible"],
}
SPEC = {"id": "AI4", "provider": "codex_cli", "model": None,
        "timeout_seconds": 90, "max_prompt_chars": 5000}


def prompt_and_expected():
    saved = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert saved["source"] == "SYNTHETIC_OFFLINE_FIXTURE"
    session = saved["sessions"][0]
    bars = session["bars_5m"][:5]
    payload = {"ticker": session["ticker"], "bars_5m": bars,
               "orders_possible": False, "source": saved["source"]}
    prompt = ("Use only this saved synthetic paper snapshot. Do not use tools or give a "
              "trading recommendation. Return the ticker, count of bars_5m, and "
              "orders_possible=false as JSON matching the supplied schema.\n" +
              json.dumps(payload, sort_keys=True, allow_nan=False))
    return prompt, {"ticker": session["ticker"], "bars_seen": len(bars),
                    "orders_possible": False}
