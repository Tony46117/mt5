#!/usr/bin/env python3.12

"""News module - trade an economic release, then get flat again.

The panel slides through the next week of events (the feed is factory.py's
ForexFactory calendar, high impact by default with an opt-out toggle).
Choosing an event and pressing TRADE opens market positions a configurable
number of seconds BEFORE the release (5 s by default) - or, in STOP ORDER
mode, arms buy stops AND sell stops together around the live quote.  Only
one direction is allowed per account for the market modes: choose BUY or
SELL and either a fixed number of positions or FULL MARGIN; STOP ORDER is
two-sided by design, so it builds both legs.  Full margin splits the whole
free margin across up to five step-aligned positions (the affordable total split evenly, so the basket
adds up to the margin) from the broker's exact margin requirement and
spends whatever that leaves over on smaller top-up positions in the SAME
concurrent batch; if the broker takes less than planned, one more wave of
smaller lots follows.  No open-until-refused probing.

The closer is mandatory.  Every position on that account is closed at the
plan's close offset AFTER the release (21 s by default) and the close is
verified against the position book,
retrying CLOSEALL for several seconds if anything still stands, so the
entry and the exit both land inside their seconds.

Timing is the whole point of this module, so the work is done by one thread
per plan: it sleeps to the deadline on the wall clock (fine-grained sleep
in the last few ms, no coarse polling), fires concurrent market-order
waves (marketexe), and closes through close.py's fast path.

Plans are persisted to news_plans.json and re-armed on boot: a restart
before the release must not silently drop the trade.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import threading
import time
import uuid
from pathlib import Path

from config import setup_logging
import marketexe
import stopexe

log = setup_logging(__name__)

# Default window: open 5 s before the release, stay in for 21 s after it
# (T-5 s -> T+21 s, a 26 s hold).  Both offsets are PER PLAN: the panel
# sends open_before_s / close_after_s, and these are only the defaults a
# plan gets when it does not override them.
OPEN_LEAD_S = 5.0
CLOSE_LAG_S = 21.0
# Accepted per-plan range.  The entry is at or before the release (0 s =
# exactly at it, 600 s = ten minutes early) and the mandatory flat is
# 1 s .. 1 h after it.
OPEN_LEAD_MIN_S = 0.0
OPEN_LEAD_MAX_S = 600.0
# STOP ORDER mode arms its bracket at its OWN offset, `stop_lead_s` seconds
# before the release, instead of inheriting the market entry's lead: a
# straddle only has to be resting when the print lands, and the operator sets
# that moment explicitly (0 s = arm exactly at the release).  The panel sends
# `stop_before_s`; a plan saved before this split keeps its old open_lead_s.
STOP_LEAD_S = 5.0
STOP_LEAD_MIN_S = 0.0
STOP_LEAD_MAX_S = 600.0
# STOP ORDER mode: buy stops + sell stops armed together at the entry time,
# `gap_pips` apart across both levels.  The broker probe's spread guard
# widens a gap that would sit inside the live spread.
STOP_GAP_MIN_PIPS = 0.1
STOP_GAP_MAX_PIPS = 1000.0
STOP_TP_MIN_PIPS = 0.0
STOP_TP_MAX_PIPS = 5000.0
STOP_SL_MIN_PIPS = 0.1
STOP_SL_MAX_PIPS = 1000.0
CLOSE_LAG_MIN_S = 1.0
CLOSE_LAG_MAX_S = 3600.0
# The closer keeps retrying for this long past the plan's close offset: a
# late fill or a transient broker refusal must never leave a news position
# standing.
CLOSE_RETRY_S = 5.0
# Ask the EA for the broker margin rate this long before a FULL MARGIN
# entry.  The first OrderCalcMargin round trip can take the EA timeout
# (1.5 s) and would otherwise be paid at T-5 s, delaying the OPEN batch
# itself; sized from a warm cache the batch leaves immediately.
WARM_LEAD_S = 8.0
def _num(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _window(plan: dict) -> tuple[float, float]:
    """This plan's (seconds before release, seconds after release)."""
    lead = _num(plan.get("open_lead_s"), OPEN_LEAD_S)
    lag = _num(plan.get("close_lag_s"), CLOSE_LAG_S)
    lead = min(OPEN_LEAD_MAX_S, max(OPEN_LEAD_MIN_S, lead))
    lag = min(CLOSE_LAG_MAX_S, max(CLOSE_LAG_MIN_S, lag))
    return lead, lag


def _arm_lead(plan: dict) -> float:
    """Seconds before the release this plan's entry is actually sent.

    A STOP ORDER plan carries its own `stop_lead_s`; every other mode uses
    `open_lead_s`.  A legacy stop plan saved before the split falls back to
    its own `open_lead_s`, never to an unrelated default.
    """
    if str(plan.get("mode", "")) == "stop_order":
        raw = plan.get("stop_lead_s")
        if raw is None:
            raw = plan.get("open_lead_s")
        lead = _num(raw, STOP_LEAD_S)
        return min(STOP_LEAD_MAX_S, max(STOP_LEAD_MIN_S, lead))
    lead, _lag = _window(plan)
    return lead


WEEK_S = 7 * 86400
# A release stays listed for a day after it lands: the panel is read all day
# and dropping the event an hour in hides the print the desk just traded
# (e.g. NZD CPI at 00:45 was gone by 01:45).
HOURS_PAST = 24.0
PLAN_FILE = Path(__file__).resolve().parent / "news_plans.json"

# Currencies -> Natural Earth ISO A3 codes, used by the mini map.  The nine
# watchlist currencies come from factory; the rest cover releases the
# calendar also carries (TRY, ZAR, MXN, ...) so their map still draws.
EXTRA_CCY_ISO: dict[str, list[str]] = {
    "TRY": ["TUR"], "ZAR": ["ZAF"], "MXN": ["MEX"], "BRL": ["BRA"],
    "INR": ["IND"], "KRW": ["KOR"], "SEK": ["SWE"], "NOK": ["NOR"],
    "DKK": ["DNK"], "PLN": ["POL"], "HUF": ["HUN"], "CZK": ["CZE"],
    "SGD": ["SGP"], "HKD": ["HKG"], "IDR": ["IDN"], "MYR": ["MYS"],
    "PHP": ["PHL"], "THB": ["THA"], "ILS": ["ISR"], "SAR": ["SAU"],
    "AED": ["ARE"], "EGP": ["EGY"], "NGN": ["NGA"], "KES": ["KEN"],
    "RON": ["ROU"], "RUB": ["RUS"], "UAH": ["UKR"], "CLP": ["CHL"],
    "COP": ["COL"], "ARS": ["ARG"], "PEN": ["PER"], "VND": ["VNM"],
    "TWD": ["TWN"], "PKR": ["PAK"], "BDT": ["BGD"], "LKR": ["LKA"],
}

