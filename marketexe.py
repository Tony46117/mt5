#!/usr/bin/env python3.12

"""MarketExe - concurrent market orders and full-margin sizing.

The news module trades scheduled releases with plain market orders now:
one direction per account, either a fixed number of positions or as many
as the account's free margin will hold.  A wave of OPEN commands is
written before the EA's next drain, so every fill in that wave is
flighted concurrently instead of one round trip per position.

Full margin auto-sizes to at most five positions: it spends a small
safety reserve of free margin, then chooses the largest step-aligned lot
that still fits all of them.  One batch of at most five OPEN commands is
sent (no open-until-rejected probing), so execution and the mandatory
T+5 s close both stay well inside the ten-second news window.

Nothing here waits for the whole basket.  A short fill is a success path:
whatever the broker took is kept and reported, and an order whose ack was
lost is confirmed against the broker's own position book instead of being
re-sent (a blind retry would double the position).

Only market orders are used here: no pending stops, no limits, no SL/TP
brackets.
"""

from __future__ import annotations

import math
import time

from config import setup_logging

log = setup_logging(__name__)

MARKET_MAGIC = 777004
MARKET_COMMENT = "news"
# One wave stays below the EA's ASYNC_MAX (64) so no open request is aged
# out of the async tracking table before its result is reported.
MARKET_BATCH = 50
# Full margin is deliberately capped: a handful of larger positions
# executes and closes faster than a wall of minimum lots.
FULL_MARGIN_MAX_POSITIONS = 5
# Keep a little free margin for the price move between sizing and fill.
FULL_MARGIN_SAFETY = 0.98
MAX_POSITIONS = 500
# How long a wave waits for the broker book to confirm fills whose acks were
# lost.  Spent only when acks are missing - a clean batch never pays it.
RECONCILE_TIMEOUT = 1.5
_BROKER_MARGIN_TTL = 60.0
_BROKER_MARGIN_RETRY = 60.0
_broker_margin_cache: dict[tuple, tuple[float, float, str]] = {}
_broker_margin_miss: dict[tuple, float] = {}
_NOT_ENOUGH = ("10019", "not enough money", "insufficient funds",
               "no money", "not enough free margin")


def _f(value) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _i(value) -> int | None:
    f = _f(value)
    return int(f) if f is not None else None


def account_funds(account: int) -> dict:
    """Account money fields from the terminal header, or empty when unknown."""
    account = int(account)
    try:
        from spot import read_accounts, pick_terminal, read_header
        login = str(read_accounts().get(account, {}).get("login", "") or "")
        if not login:
            return {"account": account, "known": False, "login": ""}
        term = pick_terminal(login)
        head = read_header(term["trades_path"]) if term else {}
    except Exception as exc:
        log.warning(f"marketexe: account {account} funds unavailable: {exc}")
        return {"account": account, "known": False, "error": str(exc)}
    if not head or str(head.get("login", "")) != login:
        return {"account": account, "known": False, "login": login}
    lev = _i(head.get("leverage"))
    if lev is None:
        raw = str(head.get("leverage", "") or "")
        if ":" in raw:
            lev = _i(raw.rsplit(":", 1)[-1])
    return {
        "account": account,
        "known": True,
        "login": login,
        "balance": _f(head.get("balance")),
        "equity": _f(head.get("equity")),
        "margin": _f(head.get("margin")),
        "margin_free": _f(head.get("margin_free")),
        "margin_level": _f(head.get("margin_level")),
        "leverage": lev,
        "currency": str(head.get("currency", "") or ""),
    }


