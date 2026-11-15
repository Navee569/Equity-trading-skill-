"""Operator-only explicit positional strategy activation.

Changes paper account metadata only under the established ledger lock.
It never orders stocks, resets a ledger, or deploys to a live broker.
"""
import argparse
import json

from .overnight_paper import (
    OvernightError, activate_positional_momentum, overview)



def readiness(root, as_of):
    """Read-only operational checks; no order, position or cash mutation.

    A source-commit plus a declared schema is not a usable market feed.
    Report each missing dependency instead of presenting the positional
    strategy as live or suitable for deployment.
    """
    from datetime import date, datetime
    from .core import IST
    from .nifty500_universe import current_nifty500_master
    from .positional_eligibility import load as load_eligibility
    from .market_data_manager import MarketDataManager
    from .positional_momentum import _bars

    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("AS_OF_MUST_BE_A_COMPLETED_MARKET_DATE")
    report = {"strategy": "POS_MOMENTUM", "as_of": as_of.isoformat(),
              "paper_only": True, "orders_possible": False,
              "ready": False, "checks": {}}
    current = datetime.now(IST)
    try:
        account = overview(root, "positional")
        active = account["strategy_contracts"]["active_contract"]["strategy_version"]
        report["checks"]["profile_activated"] = (
            active == "positional-momentum-gemini-v1")
    except (OSError, ValueError, TypeError, KeyError):
        report["checks"]["profile_activated"] = False
    try:
        master = current_nifty500_master(root, now=current)
        report["checks"]["fresh_official_index_membership"] = (
            isinstance(master, dict) and 400 <= len(master) <= 600)
    except (OSError, ValueError, TypeError):
        master = {}
        report["checks"]["fresh_official_index_membership"] = False
    if master:
        try:
            flags = load_eligibility(root, as_of, sorted(master), now=current)
            report["checks"]["dated_complete_eligibility_artifact"] = (
                len(flags) == len(master) and set(flags) == set(master))
            report["checks"]["explicit_surveillance_circuit_adjustment_proof"] = all(
                isinstance(row, dict) and row.get("as_of") == as_of.isoformat()
                and all(row.get(k) is True for k in (
                    "surveillance_verified", "circuit_history_verified",
                    "adjusted_prices_verified"))
                for row in flags.values())
        except (OSError, ValueError, TypeError, KeyError):
            report["checks"]["dated_complete_eligibility_artifact"] = False
            report["checks"]["explicit_surveillance_circuit_adjustment_proof"] = False
    else:
        report["checks"]["dated_complete_eligibility_artifact"] = False
        report["checks"]["explicit_surveillance_circuit_adjustment_proof"] = False
    try:
        provider = MarketDataManager(now=current)
        index = provider.fetch_daily_history("^NIFTY500", as_of)
        _bars(index["bars"], as_of, minimum=200, require_volume=False)
        report["checks"]["fresh_nifty500_benchmark_history"] = (
            index.get("provider") == "UPSTOX")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        report["checks"]["fresh_nifty500_benchmark_history"] = False
    # This is a dependency preflight, not an exhaustive 500-security scan,
    # order replay or Codex QA certification. Never assert full readiness
    # based on five green checks alone.
    report["checks"]["all_500_stock_history_qa"] = "NOT_CHECKED"
    report["checks"]["codex_regression_qa"] = "NOT_CHECKED"
    report["ready"] = False
    essential = ("profile_activated", "fresh_official_index_membership",
                 "dated_complete_eligibility_artifact",
                 "explicit_surveillance_circuit_adjustment_proof",
                 "fresh_nifty500_benchmark_history")
    report["status"] = ("SOURCE_INPUTS_PRESENT_UNVALIDATED" if
                        all(report["checks"][name] is True for name in essential)
                        else "BLOCKED")
    return report

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Versioned POS_MOMENTUM paper-only activation/status")
    parser.add_argument("--root", default=".")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--activate", action="store_true")
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--readiness", action="store_true")
    parser.add_argument("--as-of", default=None,
                        help="Completed NSE daily candle date YYYY-MM-DD for readiness")
    args = parser.parse_args(argv)
    if args.readiness:
        from datetime import date, datetime
        from .core import IST
        from . import swing_scan
        cutoff = (date.fromisoformat(args.as_of) if args.as_of
                  else swing_scan._cutoff(datetime.now(IST)))
        doc = readiness(args.root, cutoff)
    elif args.activate:
        doc = activate_positional_momentum(args.root)
    else:
        try:
            view = overview(args.root, "positional")
        except OvernightError as exc:
            if str(exc) != "OVERNIGHT_PORTFOLIO_NOT_INITIALIZED":
                raise
            doc = {"status": "NOT_INITIALIZED", "reason": str(exc),
                   "strategy": "POS_MOMENTUM", "paper_only": True,
                   "orders_possible": False}
        else:
            doc = {"status": "READ_ONLY", "strategy_contracts":
                   view["strategy_contracts"], "portfolio_id": view["portfolio_id"],
                   "open_positions": len(view["accounting"]["open_positions"])
                   if isinstance(view["accounting"]["open_positions"], list)
                   else view["accounting"]["open_positions"],
                   "paper_only": True, "orders_possible": False}
    print(json.dumps(doc, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