COUNTRY_NAME: dict[str, str] = {
    "USD": "UNITED STATES", "EUR": "EUROZONE", "GBP": "UNITED KINGDOM",
    "JPY": "JAPAN", "CHF": "SWITZERLAND", "CAD": "CANADA",
    "AUD": "AUSTRALIA", "NZD": "NEW ZEALAND", "CNY": "CHINA",
    "TRY": "TURKEY", "ZAR": "SOUTH AFRICA", "MXN": "MEXICO",
    "BRL": "BRAZIL", "INR": "INDIA", "KRW": "SOUTH KOREA",
    "SEK": "SWEDEN", "NOK": "NORWAY", "DKK": "DENMARK",
    "PLN": "POLAND", "HUF": "HUNGARY", "CZK": "CZECHIA",
    "SGD": "SINGAPORE", "HKD": "HONG KONG", "IDR": "INDONESIA",
    "MYR": "MALAYSIA", "PHP": "PHILIPPINES", "THB": "THAILAND",
    "ILS": "ISRAEL", "SAR": "SAUDI ARABIA", "AED": "UAE",
    "EGP": "EGYPT", "NGN": "NIGERIA", "KES": "KENYA", "RON": "ROMANIA",
    "RUB": "RUSSIA", "UAH": "UKRAINE", "CLP": "CHILE", "COP": "COLOMBIA",
    "ARS": "ARGENTINA", "PEN": "PERU", "VND": "VIETNAM", "TWD": "TAIWAN",
    "PKR": "PAKISTAN", "BDT": "BANGLADESH", "LKR": "SRI LANKA",
}


# ---------------------------------------------------------------- feed ----

@functools.lru_cache(maxsize=4096)
def _parse_iso_ms(text: str) -> int | None:
    """One ISO timestamp -> epoch milliseconds (memoized).

    The calendar endpoint re-checks the whole week's events on every poll,
    and the feed's timestamps do not change between polls: parsing the
    same 800+ ISO strings a few times a second is pure overhead next to
    the int comparison it feeds.
    """
    try:
        d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


def _event_ms(raw: str | int | float | dt.datetime | None) -> int | None:
    """Any of the feed's datetime shapes -> epoch milliseconds (UTC)."""
    if raw is None:
        return None
    if isinstance(raw, dt.datetime):
        d = raw
    elif isinstance(raw, (int, float)):
        v = float(raw)
        return int(v * 1000 if v < 1e11 else v)      # seconds vs millis
    else:
        text = str(raw).strip()
        if not text:
            return None
        return _parse_iso_ms(text)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


def ccy_iso(ccy: str) -> list[str]:
    """ISO A3 codes for a news currency ([] when the map has no shape)."""
    code = str(ccy or "").upper()
    if code in EXTRA_CCY_ISO:
        return list(EXTRA_CCY_ISO[code])
    try:
        import factory as fx
        return list(getattr(fx, "WATCH_ISO", {}).get(code, []))
    except Exception:
        return []


def country_name(ccy: str) -> str:
    code = str(ccy or "").upper()
    if code in COUNTRY_NAME:
        return COUNTRY_NAME[code]
    codes = ccy_iso(code)
    return codes[0] if codes else ""


_ccy_meta_cache: dict[str, tuple[str, bool]] = {}


def _ccy_meta(ccy: str) -> tuple[str, bool]:
    """(country name, has map outline) for a currency, memoized.

    Country and map availability never change for a currency, yet the old
    version looked both up again (one of them via a second ccy_iso import
    hop) for every event on every poll."""
    code = str(ccy or "").upper()
    hit = _ccy_meta_cache.get(code)
    if hit is not None:
        return hit
    isos = ccy_iso(code)
    meta = (COUNTRY_NAME.get(code) or (isos[0] if isos else ""), bool(isos))
    _ccy_meta_cache[code] = meta
    return meta


def week_events(events: list[dict], high_only: bool = True,
                now: float | None = None) -> dict:
    """Events in a rolling week (1 h back .. 7 d ahead), high impact first.

    `high_only` is the panel's filter toggle: on = only High impact, off =
    every impact so medium/low releases can be traded too.
    """
    now = time.time() if now is None else float(now)
    start_ms = int((now - HOURS_PAST * 3600.0) * 1000)
    end_ms = int((now + WEEK_S) * 1000)
    rows: list[dict] = []
    for e in events or []:
        ms = _event_ms(e.get("dt"))
        if ms is None or not (start_ms <= ms <= end_ms):
            continue
        impact = str(e.get("impact", "") or "").strip()
        if high_only and impact.lower() != "high":
            continue
        ccy = str(e.get("currency", "?") or "?").upper()
        country, has_map = _ccy_meta(ccy)
        rows.append({
            "dt_ms": ms,
            "dt": dt.datetime.fromtimestamp(ms / 1000.0, dt.timezone.utc)
                    .isoformat(timespec="seconds"),
            "currency": ccy,
            "impact": impact or "-",
            "title": str(e.get("title", "") or ""),
            "forecast": str(e.get("forecast", "-") or "-"),
            "previous": str(e.get("previous", "-") or "-"),
            "country": country,
            "has_map": has_map,
            "in_seconds": round(ms / 1000.0 - now, 1),
        })
    rows.sort(key=lambda r: r["dt_ms"])
    return {
        "events": rows,
        "count": len(rows),
        "high_only": bool(high_only),
        "week_start_ms": start_ms,
        "week_end_ms": end_ms,
        "open_lead_s": OPEN_LEAD_S,
        "close_lag_s": CLOSE_LAG_S,
    }


