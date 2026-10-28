#!/usr/bin/env python3.12

"""MarketExe - concurrent market orders and full-margin sizing.

The news module trades scheduled releases with plain market orders now:
one direction per account, either a fixed number of positions or as many
as the account's free margin will hold.  A wave of OPEN commands is
written before the EA's next drain, so every fill in that wave is
flighted concurrently instead of one round trip per position.

Full margin does not trust a sizing formula as the final word.  It opens
market orders in waves and keeps going until the broker itself rejects
one with "not enough money" (retcode 10019) - exactly what happens when
a desk clicks buy until the platform refuses.  The estimate exposed to
the panel is only there to preview the number of positions; the broker
remains the authority.

Only market orders are used here: no pending stops, no limits, no SL/TP
brackets.
"""

from __future__ import annotations

import time

from config import setup_logging

log = setup_logging(__name__)

MARKET_MAGIC = 777004
MARKET_COMMENT = "news"
# One wave stays below the EA's ASYNC_MAX (64) so no open request is aged
# out of the async tracking table before its result is reported.
MARKET_BATCH = 50
# Positions per wave for the estimate shown in the panel.  Execution still
# probes until the broker refuses, so this only guards runaway loops.
FULL_MARGIN_MAX_POSITIONS = 20000
MAX_POSITIONS = 500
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


def estimate_positions(account: int, symbol: str, side: str, lot: float,
                       funds: dict | None = None,
                       meta: dict | None = None) -> dict:
    """Preview how many `lot`-sized positions fit in free margin."""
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
    }
    if free is not None and free > 0 and per_pos > 0:
        out["positions"] = max(0, int(free / per_pos))
    return out


def _wave(account: int, symbol: str, side: str, lot: float, count: int,
          timeout: float) -> tuple[list, float]:
    from executor import sender_for
    from spot import resolve_symbol

    broker_sym = resolve_symbol(symbol, int(account))
    command = ("OPEN", broker_sym, str(side).upper(), f"{float(lot):.2f}",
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
    })
    return out


def _detail(out: dict) -> str:
    side = out.get("side", "?")
    symbol = out.get("symbol", "?")
    lot = float(out.get("lot") or 0)
    opened = int(out.get("opened") or 0)
    mode = out.get("mode", "orders")
    if mode == "full_margin":
        base = (f"FULL MARGIN {side} {symbol} - {opened} position(s) opened "
                f"at {lot:g} lot")
        if out.get("not_enough_money"):
            return base + " until the broker refused (not enough money)"
        if out.get("reason") == "deadline":
            return base + " - stopped at the execution deadline"
        if out.get("reason") == "safety cap":
            return base + " - stopped at the safety cap"
        if out.get("rejected"):
            return base + f"; {out['rejected']} rejected ({out.get('errors')[:1]})"
        return base + " until the broker refused"
    base = f"{side} {symbol} - {opened}/{out.get('requested')} position(s) filled at {lot:g} lot"
    if out.get("rejected"):
        return base + f"; first rejection: {out.get('errors')[:1]}"
    return base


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
    while opened < count:
        want = min(MARKET_BATCH, count - opened)
        results, _ms = _wave(account, symbol, side, lot, want, timeout)
        wave = _result_from(opts, results, 0.0, want)
        opened += wave["opened"]
        tickets.extend(wave["tickets"])
        errors.extend(wave["errors"])
        if wave["opened"] < want:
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
    })
    out["detail"] = _detail(out)
    if opened == 0 and errors:
        raise ValueError(out["detail"])
    return out


def place_full_margin(account: int, symbol: str, side: str, lot: float,
                      timeout: float = 20.0,
                      deadline: float | None = None,
                      cancel=None) -> dict:
    """Open the chosen side until the broker reports not enough money.

    `deadline` is a time.monotonic() value: no new wave starts after it,
    so the news closer always gets the last word.
    """
    side = str(side).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    lot = float(lot)
    if not 0 < lot <= 100:
        raise ValueError("lot out of range")
    from spot import resolve_symbol
    broker = resolve_symbol(symbol, int(account))
    opts = {"account": int(account), "symbol": symbol,
            "broker_symbol": broker, "side": side, "lot": lot,
            "mode": "full_margin"}
    opened = 0
    tickets: list[str] = []
    errors: list[str] = []
    reason = ""
    t0 = time.perf_counter()
    while opened < FULL_MARGIN_MAX_POSITIONS:
        if cancel is not None and cancel.is_set():
            reason = "cancelled"
            break
        if deadline is not None and time.monotonic() >= deadline:
            reason = "deadline"
            break
        funds = account_funds(account)
        free = funds.get("margin_free")
        per_pos = 0.0
        if funds.get("known") and free is not None:
            per_lot = margin_per_lot(account, symbol, side)
            per_pos = per_lot * lot
        want = MARKET_BATCH
        if per_pos > 0 and free is not None and free > 0:
            fit = max(0, int(free / per_pos))
            want = max(1, min(MARKET_BATCH, fit))
        remaining = FULL_MARGIN_MAX_POSITIONS - opened
        want = max(1, min(want, remaining))
        wave_timeout = timeout
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                reason = "deadline"
                break
            wave_timeout = max(0.5, min(float(timeout), left))
        results, _ms = _wave(account, symbol, side, lot, want, wave_timeout)
        wave = _result_from(opts, results, 0.0, want)
        opened += wave["opened"]
        tickets.extend(wave["tickets"])
        errors.extend(wave["errors"])
        if wave["not_enough_money"]:
            reason = "not enough money"
            break
        if wave["opened"] < want:
            reason = (wave["errors"][0] if wave["errors"] else "partial fill")
            break
    if not reason and opened >= FULL_MARGIN_MAX_POSITIONS:
        reason = "safety cap"
    elapsed = (time.perf_counter() - t0) * 1000.0
    out = dict(opts)
    out.update({
        "requested": opened,
        "opened": opened,
        "rejected": len(errors),
        "tickets": tickets,
        "errors": errors[:8],
        "ms": round(elapsed, 1),
        "not_enough_money": any(any(h in e.lower() for h in _NOT_ENOUGH)
                                for e in errors),
        "reason": reason,
    })
    out["detail"] = _detail(out)
    if opened == 0 and errors:
        raise ValueError(out["detail"])
    return out