def symbol_meta(account: int, symbol: str) -> dict:
    """Broker symbol + contract economics from the terminal catalogue."""
    account = int(account)
    from spot import read_symbol_catalogue, resolve_symbol
    broker = resolve_symbol(symbol, account)
    row = None
    try:
        rows = read_symbol_catalogue(account)
        row = rows.get(broker)
        if row is None:
            for key, value in rows.items():
                if str(key).upper() == str(broker).upper():
                    row, broker = value, key
                    break
    except Exception:
        row = None
    info: dict = {"symbol": symbol, "broker_symbol": broker,
                  "account": account}
    if row:
        try:
            from broker_prober import parse_probe_fields
            info.update(parse_probe_fields(row) or {})
            info["broker_symbol"] = broker
        except Exception:
            row = None
    if not row:
        try:
            import broker_prober
            terminals = broker_prober.get_prober().report()["terminals"]
            syms = terminals.get(str(account), {}) or {}
            hit = syms.get(broker)
            if hit is None:
                for key, value in syms.items():
                    if str(key).upper() == str(broker).upper():
                        hit, broker = value, key
                        break
            if hit:
                info.update(hit)
                info["broker_symbol"] = broker
        except Exception:
            pass
    if _f(info.get("bid")) is None or _f(info.get("ask")) is None:
        try:
            from spot import read_spots
            spots = read_spots()
            quote = spots.get(broker)
            if quote is None:
                for key, value in spots.items():
                    if str(key).upper() == str(broker).upper():
                        quote = value
                        break
            if quote:
                info["bid"] = _f(quote[0])
                info["ask"] = _f(quote[1])
        except Exception:
            pass
    return info


def _value_per_price(meta: dict) -> float:
    tick_value = _f(meta.get("tick_value")) or 0.0
    tick_size = _f(meta.get("tick_size")) or 0.0
    if tick_size > 0 and tick_value > 0:
        return tick_value / tick_size
    return _f(meta.get("contract_size")) or 0.0


def _broker_margin_rate(account: int, broker_symbol: str, side: str,
                        meta: dict) -> tuple[float, str] | None:
    """Initial-margin rate from the EA's OrderCalcMargin, cached briefly.

    The rate multiplies `price * value_per_price` to give margin in the
    account currency.  It captures broker-specific symbol margins (HFM's
    cent EURUSD is 1:400 while its standard EURUSD is ~1:30) that a single
    account-leverage formula cannot.  Old EAs answer "unknown cmd" and the
    formula remains the fallback.
    """
    key = (int(account), str(broker_symbol), str(side).upper())
    now = time.monotonic()
    hit = _broker_margin_cache.get(key)
    if hit and now - hit[0] < _BROKER_MARGIN_TTL:
        return hit[1], hit[2]
    if _broker_margin_miss.get(key, 0.0) > now:
        return None
    try:
        from executor import sender_for
        lot = _f(meta.get("volume_min")) or 1.0
        if lot <= 0:
            lot = 1.0
        ok, detail = sender_for(int(account)).send(
            "MARGIN", str(broker_symbol), str(side).upper(), f"{lot:.2f}",
            timeout=1.5)
        parts = str(detail).split("|")
        margin = _f(parts[0]) if ok and parts else None
        price = _f(parts[1]) if len(parts) > 1 else None
        live_vpp = 0.0
        if len(parts) > 8:
            live_tv, live_ts = _f(parts[7]) or 0.0, _f(parts[8]) or 0.0
            if live_tv > 0 and live_ts > 0:
                live_vpp = live_tv / live_ts
        if live_vpp <= 0:
            live_vpp = _value_per_price(meta)
        if (not ok or margin is None or margin <= 0 or price is None
                or price <= 0 or live_vpp <= 0):
            _broker_margin_miss[key] = now + _BROKER_MARGIN_RETRY
            return None
        rate = margin / (lot * price * live_vpp)
        note = (f"broker OrderCalcMargin {margin:.4g} "
                f"{parts[3] if len(parts) > 3 else ''} "
                f"for {lot:g} lot @ {price:g}")
        _broker_margin_cache[key] = (now, rate, note)
        return rate, note
    except Exception as exc:
        log.debug(f"marketexe: broker margin unavailable: {exc}")
        _broker_margin_miss[key] = now + _BROKER_MARGIN_RETRY
        return None