# ------------------------------------------------------------ mini map ----

_map_cache: dict[str, dict] = {}
_map_lock = threading.Lock()


def _fmt(v: float) -> str:
    """Compact fixed-point for path data (1 decimal is plenty at 100 px)."""
    return f"{v:.1f}".rstrip("0").rstrip(".")


def country_map(ccy: str) -> dict:
    """Tiny SVG path for `ccy`'s country (Eurozone = its member states).

    Borders come from factory.py's cached Natural Earth geometry - the same
    public-domain survey outlines as the globe - projected into a 100x100
    box with a cos(lat) x-scale so the shapes are not stretched.  The result
    is cached per currency and shipped with a long browser cache.
    """
    code = str(ccy or "").upper()
    with _map_lock:
        cached = _map_cache.get(code)
    if cached is not None:
        return cached
    isos = set(ccy_iso(code))
    result: dict = {"ccy": code, "name": country_name(code),
                    "iso": sorted(isos), "d": "", "w": 100, "h": 100}
    if not isos:
        return result
    try:
        import math
        import factory as fx
        fx._ensure_borders()
        rings: list[list[tuple[float, float]]] = []
        for entry in getattr(fx, "BORDERS", []):
            try:
                iso, la, lo = entry[0], entry[1], entry[2]
            except Exception:
                continue
            if iso not in isos:
                continue
            pts = [(float(x), float(y)) for x, y in zip(lo, la)]
            if len(pts) >= 2:
                rings.append(pts)
        if not rings:
            return result
        lons = [p[0] for r in rings for p in r]
        lats = [p[1] for r in rings for p in r]
        lon0, lon1 = min(lons), max(lons)
        lat0, lat1 = min(lats), max(lats)
        mid = (lat0 + lat1) / 2.0
        kx = max(0.15, math.cos(math.radians(mid)))
        span_x = max(1e-6, (lon1 - lon0) * kx)
        span_y = max(1e-6, lat1 - lat0)
        scale = 92.0 / max(span_x, span_y)          # 4 px padding each side
        off_x = 50.0 - (lon0 + (lon1 - lon0) / 2.0) * kx * scale
        off_y = 50.0 + (lat0 + (lat1 - lat0) / 2.0) * scale

        def project(lon: float, lat: float) -> tuple[float, float]:
            return (lon * kx * scale + off_x, off_y - lat * scale)

        parts: list[str] = []
        for ring in rings:
            xy = [project(lon, lat) for lon, lat in ring]
            # Drop points closer than 0.4 px to keep the payload small; a
            # 100 px thumbnail cannot show more anyway.
            keep = [xy[0]]
            for p in xy[1:]:
                if abs(p[0] - keep[-1][0]) + abs(p[1] - keep[-1][1]) >= 0.4:
                    keep.append(p)
            if len(keep) < 2:
                continue
            parts.append("M" + " L".join(f"{_fmt(x)},{_fmt(y)}"
                                         for x, y in keep) + "Z")
        result["d"] = " ".join(parts)
        result["bbox"] = [round(lon0, 2), round(lat0, 2),
                          round(lon1, 2), round(lat1, 2)]
    except Exception as exc:
        log.warning(f"news map for {code} unavailable: {exc}")
        return result
    with _map_lock:
        _map_cache[code] = result
    return result


# --------------------------------------------------------------- quotes ----

_probe_kick: dict[int, float] = {}


def _digits_of(price: str) -> int:
    try:
        return max(0, len(str(price).split(".")[1]))
    except (IndexError, ValueError):
        return 5


def quotes(account: int) -> dict:
    """Symbols the broker probe says are tradeable AND quoting right now.

    The news panel picks its pair from this list, so what it offers is what
    the terminal can actually fill (trade_mode and volume limits included),
    never a hand-typed symbol the broker does not quote.  While the probe is
    still warming up (first pass after boot) the live quote feed stands in,
    flagged `probed: false`, and a probe of that terminal is kicked off - the
    panel must never open empty just because the catalogue is not ready.
    """
    syms: dict[str, dict] = {}
    probed_at = None
    try:
        from broker_prober import get_prober, parse_probe_fields
        prober = get_prober()
        rep = prober.report()
        syms = rep.get("terminals", {}).get(str(account), {}) or {}
        probed_at = rep.get("probed_at", {}).get(str(account))
    except Exception as exc:
        return {"account": account, "symbols": [], "source": "unavailable",
                "error": str(exc), "probed_at": None}
    # The prober merges gap PROBEs into its snapshot, so after an account
    # switch it can still carry the previous broker's names.  The terminal's
    # own catalogue is login/freshness-gated and describes exactly the
    # current account (cent variants included) - prefer it for the panel.
    try:
        from spot import read_symbol_catalogue
        current: dict[str, dict] = {}
        for fields in read_symbol_catalogue(account).values():
            info = parse_probe_fields(fields)
            if info:
                current[info["symbol"]] = info
        if current:
            syms = current
    except Exception:
        pass
    try:
        from spot import read_spots
        spots = read_spots()
    except Exception:
        spots = {}
    upper = {str(k).upper(): v for k, v in spots.items()}
    rows: list[dict] = []
    try:
        from spot import gold_rank, is_cross_gold
    except Exception:
        def is_cross_gold(_s):
            return False

        def gold_rank(_s):
            return 50
    for sym, info in syms.items():
        info = info or {}
        # XAUEUR / XAUGBP / GOLDEURO are gold in another currency - never
        # offer them as the news trade's execution symbol.
        if is_cross_gold(sym):
            continue
        try:
            if int(info.get("trade_mode", 4)) == 0:
                continue
        except (TypeError, ValueError):
            pass
        row = spots.get(sym) or upper.get(str(sym).upper())
        if not row or not row[0]:
            continue
        try:
            bid = float(row[0])
        except (TypeError, ValueError):
            continue
        rows.append({
            "symbol": str(sym),
            "digits": info.get("digits"),
            "bid": bid,
            "ask": float(row[1]) if row[1] else None,
            "volume_min": info.get("volume_min"),
            "volume_max": info.get("volume_max"),
            "volume_step": info.get("volume_step"),
            "spread_pts": info.get("spread_pts"),
            "probed": True,
        })
    source = "broker probe"
    if not rows:
        source = "live quotes · probe warming up"
        for sym, row in spots.items():
            if not row or not row[0]:
                continue
            try:
                bid = float(row[0])
            except (TypeError, ValueError):
                continue
            rows.append({
                "symbol": str(sym),
                "digits": _digits_of(row[0]),
                "bid": bid,
                "ask": float(row[1]) if row[1] else None,
                "volume_min": None, "volume_max": None,
                "volume_step": None, "spread_pts": None,
                "probed": False,
            })
        now = time.time()
        if now - _probe_kick.get(account, 0.0) > 60.0:
            _probe_kick[account] = now
            try:
                threading.Thread(target=prober.probe_terminal,
                                 args=(int(account),), daemon=True,
                                 name=f"news-probe-{account}").start()
            except Exception:
                pass
    # USD gold (XAUUSD / its broker variants) leads the picker.
    rows.sort(key=lambda r: (gold_rank(r["symbol"]), str(r["symbol"])))
    return {"account": int(account), "symbols": rows,
            "source": source, "probed_at": probed_at}


