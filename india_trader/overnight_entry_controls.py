"""F-06: auditable, per-portfolio revocation of *paper BUY* intentions.

Automation OFF only stops future scans. The separate explicit action here
cancels already submitted BUY remainders and tombstones BUYs in STAGED
Swing/Positional batches without modifying SELL reductions or protective
exits. Existing F-01 broker guards enforce these durable order-ID tombstones.

All mutations occur under the strategy ledger lock and a single reconciled
atomic save. No brokerage client, trade API, or AI can be invoked here.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .auto_paper_broker import LocalPaperBroker
from .core import IST

CONFIRMATION = "CANCEL PENDING PAPER BUYS"
REASONS = frozenset((
    "USER_WITHDREW_PENDING_BUYS", "GLOBAL_ENTRY_HALT_REVOKES_BUYS",
    "USER_CANCELLED_STAGED_BATCH",
))
MAX_AUDIT = 100


class EntryCancellationError(ValueError):
    pass


def _entry_id(strategy, batch, action):
    """Reuse the exact existing entry-order ID formulas (no new IDs)."""
    if strategy not in ("swing", "positional"):
        raise EntryCancellationError("unsupported overnight strategy")
    ticker = action.get("ticker")
    if not isinstance(ticker, str) or not ticker.endswith(".NS"):
        raise EntryCancellationError("invalid staged paper BUY ticker")
    batch_id = batch.get("id")
    if not isinstance(batch_id, str) or not batch_id:
        raise EntryCancellationError("invalid staged paper batch")
    if batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER":
        if strategy == "swing":
            return "SWINGE|" + batch_id + "|" + ticker
        return "POSITIONALE|" + batch_id + "|BUY|" + ticker
    return "OV8|" + batch_id + "|BUY|" + ticker


def _is_linked_order(order, strategy, batch_id):
    if (order.get("side") != "BUY" or order.get("status") not in ("PENDING", "PARTIAL") or
            order.get("source_strategy") != strategy):
        return False
    ticker = order.get("ticker")
    return order.get("id") in (
        "SWINGE|" + batch_id + "|" + ticker,
        "POSITIONALE|" + batch_id + "|BUY|" + ticker,
        "OV8|" + batch_id + "|BUY|" + ticker,
    )


def remaining_staged_buy_actions(state, strategy):
    """Read-only count of staged BUYs not already tombstoned by a user."""
    blocked = set(state.get("blocked_signal_ids", ()))
    return sum(1 for batch in state.get("overnight_batches", ())
               if batch.get("status") == "STAGED"
               for action in batch.get("actions", ())
               if action.get("side") == "BUY" and
               _entry_id(strategy, batch, action) not in blocked)


def revoke_buy_state(state, strategy, now, *, batch_id=None, reason):
    """Mutate only BUY intents; caller owns ledger lock and must _save().

    In particular, do not tombstone a holding's inherited signal ID: a
    future genuinely new weekly rebalance must remain possible after a
    specific prior batch was explicitly cancelled.
    """
    if reason not in REASONS or strategy not in ("swing", "positional"):
        raise EntryCancellationError("invalid paper revocation request")
    if (state.get("portfolio_id") != "overnight-" + strategy or
            state.get("overnight_strategy") != strategy or
            state.get("account_kind") != "OVERNIGHT_PAPER" or
            state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False):
        raise EntryCancellationError("paper portfolio isolation violation")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise EntryCancellationError("timezone-aware cancellation clock required")
    if not isinstance(state.get("blocked_signal_ids"), list):
        raise EntryCancellationError("invalid paper tombstone history")
    if batch_id is not None and (not isinstance(batch_id, str) or len(batch_id) != 32):
        raise EntryCancellationError("invalid staged batch identifier")
    staged = [b for b in state.get("overnight_batches", ())
              if b.get("status") == "STAGED" and
              (batch_id is None or b.get("id") == batch_id)]
    # Legacy ledgers may already mark a batch CANCELLED while a partial
    # submitted BUY remains pending. Retrying an explicit withdrawal must
    # also clean those old orphans rather than immediately returning.
    matching = [b for b in state.get("overnight_batches", ())
                if b.get("id") == batch_id and
                b.get("status") in ("STAGED", "CANCELLED")]
    if batch_id is not None and len(matching) != 1:
        raise EntryCancellationError("unknown or ineligible paper batch")
    if batch_id is not None and not staged:
        staged = matching

    tombstones = set(state["blocked_signal_ids"])
    new_blocked = set()
    staged_buys = 0
    for batch in staged:
        for action in batch.get("actions", ()):
            if action.get("side") != "BUY":
                continue
            identifier = _entry_id(strategy, batch, action)
            staged_buys += 1
            if identifier not in tombstones:
                new_blocked.add(identifier)

    broker = LocalPaperBroker(state, {})  # cancel() does not need fill settings
    cancelled_ids = []
    cancelled_remaining = 0
    for order in list(broker.pending(side="BUY")):
        if order.get("source_strategy") != strategy:
            continue
        if batch_id is not None and not _is_linked_order(order, strategy, batch_id):
            continue
        # Order-ID only, not signal-ID: a later distinct weekly BUY is allowed.
        order_id = order["id"]
        if not isinstance(order_id, str) or not order_id:
            raise EntryCancellationError("invalid pending BUY order identity")
        if order_id not in tombstones:
            new_blocked.add(order_id)
        cancelled_remaining += order["quantity"] - order["filled_quantity"]
        broker.cancel(order, now, "F06_EXPLICIT_BUY_REVOCATION")
        cancelled_ids.append(order_id)

    if any(not isinstance(value, str) or not value or len(value) > 150
           for value in new_blocked):
        raise EntryCancellationError("invalid blocked paper order identity")
    state["blocked_signal_ids"].extend(sorted(new_blocked))
    changed = bool(new_blocked or cancelled_ids)
    history = state.setdefault("entry_cancel_audit", [])
    if not isinstance(history, list):
        raise EntryCancellationError("invalid paper cancellation audit history")
    audit = None
    if changed:
        audit = {
            "at": now.astimezone(IST).isoformat(), "reason": reason,
            "strategy": strategy, "batch_id": batch_id,
            "blocked_order_ids": sorted(new_blocked),
            "cancelled_pending_order_ids": sorted(cancelled_ids),
            "cancelled_remaining_shares": cancelled_remaining,
            "staged_buy_actions_observed": staged_buys,
            "protective_sell_orders_cancelled": 0,
            "paper_only": True,
        }
        history.append(audit)
        del history[:-MAX_AUDIT]
    return {
        "status": "BUY_INTENTS_REVOKED" if changed else "ALREADY_NO_ELIGIBLE_BUYS",
        "strategy": strategy, "cancelled_pending_buys": len(cancelled_ids),
        "cancelled_remaining_shares": cancelled_remaining,
        "newly_blocked_entry_ids": len(new_blocked),
        "staged_buy_actions_observed": staged_buys,
        "protective_sell_orders_cancelled": 0,
        "audit_recorded": changed,
        "paper_only": True, "orders_possible": False,
    }


def cancel_pending_buys(root, strategy, *, confirmation, now=None,
                        reason="USER_WITHDREW_PENDING_BUYS"):
    """Explicit authenticated UI control; does not touch either other ledger."""
    if confirmation != CONFIRMATION:
        raise EntryCancellationError("explicit paper BUY cancellation confirmation required")
    from .overnight_paper import _path, _clock, _load
    from .paper_lifecycle import _save, _state_lock
    if reason not in ("USER_WITHDREW_PENDING_BUYS", "GLOBAL_ENTRY_HALT_REVOKES_BUYS"):
        raise EntryCancellationError("invalid cancellation reason")
    at = _clock(now)
    path = _path(root, strategy)
    if not path.is_file():
        return {"status": "ACCOUNT_NOT_INITIALIZED", "strategy": strategy,
                "cancelled_pending_buys": 0, "paper_only": True,
                "orders_possible": False}
    with _state_lock(path):
        state = _load(path, strategy)
        result = revoke_buy_state(state, strategy, at, reason=reason)
        if result["audit_recorded"]:
            _save(path, state)
        return result


def revoke_all_for_global_halt(root, *, now=None):
    """Revoke current paper BUYs after the global entry-halt flag is saved.

    There is no cross-portfolio transaction: each isolated ledger is locked
    and saved independently. Any partial failure is returned to the dashboard
    rather than incorrectly claiming that every BUY was cancelled.
    The persistent global halt remains authoritative if one ledger is busy.
    """
    from .overnight_paper import _clock
    from .paper_lifecycle import _read, _save, _state, _state_lock
    at = _clock(now)
    root = Path(root)
    from .entry_control import control_path, read_control
    current_halt = read_control(control_path(
        root / "trader/state/paper-lifecycle.json"), strict=True)
    if current_halt["halted"] is not True:
        raise EntryCancellationError("persist global entry HALT before revocation")
    results, failures = {}, []
    intraday = root / "trader/state/paper-lifecycle.json"
    if intraday.is_file():
        try:
            with _state_lock(intraday):
                saved = _read(intraday, "paper lifecycle state")
                state = _state(intraday, {
                    "initial_capital_inr": saved["initial_capital_inr"]})
                broker = LocalPaperBroker(state, {})
                orders = list(broker.pending(side="BUY"))
                for order in orders:
                    broker.cancel(order, at, "GLOBAL_ENTRY_HALT_REVOKES_PENDING_BUY")
                if orders:
                    _save(intraday, state)
                results["intraday"] = {
                    "status": "REVOKED" if orders else "NO_PENDING_BUYS",
                    "cancelled_pending_buys": len(orders),
                }
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            failures.append("intraday:" + type(exc).__name__)
    else:
        results["intraday"] = {"status": "NOT_INITIALIZED", "cancelled_pending_buys": 0}
    for strategy in ("swing", "positional"):
        try:
            results[strategy] = cancel_pending_buys(
                root, strategy, confirmation=CONFIRMATION, now=at,
                reason="GLOBAL_ENTRY_HALT_REVOKES_BUYS")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            failures.append(strategy + ":" + type(exc).__name__)
    return {
        "status": "REVOCATION_INCOMPLETE" if failures else "BUY_REVOCATION_COMPLETE",
        "ledgers": results, "unresolved_ledger_errors": failures,
        "global_halt_persisted": True, "paper_only": True,
        "orders_possible": False,
    }