def _margin_per_lot_detail(account: int, symbol: str, side: str,
                           meta: dict, funds: dict) -> tuple[float, str, str]:
    price = _f(meta.get("ask" if str(side).upper() == "BUY" else "bid"))
    if price is None or price <= 0:
        price = _f(meta.get("bid")) or _f(meta.get("ask")) or 0.0
    value_per_price = _value_per_price(meta)
    if value_per_price <= 0 or price <= 0:
        return 0.0, "none", "no price or tick economics"
    broker = str(meta.get("broker_symbol") or symbol)
    exact = _broker_margin_rate(account, broker, side, meta)
    if exact:
        return value_per_price * price * exact[0], "broker", exact[1]
    lev = funds.get("leverage") or 0
    notional = value_per_price * price
    if lev and float(lev) > 0:
        return notional / float(lev), "formula", "account leverage fallback"
    return notional, "formula", "no leverage - full notional fallback"


def margin_per_lot(account: int, symbol: str, side: str = "BUY",
                   meta: dict | None = None,
                   funds: dict | None = None) -> float:
    """Initial margin for one lot, in the account currency.

    Asks the EA's OrderCalcMargin first; the leverage formula is only the
    fallback when the EA is old/unreachable.
    """
    meta = symbol_meta(account, symbol) if meta is None else meta
    funds = account_funds(account) if funds is None else funds
    return _margin_per_lot_detail(account, symbol, side, meta, funds)[0]


def _floor_step(value: float, step: float) -> float:
    if step is None or step <= 0:
        return max(0.0, float(value))
    try:
        n = math.floor(float(value) / float(step) + 1e-9)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0
    return max(0.0, round(n * float(step), 10))


def full_margin_sizing(account: int, symbol: str, side: str,
                       funds: dict | None = None,
                       meta: dict | None = None,
                       max_positions: int | None = None,
                       safety: float | None = None) -> dict:
    """Choose the largest lot that fits up to `max_positions` positions.

    Free margin is multiplied by a small safety factor, the affordable
    position count is capped (five by default), and the per-position lot is
    floored to the broker step.  This is the single sizing decision used by
    both the panel preview and execution.
    """
    funds = account_funds(account) if funds is None else funds
    meta = symbol_meta(account, symbol) if meta is None else meta
    side = str(side).upper()
    cap = int(FULL_MARGIN_MAX_POSITIONS if max_positions is None
              else max_positions)
    reserve = (FULL_MARGIN_SAFETY if safety is None else float(safety))
    reserve = min(1.0, max(0.0, reserve))
    vmin = _f(meta.get("volume_min")) or 0.01
    vmax = _f(meta.get("volume_max")) or 0.0
    step = _f(meta.get("volume_step")) or vmin or 0.01
    if step <= 0:
        step = 0.01
    per_lot, source, note = _margin_per_lot_detail(
        account, symbol, side, meta, funds)
    free = _f(funds.get("margin_free"))
    out = {
        "account": int(account),
        "symbol": symbol,
        "broker_symbol": meta.get("broker_symbol", symbol),
        "side": side,
        "known": bool(funds.get("known")) and per_lot > 0
                 and free is not None and free > 0,
        "free_margin": free,
        "equity": funds.get("equity"),
        "balance": funds.get("balance"),
        "leverage": funds.get("leverage"),
        "currency": funds.get("currency", ""),
        "margin_per_lot": round(per_lot, 2) if per_lot else 0.0,
        "margin_source": source,
        "margin_note": note,
        "max_positions": cap,
        "safety": reserve,
        "volume_min": vmin,
        "volume_step": step,
        "volume_max": vmax,
        "positions": 0,
        "lot": 0.0,
        "margin_per_position": 0.0,
        "margin_total": 0.0,
        "reserve": None,
    }
    if not out["known"] or per_lot <= 0 or vmin <= 0:
        return out
    margin_min = per_lot * vmin
    budget = free * reserve
    count = min(cap, max(0, int(math.floor(budget / margin_min + 1e-9))))
    if count <= 0:
        return out
    lot = _floor_step(budget / (count * per_lot), step)
    if vmax > 0:
        lot = min(lot, vmax)
    if lot < vmin - 1e-9:
        return out
    total = per_lot * lot * count
    out.update({
        "positions": count,
        "lot": round(lot, 10),
        "margin_per_position": round(per_lot * lot, 2),
        "margin_total": round(total, 2),
        "reserve": round(free - total, 2),
    })
    return out


