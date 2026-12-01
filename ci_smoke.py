#!/usr/bin/env python3

"""Boot the terminal and prove every page actually renders.

This is the check CI runs (.github/workflows/ci.yml) before the image is
published, and it is runnable by hand:

    python3 ci_smoke.py --port 8010

It starts `app.py` exactly the way run.sh does (waitress, production
mode, a throwaway machine key) with no Wine/MT5 present, waits for
/health, then loads every page the sidebar offers plus the JSON
endpoints the UI calls on first paint.  A page passes only when it comes
back 200 AND carries its own title (so a half-rendered template or a
500 page that still returns HTML is caught), must carry the page's own
markup needles, and its inline JavaScript must parse (``node --check``,
skipped when node is absent) - a syntax error kills the whole script in
the browser while leaving the markup intact.  The panel must also show
the StopExe bracket the desk is currently trading.

Exit codes: 0 = everything rendered, 1 = a check failed, 2 = the app
never came up.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# path -> a string that only that page's rendered template contains
PAGES = {
    "/": "MT5 TERMINAL - DASHBOARD",
    "/accounts": "MT5 TERMINAL - ACCOUNTS",
    "/panel": "MT5 TERMINAL - PANEL",
    "/scheduled": "MT5 TERMINAL - SCHEDULED TRADES",
    "/charts": "MT5 TERMINAL - CHARTS",
    "/factory": "MT5 TERMINAL - FACTORY",
}

# The trading panel is static HTML+JS, so what the desk gets is visible in
# the served markup: the StopExe bracket and its button must both be there.
PAGE_NEEDLES = {
    "/panel": ["\u00b10.5 pips (1 total)", "EXECUTE STOPEXE",
               "NEWS TRADER", "newsTrade()", "FIXED POSITIONS", "FULL MARGIN",
               "news-sizeopt full", "DECLINE", "openStopModal",
               "STOP ALL ", "allPosTable", "Open positions",
               "newsStopLot", "LOT EACH"],
    # the integration engine moved off the panel onto its own page
    "/accounts": ["Account Integration", "Saved accounts", "+ SAVE ACCOUNT",
                  "engSlots", "engSaved"],
    # candles are drawn locally from /api/charts (ms.py's live store);
    # indicators/drawings and the in-chart trade ticket are static markup
    "/charts": ["chart-tfs", "chCv", "/api/charts", "drawChart",
                "chTrade", "ctSell", "ctBuy", "ctLot", "ctQty",
                "ctClose", "chCloseAll", "CLOSE ALL",
                "data-ind=\"ema9\"", "data-tool=\"trend\"", "chClearDraw",
                "EMA 9", "fib"],
}

# JSON endpoints the pages call on first paint; each must answer ok=true
# (/health is checked separately - it reports {"status": "healthy"})
APIS = ["/api/dashboard", "/api/panel", "/api/spots", "/api/accounts",
        "/api/news/plans", "/api/news/events",
        "/api/charts/symbols", "/api/charts?symbol=EURUSD&tf=15&n=60"]


def _keys_file_token() -> str:
    """Same gitignored keys.txt app.py reads, so the smoke checks keep
    working when the token lives in the file instead of the environment."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "keys.txt")
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("MT5_API_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


def fetch(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url)
    token = os.getenv("MT5_API_TOKEN", "").strip() or _keys_file_token()
    if token:
        req.add_header("X-API-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def check_page_scripts(base: str) -> None:
    """Every inline <script> on every page must parse as JavaScript.

    A page can render perfectly - every marker present, HTTP 200 - while its
    script is dead, because the browser throws away the whole block on one
    syntax error.  That is exactly how /charts shipped blank with no working
    indicator or drawing buttons: Python string escaping had turned a '\\n'
    inside a JS literal into a real newline.  Markup checks cannot see it, so
    the script is handed to `node --check` when node is available.
    """
    node = shutil.which("node")
    if not node:
        print("SKIP page js     <- node not installed, inline scripts unchecked")
        return
    broken: list[str] = []
    checked = 0
    for path in PAGES:
        code, body = fetch(base + path)
        if code != 200:
            continue                    # already reported by the page loop
        text = body.decode("utf-8", errors="replace")
        for n, src in enumerate(re.findall(r"<script>(.*?)</script>", text, re.S), 1):
            if not src.strip():
                continue
            checked += 1
            fd, name = tempfile.mkstemp(suffix=".js", text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(src)
                res = subprocess.run([node, "--check", name],
                                     capture_output=True, text=True)
            finally:
                os.unlink(name)
            if res.returncode != 0:
                detail = " ".join(
                    (res.stderr.strip().splitlines() or ["syntax error"])[:3])
                broken.append(f"{path} script #{n}: {detail}")
                break                   # one report per page is enough
    if broken:
        for item in broken:
            print(f"FAIL page js     <- {item}", file=sys.stderr)
        raise AssertionError(
            f"{len(broken)} page script(s) do not parse - the page would be "
            f"dead in the browser even though its markup rendered")
    print(f"OK   page js     <- {checked} inline script(s) on {len(PAGES)} "
          f"pages parse (node --check)")


def news_timing() -> None:
    """The news bracket the desk trades: open T-5 s, mandatory flat T+21 s.

    Pinned here because the window shows up in the panel wording, the plan
    arithmetic (open_ms/close_ms) and the closer's own timer: moving the
    constant is the only sanctioned way to change it.
    """
    import news

    assert news.OPEN_LEAD_S == 5.0, (
        f"OPEN_LEAD_S is {news.OPEN_LEAD_S}, expected 5")
    assert news.CLOSE_LAG_S == 21.0, (
        f"CLOSE_LAG_S is {news.CLOSE_LAG_S}, expected 21")
    assert news.CLOSE_RETRY_S > 0, (
        "CLOSE_RETRY_S must stay positive - the closer retries after T+21 s")

    # The window is per plan: an operator can enter earlier/later than the
    # default and hold for a different time, and the plan's own arithmetic
    # (open_ms / close_ms) must follow exactly what was asked for.
    far = int((time.time() + 3600) * 1000)
    saved = (news._save, news._arm, dict(news._plans))
    news._load()
    news._save = lambda: None
    news._arm = lambda pid: None
    try:
        news._plans.clear()
        row = news.plan_event(1, "XAUUSD", 0.01, "BUY", "orders", 1,
                              {"dt_ms": far}, open_lead_s=12.5,
                              close_lag_s=40)
        assert row["open_ms"] == far - 12500, row
        assert row["close_ms"] == far + 40000, row
        assert row["open_lead_s"] == 12.5 and row["close_lag_s"] == 40.0, row
        for bad in ({"open_lead_s": -1}, {"open_lead_s": 601},
                    {"close_lag_s": 0}, {"close_lag_s": 3601}):
            try:
                news.plan_event(1, "XAUUSD", 0.01, "BUY", "orders", 1,
                                {"dt_ms": far}, **bad)
            except ValueError:
                continue
            raise AssertionError(f"{bad} must be refused")

        # A STOP ORDER plan arms at its OWN offset: the straddle rests
        # `stop_lead_s` seconds before the release no matter what the market
        # entry's lead is, and open_ms follows the stop lead (2026-11-30).
        # The strikes carry their OWN size: `lot` is the volume of every
        # resting stop, not a leftover from the market-entry field, so 2
        # pairs at 0.02 puts 4 x 0.02 on the broker.
        srow = news.plan_event(1, "XAUUSD", 0.02, "BUY", "stop_order", 2,
                               {"dt_ms": far}, stop_lead_s=37, gap_pips=8)
        assert srow["stop_lead_s"] == 37.0, srow
        assert srow["open_ms"] == far - 37000, srow
        assert srow["open_lead_s"] == news.OPEN_LEAD_S, srow
        assert news._arm_lead(srow) == 37.0, srow
        assert srow["lot"] == 0.02, srow
        assert srow["buy_orders"] == 2 and srow["sell_orders"] == 2, srow
        for bad in ({"stop_lead_s": -1}, {"stop_lead_s": 601}):
            try:
                news.plan_event(1, "XAUUSD", 0.02, "BUY", "stop_order", 2,
                                {"dt_ms": far}, **bad)
            except ValueError:
                continue
            raise AssertionError(f"stop order {bad} must be refused")
        for bad_lot in (0, -0.01, 101):
            try:
                news.plan_event(1, "XAUUSD", bad_lot, "BUY", "stop_order",
                                2, {"dt_ms": far})
            except ValueError:
                continue
            raise AssertionError(f"stop order lot {bad_lot} must be refused")
    finally:
        news._plans.clear()
        news._plans.update(saved[2])
        news._save, news._arm = saved[0], saved[1]


def stopexe_defaults() -> None:
    """The bracket the panel shows must be the bracket EXECUTE places."""
    import inspect

    import spot
    import stopexe

    default = inspect.signature(stopexe.stopexe_levels).parameters["distance_pips"].default
    assert default == 0.5, f"stopexe_levels default is {default}, expected 0.5"
    assert stopexe.STOPEXE_SL_PIPS == 0.5, (
        f"STOPEXE_SL_PIPS is {stopexe.STOPEXE_SL_PIPS}, expected 0.5")
    spot.read_spots = lambda *a, **k: {"XAUUSD": ("4150.00", "4150.50", "ci")}
    spot.resolve_symbol = lambda symbol, account: symbol
    stopexe.symbol_trade_levels = lambda symbol, account=None: {}
    lv = stopexe.stopexe_levels("XAUUSD", 1)
    assert lv["buy_price"] == 4151.0, lv
    assert lv["sell_price"] == 4149.5, lv
    # A 0.5-pip SL sits inside the 0.5-pip gold spread, so the floor lifts
    # it one tick past the live spread to avoid an instant stop-out.
    assert lv["spread_pips"] == 0.5, lv
    assert lv["sl_pips"] == 0.51, lv
    assert lv["buy_sl"] == 4150.49, lv
    assert lv["sell_sl"] == 4150.01, lv
    lv = stopexe.stopexe_levels("XAUUSD", 1, spread_cushion_pips=0.5)
    assert lv["sl_pips"] == 1.01, lv
    assert lv["buy_sl"] == 4149.99, lv
    assert lv["sell_sl"] == 4150.51, lv

    # The bracket must follow the BROKER's stops/freeze level, not a
    # symbol-name table: the same NZDUSD is 3.1 pips on HFM (30 points)
    # and the desk's 0.5 on a zero-level broker such as FXPro.
    spot.read_spots = lambda *a, **k: {
        "NZDUSD": ("0.56851", "0.56871", "ci")}
    levels = {"NZDUSD": {"digits": 5, "stops_level": 30, "freeze_level": 0}}
    stopexe.symbol_trade_levels = lambda symbol, account=None: levels[
        str(symbol).upper()]
    lv = stopexe.stopexe_levels("NZDUSD", 1)
    assert lv["distance_pips"] == 3.1, lv
    assert lv["sl_pips"] == 3.1, lv
    assert lv["buy_price"] == 0.56902, lv
    assert lv["sell_price"] == 0.56820, lv
    assert lv["buy_sl"] == 0.56871, lv
    assert lv["sell_sl"] == 0.56851, lv

    levels["NZDUSD"] = {"digits": 5, "stops_level": 0, "freeze_level": 0}
    lv = stopexe.stopexe_levels("NZDUSD", 1)
    assert lv["distance_pips"] == 0.5, lv
    assert lv["spread_pips"] == 2.0, lv
    assert lv["sl_pips"] == 2.1, lv
    assert lv["buy_price"] == 0.56876, lv
    assert lv["sell_price"] == 0.56846, lv
    assert lv["buy_sl"] == 0.56855, lv
    assert lv["sell_sl"] == 0.56867, lv


def stopsl_defaults() -> None:
    """STOP re-stops every open position of an account in one batch.

    Price levels are absolute (same stop on every position of the pair),
    pip levels follow the side (BUY below the bid, SELL above the ask),
    a wrong-side level is refused rather than flipped, and a level inside
    the broker's minimum distance is widened and reported as adjusted.
    """
    import executor
    import monitor
    import spot
    import stopexe
    import stopsl

    rows = [
        {"ticket": "111", "symbol": "XAUUSD", "side": "BUY",
         "volume": "0.10", "open": "4000.00"},
        {"ticket": "112", "symbol": "XAUUSD", "side": "SELL",
         "volume": "0.10", "open": "4150.00"},
        {"ticket": "113", "symbol": "USDJPY", "side": "BUY",
         "volume": "0.10", "open": "156.000"},
    ]
    spots = {"XAUUSD": ("4100.50", "4100.70", "ci"),
             "USDJPY": ("156.250", "156.253", "ci")}
    levels = {"XAUUSD": {"digits": 2, "stops_level": 30,
                         "freeze_level": 0},
              "USDJPY": {"digits": 3, "stops_level": 0,
                         "freeze_level": 0}}
    monitor.read_positions = lambda inst: [dict(r) for r in rows]
    spot.read_spots = lambda *a, **k: dict(spots)
    # no resting stop/limit orders unless a case below says otherwise
    spot.read_pending_orders = lambda inst: []
    stopexe.symbol_trade_levels = lambda symbol, account=None: dict(
        levels[str(symbol).upper()])

    plan = stopsl.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 10},
                                 "USDJPY": {"mode": "pips", "value": 10}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["111"]["sl"] == 4090.50, by_ticket["111"]
    assert by_ticket["112"]["sl"] == 4110.70, by_ticket["112"]
    assert by_ticket["113"]["sl"] == 156.150, by_ticket["113"]
    assert all(it["pips"] == 10.0 for it in plan["plan"]), plan

    plan = stopsl.build_plan(1, {"XAUUSD": {"mode": "price",
                                            "value": 4050}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["111"]["ok"] and by_ticket["111"]["sl"] == 4050.0
    assert not by_ticket["112"]["ok"], by_ticket["112"]
    assert "above the live ask" in by_ticket["112"]["error"]

    plan = stopsl.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 0.1}})
    tight = [it for it in plan["plan"] if it["ticket"] == "111"][0]
    assert tight["adjusted"], tight
    assert tight["sl"] == 4100.19, tight          # 30-point broker floor

    calls = []

    class Sender:
        def send_batch(self, *cmds, timeout=None):
            calls.append(cmds)
            return [(True, f"{c[2]}|0.0|4100.50|4100.70") for c in cmds]

    executor.sender_for = lambda account: Sender()
    res = stopsl.apply_stops(1, {"XAUUSD": {"mode": "price", "value": 4050},
                                 "USDJPY": {"mode": "pips", "value": 10}})
    assert res["applied"] == 2 and res["failed"] == 1, res
    assert len(calls) == 1 and len(calls[0]) == 2, calls
    assert all(c[0] == "SLPOS" for c in calls[0]), calls

    # ---- resting stop/limit orders take the same level -------------------
    # An order is measured from its OWN price (that is where it fills and
    # what the broker validates against) and moved with MODIFY, which keeps
    # the order's target: the tp field travels as 0.
    orders = [
        {"ticket": "9001", "symbol": "XAUUSD", "type": "BUY LIMIT",
         "volume": "0.10", "price": "4060.00", "sl": "", "tp": ""},
        {"ticket": "9002", "symbol": "XAUUSD", "type": "SELL STOP",
         "volume": "0.10", "price": "4120.00", "sl": "", "tp": ""},
    ]
    spot.read_pending_orders = lambda inst: [dict(o) for o in orders]
    plan = stopsl.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 10}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["111"]["sl"] == 4090.50, by_ticket["111"]
    assert by_ticket["9001"]["kind"] == "pending", by_ticket["9001"]
    assert by_ticket["9001"]["sl"] == 4050.0, by_ticket["9001"]
    assert by_ticket["9002"]["sl"] == 4130.0, by_ticket["9002"]
    assert plan["pending_orders"] == 2, plan

    plan = stopsl.build_plan(1, {"XAUUSD": {"mode": "price", "value": 4050}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["9001"]["ok"], by_ticket["9001"]      # below the order
    assert not by_ticket["9002"]["ok"], by_ticket["9002"]  # above the order
    assert "above the order price" in by_ticket["9002"]["error"], \
        by_ticket["9002"]

    mods = []

    class OrderSender:
        def send_batch(self, *cmds, timeout=None):
            mods.append(cmds)
            out = []
            for c in cmds:
                if c[0] == "MODIFY":
                    # order ack price|ticket|sl|tp
                    out.append((True, f"{c[1]}|{c[1]}|{c[2]}|0.0"))
                else:
                    # position ack sl|tp|bid|ask
                    out.append((True, f"{c[2]}|0.0|4100.50|4100.70"))
            return out

    executor.sender_for = lambda account: OrderSender()
    res = stopsl.apply_stops(1, {"XAUUSD": {"mode": "pips", "value": 10}})
    assert res["applied"] == 4 and res["failed"] == 0, res
    assert [c[0] for c in mods[0]] == ["SLPOS", "SLPOS", "MODIFY", "MODIFY"], \
        mods
    assert all(c[3] == "0" for c in mods[0] if c[0] == "MODIFY"), mods
    landed = {it["ticket"]: it["sl"] for it in res["plan"]}
    assert landed["9001"] == 4050.0 and landed["9002"] == 4130.0, landed
    assert res["pending_orders"] == 2, res
    spot.read_pending_orders = lambda inst: []
    executor.sender_for = lambda account: Sender()   # back to positions only

    many = [dict(rows[0], ticket=str(200 + i)) for i in range(40)]
    monitor.read_positions = lambda inst: [dict(r) for r in many]
    calls.clear()
    res = stopsl.apply_stops(1, {"XAUUSD": {"mode": "pips", "value": 5}})
    assert [len(c) for c in calls] == [32, 8], [len(c) for c in calls]
    assert res["applied"] == 40, res

    class OldSender:
        def send_batch(self, *cmds, timeout=None):
            return [(False, "unknown cmd SLPOS")] * len(cmds)

    executor.sender_for = lambda account: OldSender()
    res = stopsl.apply_stops(1, {"XAUUSD": {"mode": "pips", "value": 5}})
    assert res["applied"] == 0 and "v1.82" in res["detail"], res


def takeprofit_defaults() -> None:
    """TP re-targets every open position of an account in one batch.

    Mirror of STOP: pip targets follow the side (BUY above the bid, SELL
    below the ask), price targets are absolute, a wrong-side target is
    refused rather than flipped, and a target inside the broker's minimum
    distance is widened and reported as adjusted.  The stop is untouched.
    """
    import executor
    import monitor
    import spot
    import stopexe
    import takeprofit

    rows = [
        {"ticket": "111", "symbol": "XAUUSD", "side": "BUY",
         "volume": "0.10", "open": "4000.00"},
        {"ticket": "112", "symbol": "XAUUSD", "side": "SELL",
         "volume": "0.10", "open": "4150.00"},
        {"ticket": "113", "symbol": "USDJPY", "side": "BUY",
         "volume": "0.10", "open": "156.000"},
    ]
    spots = {"XAUUSD": ("4100.50", "4100.70", "ci"),
             "USDJPY": ("156.250", "156.253", "ci")}
    levels = {"XAUUSD": {"digits": 2, "stops_level": 30,
                         "freeze_level": 0},
              "USDJPY": {"digits": 3, "stops_level": 0,
                         "freeze_level": 0}}
    monitor.read_positions = lambda inst: [dict(r) for r in rows]
    spot.read_spots = lambda *a, **k: dict(spots)
    stopexe.symbol_trade_levels = lambda symbol, account=None: dict(
        levels[str(symbol).upper()])

    # no resting stop/limit orders unless a case below says otherwise
    spot.read_pending_orders = lambda inst: []

    plan = takeprofit.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 10},
                                      "USDJPY": {"mode": "pips", "value": 10}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["111"]["tp"] == 4110.50, by_ticket["111"]
    assert by_ticket["112"]["tp"] == 4090.70, by_ticket["112"]
    assert by_ticket["113"]["tp"] == 156.350, by_ticket["113"]
    assert all(it["pips"] == 10.0 for it in plan["plan"]), plan

    plan = takeprofit.build_plan(1, {"XAUUSD": {"mode": "price",
                                                "value": 4050}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert not by_ticket["111"]["ok"], by_ticket["111"]
    assert "above the live bid" in by_ticket["111"]["error"]
    assert by_ticket["112"]["ok"] and by_ticket["112"]["tp"] == 4050.0

    plan = takeprofit.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 0.1}})
    tight = [it for it in plan["plan"] if it["ticket"] == "111"][0]
    assert tight["adjusted"], tight
    assert tight["tp"] == 4100.81, tight           # 30-point broker floor

    calls = []

    class Sender:
        def send_batch(self, *cmds, timeout=None):
            calls.append(cmds)
            return [(True, f"{c[2]}|4100.00|4100.50|4100.70") for c in cmds]

    executor.sender_for = lambda account: Sender()
    res = takeprofit.apply_tps(1, {"XAUUSD": {"mode": "pips", "value": 10},
                                    "USDJPY": {"mode": "pips", "value": 10}})
    assert res["applied"] == 3 and res["failed"] == 0, res
    assert len(calls) == 1 and len(calls[0]) == 3, calls
    assert all(c[0] == "TPPOS" for c in calls[0]), calls

    # ---- resting stop/limit orders take the same target ------------------
    # An order is measured from its OWN price and moved with MODIFY, which
    # keeps the order's stop: the sl field travels as 0.
    orders = [
        {"ticket": "9001", "symbol": "XAUUSD", "type": "BUY LIMIT",
         "volume": "0.10", "price": "4060.00", "sl": "", "tp": ""},
        {"ticket": "9002", "symbol": "XAUUSD", "type": "SELL STOP",
         "volume": "0.10", "price": "4120.00", "sl": "", "tp": ""},
    ]
    spot.read_pending_orders = lambda inst: [dict(o) for o in orders]
    plan = takeprofit.build_plan(1, {"XAUUSD": {"mode": "pips", "value": 10}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert by_ticket["111"]["tp"] == 4110.50, by_ticket["111"]
    assert by_ticket["9001"]["kind"] == "pending", by_ticket["9001"]
    assert by_ticket["9001"]["tp"] == 4070.0, by_ticket["9001"]
    assert by_ticket["9002"]["tp"] == 4110.0, by_ticket["9002"]
    assert plan["pending_orders"] == 2, plan

    plan = takeprofit.build_plan(1, {"XAUUSD": {"mode": "price",
                                                "value": 4050}})
    by_ticket = {it["ticket"]: it for it in plan["plan"]}
    assert not by_ticket["9001"]["ok"], by_ticket["9001"]  # below the order
    assert "above the order price" in by_ticket["9001"]["error"], \
        by_ticket["9001"]
    assert by_ticket["9002"]["ok"], by_ticket["9002"]

    mods = []

    class OrderSender:
        def send_batch(self, *cmds, timeout=None):
            mods.append(cmds)
            out = []
            for c in cmds:
                if c[0] == "MODIFY":
                    # order ack price|ticket|sl|tp
                    out.append((True, f"{c[1]}|{c[1]}|0.0|{c[3]}"))
                else:
                    # position ack tp|sl|bid|ask
                    out.append((True, f"{c[2]}|0.0|4100.50|4100.70"))
            return out

    executor.sender_for = lambda account: OrderSender()
    res = takeprofit.apply_tps(1, {"XAUUSD": {"mode": "pips", "value": 10}})
    assert res["applied"] == 4 and res["failed"] == 0, res
    assert [c[0] for c in mods[0]] == ["TPPOS", "TPPOS", "MODIFY", "MODIFY"], \
        mods
    assert all(c[2] == "0" for c in mods[0] if c[0] == "MODIFY"), mods
    landed = {it["ticket"]: it["tp"] for it in res["plan"]}
    assert landed["9001"] == 4070.0 and landed["9002"] == 4110.0, landed
    assert res["pending_orders"] == 2, res
    spot.read_pending_orders = lambda inst: []
    executor.sender_for = lambda account: Sender()   # back to positions only

    many = [dict(rows[0], ticket=str(200 + i)) for i in range(40)]
    monitor.read_positions = lambda inst: [dict(r) for r in many]
    calls.clear()
    res = takeprofit.apply_tps(1, {"XAUUSD": {"mode": "pips", "value": 5}})
    assert [len(c) for c in calls] == [32, 8], [len(c) for c in calls]
    assert res["applied"] == 40, res

    class OldSender:
        def send_batch(self, *cmds, timeout=None):
            return [(False, "unknown cmd TPPOS")] * len(cmds)

    executor.sender_for = lambda account: OldSender()
    res = takeprofit.apply_tps(1, {"XAUUSD": {"mode": "pips", "value": 5}})
    assert res["applied"] == 0 and "v1.83" in res["detail"], res


def marketexe_defaults() -> None:
    """News execution is market orders; full margin spends the whole margin."""
    import executor
    import marketexe
    import spot

    assert marketexe.MARKET_BATCH <= 64, marketexe.MARKET_BATCH
    funds = {"account": 1, "known": True, "margin_free": 1000.0,
             "equity": 1000.0, "balance": 1000.0, "leverage": 500,
             "currency": "USD"}
    meta = {"broker_symbol": "XAUUSD", "ask": 4000.0, "bid": 3999.5,
            "tick_value": 1.0, "tick_size": 0.01, "contract_size": 100.0}
    marketexe.account_funds = lambda account: dict(funds)
    marketexe.symbol_meta = lambda account, symbol: dict(meta)
    # No real feed in CI: the book reads as flat unless a test says otherwise.
    marketexe._book_count = lambda account, symbol: 0
    exact_rate = marketexe._broker_margin_rate
    marketexe._broker_margin_rate = lambda *a, **k: None
    est = marketexe.estimate_positions(1, "XAUUSD", "BUY", 0.01)
    assert est["margin_per_lot"] == 800.0, est
    assert est["margin_per_position"] == 8.0, est
    assert est["positions"] == 5, est
    assert est["margin_source"] == "formula", est

    class FakeMarginSender:
        def send(self, *args, **kwargs):
            # The ack currency must match `funds` (USD): since 2026-11-10 a
            # rate quoted in another currency is refused instead of sizing a
            # basket 100x off, so a USC ack on a USD account is a bad fixture.
            return True, "10.12|4000|400|USD|0|0|1|1|0.01"

    meta.update({"broker_symbol": "XAUUSDc", "tick_value": 1.0,
                 "tick_size": 0.01, "contract_size": 1.0,
                 "volume_min": 0.01})
    marketexe._broker_margin_rate = exact_rate
    marketexe._broker_margin_cache.clear()
    marketexe._broker_margin_miss.clear()
    executor.sender_for = lambda account: FakeMarginSender()
    est = marketexe.estimate_positions(1, "XAUUSDc", "BUY", 0.1)
    assert est["margin_source"] == "broker", est
    assert est["margin_per_lot"] == 1012.0, est
    assert est["margin_per_position"] == 101.2, est
    # 1000 / 101.2 = 9.88 -> nine of those fit, but full margin keeps the
    # basket to five LARGE positions instead of spreading it thin.
    assert est["positions"] == 5, est
    full = est["full_margin"]
    assert full["positions"] == 5, full
    # The affordable TOTAL is split across five positions, biggest first,
    # and the step remainder goes to the first ones.
    assert full["lots"] == [0.20, 0.19, 0.19, 0.19, 0.19], full
    assert full["lot"] == 0.20 and full["lot_min"] == 0.19, full
    # Step rounding + the safety factor are sized into SMALLER positions
    # that ride in the same batch...
    assert full["topup_lots"] == [0.01, 0.01], full
    assert full["requested"] == 7, full
    # ...so the basket adds up to the full step-aligned free margin.
    assert full["total_lot"] == 0.98, full
    assert full["margin_total"] + full["topup_margin"] <= 1000.0, full

    funds["margin_free"] = 500.0
    small = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY")
    assert small["positions"] == 5, small
    assert small["lots"] == [0.10, 0.10, 0.10, 0.09, 0.09], small
    assert small["topup_lots"] == [0.01], small
    # 500 / 1012 = 0.494 -> 0.49 lots is every step-aligned lot that fits.
    assert small["total_lot"] == 0.49, small
    assert small["margin_total"] + small["topup_margin"] <= 500.0, small

    funds["margin_free"] = 42.0
    small = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY")
    assert small["positions"] == 4, small
    assert small["lot"] == 0.01, small
    # Below one extra minimum-lot margin there is nothing to top up with.
    assert small["topup_positions"] == 0, small
    assert small["total_lot"] == 0.04, small

    # The reported live case: two 690 USC accounts came out at 0.46 lot
    # when the full-margin pipeline should have spent 690/1250 = 0.55 lot.
    # Free margin is now split into five large positions that add up to it.
    exact = marketexe._margin_per_lot_detail
    marketexe._margin_per_lot_detail = lambda *a, **k: (1250.0, "broker", "test")
    try:
        for free, want_lot in ((690.0, 0.55), (1002.0, 0.80)):
            funds["margin_free"] = free
            case = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY")
            assert case["positions"] == 5, case
            assert case["lots"] == sorted(case["lots"], reverse=True), case
            assert case["total_lot"] == want_lot, case
            assert case["margin_total"] + case["topup_margin"] <= free, case
            assert case["margin_total"] + case["topup_margin"] >= \
                (want_lot - 0.01) * 1250.0, case
    finally:
        marketexe._margin_per_lot_detail = exact

    # The same sizing serves standard pairs, not just cent accounts: a
    # standard FX pair charged 1:30 margin, and an index quoted in 0.1-lot
    # steps (the split must never invent a below-step position).
    marketexe._margin_per_lot_detail = lambda *a, **k: (3333.0, "broker", "test")
    try:
        fx_meta = dict(meta, broker_symbol="EURUSD", volume_min=0.01,
                       volume_step=0.01, volume_max=100.0)
        fx = marketexe.full_margin_sizing(1, "EURUSD", "BUY", meta=fx_meta)
        assert fx["positions"] == 5, fx
        assert fx["lots"] == sorted(fx["lots"], reverse=True), fx
        assert fx["total_lot"] == 0.30, fx
        assert fx["margin_total"] + fx["topup_margin"] <= 1000.0, fx
    finally:
        marketexe._margin_per_lot_detail = exact
    marketexe._margin_per_lot_detail = lambda *a, **k: (500.0, "broker", "test")
    try:
        idx_meta = dict(meta, broker_symbol="US500", volume_min=0.1,
                        volume_step=0.1, volume_max=50.0)
        idx = marketexe.full_margin_sizing(1, "US500", "BUY", meta=idx_meta)
        assert min(idx["lots"]) >= 0.1 - 1e-9, idx
        assert all(abs(l * 10 - round(l * 10)) < 1e-9
                   for l in idx["lots"]), idx
        assert idx["lots"] == sorted(idx["lots"], reverse=True), idx
        assert idx["total_lot"] == 2.0, idx
        assert idx["margin_total"] + idx["topup_margin"] <= 1000.0, idx
    finally:
        marketexe._margin_per_lot_detail = exact
    funds["margin_free"] = 1000.0

    # A header that still reports margin_free=0 (EA just started / field not
    # written yet) must not read as NO FIT while the account holds equity
    # and uses no margin - that false negative is what told a funded account
    # it could not afford the broker minimum lot.
    marketexe._margin_per_lot_detail = lambda *a, **k: (1012.0, "broker", "test")
    try:
        funds.update({"margin_free": 0.0, "margin": 0.0, "equity": 1000.0})
        fresh = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY")
        assert fresh["known"] and fresh["positions"] >= 1, fresh
        assert fresh["free_margin"] == 1000.0, fresh
        assert fresh["min_lot_margin"] == 10.12, fresh
        assert fresh["shortfall"] == 0.0, fresh
    finally:
        marketexe._margin_per_lot_detail = exact
        funds.update({"margin_free": 1000.0, "margin": 0.0})
        funds.pop("margin", None)

    class FakeSender:
        def __init__(self, capacity: int):
            self.capacity = capacity
            self.opened = 0
            self.waves: list[int] = []
            self.wave_lots: list[list[str]] = []

        def send_batch(self, *commands, timeout=None):
            self.waves.append(len(commands))
            self.wave_lots.append([c[3] for c in commands])
            rows = []
            for _ in commands:
                if self.opened < self.capacity:
                    self.opened += 1
                    rows.append((True, f"4000.00|T{self.opened}|0.01"))
                else:
                    rows.append((False, "retcode 10019 - not enough money"))
            return rows

    fake = FakeSender(capacity=20)
    executor.sender_for = lambda account: fake
    spot.resolve_symbol = lambda symbol, account: symbol
    out = marketexe.place_full_margin(1, "XAUUSDc", "BUY", 0.10)
    assert out["opened"] == 5, out
    assert out["requested"] == 5, out
    assert out["lot"] == 0.20, out
    assert out["not_enough_money"] is False, out
    # 5 large split positions + 2 smaller top-ups, all in ONE wave.
    assert fake.waves == [7], fake.waves
    assert out["topup"]["requested"] == 2, out
    assert out["topup"]["opened"] == 2, out
    assert out["total_opened"] == 7, out
    assert out["total_lot"] == 0.98, out

    fake = FakeSender(capacity=5)
    executor.sender_for = lambda account: fake
    out = marketexe.place_full_margin(1, "XAUUSDc", "BUY", 0.10)
    assert out["opened"] == 5, out
    assert out["requested"] == 5, out
    assert out["not_enough_money"] is False, out
    # The sized positions all filled; only the two tiny top-ups were
    # refused, and there is no margin left to justify another wave.
    assert fake.waves == [7], fake.waves
    assert out["topup"]["requested"] == 2, out
    assert out["topup"]["opened"] == 0, out

    fake = FakeSender(capacity=3)
    executor.sender_for = lambda account: fake
    out = marketexe.place_full_margin(1, "XAUUSDc", "BUY", 0.10)
    assert out["opened"] == 3, out
    assert out["rejected"] == 2, out
    assert out["not_enough_money"] is True, out
    assert fake.waves[0] == 7, fake.waves
    assert len(fake.waves) == 2, fake.waves
    assert all(float(v) < 0.19 for v in fake.wave_lots[1]), fake.wave_lots
    assert out["topup"]["opened"] == 0, out

    # A batch whose acks were lost but whose fills landed must report what
    # the broker book holds - 4 of 5 is a success path, not "nothing opened".
    book = {"n": 0}

    class SilentSender:
        def send_batch(self, *commands, timeout=None):
            book["n"] = 4
            return [(False, "terminal 1 not responding")] * len(commands)

    saved_book = marketexe._book_count
    marketexe._book_count = lambda account, symbol: book["n"]
    executor.sender_for = lambda account: SilentSender()
    try:
        out = marketexe.place_full_margin(1, "XAUUSDc", "BUY", 0.10)
    finally:
        marketexe._book_count = saved_book
    assert out["opened"] == 4, out
    assert out["recovered"] == 4, out
    assert "4/5" in out["detail"], out
    assert "position book" in out["detail"], out
    # The un-acked top-up is reported, not silently folded into the basket.
    assert "top-up" in out["detail"], out


def scheduler_flexibility_defaults() -> None:
    """Fires never block the loop, and a lost ack never loses a position."""
    import database as db
    import executor
    import spot

    # 1) dispatch must return before the fires finish - closes and the next
    #    slots belong to the same loop, and they cannot wait for a batch.
    scheduler = executor.FutureTradeScheduler()
    done: list[int] = []

    def slow_fire(row):
        time.sleep(0.25)
        done.append(row["id"])

    scheduler._fire = slow_fire
    t0 = time.perf_counter()
    scheduler._fire_concurrently([{"id": 1}, {"id": 2}, {"id": 3}])
    dispatch_ms = (time.perf_counter() - t0) * 1000.0
    assert dispatch_ms < 120.0, dispatch_ms
    deadline = time.time() + 3.0
    while len(done) < 3 and time.time() < deadline:
        time.sleep(0.02)
    assert sorted(done) == [1, 2, 3], done
    scheduler._fire_concurrently([])          # prunes finished threads
    assert not scheduler._fires, scheduler._fires

    # 2) a batch of 5 whose acks were ALL lost but which filled 4 must count
    #    as opened (and arm the auto-close) instead of "nothing opened".
    sched = {"id": 42, "account": 1, "pair": "XAUUSD", "side": "BUY",
             "lot": 0.01, "n_positions": 5, "close_h": 1, "close_m": 0,
             "close_s": 0}
    book = {"n": 0}
    fired: list[tuple] = []
    armed: list[int] = []

    class SilentSender:
        def send_batch(self, *commands, timeout=None):
            book["n"] = 4
            return [(False, "terminal 1 not responding")] * len(commands)

        def close_all(self, *args, **kwargs):
            return True, "closed"

    class StubProber:
        def report(self):
            return {"terminals": {}}

    import broker_prober
    saved = (executor.sender_for, executor._open_count, executor.resolve_symbol,
             executor.RECONCILE_WAIT_S, executor.RETRY_DELAY_S, db.log_fired,
             executor.FutureTradeScheduler._register_close,
             spot.read_accounts, spot.read_spots, broker_prober.get_prober)
    executor._open_count = lambda account, pair: book["n"]
    executor.resolve_symbol = lambda symbol, account: symbol
    executor.RECONCILE_WAIT_S = 0.1
    executor.RETRY_DELAY_S = 0.0
    db.log_fired = lambda *a, **k: fired.append((a, k))
    executor.FutureTradeScheduler._register_close = (
        lambda self, row: armed.append(row["id"]))
    spot.read_accounts = dict
    spot.read_spots = dict
    broker_prober.get_prober = lambda: StubProber()
    try:
        executor.sender_for = lambda account: SilentSender()
        opened = {"ok": 0}
        scheduler._fire_inner(sched, opened)
        assert opened["ok"] == 4, opened
        assert armed == [42], armed
        verified = [(a, k) for a, k in fired
                    if a[7] is True and "book-verified" in str(a[8])]
        assert len(verified) == 1, fired
        assert "4/5" in str(verified[0][0][8]), verified

        # A SHORT basket the broker itself answered (margin moved between
        # sizing and fill) is the same success path: 4 acks, 1 reject,
        # close still armed - nobody waits for the fifth.
        class MarginShortSender:
            def send_batch(self, *commands, timeout=None):
                rows = []
                for i in range(len(commands)):
                    if i == len(commands) - 1:
                        rows.append((False, "retcode 10019 - not enough money"))
                    else:
                        rows.append((True, f"4000.00|T{i}|0.01"))
                return rows

        fired.clear()
        armed.clear()
        book["n"] = 0
        executor.sender_for = lambda account: MarginShortSender()
        opened = {"ok": 0}
        scheduler._fire_inner(sched, opened)
        assert opened["ok"] == 4, opened
        assert armed == [42], armed

        # Nothing answered AND the book really is flat: retry (no duplicate
        # suspicion needed), report zero, arm no close.
        attempts = {"n": 0}

        class DownSender:
            def send_batch(self, *commands, timeout=None):
                attempts["n"] += 1
                return [(False, "terminal 1 not responding")] * len(commands)

        fired.clear()
        armed.clear()
        executor.sender_for = lambda account: DownSender()
        opened = {"ok": 0}
        scheduler._fire_inner(sched, opened)
        assert opened["ok"] == 0, opened
        assert armed == [], armed
        assert attempts["n"] == executor.RETRY_MAX, attempts
    finally:
        (executor.sender_for, executor._open_count, executor.resolve_symbol,
         executor.RECONCILE_WAIT_S, executor.RETRY_DELAY_S, db.log_fired,
         executor.FutureTradeScheduler._register_close,
         spot.read_accounts, spot.read_spots,
         broker_prober.get_prober) = saved


def scheduler_restart_memory() -> None:
    """Schedules and their auto-closes survive the software being shut."""
    import datetime as dt

    import database as db
    import executor

    now = dt.datetime.now(dt.timezone.utc)
    # The real schema must carry the persisted close deadline; both queries
    # are safe no-ops against a store with no rows for id -1.
    assert isinstance(db.list_pending_closes(), list)
    assert db.set_close_fire(-1, now) is False

    scheduler = executor.FutureTradeScheduler()

    def sched(age_s: float, close_after_s: float) -> dict:
        fire = now - dt.timedelta(seconds=age_s)
        close = (fire + dt.timedelta(seconds=close_after_s)).astimezone()
        return {"id": 7, "account": 1, "pair": "XAUUSD247", "side": "BUY",
                "lot": 0.01, "n_positions": 1,
                "next_fire": fire.isoformat(timespec="seconds"),
                "close_h": close.hour, "close_m": close.minute,
                "close_s": close.second}

    calls: dict[str, list] = {"claim": [], "deactivate": [], "fired": [],
                              "set_close": [], "clear_close": []}
    saved = (db.claim_schedule, db.deactivate, db.log_fired,
             db.set_close_fire, db.clear_close_fire, db.list_pending_closes,
             executor._close_one)
    db.claim_schedule = lambda sid, exp: calls["claim"].append((sid, exp)) or True
    db.deactivate = lambda sid: calls["deactivate"].append(sid)
    db.log_fired = lambda *a, **k: calls["fired"].append(a)
    db.set_close_fire = (lambda sid, when:
                         calls["set_close"].append((sid, when)) or True)
    db.clear_close_fire = lambda sid: calls["clear_close"].append(sid)
    try:
        # 1) a slot missed while the software was off still fires on the next
        #    start, because its close window is still open.
        s = sched(executor.MAX_FIRE_LATE + 300, 3600)
        assert scheduler._claim(s) is True
        assert calls["claim"] == [(7, s["next_fire"])], calls
        assert not calls["deactivate"], calls

        # 2) a slot whose whole window (through its close time) closed while
        #    the software was off is logged as missed, not silently dropped.
        calls["claim"].clear()
        calls["deactivate"].clear()
        calls["fired"].clear()
        s = sched(2 * 86400, 600)          # fire two days ago, close 10 min on
        assert scheduler._claim(s) is False
        assert not calls["claim"], calls
        assert calls["deactivate"] == [7], calls
        assert [a[5] for a in calls["fired"]] == ["missed"], calls["fired"]
        assert calls["fired"][0][7] is False, calls["fired"]
        assert "nothing opened" in str(calls["fired"][0][8]), calls["fired"]

        # 3) the auto-close deadline is persisted with the fire and re-armed
        #    by a fresh process, which closes as soon as it is due.
        s = sched(1, 1800)
        scheduler._register_close(s)
        assert calls["set_close"], calls
        sid, persisted = calls["set_close"][-1]
        assert sid == 7 and persisted > now, calls["set_close"]

        row = dict(s, close_fire=persisted.isoformat(timespec="seconds"))
        db.list_pending_closes = lambda: [row]
        restarted = executor.FutureTradeScheduler()
        restarted._recover_pending_closes()
        assert "sch#7" in restarted._closes, restarted._closes
        assert restarted._due_closes() == []          # 30 min out - not yet
        restarted._closes["sch#7"] = (now - dt.timedelta(seconds=1), 7, 1,
                                      "XAUUSD247")
        assert restarted._due_closes() == [(7, 1, "XAUUSD247")]

        # A close that succeeds clears the stored deadline; one that fails
        # keeps it so the next start retries instead of leaving the basket.
        executor._close_one = lambda acc, pair: (True, "closed")
        restarted._close_then_clear(7, 1, "XAUUSD247")
        assert calls["clear_close"] == [7], calls
        executor._close_one = lambda acc, pair: (False, "terminal down")
        restarted._close_then_clear(7, 1, "XAUUSD247")
        assert calls["clear_close"] == [7], calls
    finally:
        (db.claim_schedule, db.deactivate, db.log_fired,
         db.set_close_fire, db.clear_close_fire, db.list_pending_closes,
         executor._close_one) = saved


def prober_catalogue_defaults() -> None:
    """A full catalogue replaces the account's previous symbol universe."""
    import broker_prober

    prober = broker_prober.BrokerProber()
    prober._store(1, {"EURUSD.Z": {"symbol": "EURUSD.Z", "trade_mode": 4}})
    prober._replace(1, {"EURUSDc.Z": {"symbol": "EURUSDc.Z", "trade_mode": 4}})
    assert set(prober._data[1]) == {"EURUSDc.Z"}, prober._data[1]
    assert set(prober._upper[1]) == {"EURUSDC.Z"}, prober._upper[1]
    prober._replace(1, {})
    assert 1 not in prober._data and 1 not in prober._upper


def symbol_resolution_defaults() -> None:
    """A cent catalogue must win over the shared live feed/other terminal."""
    import config
    import spot

    cat = {
        "XAUUSD": ["XAUUSD", "2", "1", "2", "0", "127", "0", "8",
                   "0.01", "1000", "0.01", "34", "1", "1", "0.01", "0", "0"],
        "XAUUSDc": ["XAUUSDc", "2", "1", "2", "4", "127", "0", "8",
                    "0.01", "1000", "0.01", "34", "1", "1", "0.01",
                    "4030", "4031"],
        "XAUUSD247c": ["XAUUSD247c", "2", "1", "2", "4", "127", "0", "8",
                       "0.01", "1000", "0.01", "34", "1", "1", "0.01",
                       "4030", "4031"],
        "USDCAD": ["USDCAD", "5", "1", "2", "0", "127", "0", "1",
                   "0.01", "60", "0.01", "21", "100000", "71", "0.00001",
                   "1.40616", "1.40637"],
        "USDCADc.Z": ["USDCADc.Z", "5", "1", "2", "4", "127", "0", "1",
                      "0.01", "1000", "0.01", "21", "1000", "0.71",
                      "0.00001", "1.40616", "1.40637"],
    }
    saved = (spot.read_symbol_catalogue, spot._live_spots,
             spot.detect_suffix, config.map_symbol)
    spot.read_symbol_catalogue = lambda inst: {k: list(v) for k, v in cat.items()}
    spot._live_spots = lambda: {"XAUUSD": ("4030", "4031", "ci"),
                                "USDCAD": ("1.406", "1.407", "ci")}
    spot.detect_suffix = lambda inst: ""
    config.map_symbol = lambda symbol, inst: symbol
    try:
        assert spot.resolve_symbol("XAUUSD", 1) == "XAUUSDc"
        assert spot.resolve_symbol("USDCAD", 1) == "USDCADc.Z"
        assert spot.resolve_symbol("xauusd", 1) == "XAUUSDc"
        assert spot.resolve_symbol("XAUUSDc", 1) == "XAUUSDc"
        cat["XAUUSD"][4] = "4"
        assert spot.resolve_symbol("XAUUSD", 1) == "XAUUSD"
    finally:
        (spot.read_symbol_catalogue, spot._live_spots,
         spot.detect_suffix, config.map_symbol) = saved


def port_free(host: str, port: int) -> bool:
    """True when nothing already listens on host:port.

    Without this a checkout that already runs the panel on :8000 would
    make the checks talk to THAT process and pass against stale code
    while the freshly started one died on "address already in use".
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # SO_REUSEADDR matches how waitress binds, so a port still in
        # TIME_WAIT from the previous run is not mistaken for a live one
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def wait_healthy(base: str, proc: subprocess.Popen,
                 timeout: float) -> tuple[dict | None, str | None]:
    """(health payload, problem) - the payload must come from OUR pid."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return None, "app.py exited before becoming healthy"
        try:
            code, body = fetch(f"{base}/health", timeout=1.0)
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
            continue
        try:
            payload = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            return None, f"/health answered HTTP {code} with non-JSON"
        if payload.get("pid") != proc.pid:
            return None, (f"{base} is answered by pid {payload.get('pid')!r}, "
                          f"not the app we started (pid {proc.pid})")
        if payload.get("status") not in ("healthy", "degraded"):
            return None, f"/health reported status {payload.get('status')!r}"
        return payload, None
    return None, f"app never answered {base}/health within {timeout:g}s"


def tail(path: Path, lines: int = 40) -> str:
    try:
        body = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "(no log)"
    return "\n".join(body[-lines:])


def margin_currency_guard() -> None:
    """A broker margin rate is never reused on another account/currency.

    A terminal switch (cent <-> KES demo <-> USD live) used to leave the
    previous rate in the 60 s cache, and applying it to the new account's
    free margin sized a 0.14-lot gold basket as 40+ lots per position
    (2026-11-10, the CPI plan on account 1).
    """
    import executor
    import marketexe

    class Ack:
        def __init__(self, reply: str):
            self.reply = reply

        def send(self, *a, **k):
            return True, self.reply

    meta = {"symbol": "XAUUSDc", "broker_symbol": "XAUUSDc", "ask": 4120.0,
            "contract_size": 100.0, "volume_min": 0.01}
    saved_sender = executor.sender_for
    saved_cache = dict(marketexe._broker_margin_cache)
    saved_ccy = dict(marketexe._broker_margin_ccy)
    try:
        kes = {"account": 1, "known": True, "login": "57525387",
               "currency": "KES", "leverage": 400, "margin_free": 214680.5,
               "equity": 214680.5, "margin": 0.0, "balance": 214680.5}

        # 1. A USC rate left behind by the previous account is refused, and
        #    no leverage-formula fallback guesses a basket from it either.
        executor.sender_for = lambda account: Ack(
            "10.3|4120.63|0.01|USC|0|0|0|1|0.01")
        marketexe._broker_margin_cache.clear()
        marketexe._broker_margin_ccy.clear()
        per_lot, source, note = marketexe._margin_per_lot_detail(
            1, "XAUUSDc", "BUY", meta, kes)
        assert per_lot == 0.0, (per_lot, note)
        assert source == "none", (source, note)
        assert "USC" in note, note
        sized = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY",
                                             funds=kes, meta=meta)
        assert sized["known"] is False, sized
        assert sized["positions"] == 0 and sized["lot"] == 0.0, sized

        # 2. The pain the panel showed: 214,680 KES / 1,029.95 was 40.81 a
        #    position.  With the rate refused it can never come back.
        assert sized["lot"] < 1.0, sized

        # 3. A rate in the account's own currency is still used.
        executor.sender_for = lambda account: Ack(
            "2060|4120.63|0.01|KES|0|0|0|1|0.01")
        marketexe._broker_margin_cache.clear()
        marketexe._broker_margin_ccy.clear()
        per_lot, source, _ = marketexe._margin_per_lot_detail(
            1, "XAUUSDc", "BUY", meta, kes)
        assert source == "broker", (per_lot, source)
        assert 200_000 < per_lot < 210_000, per_lot

        # 4. After a switch the new login's rate is used, not the cached one.
        executor.sender_for = lambda account: Ack(
            "10.3|4120.63|0.01|USC|0|0|0|1|0.01")
        usc = dict(kes, login="55059996", currency="USC", margin_free=726.72,
                   equity=726.72, balance=726.72)
        per_lot, source, note = marketexe._margin_per_lot_detail(
            1, "XAUUSDc", "BUY", meta, usc)
        assert source == "broker", (per_lot, source, note)
        assert 1000 < per_lot < 1100, per_lot
        sized = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY",
                                             funds=usc, meta=meta)
        assert sized["positions"] == 5, sized
        assert sized["lot"] == 0.14, sized

        # 5. A plan armed on the PREVIOUS account's symbol (XAUUSDc on a
        #    broker that only quotes XAUUSD): there is no broker rate at all,
        #    and the contract-size formula prices a USD notional into a KES
        #    balance - 212 lots of gold from 216,369 KES, every one refused.
        executor.sender_for = lambda account: Ack("unknown symbol XAUUSDc")
        marketexe._broker_margin_cache.clear()
        marketexe._broker_margin_ccy.clear()
        marketexe._broker_margin_miss.clear()
        bare = {"symbol": "XAUUSDc", "broker_symbol": "XAUUSDc",
                "ask": 4076.52, "bid": 4076.2, "contract_size": 100.0,
                "volume_min": 0.01, "volume_step": 0.01}
        per_lot, source, note = marketexe._margin_per_lot_detail(
            1, "XAUUSDc", "BUY", bare, kes)
        assert per_lot == 0.0, (per_lot, note)
        assert source == "none", (source, note)
        sized = marketexe.full_margin_sizing(1, "XAUUSDc", "BUY",
                                             funds=kes, meta=bare)
        assert sized["positions"] == 0 and sized["lot"] == 0.0, sized
    finally:
        executor.sender_for = saved_sender
        marketexe._broker_margin_cache.clear()
        marketexe._broker_margin_cache.update(saved_cache)
        marketexe._broker_margin_ccy.clear()
        marketexe._broker_margin_ccy.update(saved_ccy)


