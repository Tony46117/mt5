#!/usr/bin/env python3.12

"""MarketExe - concurrent market orders and full-margin sizing.

The news module trades scheduled releases with plain market orders now:
one direction per account, either a fixed number of positions or as many
as the account's free margin will hold.  A wave of OPEN commands is
written before the EA's next drain, so every fill in that wave is
flighted concurrently instead of one round trip per position.

Full margin spends the whole free margin (less a small safety reserve)
across several large step-aligned positions instead of one outsized
one or a handful that leave margin unspent.
It floors the affordable TOTAL lots to the broker step, spreads that
total as evenly as the step permits and hands the step remainder to the
first positions, so the basket adds up to the full margin instead of
losing one step per position to independent rounding.  Lots are sent
biggest-first so the large positions win any margin race and the tiny
top-ups are the only orders that can be refused.  Whatever the
safety factor and the step rounding still leave over (or a basket the
broker partly refused) is spent on SMALLER positions in the same second:
they are folded into the same concurrent batch, so a fully-utilised
margin costs no extra round trip and no serial open-until-rejected
probing.  One batch of at most `MARKET_BATCH` OPEN commands is sent, so
execution and the mandatory T+21 s close both stay well inside the
twenty-six-second news window.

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
# Full margin is spread over several large positions: splitting the
# affordable TOTAL lots (rather than flooring a fixed handful of large
# ones) is what makes the basket add up to the whole free margin.  Five
# keeps each position big and the batch fast; more than that only shrinks
# every order towards the broker minimum.
FULL_MARGIN_MAX_POSITIONS = 5
# The margin the sizing leaves unspent (safety factor + step rounding) is
# spent on at most this many SMALLER positions, added to the same batch.
FULL_MARGIN_TOPUP_MAX = 5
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


def _formula_units_known(meta: dict, funds: dict) -> bool:
    """True when the leverage formula's notional is in account currency.

    `_value_per_price` prefers the broker's tick economics, which are quoted
    in the account's own currency; only when those are missing does it fall
    back to contract_size, a notional in the SYMBOL's margin currency (USD
    for XAUUSD).  Dividing that by the account leverage gives a margin in
    USD, so on a KES account the result was read as 129x too small: 212
    lots of gold from 216,369 KES instead of 0.8 (2026-11-10).
    """
    tick_value = _f(meta.get("tick_value")) or 0.0
    tick_size = _f(meta.get("tick_size")) or 0.0
    if tick_value > 0 and tick_size > 0:
        return True
    acc = str((funds or {}).get("currency", "") or "").strip().upper()
    sym = str(meta.get("currency") or meta.get("margin_currency")
              or "USD").strip().upper()
    return not acc or acc == sym


# The account (and currency) a cached rate was measured on.  A terminal that
# switches accounts - cent <-> KES demo <-> USD live - leaves the previous
# rate in the 60 s cache, and applying it to the NEW account's free margin is
# what sized a 0.14-lot gold basket as 40+ lots per position on 2026-11-10.
# A rate is only usable on the login it was measured for, in that account's
# own currency.
_broker_margin_ccy: dict[tuple, str] = {}


def _margin_cache_key(account: int, broker_symbol: str, side: str,
                      funds: dict | None = None) -> tuple:
    return (int(account), str((funds or {}).get("login", "") or ""),
            str(broker_symbol), str(side).upper())


def _broker_margin_rate(account: int, broker_symbol: str, side: str,
                        meta: dict, funds: dict | None = None,
                        ) -> tuple[float, str] | None:
    """Initial-margin rate from the EA's OrderCalcMargin, cached briefly.

    The rate multiplies `price * value_per_price` to give margin in the
    account currency.  It captures broker-specific symbol margins (HFM's
    cent EURUSD is 1:400 while its standard EURUSD is ~1:30) that a single
    account-leverage formula cannot.  Old EAs answer "unknown cmd" and the
    formula remains the fallback.
    """
    key = _margin_cache_key(account, broker_symbol, side, funds)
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
        # The ack carries the currency the margin is quoted in.  After a
        # terminal switch that is NOT this account's currency, and dividing
        # a KES balance by a USD/USC margin is a 100x mis-size.
        ack_ccy = str(parts[3]).strip().upper() if len(parts) > 3 else ""
        want_ccy = str((funds or {}).get("currency", "") or "").strip().upper()
        if ack_ccy and want_ccy and ack_ccy != want_ccy:
            log.warning(f"marketexe: account {account} is {want_ccy} but the "
                        f"broker answered margin in {ack_ccy} - ignoring "
                        f"that rate (stale after an account switch)")
            _broker_margin_ccy[key] = ack_ccy
            _broker_margin_cache.pop(key, None)
            return None
        _broker_margin_ccy.pop(key, None)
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


# Sizing inputs (symbol economics + account funds) read a few seconds before
# the entry, so the fire itself is arithmetic and one write instead of a
# catalogue parse plus a broker round trip.  Deliberately short-lived: the
# fire may size from these numbers, but never from an old balance.
_PREWARM_TTL = 20.0
_prewarm: dict[int, tuple[float, dict, dict]] = {}


def prewarm_sizing(account: int, symbol: str, side: str = "BUY") -> bool:
    """Read everything full-margin sizing needs, a few seconds early.

    Called WARM_LEAD_S before an entry: at the fire the same numbers are a
    cache hit, so the OPEN batch leaves on time instead of after a catalogue
    parse and an OrderCalcMargin round trip.  Measured live on a 5-position
    full-margin basket, doing that work at the deadline put the entry 1.4 s
    past the time the operator set.
    """
    try:
        account = int(account)
        meta = symbol_meta(account, symbol)
        funds = account_funds(account)
        if not meta or not funds.get("known"):
            return False
        _prewarm[account] = (time.monotonic(), meta, funds)
        _broker_margin_rate(account,
                            str(meta.get("broker_symbol") or symbol),
                            str(side).upper(), meta, funds)
        return True
    except Exception as exc:
        log.debug(f"marketexe: prewarm failed: {exc}")
        return False


def _prewarmed(account: int, symbol: str) -> tuple[dict, dict] | None:
    hit = _prewarm.get(int(account))
    if not hit:
        return None
    ts, meta, funds = hit
    if time.monotonic() - ts > _PREWARM_TTL:
        return None
    if str(meta.get("symbol", "")).upper() != str(symbol).upper():
        return None
    return dict(meta), dict(funds)


def _margin_per_lot_detail(account: int, symbol: str, side: str,
                           meta: dict, funds: dict) -> tuple[float, str, str]:
    price = _f(meta.get("ask" if str(side).upper() == "BUY" else "bid"))
    if price is None or price <= 0:
        price = _f(meta.get("bid")) or _f(meta.get("ask")) or 0.0
    value_per_price = _value_per_price(meta)
    if value_per_price <= 0 or price <= 0:
        return 0.0, "none", "no price or tick economics"
    broker = str(meta.get("broker_symbol") or symbol)
    exact = _broker_margin_rate(account, broker, side, meta, funds)
    if exact:
        return value_per_price * price * exact[0], "broker", exact[1]
    # The broker answered, but in a currency this account is not in.  The
    # leverage formula below would divide this account's free margin by a
    # notional in that other currency - the same 100x error.  Refuse instead
    # of sizing blind on a live account.
    other = _broker_margin_ccy.get(_margin_cache_key(account, broker, side, funds))
    if other:
        return 0.0, "none", (f"broker margin is quoted in {other} but the "
                             f"account is {funds.get('currency') or '?'} - no "
                             f"FX conversion, refusing to size blind")
    if not _formula_units_known(meta, funds):
        return 0.0, "none", (
            f"no broker margin rate for {broker} and the contract-size "
            f"formula is not in {funds.get('currency') or 'this currency'} "
            f"- refusing to size blind")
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


def warm_margin(account: int, symbol: str, side: str = "BUY") -> bool:
    """Fill the broker margin-rate cache for an entry that is about to fire.

    The FIRST MARGIN round trip costs up to the EA timeout (1.5 s).  Paid
    inside a news window it delays the OPEN batch itself, because sizing
    runs before the wave is written.  Called a few seconds early, the
    sizing at fire time is a cache hit and the batch goes out immediately.
    """
    try:
        meta = symbol_meta(int(account), symbol)
        broker = str(meta.get("broker_symbol") or symbol)
        funds = account_funds(int(account))
        return _broker_margin_rate(int(account), broker, side, meta,
                                   funds) is not None
    except Exception as exc:
        log.debug(f"marketexe: margin warm-up failed: {exc}")
        return False


def _floor_step(value: float, step: float) -> float:
    if step is None or step <= 0:
        return max(0.0, float(value))
    try:
        n = math.floor(float(value) / float(step) + 1e-9)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0
    return max(0.0, round(n * float(step), 10))


def _ceil_step(value: float, step: float) -> float:
    """Smallest step multiple that is >= `value` (the broker's real minimum)."""
    if step is None or step <= 0:
        return max(0.0, float(value))
    try:
        n = math.ceil(float(value) / float(step) - 1e-9)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0
    return max(0.0, round(n * float(step), 10))


def _unit_lot(vmin: float, step: float) -> float:
    """Smallest positive lot the broker will actually accept.

    A lot must be a multiple of the step AND at least the broker minimum,
    so a symbol with step 0.1 and min 0.01 trades 0.1, not 0.01.
    """
    step = float(step) if step and step > 0 else (float(vmin) if vmin else 0.01)
    vmin = float(vmin) if vmin and vmin > 0 else step
    return max(_ceil_step(vmin, step), step)


def _split_lots(total: float, unit: float, step: float, vmax: float,
                cap: int) -> list[float]:
    """Split `total` tradable lots into up to `cap` step-aligned positions.

    The lots sum to `total` exactly (the step remainder is handed to the
    first positions one step at a time), so splitting never leaves a
    step-sized hole in free margin the way flooring each of a fixed few
    positions does.  Every lot is at least `unit` and at most `vmax`, and
    the result is sorted biggest-first so the large positions reach the
    broker before the small ones.
    """
    total = _floor_step(float(total), step)
    if total <= 0 or unit <= 0 or cap <= 0 or total < unit - 1e-9:
        return []
    max_n = int(math.floor(total / unit + 1e-9))
    n = max(1, min(int(cap), max_n))
    if vmax and vmax > 0:
        # A total larger than cap * vmax cannot be spent without more
        # positions; use as many as the cap allows instead of silently
        # over-sizing one position past the broker maximum.
        need = int(math.ceil(total / vmax - 1e-9))
        n = min(max_n, max(n, min(int(cap), need)))
    base = _floor_step(total / n, step)
    if base < unit - 1e-9:
        base = unit
    lots = [round(base, 10)] * n
    rem = int(round((total - base * n) / step))
    for i in range(min(max(0, rem), n)):
        lots[i] = round(lots[i] + step, 10)
    if vmax and vmax > 0:
        lots = [round(min(l, vmax), 10) for l in lots]
    # Biggest first: the batch is processed in order, so if the broker's
    # margin check runs out part-way the large positions are already in and
    # the smallest (top-up) orders are the ones that can be refused.
    lots.sort(reverse=True)
    return lots


def _lots_txt(lots) -> str:
    """Compact size range for a basket: '0.06' or '0.04-0.05'."""
    vals = sorted({round(float(l), 10) for l in lots or [] if float(l) > 0})
    if not vals:
        return "?"
    if len(vals) == 1:
        return f"{vals[0]:g}"
    return f"{vals[0]:g}-{vals[-1]:g}"


def _drain_lots(residual: float, per_lot: float, vmin: float, vmax: float,
                step: float, cap: int) -> list[float]:
    """Smaller step-aligned lots that spend `residual` margin.

    At most `cap` positions, each at least the broker's tradable minimum
    (`vmin` is the step-aligned unit from `_unit_lot`) and never more than
    the step allows, split as evenly as the broker's step permits.  The
    step-rounded dust is given back to as many of them as still fit, so
    the leftover of the sizing decision is spent instead of sitting in
    free margin.  Used both for the top-up that travels in the first batch
    and for the second wave after a short basket.
    """
    if residual <= 0 or per_lot <= 0 or vmin <= 0 or cap <= 0:
        return []
    if step is None or step <= 0:
        step = vmin
    count = min(int(cap), int(math.floor(residual / (vmin * per_lot) + 1e-9)))
    lot = 0.0
    budget = float(residual)
    while count > 0:
        lot = _floor_step(budget / (count * per_lot), step)
        if vmax > 0:
            lot = min(lot, vmax)
        if lot >= vmin - 1e-9:
            break
        count -= 1
    if count <= 0 or lot <= 0:
        return []
    dust = max(0.0, budget - lot * per_lot * count)
    lots = [round(lot, 10)] * count
    # Hand the step-rounded dust back to as many positions as still fit.
    extra = min(count, int(math.floor(dust / (step * per_lot) + 1e-9)))
    bumped = round(lot + step, 10)
    if extra > 0 and (vmax <= 0 or bumped <= vmax):
        for i in range(extra):
            lots[i] = bumped
    lots.sort(reverse=True)
    return lots


def full_margin_sizing(account: int, symbol: str, side: str,
                       funds: dict | None = None,
                       meta: dict | None = None,
                       max_positions: int | None = None,
                       safety: float | None = None) -> dict:
    """Spend the whole free margin across up to `max_positions` positions.

    Free margin is multiplied by a small safety factor, the affordable
    TOTAL lots are floored to the broker step and split evenly across up
    to `max_positions` step-aligned positions (the remainder goes to the
    first ones), so the basket sums to the full margin.  Whatever the
    safety factor, the step rounding or the broker maximum still leaves
    unspent is sized into smaller top-up positions in the same batch.
    This is the single sizing decision used by both the panel preview and
    execution.
    """
    if funds is None or meta is None:
        warm = _prewarmed(account, symbol)
        if warm:
            # A prewarm taken seconds before a terminal switch belongs to the
            # PREVIOUS account; sizing the new one from it is the same mix-up
            # the currency guard exists for, so the login must still match.
            live_login = str((account_funds(account) or {}).get("login", "") or "")
            warm_login = str((warm[1] or {}).get("login", "") or "")
            if not live_login or live_login == warm_login:
                meta, funds = warm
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
    equity = _f(funds.get("equity"))
    used = _f(funds.get("margin"))
    # The account is "known" when the terminal header was read and the
    # broker reported a positive balance (margin_free can be stale or be
    # 0 on an old SpotDump that has not yet reported it - that does NOT
    # mean the account is unusable: a live equity balance is enough to
    # auto-size a full-margin basket.  Only missing header + no balance
    # is truly unusable.
    known = bool(funds.get("known")) and per_lot > 0
    if known and (free is None
                  or (free <= 0 and (used is None or used <= 0)
                      and equity is not None and equity > 0)):
        # margin_free never arrived - or it still reads 0 on a header that
        # has not reported it yet - while no margin is in use.  That is a
        # FUNDED account: the whole equity is free margin, and reading the
        # 0 as "not enough free margin" refused to size it.
        if equity is not None and equity > 0:
            free = max(0.0, equity - (used or 0.0))
        else:
            lev = funds.get("leverage")
            basis = _f(funds.get("balance"))
            if lev and float(lev) > 0 and basis and basis > 0:
                free = basis / float(lev)
    out = {
        "account": int(account),
        "symbol": symbol,
        "broker_symbol": meta.get("broker_symbol", symbol),
        "side": side,
        "known": known,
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
        "topup_lots": [],
        "topup_positions": 0,
        "topup_margin": 0.0,
        "requested": 0,
        # What the broker's smallest tradable lot costs, and how much of
        # that the account is short: the NO FIT message states both instead
        # of leaving the operator to guess why a funded account refuses.
        "min_lot": 0.0,
        "min_lot_margin": 0.0,
        "shortfall": 0.0,
    }
    if not out["known"] or per_lot <= 0 or vmin <= 0:
        return out
    unit = _unit_lot(vmin, step)
    if unit <= 0:
        return out
    out["min_lot"] = round(unit, 10)
    out["min_lot_margin"] = round(per_lot * unit, 2)
    if free is not None:
        out["shortfall"] = round(max(0.0, per_lot * unit - free), 2)
    budget = free * reserve
    total_lots = _floor_step(budget / per_lot, step)
    # The safety factor must never be the reason the broker minimum does
    # not fit: if the full free margin covers one unit, take it.
    if total_lots < unit - 1e-9 and free >= per_lot * unit - 1e-9:
        total_lots = unit
    primary = _split_lots(total_lots, unit, step, vmax, cap)
    if not primary:
        return out
    total = per_lot * sum(primary)
    # Spend what the safety factor and the step rounding left over on
    # SMALLER positions in the same batch.  The true leftover is used here
    # (the safety factor already shaped the bulk of the basket), which is
    # what lifts a basket that stopped one step short up to the full
    # margin.  If price moves, only these last small orders can be refused
    # - the basket keeps whatever opened.
    topup = _drain_lots(max(0.0, free - total), per_lot, unit,
                        vmax, step, FULL_MARGIN_TOPUP_MAX)
    out.update({
        "positions": len(primary),
        "lot": round(max(primary), 10),
        "lot_min": round(min(primary), 10),
        "lots": [round(l, 10) for l in primary],
        "total_lot": round(sum(primary) + sum(topup), 10),
        "margin_per_position": round(total / len(primary), 2),
        "margin_total": round(total, 2),
        "reserve": round(free - total - sum(topup) * per_lot, 2),
        "topup_lots": topup,
        "topup_positions": len(topup),
        "topup_margin": round(sum(topup) * per_lot, 2),
        "requested": len(primary) + len(topup),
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


def _open_command(account: int, symbol: str, side: str,
                  lot: float) -> tuple[str, ...]:
    from spot import resolve_symbol
    broker_sym = resolve_symbol(symbol, int(account))
    volume = f"{float(lot):.8f}".rstrip("0").rstrip(".") or "0"
    return ("OPEN", broker_sym, str(side).upper(), volume,
            "0", "0", str(MARKET_MAGIC), MARKET_COMMENT)


def _wave_lots(account: int, symbol: str, side: str, lots, timeout: float
               ) -> tuple[list, float]:
    """One concurrent wave: every entry of `lots` is one OPEN command.

    Every command file is written before the EA's next drain, so a mixed
    basket (large full-margin positions plus smaller top-ups) reaches the
    broker in the same tick - the extra positions cost no extra round
    trip.
    """
    from executor import sender_for

    commands = [_open_command(account, symbol, side, lot) for lot in lots]
    t0 = time.perf_counter()
    results = list(sender_for(int(account)).send_batch(*commands,
                                                      timeout=timeout))
    return results, (time.perf_counter() - t0) * 1000.0


def _wave(account: int, symbol: str, side: str, lot: float, count: int,
          timeout: float) -> tuple[list, float]:
    return _wave_lots(account, symbol, side, [float(lot)] * int(count),
                      timeout)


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


def _topup_txt(out: dict) -> str:
    top = out.get("topup") or {}
    req, got = int(top.get("requested") or 0), int(top.get("opened") or 0)
    if req <= 0:
        return ""
    sizes: list[str] = []
    for raw in top.get("lots") or []:
        txt = f"{float(raw):g}"
        if txt not in sizes:
            sizes.append(txt)
    txt = " + ".join(sizes) if sizes else "smaller"
    if got <= 0:
        return f", smaller top-up {got}/{req} ({txt}) refused"
    return (f" + {got} smaller top-up position{'' if got == 1 else 's'} "
            f"at {txt} lot")


def _detail(out: dict) -> str:
    side = out.get("side", "?")
    symbol = out.get("symbol", "?")
    lot = float(out.get("lot") or 0)
    opened = int(out.get("opened") or 0)
    mode = out.get("mode", "orders")
    note = (f" ({out.get('recovered')} confirmed by the position book - "
            f"broker ack lost)" if out.get("recovered") else "")
    if mode == "full_margin":
        size_txt = _lots_txt(out.get("position_lots") or [lot])
        base = (f"FULL MARGIN {side} {symbol} - {opened}/"
                f"{out.get('requested', 0)} position(s) opened at "
                f"{size_txt} lot" + _topup_txt(out))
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


def _drain_wave(account: int, symbol: str, side: str, lots: list[float],
                timeout: float, deadline: float | None,
                cancel=None) -> dict:
    """One extra concurrent wave of smaller lots.

    Same batch mechanics as the first wave, bounded by the news deadline
    and by `cancel`; a skipped or refused wave never disturbs what the
    sized basket already reported.
    """
    out = {"requested": 0, "opened": 0, "rejected": 0, "lots": [],
           "tickets": [], "errors": [], "ms": 0.0, "recovered": 0}
    if not lots or (cancel is not None and cancel.is_set()):
        return out
    to = float(timeout)
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0.05:
            return out
        # Clamp to the remaining news window instead of a 0.5 s floor: the
        # floor could push an extra wave past the closer's deadline.
        to = max(0.15, min(to, left))
    before = _book_count(int(account), symbol)
    results, ms = _wave_lots(account, symbol, side, lots, to)
    opened = 0
    for ok, detail in results:
        if ok:
            opened += 1
            parts = str(detail).split("|")
            out["tickets"].append(parts[1] if len(parts) > 1 and parts[1]
                                  else str(detail))
        else:
            out["errors"].append(str(detail))
    if opened < len(lots) and _unreported(results) and before is not None:
        budget = RECONCILE_TIMEOUT
        if deadline is not None:
            budget = max(0.0, min(budget, deadline - time.monotonic()))
        checked = _reconcile(account, symbol, before, opened, len(lots),
                             timeout=budget)
        if checked > opened:
            out["recovered"] = checked - opened
            opened = checked
    out.update({"requested": len(lots), "opened": opened,
                "rejected": len(lots) - opened,
                "lots": [round(l, 10) for l in lots],
                "errors": out["errors"][:8], "ms": round(ms, 1)})
    return out


def place_full_margin(account: int, symbol: str, side: str, lot: float,
                      timeout: float = 20.0,
                      deadline: float | None = None,
                      cancel=None) -> dict:
    """Split the whole free margin across several large positions in one batch.

    The sized basket is `sizing["lots"]`: up to `FULL_MARGIN_MAX_POSITIONS`
    step-aligned positions, biggest first, that together add up to the
    affordable total.  Whatever the safety factor and the step rounding
    leave unspent is spent on smaller positions (at most
    `FULL_MARGIN_TOPUP_MAX` of them) at the END of that same batch, so the
    margin is fully utilised with no extra round trip and the large
    positions are the ones that get in even if margin runs tight.
    If the broker still takes less than the plan - the usual outcome of a
    price move between sizing and fill - one more wave of smaller lots
    follows, sized from what the broker actually took and bounded by the
    news deadline.  This is not an open-until-rejected loop: at most two
    waves are ever sent.

    The `lot` argument is accepted for call compatibility but is not used:
    sizing always comes from the current free margin and the broker's
    margin rate.
    """
    side = str(side).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    from spot import resolve_symbol
    broker = resolve_symbol(symbol, int(account))
    sizing = full_margin_sizing(account, symbol, side)
    if not sizing.get("known"):
        raise ValueError("free margin unavailable - cannot auto-size")
    basket = [float(l) for l in (sizing.get("lots") or [])
              if float(l) > 0]
    if not basket:
        # Compatibility with sizing dicts that predate the split: fall back
        # to the old single-size basket.
        basket = [float(sizing.get("lot") or 0.0)] * int(
            sizing.get("positions") or 0)
        basket = [l for l in basket if l > 0]
    if not basket:
        raise ValueError("not enough free margin for the broker minimum lot")
    count = len(basket)
    chosen = max(basket)
    # The margin the sizing decision leaves over (step rounding plus the
    # safety factor) is spent on SMALLER positions folded into the SAME
    # batch: they reach the broker in the same tick, so a fully-spent
    # margin costs no extra round trip and no extra second.
    topup_lots = [float(l) for l in (sizing.get("topup_lots") or [])
                  if float(l) > 0]
    lots = basket + topup_lots
    opts = {"account": int(account), "symbol": symbol,
            "broker_symbol": broker, "side": side, "lot": chosen,
            "mode": "full_margin", "requested": count,
            "position_lots": [round(l, 10) for l in basket],
            "topup_requested": len(topup_lots),
            "total_requested": len(lots),
            "total_lot": round(sum(lots), 10),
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
    sent_ms = None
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
            # Epoch time the batch is actually written: the entry's real
            # distance from the planned open, before fill latency.
            sent_ms = int(time.time() * 1000)
            results, elapsed = _wave_lots(account, symbol, side, lots,
                                          wave_timeout)
    top = {"requested": len(topup_lots), "opened": 0, "rejected": 0,
           "lots": [round(l, 10) for l in topup_lots], "tickets": [],
           "errors": [], "ms": round(elapsed, 1), "recovered": 0}
    if reason:
        out = dict(opts)
        out.update({"opened": 0, "rejected": 0, "tickets": [],
                    "errors": [], "ms": 0.0, "not_enough_money": False,
                    "reason": reason, "recovered": 0})
    else:
        primary, tail = results[:count], results[count:]
        out = _result_from(opts, primary, elapsed, count)
        out["reason"] = reason
        out["recovered"] = 0
        for ok, detail in tail:
            if ok:
                parts = str(detail).split("|")
                top["tickets"].append(parts[1] if len(parts) > 1
                                      and parts[1] else str(detail))
                top["opened"] += 1
            else:
                top["errors"].append(str(detail))
        top["rejected"] = len(tail) - top["opened"]
        acked = out["opened"] + top["opened"]
        if acked < len(lots) and _unreported(results) and before is not None:
            # A sized batch is all-or-nothing in intent, but fills are
            # asynchronous: some acks can be missing while positions stand.
            # Count what the book holds so 4-of-5 (or a slow terminal) is a
            # success with 4 positions, not a phantom "nothing opened".
            budget = RECONCILE_TIMEOUT
            if deadline is not None:
                budget = max(0.0, min(budget, deadline - time.monotonic()))
            checked = _reconcile(account, symbol, before, acked, len(lots),
                                 timeout=budget)
            if checked > acked:
                # Un-acked fills are credited to the sized basket first
                # (that is the basket the report is about), the rest to the
                # top-up.
                give = min(checked - acked, count - out["opened"])
                out["recovered"] = give
                out["opened"] += give
                top["opened"] += checked - acked - give
                top["rejected"] = len(tail) - top["opened"]
        if out["opened"] < count:
            # A short basket is a normal outcome (margin moved between
            # sizing and fill, one leg refused).  Nothing here waits for all
            # of them: whatever opened is kept, reported and closed.
            out["reason"] = "not enough money" if out["not_enough_money"] \
                else (out["errors"][0] if out["errors"] else "partial fill")
        elif count:
            out["reason"] = "filled"
        # A short basket or a refused top-up leaves real margin unspent:
        # spend it in one more concurrent wave of smaller positions while
        # the deadline allows.  Same attempt, sized from what the broker
        # actually took.
        per_lot = float(sizing.get("margin_per_lot") or 0.0)
        safety = float(sizing.get("safety") or FULL_MARGIN_SAFETY)
        budget0 = float(sizing.get("free_margin") or 0.0) * safety
        vmin = float(sizing.get("volume_min") or 0.0)
        vmax = float(sizing.get("volume_max") or 0.0)
        step = float(sizing.get("volume_step") or 0.0)
        unit = _unit_lot(vmin, step)
        # Assume the biggest sized positions filled first (they are sent
        # first); a smaller leftover is never a bigger order than the
        # broker will take.  Same for the top-ups.
        spent = per_lot * sum(sorted(basket, reverse=True)[:int(out["opened"])])
        spent += per_lot * sum(sorted(topup_lots, reverse=True)[:top["opened"]])
        # budget0 already carries the safety factor - do not discount the
        # leftover a second time or the refill stops short of the margin.
        more = _drain_lots(max(0.0, budget0 - spent), per_lot, unit, vmax,
                           step, FULL_MARGIN_TOPUP_MAX)
        # Never re-send a size the broker has just seen: this pass exists
        # to try something SMALLER, not to repeat a refused order.
        attempted = {round(l, 10) for l in lots}
        more = [l for l in more if round(l, 10) not in attempted]
        if more and (out["opened"] or top["opened"] or not _unreported(results)):
            retry = _drain_wave(account, symbol, side, more, timeout,
                                deadline, cancel)
            top["requested"] += retry["requested"]
            top["opened"] += retry["opened"]
            top["rejected"] += retry["rejected"]
            top["tickets"].extend(retry["tickets"])
            top["errors"] = (top["errors"] + retry["errors"])[:8]
            top["recovered"] += retry["recovered"]
            top["lots"].extend(retry["lots"])
            top["ms"] = round(float(top["ms"]) + float(retry["ms"]), 1)
    out["sent_ms"] = sent_ms
    out["total_opened"] = int(out.get("opened") or 0) + int(top["opened"])
    out["tickets"] = list(out.get("tickets") or []) + list(top["tickets"])
    out["topup"] = top
    out["detail"] = _detail(out)
    if out["opened"] == 0 and top["opened"] == 0 and out["errors"]:
        raise ValueError(out["detail"])
    return out