def estimate_positions(account: int, symbol: str, side: str, lot: float,
                       funds: dict | None = None,
                       meta: dict | None = None) -> dict:
    """Preview fixed-lot sizing and the auto full-margin plan."""
    funds = account_funds(account) if funds is None else funds
    meta = symbol_meta(account, symbol) if meta is None else meta
    lot = float(lot)
    per_lot, source, note = _margin_per_lot_detail(
        account, symbol, side, meta, funds)
    per_pos = per_lot * lot
    free = funds.get("margin_free")
    out = {
        "account": int(account),
        "symbol": symbol,
        "broker_symbol": meta.get("broker_symbol", symbol),
        "side": str(side).upper(),
        "lot": lot,
        "known": bool(funds.get("known")) and per_pos > 0,
        "free_margin": free,
        "equity": funds.get("equity"),
        "balance": funds.get("balance"),
        "leverage": funds.get("leverage"),
        "currency": funds.get("currency", ""),
        "margin_per_lot": round(per_lot, 2) if per_lot else 0.0,
        "margin_per_position": round(per_pos, 2) if per_pos else 0.0,
        "margin_source": source,
        "margin_note": note,
        "positions": 0,
        "max_positions": FULL_MARGIN_MAX_POSITIONS,
        "full_margin": full_margin_sizing(account, symbol, side,
                                          funds=funds, meta=meta),
    }
    if free is not None and free > 0 and per_pos > 0:
        out["positions"] = min(FULL_MARGIN_MAX_POSITIONS,
                               max(0, int(free / per_pos)))
    return out


def _book_count(account: int, symbol: str) -> int | None:
    """This module's open positions on (account, symbol), or None if unknown.

    Counted by magic so a position another module opened on the same symbol
    is never mistaken for one of ours.  An unreadable feed reads as None.
    """
    from monitor import read_positions
    from spot import read_accounts, resolve_symbol
    try:
        login = str(read_accounts().get(int(account), {}).get("login", "") or "")
        if not login:
            return None
        rows = read_positions(int(account))
    except Exception:
        return None
    try:
        broker = resolve_symbol(symbol, int(account))
    except Exception:
        broker = symbol
    names_up = {str(symbol).upper(), str(broker).upper()}
    count = 0
    for row in rows:
        if str(row.get("symbol", "")).upper() not in names_up:
            continue
        magic = str(row.get("magic", "")).strip()
        if magic not in ("", str(MARKET_MAGIC)):
            continue
        count += 1
    return count


def _unreported(results) -> int:
    """Results the terminal never answered (channel loss), not broker rejects.

    A broker rejection carries a retcode and is final; a missing answer means
    the order may still have filled, so only those justify a book check.
    """
    return sum(1 for ok, detail in results
               if not ok and "retcode" not in str(detail).lower())


def _reconcile(account: int, symbol: str, before: int | None, opened: int,
               requested: int, timeout: float | None = None) -> int:
    """Raise `opened` to what the broker book actually holds.

    Order results arrive asynchronously, so a batch can time out while its
    fills land anyway.  The book can only ever ADD to the reported count and
    is capped by what was requested, so a veiled/unknown feed can never
    invent positions - it just falls back to the acks.
    """
    if before is None or opened >= requested:
        return opened
    deadline = time.monotonic() + max(0.0, RECONCILE_TIMEOUT if timeout is None
                                       else timeout)
    while True:
        now = _book_count(int(account), symbol)
        if now is not None and now - before > opened:
            return min(int(requested), int(now - before))
        if time.monotonic() >= deadline:
            return opened
        time.sleep(0.05)


def _wave(account: int, symbol: str, side: str, lot: float, count: int,
          timeout: float) -> tuple[list, float]:
    from executor import sender_for
    from spot import resolve_symbol

    broker_sym = resolve_symbol(symbol, int(account))
    volume = f"{float(lot):.8f}".rstrip("0").rstrip(".") or "0"
    command = ("OPEN", broker_sym, str(side).upper(), volume,
               "0", "0", str(MARKET_MAGIC), MARKET_COMMENT)
    t0 = time.perf_counter()
    results = list(sender_for(int(account)).send_batch(
        *([command] * int(count)), timeout=timeout))
    return results, (time.perf_counter() - t0) * 1000.0