def order_magic_guard() -> None:
    """No order leaves this app with magic 0.

    A magic-0 position cannot be attributed: it looks exactly like one opened
    by another terminal signed into the same account (2026-11-30, the 0.10-lot
    XAUUSD bursts).  ``_write_cmd`` is the only funnel every send goes
    through, so refusing there covers the manual, news, scheduler, stop and
    market paths at once.
    """
    import tempfile
    from pathlib import Path as _Path

    import executor

    sender = executor.SendCommand(1)
    with tempfile.TemporaryDirectory() as tmp:
        root = _Path(tmp)
        for parts in (("OPEN", "XAUUSD", "BUY", "0.10", "0", "0", "0", "py"),
                      ("PENDING", "XAUUSD", "BUYSTOP", "0.01", "3700",
                       "0", "0", "", "pend")):
            try:
                sender._write_cmd(root, parts)
            except ValueError:
                pass
            else:
                raise AssertionError(f"{parts[0]} with magic 0 was accepted")
        assert not list(root.glob("exec_in.*.txt")), "refused command still written"
        sender._write_cmd(root, ("OPEN", "XAUUSD", "BUY", "0.01",
                                 "0", "0", "777001", "py"))
        body = next(root.glob("exec_in.*.txt")).read_text(encoding="ascii")
        assert "\t777001\tpy" in body, body

    ea = _Path(__file__).with_name("SpotDump.mq5")
    src = ea.read_text(encoding="utf-8", errors="replace")
    assert src.count("magic 0 is not a bridge magic") == 2, \
        "EA must refuse magic 0 on both OPEN and PENDING"


