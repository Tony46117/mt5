#!/usr/bin/env python3.12

"""Per-account stop-loss fan-out for OPEN positions.

The panel's STOP button (one per account) opens a section that names a
level per pair, and that level is moved onto EVERY open position of the
pair in the account at once.

A level arrives as either

    * ``{"mode": "price", "value": 4050.0}`` - one exact absolute price in
      the quote's own digits (XAUUSD 4050.00, USDJPY 156.250), the same
      stop for every position of that pair; or
    * ``{"mode": "pips", "value": 10}`` - a distance from the CURRENT
      price, so a BUY is stopped 10 pips below the live bid and a SELL
      10 pips above the live ask.

One ``send_batch`` (one SLPOS per position, one MODIFY per resting order)
re-stops the whole account in a single EA drain instead of N round trips;
accounts with more items than the EA's per-drain guard are chunked, each
chunk still one batch.

Resting stop/limit orders of a listed pair are re-stopped too, through the
EA's MODIFY (it keeps the order's own price and its target: ``tp=0`` means
"leave the take profit as it is").  An order's level is resolved against
its own ORDER price, because that is where it will fill and what the
broker validates its stops against - pips on an order mean pips from that
price, not from the current market.

A level on the wrong side of the live price is refused per item, never
flipped: a typo must not arm a stop one point from the market.  A level
that is protective but sits inside the broker's
SYMBOL_TRADE_STOPS_LEVEL/FREEZE_LEVEL is widened to that minimum (the EA
applies the same floor) and reported with ``adjusted`` set, so the panel
shows the level that actually landed on the broker.
"""

from __future__ import annotations

import time

from config import setup_logging

log = setup_logging(__name__)

# The EA drains at most 64 command files per tick; stay well inside it so
# every SLPOS of a chunk is flighted in the same pass.
BATCH_SIZE = 32
DEFAULT_TIMEOUT_S = 20.0


def _live_quote(symbol: str) -> tuple[str, float, float, str]:
    """(broker symbol, bid, ask, quote string) from the spot cache."""
    from spot import read_spots

    spots = read_spots()
    row = spots.get(symbol)
    name = symbol
    if row is None:
        up = str(symbol).upper()
        for key, value in spots.items():
            if str(key).upper() == up:
                name, row = key, value
                break
    if not row:
        raise ValueError(f"no live quote for {symbol}")
    bid_s = str(row[0] or "")
    ask_s = str(row[1] or "")
    try:
        bid, ask = float(bid_s), float(ask_s)
    except (TypeError, ValueError):
        raise ValueError(f"no live quote for {symbol} (unparseable tick)")
    if bid <= 0 or ask <= 0:
        raise ValueError(f"no live quote for {symbol} (non-positive bid/ask)")
    return name, bid, ask, bid_s or ask_s


def _broker_min_distance(symbol: str, account: int, digits: int) -> float:
    """Broker stops/freeze distance in price units, plus one point."""
    from stopexe import symbol_trade_levels

    info = symbol_trade_levels(symbol, account)
    point = 10.0 ** (-max(0, int(digits)))
    levels = max(int(info.get("stops_level") or 0),
                 int(info.get("freeze_level") or 0))
    return (levels + 1) * point


def _order_side(order_type: str) -> str:
    """BUY/SELL for orders.csv's four stop/limit types, '' for anything else.

    Stop-limit orders are left alone: TRADE_ACTION_MODIFY needs their
    stoplimit price and touching them blind could break the order.
    """
    t = str(order_type or "").strip().upper()
    if t in ("BUY LIMIT", "BUY STOP"):
        return "BUY"
    if t in ("SELL LIMIT", "SELL STOP"):
        return "SELL"
    return ""