def _result_from(options: dict, results: list[tuple[bool, str]],
                 elapsed: float, requested: int,
                 reason: str = "") -> dict:
    tickets: list[str] = []
    errors: list[str] = []
    opened = 0
    for ok, detail in results:
        if ok:
            opened += 1
            parts = str(detail).split("|")
            if len(parts) > 1 and parts[1]:
                tickets.append(parts[1])
        else:
            errors.append(str(detail))
    not_enough = any(any(h in err.lower() for h in _NOT_ENOUGH)
                     for err in errors)
    out = dict(options)
    out.update({
        "requested": int(requested),
        "opened": opened,
        "rejected": len(errors),
        "tickets": tickets,
        "ms": round(elapsed, 1),
        "errors": errors[:8],
        "not_enough_money": not_enough,
        "reason": reason,
        "recovered": 0,
    })
    return out


def _detail(out: dict) -> str:
    side = out.get("side", "?")
    symbol = out.get("symbol", "?")
    lot = float(out.get("lot") or 0)
    opened = int(out.get("opened") or 0)
    mode = out.get("mode", "orders")
    note = (f" ({out.get('recovered')} confirmed by the position book - "
            f"broker ack lost)" if out.get("recovered") else "")
    if mode == "full_margin":
        base = (f"FULL MARGIN {side} {symbol} - {opened}/"
                f"{out.get('requested', 0)} position(s) opened at {lot:g} lot")
        reason = str(out.get("reason") or "")
        if reason == "filled":
            return base + f" (auto-sized, max {FULL_MARGIN_MAX_POSITIONS}){note}"
        if reason == "not enough money":
            return (base + " - broker rejected part of the batch (not enough "
                    f"money){note}")
        if reason == "deadline":
            return base + f" - stopped at the execution deadline{note}"
        if reason == "cancelled":
            return base + " - cancelled before entry"
        if out.get("rejected"):
            return base + f"; {out['rejected']} rejected ({out.get('errors')[:1]}){note}"
        return base + (f" - {reason}" if reason else " (auto-sized)") + note
    base = f"{side} {symbol} - {opened}/{out.get('requested')} position(s) filled at {lot:g} lot"
    if out.get("rejected"):
        return base + f"; first rejection: {out.get('errors')[:1]}{note}"
    return base + note


def place_market(account: int, symbol: str, side: str, lot: float,
                 count: int, timeout: float = 20.0) -> dict:
    """Open `count` market positions of one side in concurrent waves."""
    side = str(side).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    count = int(count)
    if not 1 <= count <= MAX_POSITIONS:
        raise ValueError(f"positions must be 1..{MAX_POSITIONS}")
    lot = float(lot)
    if not 0 < lot <= 100:
        raise ValueError("lot out of range")
    from spot import resolve_symbol
    broker = resolve_symbol(symbol, int(account))
    opts = {"account": int(account), "symbol": symbol,
            "broker_symbol": broker, "side": side, "lot": lot,
            "mode": "orders"}
    opened = 0
    tickets: list[str] = []
    errors: list[str] = []
    t0 = time.perf_counter()
    reason = ""
    recovered = 0
    while opened < count:
        want = min(MARKET_BATCH, count - opened)
        before = _book_count(int(account), symbol)
        results, _ms = _wave(account, symbol, side, lot, want, timeout)
        wave = _result_from(opts, results, 0.0, want)
        got = wave["opened"]
        if got < want and _unreported(results) and before is not None:
            # Lost acks: believe the book.  Without this the next wave would
            # re-open positions that are already live (duplicates), and a
            # slow terminal would look like a failed entry.
            checked = _reconcile(account, symbol, before, got, want)
            if checked > got:
                recovered += checked - got
                got = checked
        opened += got
        tickets.extend(wave["tickets"])
        errors.extend(wave["errors"])
        if got < want:
            reason = ("not enough money" if wave["not_enough_money"]
                      else (wave["errors"][0] if wave["errors"]
                            else "partial fill"))
            break
    elapsed = (time.perf_counter() - t0) * 1000.0
    out = dict(opts)
    out.update({
        "requested": count,
        "opened": opened,
        "rejected": len(errors),
        "tickets": tickets,
        "errors": errors[:8],
        "ms": round(elapsed, 1),
        "not_enough_money": any(any(h in e.lower() for h in _NOT_ENOUGH)
                                for e in errors),
        "reason": reason,
        "recovered": recovered,
    })
    out["detail"] = _detail(out)
    if opened == 0 and errors:
        raise ValueError(out["detail"])
    return out