def pending_level_guard() -> None:
    """A resting order whose level the market already reached is refused.

    On 2026-12-01 ten SELL LIMITs typed at 3654 went to the terminal as
    SELL LIMITs at the live bid and filled on the next tick.  The level is
    now checked against the live quote before anything is written: wrong
    side (or exactly on it) is a refusal with the side it needs, not a
    trade.  The EA refuses equality too, so a hand-written command file
    cannot bypass the panel.
    """
    import app

    err = app.pending_level_error
    bid, ask = 3645.16, 3645.46
    good = [("SELLLIMIT", 3654.0), ("SELLLIMIT", 3645.40),
            ("BUYLIMIT", 3640.0), ("BUYSTOP", 3649.0),
            ("SELLSTOP", 3641.0)]
    for ptype, price in good:
        assert err(ptype, price, bid, ask, 0.01) is None, \
            f"{ptype} {price} is a valid resting level and must be allowed"
    bad = [("SELLLIMIT", bid), ("SELLLIMIT", 3600.0),
           ("BUYLIMIT", ask), ("BUYLIMIT", 3700.0),
           ("BUYSTOP", ask), ("BUYSTOP", 3600.0),
           ("SELLSTOP", bid), ("SELLSTOP", 3700.0)]
    for ptype, price in bad:
        why = err(ptype, price, bid, ask, 0.01)
        assert why, f"{ptype} {price} would fill instantly and must be refused"
        assert "instantly" in why, why

    ea = Path(__file__).with_name("SpotDump.mq5").read_text(
        encoding="utf-8", errors="replace")
    for line in ("price >= ask - gap", "price <= ask + gap",
                 "price <= bid + gap", "price >= bid - gap"):
        assert line in ea, f"EA must refuse a level sitting exactly on the quote ({line})"