# --------------------------------------------------------------- plans ----

_plans: dict[str, dict] = {}
_threads: dict[str, threading.Thread] = {}
_cancels: dict[str, threading.Event] = {}
_plans_lock = threading.Lock()
_loaded = False
# Statuses that still have work to do.  Everything else is history: kept
# for a day (the panel is read all day, like the calendar) and then dropped,
# so arming releases every week no longer grows the in-memory book (and the
# payload of every /api/news/plans poll) without bound.
_ACTIVE_STATUSES = ("scheduled", "arming", "armed", "closing", "firing")
PLAN_HISTORY_S = HOURS_PAST * 3600.0
PLAN_HISTORY_MAX = 200
_PRUNE_INTERVAL_S = 60.0
_prune_ts = 0.0


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sleep_until(ts: float, cancel: threading.Event | None = None) -> None:
    """Wall-clock sleep with millisecond accuracy in the last stretch."""
    while True:
        rem = ts - time.time()
        if rem <= 0:
            return
        if cancel is not None and cancel.is_set():
            return
        if rem > 0.25:
            time.sleep(min(rem - 0.05, 0.2))
        elif rem > 0.005:
            time.sleep(rem - 0.004)
        elif rem > 0.001:
            time.sleep(0.001)
        else:
            time.sleep(0)


def _public(plan: dict) -> dict:
    return {
        "id": plan["id"],
        "account": plan["account"],
        "symbol": plan["symbol"],
        "lot": plan["lot"],
        "side": plan.get("side", "BUY"),
        "mode": plan.get("mode", "orders"),
        "positions": plan.get("positions", plan.get("orders", 1)),
        "orders": plan.get("positions", plan.get("orders", 1)),
        "closer": True,
        "open_lead_s": _num(plan.get("open_lead_s"), OPEN_LEAD_S),
        "close_lag_s": _num(plan.get("close_lag_s"), CLOSE_LAG_S),
        "stop_lead_s": _num(plan.get("stop_lead_s"), STOP_LEAD_S)
                       if str(plan.get("mode", "")) == "stop_order" else None,
        "event_ms": plan["event_ms"],
        "event": plan["event"],
        "open_ms": plan["open_ms"],
        "close_ms": plan["close_ms"],
        # How far the entry and the exit actually landed from the times the
        # operator set: 0 means on the millisecond, negative means early.
        "open_late_ms": plan.get("open_late_ms"),
        "open_send_late_ms": plan.get("open_send_late_ms"),
        "close_late_ms": plan.get("close_late_ms"),
        "close_send_late_ms": plan.get("close_send_late_ms"),
        "status": plan.get("status", "scheduled"),
        "detail": plan.get("detail", ""),
        "created_ms": plan.get("created_ms"),
        "fired_ms": plan.get("fired_ms"),
        "closed_ms": plan.get("closed_ms"),
        "exec_ms": plan.get("exec_ms"),
        "close_ms_taken": plan.get("close_taken_ms"),
        "opened": plan.get("opened"),
        "rejected": plan.get("rejected"),
        "exec_lot": plan.get("exec_lot"),
        "exec_positions": plan.get("exec_positions"),
        "margin_source": plan.get("margin_source"),
        "gap_pips": plan.get("gap_pips"),
        "tp_pips": plan.get("tp_pips"),
        "sl_pips": plan.get("sl_pips"),
        "buy_orders": plan.get("buy_orders"),
        "sell_orders": plan.get("sell_orders"),
        "spread_pips": plan.get("spread_pips"),
        "tickets": plan.get("tickets", []),
    }


def _update(pid: str, **fields) -> dict | None:
    with _plans_lock:
        plan = _plans.get(pid)
        if plan is None:
            return None
        plan.update(fields)
        snap = dict(plan)
    _save()
    return snap


# Two plans firing in the same second update and save concurrently; the
# writes used to share one .tmp name and race (one replace won, the other
# raised and the state of a live plan was never written).  Snapshot + write
# are serialized, so the last writer always persists the complete state.
_save_lock = threading.Lock()


