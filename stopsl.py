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

One ``send_batch`` (one SLPOS per position) re-stops the whole account in
a single EA drain instead of N round trips; accounts with more positions
than the EA's per-drain guard are chunked, each chunk still one batch.

A level on the wrong side of the live price is refused per position, never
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


def resolve_stop(pos: dict, account: int, spec: dict) -> dict:
    """Stop for one position: {ticket, side, sl, pips, adjusted, error}."""
    from stopexe import digits_for, pip_size

    item = {
        "ticket": str(pos.get("ticket") or ""),
        "symbol": str(pos.get("symbol") or ""),
        "side": str(pos.get("side") or "").upper(),
        "volume": pos.get("volume"),
        "open": pos.get("open"),
        "mode": str(spec.get("mode") or "pips").lower(),
        "requested": spec.get("value"),
        "digits": 0, "sl": None, "pips": None,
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
        broker_sym, bid, ask, quote = _live_quote(item["symbol"])
        digits = digits_for(broker_sym, quote)
        pip = pip_size(broker_sym, digits)
        if pip <= 0:
            raise ValueError(f"cannot size a pip for {broker_sym}")
        item["digits"] = digits
        ref = bid if item["side"] == "BUY" else ask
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
        if item["side"] == "BUY":
            if sl >= bid:
                raise ValueError(
                    f"stop {sl:.{digits}f} must sit below the live bid "
                    f"{bid:.{digits}f}")
            if bid - sl < mind:
                # round first, then step away from the price if rounding
                # landed back inside the broker's minimum distance
                sl = round(bid - mind, digits)
                if bid - sl < mind:
                    sl = round(sl - 1.0 / step, digits)
                item["adjusted"] = True
        else:
            if sl <= ask:
                raise ValueError(
                    f"stop {sl:.{digits}f} must sit above the live ask "
                    f"{ask:.{digits}f}")
            if sl - ask < mind:
                sl = round(ask + mind, digits)
                if sl - ask < mind:
                    sl = round(sl + 1.0 / step, digits)
                item["adjusted"] = True
        item["sl"] = round(sl, digits)
        item["pips"] = round(abs(ref - item["sl"]) / pip, 2)
        item["ok"] = True
    except ValueError as exc:
        item["error"] = str(exc)
    return item


def build_plan(account: int, specs: dict) -> dict:
    """Resolve a level for every open position of every listed pair."""
    from monitor import read_positions

    rows = read_positions(int(account))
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
    unmatched = [name for key, (name, _spec) in wanted.items()
                 if key not in seen]
    return {"account": int(account), "plan": plan, "unmatched": unmatched,
            "open_positions": len(rows)}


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
            cmds = [("SLPOS", it["ticket"],
                     f"{it['sl']:.{it['digits']}f}") for it in chunk]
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
                    it["error"] = ("terminal EA predates SLPOS - attach "
                                   "SpotDump.mq5 v1.82 (recompile) and "
                                   "restart the terminal, then retry")
                    continue
                it["ok"] = bool(ok)
                it["detail"] = str(detail)
                if ok:
                    # ack is sl|tp|bid|ask - trust the level the EA clamped
                    head = str(detail).split("|")[0]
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
    if dry_run:
        detail = f"plan: {total} position(s)"
    elif not plan:
        detail = "no open positions on the selected pairs"
    else:
        detail = f"{applied}/{total} stops moved"
    skipped = built["unmatched"]
    if skipped:
        detail += f"; no open position on {', '.join(skipped)}"
    if failed:
        detail += f"; {failed} rejected - {unroutable[0]['error']}"
    return {"account": int(account), "dry_run": bool(dry_run),
            "detail": detail, "plan": plan, "unmatched": built["unmatched"],
            "open_positions": built["open_positions"],
            "applied": applied, "failed": failed,
            "wall_ms": round(wall, 1)}
