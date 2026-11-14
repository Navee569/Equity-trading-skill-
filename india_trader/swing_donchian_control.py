"""Explicit paper-only Stage 3 swing profile activation and drawdown review."""
from __future__ import annotations
import argparse
import json
from .overnight_paper import (
    activate_swing_donchian, reset_swing_donchian_drawdown, overview)


def main(argv=None):
    p = argparse.ArgumentParser(description="Paper-only versioned swing management")
    p.add_argument("--root", default=".")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--activate", action="store_true")
    group.add_argument("--status", action="store_true")
    group.add_argument("--review-reset-drawdown", action="store_true")
    p.add_argument("--review-note", default=None)
    args = p.parse_args(argv)
    if args.activate:
        answer = activate_swing_donchian(args.root)
    elif args.review_reset_drawdown:
        answer = reset_swing_donchian_drawdown(
            args.root, note=args.review_note)
    else:
        snap = overview(args.root, "swing")
        answer = {"status": "READ_ONLY", "paper_only": True,
                  "strategy_contracts": snap.get("strategy_contracts"),
                  "accounting": snap.get("accounting")}
    print(json.dumps(answer, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