def _save() -> None:
    """Persist plans that still need an action (never the threads).

    A plan that has already closed is history and must not be written back:
    re-arming it after a restart would open a second market basket for a
    release that already happened.
    """
    with _save_lock:
        with _plans_lock:
            rows = [{k: v for k, v in p.items() if k != "event_raw"}
                    for p in _plans.values()
                    if p.get("status") in ("scheduled", "arming", "armed",
                                           "closing")]
        try:
            tmp = PLAN_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(rows, indent=1), encoding="utf-8")
            tmp.replace(PLAN_FILE)
        except OSError as exc:
            log.warning(f"news: could not persist plans: {exc}")


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        raw = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for row in raw if isinstance(raw, list) else []:
        try:
            pid = str(row["id"])
            row["event"] = dict(row.get("event") or {})
            row.setdefault("status", "scheduled")
            # Saved before the market-order change: those plans were stop
            # brackets (buy stops AND sell stops).  Never re-arm a straddle
            # under the new one-direction rules - leave it as history.
            if not row.get("side") or row.get("mode") not in (
                    "orders", "full_margin", "stop_order"):
                row["status"] = "expired"
                row["detail"] = ("legacy stop-order plan - not re-armed; "
                                 "schedule it again as a market trade")
            row["closer"] = True
            row.setdefault("positions", row.get("orders", 1))
            # The window is PER PLAN now.  A plan saved before the offsets
            # existed gets the defaults; a plan saved with custom offsets
            # keeps them, and its open_ms / close_ms are re-derived from
            # them so the display and the closer agree.
            try:
                event_ms = int(row["event_ms"])
                lead = min(OPEN_LEAD_MAX_S,
                           max(OPEN_LEAD_MIN_S,
                               _num(row.get("open_lead_s"), OPEN_LEAD_S)))
                lag = min(CLOSE_LAG_MAX_S,
                          max(CLOSE_LAG_MIN_S,
                              _num(row.get("close_lag_s"), CLOSE_LAG_S)))
                row["open_lead_s"], row["close_lag_s"] = lead, lag
                if str(row.get("mode", "")) == "stop_order":
                    # A stop plan saved before the dedicated offset existed
                    # keeps the timing it was created with.
                    if row.get("stop_lead_s") is None:
                        row["stop_lead_s"] = lead
                    lead = min(STOP_LEAD_MAX_S,
                               max(STOP_LEAD_MIN_S,
                                   _num(row["stop_lead_s"], lead)))
                    row["stop_lead_s"] = lead
                row["open_ms"] = event_ms - int(round(lead * 1000))
                row["close_ms"] = event_ms + int(round(lag * 1000))
            except (KeyError, TypeError, ValueError):
                pass
            with _plans_lock:
                _plans[pid] = row
        except Exception:
            continue


def _arm(pid: str) -> None:
    cancel = threading.Event()
    thread = threading.Thread(target=_run, args=(pid, cancel), daemon=True,
                              name=f"news-plan-{pid}")
    with _plans_lock:
        _cancels[pid] = cancel
        _threads[pid] = thread
    thread.start()
    # The closer is armed NOW, in its own thread, not after the entry returns:
    # a full-margin wave can be slow (five orders, lost acks, a broker that
    # fills late) and that must never move the exit past the close time the
    # operator set.
    threading.Thread(target=_closer, args=(pid, cancel), daemon=True,
                     name=f"news-closer-{pid}").start()


def _run(pid: str, cancel: threading.Event) -> None:
    with _plans_lock:
        plan = dict(_plans.get(pid) or {})
    if not plan:
        return
    event_ts = plan["event_ms"] / 1000.0
    lead = _arm_lead(plan)
    open_at = event_ts - lead
    try:
        if plan.get("fired_ms") or plan.get("fire_started_ms"):
            # Restarted after the entry started: never fire it twice.
            # Resume straight at the mandatory closer; any positions that
            # did go in (or were still in flight) are closed by it.
            detail = plan.get("detail", "")
            if not plan.get("fired_ms"):
                detail = ("entry interrupted by restart - closer only"
                          + (f" | {detail}" if detail else ""))
            out = {"detail": detail,
                   "ms": plan.get("exec_ms") or 0.0,
                   "tickets": plan.get("tickets", []),
                   "opened": plan.get("opened"),
                   "rejected": plan.get("rejected")}
        else:
            if str(plan.get("mode", "")) == "full_margin":
                _warm_margin(plan, open_at, cancel)
            _sleep_until(open_at, cancel)
            if cancel.is_set():
                return
            _update(pid, status="arming", armed_ms=_now_ms(),
                    fire_started_ms=_now_ms())
            out = _fire(pid)
        # The closer thread owns the exit; this thread only records the entry
        # and must not overwrite a status the closer already moved on.
        with _plans_lock:
            cur = str((_plans.get(pid) or {}).get("status", ""))
        fields = dict(
            detail=out["detail"], exec_ms=out["ms"], tickets=out["tickets"],
            opened=out.get("opened"), rejected=out.get("rejected"),
            exec_lot=out.get("lot", plan.get("exec_lot")),
            exec_positions=out.get("requested", plan.get("exec_positions")),
            margin_source=out.get("margin_source", plan.get("margin_source")),
            fired_ms=_now_ms(),
            open_late_ms=_now_ms() - int(round(open_at * 1000)),
            open_send_late_ms=((int(out["sent_ms"]) - int(round(open_at * 1000)))
                               if out.get("sent_ms") else None))
        if cur not in ("closing", "closed", "close-failed"):
            fields["status"] = "armed"
        _update(pid, **fields)
    except Exception as exc:                 # a plan must never kill the app
        log.exception(f"news plan {pid} failed: {exc}")
        _update(pid, status="failed", detail=str(exc))
    finally:
        # The plan's work is over: drop the thread + cancel handles.  They
        # used to be kept for the life of the process, one quiet thread
        # object per release ever armed.
        with _plans_lock:
            _threads.pop(pid, None)
            _cancels.pop(pid, None)


def _warm_margin(plan: dict, open_at: float,
                 cancel: threading.Event) -> None:
    """Prime the broker margin rate shortly before the entry.

    Full-margin sizing asks the EA's OrderCalcMargin first; on a cold
    cache that is a 1.5 s round trip spent between the entry deadline and
    the OPEN batch.  This thread asks WARM_LEAD_S before the fire, so the
    sizing at T-5 s is a cache hit.  A cancelled plan asks nothing.
    """
    pid = str(plan.get("id", "?"))

    def _worker() -> None:
        delay = (open_at - WARM_LEAD_S) - time.time()
        if delay > 0 and cancel.wait(delay):
            return
        try:
            ok = marketexe.prewarm_sizing(int(plan["account"]),
                                          str(plan["symbol"]),
                                          str(plan.get("side", "BUY")))
            log.debug(f"news plan {pid}: margin warm-up "
                      f"{'ok' if ok else 'unavailable'}")
        except Exception as exc:
            log.debug(f"news plan {pid}: margin warm-up failed: {exc}")

    threading.Thread(target=_worker, daemon=True,
                     name=f"news-warm-{pid}").start()


