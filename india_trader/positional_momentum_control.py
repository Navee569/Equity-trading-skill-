"""Operator-only explicit positional strategy activation.

Changes paper account metadata only under the established ledger lock.
It never orders stocks, resets a ledger, or deploys to a live broker.
"""
import argparse
import json

from .overnight_paper import activate_positional_momentum, overview


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Versioned POS_MOMENTUM paper-only activation/status")
    parser.add_argument("--root", default=".")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--activate", action="store_true")
    actions.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)
    if args.activate:
        doc = activate_positional_momentum(args.root)
    else:
        view = overview(args.root, "positional")
        doc = {"status": "READ_ONLY", "strategy_contracts":
               view["strategy_contracts"], "portfolio_id": view["portfolio_id"],
               "open_positions": len(view["accounting"]["open_positions"])
               if isinstance(view["accounting"]["open_positions"], list)
               else view["accounting"]["open_positions"],
               "paper_only": True}
    print(json.dumps(doc, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