def place_full_margin(account: int, symbol: str, side: str, lot: float,
                      timeout: float = 20.0,
                      deadline: float | None = None,
                      cancel=None) -> dict:
    """Auto-size to at most five positions, then send one concurrent batch.

    The `lot` argument is accepted for call compatibility but is not used:
    sizing always comes from the current free margin and the broker's
    margin rate.  No open-until-refused loop is run, so no avoidable
    rejected orders and no long tail of small positions.
    """
    side = str(side).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    from spot import resolve_symbol
    broker = resolve_symbol(symbol, int(account))
    sizing = full_margin_sizing(account, symbol, side)
    count = int(sizing.get("positions") or 0)
    chosen = float(sizing.get("lot") or 0.0)
    if not sizing.get("known"):
        raise ValueError("free margin unavailable - cannot auto-size")
    if count <= 0 or chosen <= 0:
        raise ValueError("not enough free margin for the broker minimum lot")
    opts = {"account": int(account), "symbol": symbol,
            "broker_symbol": broker, "side": side, "lot": chosen,
            "mode": "full_margin", "requested": count,
            "margin_per_lot": sizing.get("margin_per_lot"),
            "margin_per_position": sizing.get("margin_per_position"),
            "margin_total": sizing.get("margin_total"),
            "free_margin": sizing.get("free_margin"),
            "safety": sizing.get("safety"),
            "margin_source": sizing.get("margin_source"),
            "margin_note": sizing.get("margin_note")}
    reason = ""
    if cancel is not None and cancel.is_set():
        reason = "cancelled"
    if not reason and deadline is not None and time.monotonic() >= deadline:
        reason = "deadline"
    results: list[tuple[bool, str]] = []
    elapsed = 0.0
    before = None
    if not reason:
        wave_timeout = timeout
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                reason = "deadline"
            else:
                wave_timeout = max(0.5, min(float(timeout), left))
        if not reason:
            before = _book_count(int(account), symbol)
            results, elapsed = _wave(account, symbol, side, chosen, count,
                                     wave_timeout)
    if reason:
        out = dict(opts)
        out.update({"opened": 0, "rejected": 0, "tickets": [],
                    "errors": [], "ms": 0.0, "not_enough_money": False,
                    "reason": reason, "recovered": 0})
    else:
        out = _result_from(opts, results, elapsed, count)
        out["reason"] = reason
        out["recovered"] = 0
        if out["opened"] < count and _unreported(results) and before is not None:
            # A sized batch is all-or-nothing in intent, but fills are
            # asynchronous: some acks can be missing while positions stand.
            # Count what the book holds so 4-of-5 (or a slow terminal) is a
            # success with 4 positions, not a phantom "nothing opened".
            budget = RECONCILE_TIMEOUT
            if deadline is not None:
                budget = max(0.0, min(budget, deadline - time.monotonic()))
            checked = _reconcile(account, symbol, before, out["opened"], count,
                                 timeout=budget)
            if checked > out["opened"]:
                out["recovered"] = checked - out["opened"]
                out["opened"] = checked
        if out["opened"] < count:
            # A short basket is a normal outcome (margin moved between
            # sizing and fill, one leg refused).  Nothing here waits for all
            # of them: whatever opened is kept, reported and closed.
            out["reason"] = "not enough money" if out["not_enough_money"] \
                else (out["errors"][0] if out["errors"] else "partial fill")
        elif count:
            out["reason"] = "filled"
    out["detail"] = _detail(out)
    if out["opened"] == 0 and out["errors"]:
        raise ValueError(out["detail"])
    return out