def _fire(pid: str) -> dict:
    with _plans_lock:
        plan = dict(_plans.get(pid) or {})
    from config import CONFIG

    with _plans_lock:
        _plans[pid]["status"] = "firing"
    account = int(plan["account"])
    symbol = str(plan["symbol"])
    side = str(plan.get("side", "BUY")).upper()
    mode = str(plan.get("mode", "orders"))
    lot = float(plan["lot"])
    _lead, lag = _window(plan)
    close_at = plan["event_ms"] / 1000.0 + lag
    deadline = time.monotonic() + max(0.0, close_at - 0.75 - time.time())
    try:
        if mode == "full_margin":
            out = marketexe.place_full_margin(
                account, symbol, side, lot,
                timeout=CONFIG.exec_timeout_seconds,
                deadline=deadline)
        elif mode == "stop_order":
            out = stopexe.place_stopexe_news(
                account, symbol, lot,
                int(plan.get("buy_orders") or plan.get("positions") or 1),
                int(plan.get("sell_orders") or plan.get("positions") or 1),
                float(plan.get("gap_pips") or 0.0),
                sl_pips=float(plan.get("sl_pips")
                              or stopexe.STOPEXE_SL_PIPS),
                tp_pips=float(plan.get("tp_pips") or 0.0),
                timeout=max(20.0, CONFIG.exec_timeout_seconds),
                spread_cushion_pips=plan.get("spread_cushion_pips"))
        else:
            out = marketexe.place_market(
                account, symbol, side, lot,
                int(plan.get("positions", plan.get("orders", 1))),
                timeout=CONFIG.exec_timeout_seconds)
    except Exception as exc:
        out = {"detail": f"market entry rejected - {exc}", "ms": 0.0,
               "tickets": [], "opened": 0, "rejected": None}
    log.info(f"news plan {pid}: {out['detail']} [{out['ms']} ms]")
    return out


def _wait_flat(account: int, pair: str | None = None,
               timeout: float = 1.2, include_pending: bool = False) -> bool:
    """True once the terminal's position (and optionally pending) book is 0.

    A STOP ORDER plan leaves buy/sell stops resting until they fill, so its
    closer must wait for the pending book too - verifying only positions
    would report flat while the bracket still stands on the broker.
    """
    from executor import _open_count, _pending_count

    def empty() -> bool:
        if _open_count(int(account), pair) != 0:
            return False
        if include_pending and _pending_count(int(account), pair) != 0:
            return False
        return True

    deadline = time.monotonic() + max(0.2, float(timeout))
    while time.monotonic() < deadline:
        if empty():
            return True
        time.sleep(0.05)
    return empty()


def _plan_symbol_positions(plan: dict) -> int | None:
    """Open positions of this plan's own symbol, or None when unreadable."""
    try:
        import monitor
        from spot import resolve_symbol
        account = int(plan["account"])
        broker = resolve_symbol(str(plan.get("symbol", "")), account)
        names = {str(plan.get("symbol", "")).upper(), str(broker).upper()}
        rows = monitor.read_positions(account)
        return sum(1 for r in rows
                   if str(r.get("symbol", "")).upper() in names)
    except Exception:
        return None


def _closer(pid: str, cancel: threading.Event) -> None:
    """Flatten this plan at exactly its close time, whatever the entry did.

    Runs in the thread `_arm` starts next to the entry thread, so the exit is
    anchored on `event_ms + close_lag_s` and not on "whenever the entry came
    back".  Nothing is closed when the entry never fired (a cancelled or
    refused plan must not flatten another module's book).
    """
    with _plans_lock:
        plan = dict(_plans.get(pid) or {})
    if not plan:
        return
    event_ts = plan["event_ms"] / 1000.0
    _lead, lag = _window(plan)
    close_at = event_ts + lag
    try:
        _sleep_until(close_at, cancel)
        if cancel.is_set():
            return
        with _plans_lock:
            row = dict(_plans.get(pid) or {})
        if not (row.get("fired_ms") or row.get("fire_started_ms")):
            if not (_plan_symbol_positions(plan) or 0):
                _update(pid, status="expired",
                        detail="close skipped - the entry never fired")
                return
        wake_ms = _now_ms()
        _update(pid, status="closing", clip_ms=wake_ms,
                close_send_late_ms=wake_ms - int(round(close_at * 1000)),
                close_late_ms=wake_ms - int(round(close_at * 1000)))
        close_ms, detail = _close(plan)
        ok = ("closed" if not str(detail).lower().startswith("failed")
              else "close-failed")
        entry_txt = str(row.get("detail") or "")
        _update(pid, status=ok,
                detail=(f"{entry_txt} | closer: {detail}" if entry_txt
                        else f"closer: {detail}"),
                closed_ms=_now_ms(), close_taken_ms=close_ms,
                close_late_ms=_now_ms() - int(round(close_at * 1000)))
    except Exception as exc:              # a closer must never kill the app
        log.exception(f"news plan {pid} closer failed: {exc}")
        _update(pid, status="close-failed", detail=f"closer error: {exc}")


def _close(plan: dict) -> tuple[float, str]:
    """Close this plan's positions, verify flat, retry, then escalate.

    Scoped to the plan's own broker symbol, so a news plan never flattens a
    bracket that belongs to another module; if anything is still standing
    when the retry window ends, the whole account is closed as the last
    resort rather than leaving a full-margin basket open overnight.
    """
    import close as closer
    from spot import resolve_symbol

    account = int(plan["account"])
    try:
        pair = resolve_symbol(str(plan.get("symbol", "")), account)
    except Exception:
        pair = str(plan.get("symbol", ""))
    t0 = time.perf_counter()
    deadline = time.monotonic() + CLOSE_RETRY_S
    attempts = 0
    last = "no attempt"
    escalated = False
    stop_mode = str(plan.get("mode", "")) == "stop_order"
    while True:
        attempts += 1
        try:
            res = closer.close_all_fast(None if escalated else pair,
                                        accounts=[account], timeout=3.0)
            row = res["accounts"].get(account) or {"ok": False,
                                                   "detail": "no result"}
            mark = "ok" if row.get("ok") else "failed"
            last = f"{mark}: {row.get('detail')}"
        except Exception as exc:
            last = f"exception: {exc}"
        if _wait_flat(account, None if escalated else pair, 1.2,
                      include_pending=stop_mode):
            elapsed = (time.perf_counter() - t0) * 1000.0
            attempts_txt = ("" if attempts == 1
                            else f" - verified flat after {attempts} attempts")
            extra = " (escalated to the whole account)" if escalated else ""
            return elapsed, f"ok: {last}{attempts_txt}{extra}"
        if time.monotonic() >= deadline:
            if not escalated:
                escalated = True
                deadline = time.monotonic() + CLOSE_RETRY_S
                continue
            elapsed = (time.perf_counter() - t0) * 1000.0
            return (elapsed,
                    f"failed: {last} - positions still open after "
                    f"{attempts} attempt(s)")
        time.sleep(0.15)


