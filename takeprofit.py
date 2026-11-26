#!/usr/bin/env python3.12

"""Per-account take-profit fan-out for OPEN positions.

The panel's green TP button (one per account, beside STOP) opens a section
that names a target per pair, and that target is moved onto EVERY open
position of the pair in the account at once.  It is the mirror image of
``stopsl.py``: the same level shapes, the same one-batch write, the same
refusal of a level on the wrong side of the live price.

A level arrives as either

    * ``{"mode": "price", "value": 4150.0}`` - one exact absolute price in
      the quote's own digits, the same target for every position of that
      pair; or
    * ``{"mode": "pips", "value": 10}`` - a distance from the CURRENT
      closing price, so a BUY targets 10 pips above the live bid and a
      SELL 10 pips below the live ask.

One ``send_batch`` (one TPPOS per position, one MODIFY per resting order)
re-targets the whole account in a single EA drain; accounts with more
items than the EA's per-drain guard are chunked, each chunk still one
batch.

Resting stop/limit orders of a listed pair are re-targeted too, through the
EA's MODIFY (it keeps the order's own price and its stop: ``sl=0`` means
"leave the stop loss as it is").  An order's target is resolved against
its own ORDER price, because that is where it will fill and what the broker
validates its target against - pips on an order mean pips from that price,
not from the current market.

The protective stop on each position is left exactly as it is: TPPOS sends
only the target.  A target on the wrong side of the live price is refused
per item, never flipped, and a target inside the broker's
SYMBOL_TRADE_STOPS_LEVEL/FREEZE_LEVEL is widened to that minimum (the EA
applies the same floor) and reported with ``adjusted`` set.
"""

from __future__ import annotations

import time

from config import setup_logging
from stopsl import _broker_min_distance, _live_quote, _order_side

log = setup_logging(__name__)

# The EA drains at most 64 command files per tick; stay well inside it so
# every TPPOS of a chunk is flighted in the same pass.
BATCH_SIZE = 32
DEFAULT_TIMEOUT_S = 20.0


def resolve_tp(pos: dict, account: int, spec: dict) -> dict:
    """Target for one position or order: {kind, ticket, side, tp, ...}."""
    from stopexe import digits_for, pip_size

    kind = "pending" if str(pos.get("kind") or "") == "pending" else "position"
    side = str(pos.get("side") or "").upper()
    if kind == "pending":
        side = _order_side(pos.get("type")) or side
    item = {
        "kind": kind,
        "ticket": str(pos.get("ticket") or ""),
        "symbol": str(pos.get("symbol") or ""),
        "side": side,
        "type": str(pos.get("type") or ""),
        "volume": pos.get("volume"),
        "open": pos.get("open") or pos.get("price"),
        "mode": str(spec.get("mode") or "pips").lower(),
        "requested": spec.get("value"),
        "digits": 0, "ref": None, "tp": None, "pips": None,
        "adjusted": False, "ok": False, "error": "",
    }
    try:
        value = float(spec.get("value"))
    except (TypeError, ValueError):
        item["error"] = "no level given"
        return item
    if item["side"] not in ("BUY", "SELL"):
        item["error"] = f"unknown position side {item['side']!r}"
        return item
    try:
        # An order's target is validated against its own open price, and
        # that is where pips are measured from.  A live position uses the
        # price side it exits at (BUY bid, SELL ask).
        broker_sym = item["symbol"]
        if kind == "pending":
            price_s = str(pos.get("price") or "").strip()
            try:
                ref = float(price_s)
            except (TypeError, ValueError):
                raise ValueError("resting order has no price")
            if ref <= 0:
                raise ValueError("resting order has no price")
            digits = digits_for(broker_sym, price_s)
        else:
            broker_sym, bid, ask, quote = _live_quote(item["symbol"])
            digits = digits_for(broker_sym, quote)
            # a BUY exits at the bid and a SELL at the ask, so the target
            # sits on the far side of that same price
            ref = bid if item["side"] == "BUY" else ask
        pip = pip_size(broker_sym, digits)
        if pip <= 0:
            raise ValueError(f"cannot size a pip for {broker_sym}")
        item["digits"] = digits
        item["ref"] = round(ref, digits)
        if item["mode"] == "price":
            if value <= 0:
                raise ValueError("target price must be above zero")
            tp = round(value, digits)
        else:
            if value <= 0:
                raise ValueError("pips must be greater than 0")
            tp = (ref + value * pip) if item["side"] == "BUY" \
                else (ref - value * pip)
            tp = round(tp, digits)
        mind = _broker_min_distance(broker_sym, account, digits)
        step = 10.0 ** digits
        where = "the live bid" if kind == "position" else "the order price"
        where_sell = "the live ask" if kind == "position" else "the order price"
        if item["side"] == "BUY":
            if tp <= ref:
                raise ValueError(
                    f"target {tp:.{digits}f} must sit above {where} "
                    f"{ref:.{digits}f}")
            if tp - ref < mind:
                # round first, then step away from the price if rounding
                # landed back inside the broker's minimum distance
                tp = round(ref + mind, digits)
                if tp - ref < mind:
                    tp = round(tp + 1.0 / step, digits)
                item["adjusted"] = True
        else:
            if tp >= ref:
                raise ValueError(
                    f"target {tp:.{digits}f} must sit below {where_sell} "
                    f"{ref:.{digits}f}")
            if ref - tp < mind:
                tp = round(ref - mind, digits)
                if ref - tp < mind:
                    tp = round(tp - 1.0 / step, digits)
                item["adjusted"] = True
        item["tp"] = round(tp, digits)
        item["pips"] = round(abs(ref - item["tp"]) / pip, 2)
        item["ok"] = True
    except ValueError as exc:
        item["error"] = str(exc)
    return item