def resolve_stop(pos: dict, account: int, spec: dict) -> dict:
    """Stop for one position or order: {kind, ticket, side, sl, ...}."""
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
        "digits": 0, "ref": None, "sl": None, "pips": None,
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
        # An order's stops are validated against its own open price, and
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
            ref = bid if item["side"] == "BUY" else ask
        pip = pip_size(broker_sym, digits)
        if pip <= 0:
            raise ValueError(f"cannot size a pip for {broker_sym}")
        item["digits"] = digits
        item["ref"] = round(ref, digits)
        if item["mode"] == "price":
            if value <= 0:
                raise ValueError("stop price must be above zero")
            sl = round(value, digits)
        else:
            if value <= 0:
                raise ValueError("pips must be greater than 0")
            sl = (ref - value * pip) if item["side"] == "BUY" \
                else (ref + value * pip)
            sl = round(sl, digits)
        mind = _broker_min_distance(broker_sym, account, digits)
        step = 10.0 ** digits
        where = "the live bid" if kind == "position" else "the order price"
        where_sell = "the live ask" if kind == "position" else "the order price"
        if item["side"] == "BUY":
            if sl >= ref:
                raise ValueError(
                    f"stop {sl:.{digits}f} must sit below {where} "
                    f"{ref:.{digits}f}")
            if ref - sl < mind:
                # round first, then step away from the price if rounding
                # landed back inside the broker's minimum distance
                sl = round(ref - mind, digits)
                if ref - sl < mind:
                    sl = round(sl - 1.0 / step, digits)
                item["adjusted"] = True
        else:
            if sl <= ref:
                raise ValueError(
                    f"stop {sl:.{digits}f} must sit above {where_sell} "
                    f"{ref:.{digits}f}")
            if sl - ref < mind:
                sl = round(ref + mind, digits)
                if sl - ref < mind:
                    sl = round(sl + 1.0 / step, digits)
                item["adjusted"] = True
        item["sl"] = round(sl, digits)
        item["pips"] = round(abs(ref - item["sl"]) / pip, 2)
        item["ok"] = True
    except ValueError as exc:
        item["error"] = str(exc)
    return item


def build_plan(account: int, specs: dict) -> dict:
    """Resolve a level for every open position AND resting order of a pair."""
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
        plan.append(resolve_stop(pos, int(account), wanted[key][1]))
    for order in orders:
        key = str(order.get("symbol") or "").upper()
        # only stop/limit orders have a BUY/SELL side we can address
        if key not in wanted or not _order_side(order.get("type")):
            continue
        seen.add(key)
        item = dict(order)
        item["kind"] = "pending"
        plan.append(resolve_stop(item, int(account), wanted[key][1]))
    unmatched = [name for key, (name, _spec) in wanted.items()
                 if key not in seen]
    return {"account": int(account), "plan": plan, "unmatched": unmatched,
            "open_positions": len(rows), "pending_orders": len(orders)}


def _command(it: dict) -> tuple[str, ...]:
    """EA command for one plan row: SLPOS for a position, MODIFY for an order.

    MODIFY keeps the field that arrives as 0, so the order's take profit is
    left exactly as it is - only the stop moves.
    """
    level = f"{it['sl']:.{it['digits']}f}"
    if it.get("kind") == "pending":
        return ("MODIFY", it["ticket"], level, "0")
    return ("SLPOS", it["ticket"], level)


def apply_stops(account: int, specs: dict, dry_run: bool = False) -> dict:
    """Plan (and unless dry_run, move) the stops for the whole account."""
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
                        it["error"] = ("terminal EA predates SLPOS - attach "
                                       "SpotDump.mq5 v1.82 (recompile) and "
                                       "restart the terminal, then retry")
                    continue
                it["ok"] = bool(ok)
                it["detail"] = str(detail)
                if ok:
                    # position ack is sl|tp|bid|ask; order ack is
                    # price|ticket|sl|tp - trust the level the EA clamped
                    parts = str(detail).split("|")
                    head = (parts[2] if len(parts) > 2 else "") \
                        if it.get("kind") == "pending" else parts[0]
                    try:
                        landed = float(head)
                        if it["sl"] is not None:
                            it["adjusted"] = (abs(landed - float(it["sl"]))
                                              > 1e-12)
                        it["sl"] = landed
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
        detail = f"{applied}/{total} stops moved"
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