def plan_event(account: int, symbol: str, lot: float, side: str,
               mode: str, positions: int, event: dict,
               open_lead_s: float | None = None,
               close_lag_s: float | None = None,
               stop_lead_s: float | None = None,
               gap_pips: float | None = None,
               tp_pips: float | None = None,
               sl_pips: float | None = None) -> dict:
    """Arm one news event: market entry before the release, flat after it.

    `open_lead_s` and `close_lag_s` place this plan's entry/exit around the
    release (defaults T-5 s / T+21 s).  They are validated and stored on
    the plan, so the entry, the closer and the panel all use one window.

    `event` is the calendar row the panel selected (dt_ms/dt, title,
    currency, impact); it is copied into the plan so a later feed refresh
    cannot change what was traded.  For `full_margin`, `lot` is only a
    compatibility value: the real lot is auto-sized at T-5 s from free
    margin and split across up to five step-aligned positions.  Only one
    side may be live on an
    account at a time - a BUY plan blocks a SELL plan until it closes.

    `stop_lead_s` is the STOP ORDER bracket's own arming offset (seconds
    before the release); it is independent of `open_lead_s`, so a straddle
    can be set to rest 30 s out while market entries stay at T-5 s.

    `mode="stop_order"` uses stopexe: `positions` is the number of
    straddles (N buy stops + N sell stops), `lot` is the volume of EVERY
    resting stop (so 2 pairs at 0.02 lot puts 4 x 0.02 on the broker),
    `gap_pips` is the price distance between the buy and sell stop levels
    (the broker probe widens it when the live spread demands it), and
    `tp_pips` sets each leg's take profit (0 = none).  Both sides are always
    armed together, so the single-side rule does not apply to this mode.
    """
    _load()
    account = int(account)
    if account not in (1, 2):
        raise ValueError("account must be 1 or 2")
    symbol = str(symbol or "").strip()
    if not symbol:
        raise ValueError("symbol is required")
    lot = float(lot)
    if not 0 < lot <= 100:
        raise ValueError("lot out of range")
    side = str(side or "").upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL - one direction per account")
    mode = str(mode or "orders").lower()
    if mode not in ("orders", "full_margin", "stop_order"):
        raise ValueError("mode must be orders, full_margin or stop_order")
    positions = int(positions or 1)
    if mode == "orders" and not 1 <= positions <= marketexe.MAX_POSITIONS:
        raise ValueError(f"positions must be 1..{marketexe.MAX_POSITIONS}")
    if mode == "stop_order" and not 1 <= positions <= stopexe.STOPEXE_MAX_STRADDLES:
        raise ValueError("stop-order pairs must be 1.."
                         f"{stopexe.STOPEXE_MAX_STRADDLES}")
    if mode == "full_margin":
        positions = 0
    gap = tp = sl = None
    if mode == "stop_order":
        gap = STOP_GAP_MIN_PIPS if gap_pips is None else float(gap_pips)
        tp = 0.0 if tp_pips is None else float(tp_pips)
        sl = stopexe.STOPEXE_SL_PIPS if sl_pips is None else float(sl_pips)
        if not STOP_GAP_MIN_PIPS <= gap <= STOP_GAP_MAX_PIPS:
            raise ValueError(f"stop gap must be {STOP_GAP_MIN_PIPS:g}.."
                             f"{STOP_GAP_MAX_PIPS:g} pips (got {gap:g})")
        if not STOP_TP_MIN_PIPS <= tp <= STOP_TP_MAX_PIPS:
            raise ValueError(f"TP must be {STOP_TP_MIN_PIPS:g}.."
                             f"{STOP_TP_MAX_PIPS:g} pips (got {tp:g})")
        if not STOP_SL_MIN_PIPS <= sl <= STOP_SL_MAX_PIPS:
            raise ValueError(f"SL must be {STOP_SL_MIN_PIPS:g}.."
                             f"{STOP_SL_MAX_PIPS:g} pips (got {sl:g})")
    lead = OPEN_LEAD_S if open_lead_s is None else float(open_lead_s)
    lag = CLOSE_LAG_S if close_lag_s is None else float(close_lag_s)
    if not OPEN_LEAD_MIN_S <= lead <= OPEN_LEAD_MAX_S:
        raise ValueError(f"open before release must be {OPEN_LEAD_MIN_S:g}"
                         f"..{OPEN_LEAD_MAX_S:g} s (got {lead:g})")
    if not CLOSE_LAG_MIN_S <= lag <= CLOSE_LAG_MAX_S:
        raise ValueError(f"close after release must be {CLOSE_LAG_MIN_S:g}"
                         f"..{CLOSE_LAG_MAX_S:g} s (got {lag:g})")
    stop_lead = None
    if mode == "stop_order":
        stop_lead = STOP_LEAD_S if stop_lead_s is None else float(stop_lead_s)
        if not STOP_LEAD_MIN_S <= stop_lead <= STOP_LEAD_MAX_S:
            raise ValueError(
                f"stops must be set {STOP_LEAD_MIN_S:g}.."
                f"{STOP_LEAD_MAX_S:g} s before the release (got {stop_lead:g})")
    # The moment this plan actually starts sending is the stop lead for a
    # straddle and the open lead otherwise - the guard below and open_ms
    # must both be derived from the same number.
    ms = _event_ms(event.get("dt_ms", event.get("dt")))
    if ms is None:
        raise ValueError("event needs a release time")
    now = _now_ms()
    # Bound by THIS plan's entry offset, not the close lag: an event whose
    # entry time already passed would otherwise arm, fire immediately and be
    # flat seconds later - a guaranteed loss, not a news trade.
    eff_lead = stop_lead if stop_lead is not None else lead
    if ms <= now - int(eff_lead * 1000):
        raise ValueError("that release is already over - slide to the next one")
    with _plans_lock:
        for other in _plans.values():
            # A stop-order plan is two-sided (buy stops AND sell stops), so
            # it never conflicts with a directional plan's side rule.
            if (mode != "stop_order"
                    and str(other.get("mode", "")) != "stop_order"
                    and other.get("account") == account
                    and other.get("status") in _ACTIVE_STATUSES
                    and str(other.get("side", "")).upper() in ("BUY", "SELL")
                    and str(other.get("side", "")).upper() != side):
                raise ValueError(
                    f"account {account} already has an active "
                    f"{other['side']} news plan - news trades are one "
                    f"direction per account; close it or wait")
    pid = uuid.uuid4().hex[:8]
    plan = {
        "id": pid,
        "account": account,
        "symbol": symbol,
        "lot": lot,
        "side": side,
        "mode": mode,
        "positions": positions,
        "orders": positions,
        "gap_pips": round(gap, 4) if gap is not None else None,
        "tp_pips": round(tp, 4) if tp is not None else None,
        "sl_pips": round(sl, 4) if sl is not None else None,
        "buy_orders": positions if mode == "stop_order" else None,
        "sell_orders": positions if mode == "stop_order" else None,
        "closer": True,
        "event_ms": ms,
        "event": {
            "dt": str(event.get("dt", "")),
            "currency": str(event.get("currency", "")),
            "impact": str(event.get("impact", "")),
            "title": str(event.get("title", "")),
            "forecast": str(event.get("forecast", "-")),
            "previous": str(event.get("previous", "-")),
            "country": str(event.get("country", "")),
        },
        "open_lead_s": round(lead, 3),
        "close_lag_s": round(lag, 3),
        "stop_lead_s": (round(stop_lead, 3)
                        if stop_lead is not None else None),
        "open_ms": ms - int(round(eff_lead * 1000)),
        "close_ms": ms + int(round(lag * 1000)),
        "status": "scheduled",
        "detail": "",
        "created_ms": now,
        "fired_ms": None,
        "closed_ms": None,
        "exec_ms": None,
        "close_taken_ms": None,
        "opened": 0,
        "rejected": 0,
        "tickets": [],
    }
    with _plans_lock:
        _plans[pid] = plan
    _save()
    _arm(pid)
    return _public(plan)