def auth_redirect(base: str) -> None:
    """The token URL must land on a clean page - never loop.

    A GET page with no cookie is redirected once to the same URL carrying
    the token; that request sets the HttpOnly cookie and redirects back to
    the plain path.  The 2026-11-30 version redirected to a URL that still
    had no token, so a browser spun between two 302s and reported the
    tunnel as broken.
    """
    import http.client

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
            return None

    token = (os.getenv("MT5_API_TOKEN", "").strip() or _keys_file_token())
    if not token:
        return                       # gate off: nothing to redirect
    host = base.split("://", 1)[1]

    def get(path: str, cookie: str = ""):
        conn = http.client.HTTPConnection(host, timeout=10)
        headers = {"Cookie": cookie} if cookie else {}
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        out = (resp.status, resp.getheader("Location") or "",
               resp.getheader("Set-Cookie") or "", body)
        conn.close()
        return out

    # 1. no cookie -> 302 whose Location really carries the token
    status, location, _cookie, _body = get("/scheduled")
    assert status == 302, f"no-token page returned {status}, expected 302"
    assert "token=" in location, f"redirect {location!r} carries no token - that is a loop"
    assert not location.endswith("token=") and "token=&" not in location, location

    # 2. the token URL itself -> 302 to the SAME path, cookie set, no token
    status, location, cookie, _body = get(location)
    assert status == 302, f"token URL returned {status}, expected 302 to the clean path"
    assert "token=" not in location, f"{location!r} still carries the token"
    assert location.rstrip("/").endswith("/scheduled"), location
    assert "mt5_token=" in cookie, "the token URL did not set the auth cookie"

    # 3. with the cookie the clean path answers 200 - no loop, no 401
    jar = cookie.split(";", 1)[0]
    status, _location, _cookie, body = get(location, cookie=jar)
    assert status == 200, f"clean page with the cookie returned {status}"
    assert b"SCHEDULED TRADES" in body, "cookie session did not render the page"

    # 4. a wrong token is a plain 401, never another redirect
    status, location, _cookie, _body = get("/scheduled?token=wrong")
    assert status == 401 and not location, f"wrong token gave {status} -> {location}"

    # 5. an API call without a token is 401, not a redirect to HTML
    status, location, _cookie, _body = get("/api/clock")
    assert status == 401 and not location, f"/api/clock gave {status} -> {location}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Boot the panel and check every page renders")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--timeout", type=float, default=90.0,
                    help="seconds to wait for /health before giving up")
    ap.add_argument("--log", default="ci_app.log")
    args = ap.parse_args()

    log_path = (ROOT / args.log) if not os.path.isabs(args.log) else Path(args.log)
    base = f"http://{args.host}:{args.port}"
    env = dict(os.environ)
    # a throwaway key: CI has no stored session, and this keeps session.json
    # from ever being readable with a real deployment's key
    env.setdefault("MT5_MACHINE_KEY", "ci-smoke-throwaway-key")

    if not port_free(args.host, args.port):
        print(f"FAIL: {args.host}:{args.port} is already in use - stop whatever "
              f"serves it (or pass --port <free port>)", file=sys.stderr)
        return 2

    failures: list[str] = []
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "app.py"),
         "--host", args.host, "--port", str(args.port), "--production"],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    try:
        health, problem = wait_healthy(base, proc, args.timeout)
        if health is None:
            print(f"FAIL: {problem}", file=sys.stderr)
            print(tail(log_path), file=sys.stderr)
            return 2

        # "degraded" is normal here: CI has no Wine/MT5, so the health
        # report can only speak for the web layer, not the trade feed.
        note = "" if health["status"] == "healthy" else " (no MT5 feed - expected off-box)"
        print(f"OK   /health  <- pid {health['pid']}, status {health['status']}, "
              f"app up on {base}{note}")

        for path, marker in PAGES.items():
            code, body = fetch(base + path)
            text = body.decode("utf-8", errors="replace")
            problem = None
            if code != 200:
                problem = f"HTTP {code}"
            elif marker not in text:
                problem = f"missing marker {marker!r}"
            else:
                for needle in PAGE_NEEDLES.get(path, []):
                    if needle not in text:
                        problem = f"missing {needle!r}"
                        break
            if problem:
                failures.append(f"{path}: {problem}")
                print(f"FAIL {path:<11} <- {problem}", file=sys.stderr)
            else:
                print(f"OK   {path:<11} <- 200, {len(body)} bytes, rendered {marker!r}")

        try:
            check_page_scripts(base)
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"page scripts: {exc}")

        # The globe map is ~1.4 MB of JSON; it must ship gzipped (~140 KB)
        # or the Factory page takes seconds to paint on a slow link.
        try:
            map_headers = {"Accept-Encoding": "gzip"}
            map_token = (os.getenv("MT5_API_TOKEN", "").strip()
                         or _keys_file_token())
            if map_token:
                map_headers["X-API-Token"] = map_token
            req = urllib.request.Request(
                base + "/api/factory/map", headers=map_headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                encoding = resp.headers.get("Content-Encoding")
                compressed = len(resp.read())
            assert encoding == "gzip", f"Content-Encoding {encoding!r}, expected gzip"
            assert compressed < 400_000, (
                f"compressed map is {compressed} bytes, expected < 400 KB")
            print(f"OK   map gzip  <- {compressed} bytes compressed (raw ~1.4 MB)")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"factory map gzip: {exc}")
            print(f"FAIL map gzip  <- {exc}", file=sys.stderr)

        for path in APIS:
            try:
                code, body = fetch(base + path)
            except (urllib.error.URLError, OSError) as exc:
                failures.append(f"{path}: {exc}")
                print(f"FAIL {path:<11} <- {exc}", file=sys.stderr)
                continue
            try:
                payload = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                payload = None
            if code != 200 or not isinstance(payload, dict) or payload.get("ok") is not True:
                failures.append(f"{path}: HTTP {code} not ok=true")
                print(f"FAIL {path:<11} <- HTTP {code} (expected ok=true)", file=sys.stderr)
            else:
                print(f"OK   {path:<11} <- 200, ok=true")

        try:
            symbol_resolution_defaults()
            print("OK   symbols   <- cent catalogue wins over shared feed "
                  "(XAUUSDc / USDCADc.Z)")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"symbol resolution: {exc}")
            print(f"FAIL symbols   <- {exc}", file=sys.stderr)

        try:
            stopexe_defaults()
            print("OK   stopexe   <- default bracket \u00b10.5 pips (1.0 total), "
                  "broker/spread-adaptive SL")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"stopexe defaults: {exc}")
            print(f"FAIL stopexe   <- {exc}", file=sys.stderr)

        try:
            news_timing()
            print("OK   news      <- opens T-5 s (stops at their own lead), "
                  "mandatory close T+21 s, "
                  "closer verifies and retries")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"news timing: {exc}")
            print(f"FAIL news      <- {exc}", file=sys.stderr)

        try:
            stopsl_defaults()
            print("OK   stopsl    <- one level per pair moved onto every open "
                  "position and resting order in one batch, broker floor "
                  "respected")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"stopsl defaults: {exc}")
            print(f"FAIL stopsl   <- {exc}", file=sys.stderr)

        try:
            takeprofit_defaults()
            print("OK   takeprofit <- one target per pair moved onto every "
                  "open position and resting order in one batch, stops "
                  "untouched")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"takeprofit defaults: {exc}")
            print(f"FAIL takeprofit <- {exc}", file=sys.stderr)

        try:
            marketexe_defaults()
            print("OK   marketexe <- market orders, full margin split across "
                  "five large positions and spent in one batch")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"marketexe defaults: {exc}")
            print(f"FAIL marketexe <- {exc}", file=sys.stderr)

        try:
            margin_currency_guard()
            print("OK   margin    <- broker rate never reused across accounts "
                  "or currencies after a switch")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"margin currency guard: {exc}")
            print(f"FAIL margin    <- {exc}", file=sys.stderr)

        try:
            pending_level_guard()
            print("OK   levels    <- a resting level at/through the market is "
                  "refused, not filled")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"pending level guard: {exc}")
            print(f"FAIL levels   <- {exc}", file=sys.stderr)

        try:
            auth_redirect(base)
            print("OK   auth      <- token URL redirects to a clean page once "
                  "(no 302 loop, API stays 401)")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"auth redirect: {exc}")
            print(f"FAIL auth     <- {exc}", file=sys.stderr)

        try:
            order_magic_guard()
            print("OK   magic     <- no order leaves the app with magic 0 "
                  "(unattributable to this client)")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"order magic guard: {exc}")
            print(f"FAIL magic     <- {exc}", file=sys.stderr)

        try:
            scheduler_flexibility_defaults()
            print("OK   scheduler  <- fires in own threads, lost acks -> book "
                  "verified")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"scheduler flexibility: {exc}")
            print(f"FAIL scheduler <- {exc}", file=sys.stderr)

        try:
            scheduler_restart_memory()
            print("OK   restart   <- missed slots fire on the next start, "
                  "auto-close persisted and re-armed")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"scheduler restart memory: {exc}")
            print(f"FAIL restart   <- {exc}", file=sys.stderr)

        try:
            prober_catalogue_defaults()
            print("OK   prober    <- full catalogue replaces old account symbols")
        except Exception as exc:                       # noqa: BLE001 - reported below
            failures.append(f"prober catalogue: {exc}")
            print(f"FAIL prober    <- {exc}", file=sys.stderr)

        if failures:
            print(f"\n{len(failures)} check(s) failed - app log tail:", file=sys.stderr)
            print(tail(log_path), file=sys.stderr)
            return 1
        print("\nall pages and endpoints rendered")
        return 0
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