def build_plan(account: int, specs: dict) -> dict:
    """Resolve a target for every open position AND resting order of a pair."""
    from monitor import read_positions
    from spot import read_pending_orders

    rows = read_positions(int(account))
    orders = read_pending_orders(int(account))
    wanted = {str(sym).upper(): (str(sym), spec)
              for sym, spec in (specs or {}).items()}
    plan: list[dict] = []
    seen: set[str] = set()
    for pos in rows:
        key = str(pos.get("symbol") or "").upper()
        if key not in wanted:
            continue
        seen.add(key)
        plan.append(resolve_tp(pos, int(account), wanted[key][1]))
    for order in orders:
        key = str(order.get("symbol") or "").upper()
        # only stop/limit orders have a BUY/SELL side we can address
        if key not in wanted or not _order_side(order.get("type")):
            continue
        seen.add(key)
        item = dict(order)
        item["kind"] = "pending"
        plan.append(resolve_tp(item, int(account), wanted[key][1]))
    unmatched = [name for key, (name, _spec) in wanted.items()
                 if key not in seen]
    return {"account": int(account), "plan": plan, "unmatched": unmatched,
            "open_positions": len(rows), "pending_orders": len(orders)}


def _command(it: dict) -> tuple[str, ...]:
    """EA command for one plan row: TPPOS for a position, MODIFY for an order.

    MODIFY keeps the field that arrives as 0, so the order's stop loss is
    left exactly as it is - only the target moves.
    """
    level = f"{it['tp']:.{it['digits']}f}"
    if it.get("kind") == "pending":
        return ("MODIFY", it["ticket"], "0", level)
    return ("TPPOS", it["ticket"], level)


def apply_tps(account: int, specs: dict, dry_run: bool = False) -> dict:
    """Plan (and unless dry_run, move) the targets for the whole account."""
    built = build_plan(account, specs)
    plan = built["plan"]
    unroutable = [it for it in plan if not it["ok"]]

    applied = 0
    wall = 0.0
    if not dry_run and plan:
        from executor import sender_for

        sender = sender_for(account)
        todo = [it for it in plan if it["ok"]]
        t0 = time.perf_counter()
        for start in range(0, len(todo), BATCH_SIZE):
            chunk = todo[start:start + BATCH_SIZE]
            cmds = [_command(it) for it in chunk]
            try:
                results = list(sender.send_batch(*cmds,
                                                 timeout=DEFAULT_TIMEOUT_S))
            except Exception as exc:
                for it in chunk:
                    it["ok"] = False
                    it["error"] = str(exc)
                continue
            for it, (ok, detail) in zip(chunk, results):
                if not ok and "unknown cmd" in str(detail):
                    it["ok"] = False
                    if it.get("kind") == "pending":
                        it["error"] = ("terminal EA predates MODIFY - attach "
                                       "SpotDump.mq5 v1.78+ (recompile) and "
                                       "restart the terminal, then retry")
                    else:
                        it["error"] = ("terminal EA predates TPPOS - attach "
                                       "SpotDump.mq5 v1.83 (recompile) and "
                                       "restart the terminal, then retry")
                    continue
                it["ok"] = bool(ok)
                it["detail"] = str(detail)
                if ok:
                    # position ack is tp|sl|bid|ask; order ack is
                    # price|ticket|sl|tp - trust the level the EA clamped
                    parts = str(detail).split("|")
                    head = (parts[3] if len(parts) > 3 else "") \
                        if it.get("kind") == "pending" else parts[0]
                    try:
                        landed = float(head)
                        if it["tp"] is not None:
                            it["adjusted"] = (abs(landed - float(it["tp"]))
                                              > 1e-12)
                        it["tp"] = landed
                    except ValueError:
                        pass
                else:
                    it["error"] = str(detail)
        wall = (time.perf_counter() - t0) * 1000.0
        applied = sum(1 for it in todo if it["ok"])
        unroutable = [it for it in plan if not it["ok"]]

    total = len(plan)
    failed = len(unroutable)
    resting = sum(1 for it in plan if it.get("kind") == "pending")
    if dry_run:
        detail = f"plan: {total - resting} position(s)"
        if resting:
            detail += f" + {resting} resting order(s)"
    elif not plan:
        detail = "no open positions or pending orders on the selected pairs"
    else:
        detail = f"{applied}/{total} targets moved"
    skipped = built["unmatched"]
    if skipped:
        detail += f"; nothing open or resting on {', '.join(skipped)}"
    if failed:
        detail += f"; {failed} rejected - {unroutable[0]['error']}"
    return {"account": int(account), "dry_run": bool(dry_run),
            "detail": detail, "plan": plan, "unmatched": built["unmatched"],
            "open_positions": built["open_positions"],
            "pending_orders": built["pending_orders"],
            "applied": applied, "failed": failed,
            "wall_ms": round(wall, 1)}