def plan_full_margin(account: int, symbol: str, side: str, lot: float,
                     n: int, event: dict, dpips: float | None = None) -> dict:
    """Backward-compatible alias: `n` market positions on one side.

    The unified news API is `plan_event()`, where a plan is either a fixed
    number of market positions or `mode="full_margin"` (split the whole
    free margin across up to five positions).  Old callers that pass a count
    keep their fixed-count behaviour; `dpips` is accepted and ignored.
    """
    return plan_event(account, symbol, lot, side, "orders", n, event)


def cancel_full_margin(pid: str) -> dict:
    """Backward-compatible alias for cancel() - same no-cancel-after-fire rule."""
    return cancel(pid)


def cancel(pid: str) -> dict:
    """Cancel an armed plan.  A plan already firing is left to finish."""
    with _plans_lock:
        plan = _plans.get(str(pid))
        if plan is None:
            raise ValueError("no such news plan")
        status = plan.get("status", "scheduled")
        if (plan.get("fired_ms") or plan.get("fire_started_ms")
                or status in ("fired", "firing", "closing", "closed",
                              "placed")):
            _lead, lag = _window(plan)
            raise ValueError(
                f"plan {pid} already fired - nothing to cancel; the mandatory "
                f"closer still runs at T+{lag:g} s")
        plan["status"] = "cancelled"
    ev = _cancels.get(str(pid))
    if ev is not None:
        ev.set()
    _save()
    return _public(plan)


def _prune() -> None:
    """Forget finished plans older than a day (and any beyond the cap)."""
    global _prune_ts
    now_m = time.monotonic()
    if now_m - _prune_ts < _PRUNE_INTERVAL_S:
        return
    _prune_ts = now_m
    cutoff = _now_ms() - int(PLAN_HISTORY_S * 1000)
    with _plans_lock:
        active = 0
        finished: list[tuple[int, str]] = []
        for pid, plan in _plans.items():
            if plan.get("status") in _ACTIVE_STATUSES:
                active += 1
                continue
            stamp = (plan.get("closed_ms") or plan.get("fired_ms")
                     or plan.get("created_ms") or 0)
            try:
                finished.append((int(stamp), pid))
            except (TypeError, ValueError):
                finished.append((0, pid))
        drop = {pid for stamp, pid in finished if stamp and stamp <= cutoff}
        over = active + len(finished) - PLAN_HISTORY_MAX
        if over > 0:
            finished.sort()
            drop.update(pid for _stamp, pid in finished[:over])
        for pid in drop:
            _plans.pop(pid, None)
            ev = _cancels.pop(pid, None)
            if ev is not None:
                ev.set()
            _threads.pop(pid, None)


def plans() -> list[dict]:
    _load()
    _prune()
    with _plans_lock:
        rows = [_public(p) for p in _plans.values()]
    rows.sort(key=lambda r: r["event_ms"])
    return rows


def start() -> None:
    """Re-arm persisted plans (called once from app.main)."""
    _load()
    now = _now_ms()
    armed = 0
    with _plans_lock:
        pending = [dict(p) for p in _plans.values()
                   if p.get("status") in ("scheduled", "arming", "armed",
                                          "closing")]
    for plan in pending:
        pid = plan["id"]
        started = bool(plan.get("fired_ms") or plan.get("fire_started_ms"))
        _lead, lag = _window(plan)
        if plan["event_ms"] + int(round(lag * 1000)) <= now:
            if started:
                # The entry already went in (or was in flight) before the
                # restart.  The mandatory closer must still run now.
                _arm(pid)
                armed += 1
                continue
            _update(pid, status="expired",
                    detail="release passed while the app was down")
            continue
        _arm(pid)
        armed += 1
    if armed:
        log.info(f"news: re-armed {armed} saved news plan(s)")


def stop() -> None:
    for ev in list(_cancels.values()):
        ev.set()
