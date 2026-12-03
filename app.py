#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import datetime as dt
import hmac
import json
import logging
import os
import signal
import sys
import threading
import time
from functools import wraps
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode

from flask import (Flask, Response, g, jsonify, redirect, request)

from config import CONFIG, setup_logging, validate_config

import front
import database as db
from info import snapshot
from spot import (read_spots, feed_age, term_running, read_header,
                  resolve_symbol, read_accounts, pick_terminal)
from executor import start_scheduler, sender_for
from monitor import read_positions, account_info, foreign_positions
import stopexe as stopexe_mod
import stopsl
import takeprofit
import ms as ms_mod
import marketexe
import metrics
import broker_prober
import account_engine
import news as news_mod

logging.getLogger('werkzeug').setLevel(logging.WARNING)

log = setup_logging(__name__)

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False
app.config["JSONIFY_PRETTYPRINT_REGULAR"] = False

# Optional bearer-token gate for the public tunnel.  Unset (the default)
# keeps the old loopback-only behaviour; set MT5_API_TOKEN in the same
# environment that starts app.py and every page/API call must present it
# as `Authorization: Bearer ...`, `X-API-Token`, `?token=` or the cookie
# set by the first browser visit.  /health stays reachable so run.sh and
# CI can probe it, but account details are stripped until authenticated.
def _token_from_keys_file() -> str:
    """Fallback for a hand-started app.py: read the same gitignored
    keys.txt that tunnel.sh loads, so the gate cannot be on in the launcher
    and off in the app (that mismatch makes tunnel.sh refuse to start)."""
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

_API_TOKEN = (os.getenv("MT5_API_TOKEN", "").strip()
              or _token_from_keys_file())
_AUTH_COOKIE = "mt5_token"
_AUTH_MAX_AGE = 30 * 24 * 3600

def _request_is_https() -> bool:
    proto = str(request.headers.get("X-Forwarded-Proto") or "")
    proto = proto.split(",", 1)[0].strip().lower()
    return request.is_secure or proto == "https"

def _supplied_token() -> str:
    auth = str(request.headers.get("Authorization") or "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return str(request.headers.get("X-API-Token")
               or request.args.get("token")
               or request.cookies.get(_AUTH_COOKIE)
               or "").strip()

def _set_auth_cookie(response):
    response.set_cookie(_AUTH_COOKIE, _API_TOKEN, max_age=_AUTH_MAX_AGE,
                        httponly=True, samesite="Lax",
                        secure=_request_is_https(), path="/")
    return response

def _clean_url() -> str:
    """This page's URL with every `token` argument removed.

    The token is carried by the HttpOnly cookie after the first visit, so
    the address bar (and browser history) never keep it.  Other query
    arguments survive, so /scheduled?day=2 keeps working.
    """
    args = request.args.to_dict(flat=False)
    args.pop("token", None)
    return request.path + (("?" + urlencode(args, doseq=True)) if args else "")

_rate_limit_store: dict[str, list[float]] = {}
_rate_lock = threading.Lock()

def rate_limit(max_requests: int = 60, window: float = 60.0):
    def decorator(f: Callable) -> Callable:
        @wraps(f)
        def wrapper(*args, **kwargs):
            key = f"{request.remote_addr}:{f.__name__}"
            now = time.time()
            with _rate_lock:
                reqs = _rate_limit_store.get(key, [])
                reqs = [t for t in reqs if now - t < window]
                if len(reqs) >= max_requests:
                    return jsonify({"ok": False, "error": "Rate limit exceeded"}), 429
                reqs.append(now)
                _rate_limit_store[key] = reqs
            return f(*args, **kwargs)
        return wrapper
    return decorator

@app.before_request
def log_request():
    if request.path.startswith("/api/"):
        log.debug(f"{request.method} {request.path} from {request.remote_addr}")

@app.before_request
def authenticate():
    g.auth_ok = not _API_TOKEN
    g.auth_from_query = False
    if not _API_TOKEN or request.method == "OPTIONS" or request.path == "/favicon.ico":
        return None
    supplied = _supplied_token()
    if supplied and hmac.compare_digest(supplied.encode("utf-8"),
                                        _API_TOKEN.encode("utf-8")):
        g.auth_ok = True
        if (request.args.get("token") and request.method == "GET"
                and not request.path.startswith("/api/")):
            # The token arrived in the URL: set the HttpOnly cookie AND send
            # the browser to the same page without it, so the address bar
            # never keeps "?token=...".  Dropping this redirect (2026-11-30)
            # left every tab on the token URL and, worse, made the no-token
            # branch below redirect to a URL that still had no token - an
            # endless 302 loop the browser reports as a broken tunnel.
            g.auth_from_query = True
            return redirect(_clean_url(), code=302)
        return None
    if request.path == "/health":
        return None                  # public liveness probe; health() redacts
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    if request.method == "GET" and not request.args.get("token"):
        # A browser with no cookie must never be shown an "Unauthorized"
        # page: send it once to the same URL carrying the token, which the
        # branch above turns into a cookie + a redirect back to the clean
        # path.  A request that ALREADY carries a token (i.e. a wrong one)
        # is never redirected again - that is what caused the loop.
        args = request.args.to_dict(flat=False)
        args["token"] = [_API_TOKEN]
        target = request.path + "?" + urlencode(args, doseq=True)
        return redirect(target, code=302)
    return ("Unauthorized - open this URL once with ?token=<MT5_API_TOKEN>",
            401, {"Content-Type": "text/plain; charset=utf-8"})

@app.after_request
def add_security_headers(response):
    origin = os.getenv("MT5_CORS_ORIGIN", "").strip()
    if origin and origin != "*":
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = \
            "Content-Type, Authorization, X-API-Token"
        response.headers["Vary"] = "Origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # Every HTML page is regenerated from front.py per request, but without a
    # cache header browsers keep a heuristic copy - after a restart the panel
    # can still show the previous UI (a newly added button looks missing).
    # JSON payloads keep their own explicit Cache-Control where it matters.
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store, max-age=0"
    if getattr(g, "auth_from_query", False):
        _set_auth_cookie(response)
        g.auth_from_query = False
    return response

@app.after_request
def gzip_json(response):
    """Compress JSON bodies the UI polls and the full HTML pages.

    /api/charts is ~50 KB at 4 Hz and /api/panel ~35 KB at ~2 Hz; the
    pages themselves are 82-150 KB, all gzipping ~3.5x.  Over a phone
    tunnel that was the lag (the server side of any of them is ~20 ms).
    Bodies under 2 KB are left alone - the gzip header costs more than the
    saving - and anything already encoded (the factory map) is untouched.
    """
    if (response.headers.get("Content-Encoding")
            or response.mimetype not in ("application/json", "text/html")
            or response.is_streamed
            or response.direct_passthrough
            or request.method == "HEAD"
            or "gzip" not in str(request.headers.get("Accept-Encoding") or "").lower()):
        return response
    try:
        raw = response.get_data()
    except Exception:
        return response
    if len(raw) < 2048:
        return response
    try:
        import gzip
        body = gzip.compress(raw, 5)
    except Exception:
        return response
    response.set_data(body)
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(body))
    response.headers["Vary"] = "Accept-Encoding"
    return response

@app.route("/api/<path:_p>", methods=["OPTIONS"])
def api_preflight(_p):
    origin = os.getenv("MT5_CORS_ORIGIN", "").strip()
    if origin and origin != "*":
        return ("", 204, {"Access-Control-Allow-Origin": origin,
                          "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
                          "Access-Control-Allow-Headers":
                              "Content-Type, Authorization, X-API-Token",
                          "Vary": "Origin"})
    return ("", 204)

@app.get("/")
def page_dashboard():
    return front.render_dashboard()

@app.get("/panel")
def page_panel():
    return front.render_panel()

@app.get("/scheduled")
def page_scheduled():
    return front.render_scheduled()

@app.get("/factory")
def page_factory():
    return front.render_factory()

@app.get("/accounts")
def page_accounts():
    return front.render_accounts()

@app.get("/charts")
def page_charts():
    return front.render_charts()

@app.get("/api/factory/map")
@rate_limit(max_requests=60, window=60)
def api_factory_map():
    try:
        payload = _factory_map_payload()
    except Exception as exc:
        log.error(f"factory map unavailable: {exc}")
        return _fail(f"factory map unavailable: {exc}", code=503)
    accepts_gzip = "gzip" in str(
        request.headers.get("Accept-Encoding") or "").lower()
    if accepts_gzip:
        resp = Response(_factory_map_gzip_bytes(payload),
                        mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
    else:
        resp = jsonify(payload)
    resp.headers["Vary"] = "Accept-Encoding"
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp

@app.get("/api/factory/news")
@rate_limit(max_requests=240, window=60)
def api_factory_news():
    snap = _factory_news_snapshot(force=request.args.get("force") == "1")
    return jsonify({"ok": True, "now_ms": int(time.time() * 1000), **snap})

@app.get("/health")
def health():
    health = {
        "status": "healthy",
        "timestamp": dt.datetime.now().isoformat(),
        "version": "2.0.0",
        # which process answers here - CI's smoke check uses this to prove it
        # is talking to the app it started and not a leftover server
        "pid": os.getpid(),
        "components": {}
    }

    try:
        db.list_future_trades(active_only=True)
        health["components"]["database"] = "ok"
    except Exception as e:
        health["components"]["database"] = f"error: {e}"
        health["status"] = "degraded"

    for inst in (1, 2):
        running = term_running(inst)
        age = feed_age(inst)
        stale = age > CONFIG.bridge_stale_seconds
        health["components"][f"terminal_{inst}"] = {
            "running": running,
            "feed_age_s": round(age, 2),
            "stale": stale
        }
        if not running or stale:
            health["status"] = "degraded"

    # account logins/servers are only for an authenticated caller; the
    # unauthenticated /health response stays useful to run.sh/CI without
    # leaking broker details over a public tunnel
    if getattr(g, "auth_ok", not _API_TOKEN):
        for inst in (1, 2):
            try:
                acc = read_accounts().get(inst, {})
                login = str(acc.get("login", ""))
                server = str(acc.get("server", ""))
                if login and server:
                    from config import access_point_for
                    ap = access_point_for(server)
                    health["components"][f"access_point_{inst}"] = {
                        "login": login,
                        "server": server,
                        "access_point": ap
                    }
            except Exception:
                pass

    sched = getattr(sys.modules[__name__], "_scheduler", None)
    health["components"]["scheduler"] = "running" if sched and sched.is_alive() else "stopped"

    health["components"]["metrics"] = "running" if metrics.is_running() else "stopped"

    health["components"]["broker_prober"] = ("running" if broker_prober.get_prober().is_running()
                                              else "stopped")

    code = 200 if health["status"] == "healthy" else 503
    return jsonify(health), code

def _acc_panel(acc_snapshot: dict, inst: int) -> dict:
    out = dict(acc_snapshot)
    out["positions"] = read_positions(inst)
    try:
        from spot import read_pending_orders
        out["pendings"] = read_pending_orders(inst)
    except Exception:
        out["pendings"] = []
    return out

_sys_cache: dict = {}
_sys_cache_ts: float = 0.0
_SYS_CACHE_TTL_S = 0.5

def _system() -> dict:
    global _sys_cache, _sys_cache_ts
    now = time.time()
    if _sys_cache and now - _sys_cache_ts < _SYS_CACHE_TTL_S:
        return _sys_cache
    sched_alive = bool(getattr(sys.modules[__name__], "_scheduler", None)
                       and getattr(sys.modules[__name__], "_scheduler", None).is_alive())
    sys_info = {
        "scheduler": sched_alive,
        "metrics": bool(metrics.is_running()),
        "schedules_active": len(db.list_future_trades(active_only=True)),
        "version": "2.0.0"
    }
    for inst in (1, 2):
        age = feed_age(inst)
        try:
            login = read_accounts().get(inst, {}).get("login", "")
            term = pick_terminal(login) if login else None
            h = read_header(term["trades_path"]) if term else {}
        except Exception:
            h = {}
        logged_in = bool(str(h.get("login", "")) not in ("", "0"))
        sys_info[f"t{inst}"] = {
            "running": term_running(inst),
            "age": age,
            "stale": age > CONFIG.bridge_stale_seconds,
            "logout": (not logged_in and not (age > CONFIG.bridge_stale_seconds)),
            "logged_in": logged_in,
        }
    _sys_cache = sys_info
    _sys_cache_ts = now
    return sys_info


# ---------------- full-margin module (fast news-window execution) ----------------
# Same execution window as the StopExe news scheduler (T-5 s -> open, T+21 s
# -> close = 26 s wide), but the entry is an immediate MARKET order on the
# chosen side instead of a buy-stop + sell-stop straddle.  Closer is always
# armed for these plans (every scheduled news trade, margin or StopExe,
# gets a T+21 s flat), and the margin plans additionally keep a real backstop
# closer task alive) so a mis-fire, a stuck terminal, or a missed release
# still gets closed.

_full_margin_lock = threading.Lock()


def full_margin_plans() -> list[dict]:
    """Full-margin plans currently armed (from the news module's shared plan
    store).  These are the plans the full-margin button creates and the panel
    shows under the full-margin filter.
    """
    try:
        rows = [p for p in news_mod.plans()
                if str(p.get("side", "")).upper() in ("BUY", "SELL")]
    except Exception:
        rows = []
    return rows


@app.get("/api/fullmargin/plans")
@rate_limit(max_requests=300, window=60)
def api_fullmargin_plans():
    return jsonify({"ok": True, "now_ms": int(time.time() * 1000),
                    "plans": full_margin_plans()})


@app.post("/api/fullmargin/plan")
@rate_limit(max_requests=30, window=60)
def api_fullmargin_plan():
    """Arm a full-margin news plan: market entry on the chosen side 5 s
    before the release (fast real-time order), then flat 26 s later.
    Closer is always ON for these plans."""
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(d.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    _xg = _cross_gold_guard(symbol)
    if _xg:
        return _xg
    side = str(d.get("side", "")).upper()
    if side not in ("BUY", "SELL"):
        return _fail("side must be BUY or SELL")
    try:
        lot = float(d.get("lot", 0))
    except (TypeError, ValueError):
        return _fail("bad lot")
    if not 0 < lot <= 100:
        return _fail("lot out of range")
    mode = str(d.get("mode") or "full_margin").lower()
    if mode not in ("orders", "full_margin"):
        return _fail("mode must be orders or full_margin")
    try:
        positions = int(d.get("positions",
                              d.get("n", d.get("orders", 1))) or 1)
    except (TypeError, ValueError):
        return _fail("bad positions")
    if mode == "orders" and not 1 <= positions <= marketexe.MAX_POSITIONS:
        return _fail(f"positions must be 1..{marketexe.MAX_POSITIONS}")
    try:
        open_lead_s, close_lag_s = _plan_offsets(d)
    except ValueError as exc:
        return _fail(str(exc))
    event = d.get("event") or {}
    if not isinstance(event, dict) or not event:
        return _fail("event is required (pick one from the calendar)")
    broker_sym = resolve_symbol(symbol, account)
    spots = read_spots()
    if broker_sym not in spots or not spots[broker_sym][0]:
        return _fail("no live quote for " + symbol)
    # The spot feed is shared by both terminals and can still carry the
    # PREVIOUS account's names after a switch, so it cannot say whether this
    # symbol exists on THIS terminal.  A plan armed on the other account's
    # name (XAUUSD on a cent account, or XAUUSDc after switching back) fires
    # "unknown symbol" at the release and never trades - refuse it here.
    try:
        from spot import read_symbol_catalogue
        catalogue = read_symbol_catalogue(account)
        if catalogue and not any(str(k).upper() == broker_sym.upper()
                                 for k in catalogue):
            near = sorted(k for k in catalogue
                          if str(k).upper().startswith(str(symbol)[:3].upper()))[:4]
            return _fail(
                f"{broker_sym} is not quoted on account {account}'s terminal "
                f"- that plan would fire \"unknown symbol\" and never trade"
                + (f" (this account quotes {', '.join(near)})" if near else ""))
    except Exception:
        pass
    try:
        _sym = broker_prober.get_prober().report()["terminals"] \
            .get(str(account), {}).get(broker_sym)
        if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
            return _fail(f"{symbol} is DISABLED for trading by the broker "
                         f"on account {account} (trade_mode=0, retcode 10017)")
    except Exception:
        pass
    if mode == "orders":
        lot_err = _lot_check(account, broker_sym, lot)
        if lot_err:
            return _fail(lot_err)
    else:
        try:
            sizing = marketexe.full_margin_sizing(account, symbol, side)
        except Exception as exc:
            return _fail(f"full margin sizing failed: {exc}")
        if (not sizing.get("known")
                or int(sizing.get("positions") or 0) < 1
                or float(sizing.get("lot") or 0.0) <= 0):
            free = sizing.get("free_margin")
            need = sizing.get("min_lot_margin") or 0.0
            unit = sizing.get("min_lot") or sizing.get("volume_min") or 0.01
            cur = sizing.get('currency', '') or 'account units'
            msg = "NO FIT: not enough free margin for the broker minimum lot"
            if free is not None and need:
                msg += (f" - {unit:g} lot needs {need:,.2f} {cur}, "
                        f"free {free:,.2f} {cur}")
            elif free is not None:
                msg += f" (free {free:g} {cur})"
            return _fail(msg)
    try:
        plan = news_mod.plan_event(account, symbol, lot, side, mode,
                                   positions, event,
                                   open_lead_s=open_lead_s,
                                   close_lag_s=close_lag_s)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    at = dt.datetime.fromtimestamp(plan["event_ms"] / 1000.0,
                                   dt.timezone.utc)
    size = ("FULL MARGIN AUTO (whole free margin, up to 5 positions)"
            if plan["mode"] == "full_margin"
            else f"{plan['positions']}x{plan['lot']:g}")
    lead = float(plan.get("open_lead_s", 5.0))
    lag = float(plan.get("close_lag_s", 21.0))
    return _ok({"plan": plan,
                "detail": f"full-margin plan #{plan['id']} armed for {plan['symbol']} "
                          f"{plan['side']} {size} at "
                          f"{at:%H:%M:%S} UTC (T-{lead:g} s, market) - "
                          f"closer ON at T+{lag:g} s"})


@app.post("/api/fullmargin/cancel")
@rate_limit(max_requests=60, window=60)
def api_fullmargin_cancel():
    d = request.get_json(silent=True) or {}
    pid = str(d.get("id", "")).strip()
    if not pid:
        return _fail("id is required")
    try:
        plan = news_mod.cancel(pid)
    except ValueError as exc:
        return _fail(str(exc))
    return _ok({"plan": plan, "detail": f"full-margin plan #{pid} cancelled"})


@app.get("/api/fullmargin/quotes")
@rate_limit(max_requests=120, window=60)
def api_fullmargin_quotes():
    """Live QUOTE/SLIPPAGE/ACCESS-POINT + Pepperstone-account wiring probe for
    the full-margin module.  No order is placed - this is the 'make sure it
    will work on the Pepperstone accounts' readiness check, including the
    AUDUSD StopExe + AUD CPI news stop-scheduling plumbing (same resolver,
    same access-point routing, same closer toggle).

    Returns per-account: current symbol mapping, live tick, the access point
    that would be used for the account's server, whether the symbol is
    tradeable right now, and the StopExe bracket the AUDUSD plan would use.
    """
    try:
        account = int(request.args.get("account", 0) or 0)
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(request.args.get("symbol", "")).strip().upper() or "AUDUSD"
    out: dict = {"account": account, "symbol": symbol,
                  "broker_symbol": "", "ask": None, "bid": None,
                  "access_point": "", "tradeable": False,
                  "stopexe_bracket": None, "note": ""}
    try:
        acc = read_accounts().get(account, {})
        server = str(acc.get("server", ""))
        out["server"] = server
        from config import access_point_for
        ap = access_point_for(server)
        out["access_point"] = ap or server
        if not server:
            out["note"] = "account not logged in yet - no server to route on"
            return jsonify({"ok": True, **out})
    except Exception as exc:
        out["note"] = f"account metadata read failed: {exc}"
        return jsonify({"ok": True, **out})
    try:
        bs = resolve_symbol(symbol, account)
        out["broker_symbol"] = bs
    except Exception as exc:
        out["note"] = f"resolve_symbol failed: {exc}"
        return jsonify({"ok": True, **out})
    spots = read_spots()
    tick = spots.get(bs)
    if tick and tick[0]:
        out["bid"], out["ask"] = tick[0], tick[1]
    else:
        out["note"] = "no live tick for " + symbol
        return jsonify({"ok": True, **out})
    try:
        _sym = broker_prober.get_prober().report()["terminals"] \
            .get(str(account), {}).get(bs)
        if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
            out["note"] = (f"{symbol} DISABLED on this account "
                            f"(trade_mode=0, retcode 10017)")
            return jsonify({"ok": True, **out})
    except Exception:
        pass
    out["tradeable"] = True
    if symbol.upper() == "AUDUSD":
        try:
            lv = stopexe_mod.stopexe_levels(symbol, account,
                                            stopexe_mod.STOPEXE_DISTANCE_PIPS,
                                            stopexe_mod.STOPEXE_SL_PIPS,
                                            stopexe_mod.STOPEXE_SPREAD_CUSHION_PIPS)
            out["stopexe_bracket"] = lv
        except ValueError as exc:
            out["note"] = f"AUDUSD StopExe level calc failed: {exc}"
    else:
        out["note"] = (f"stopexe_bracket only returned for AUDUSD "
                        f"(requested {symbol})")
    server = str(out.get("server", "")).strip()
    if server.lower().startswith("pepperstone"):
        if not out.get("access_point") or out["access_point"] == server:
            out["note"] = (out["note"] + " | " if out["note"] else "") + (
                "Pepperstone access point not resolved for this server - "
                "save its host:port in access_points.env before scheduling")
    elif not server:
        out["note"] = (out["note"] + " | " if out["note"] else "") + (
            "no logged-in account - live routing cannot be proven here")
    return jsonify({"ok": True, **out})


# Basic smoke check for the new full-margin + closer-wiring paths at import
# time: the plan/cancel/quotes endpoints must exist and resolve.  These calls
# are guarded so an empty/no-terminal environment (CI, first boot) does not
# turn a successful import into a fatal one.
_full_margin_smoke_warnings: list[str] = []
try:
    if not isinstance(full_margin_plans(), list):
        _full_margin_smoke_warnings.append("full_margin_plans() did not return a list")
except Exception as exc:
    _full_margin_smoke_warnings.append(f"full_margin_plans() raised: {exc}")
try:
    assert callable(api_fullmargin_plan)
    assert callable(api_fullmargin_cancel)
    assert callable(api_fullmargin_quotes)
    assert callable(api_fullmargin_plans)
except AssertionError as exc:
    _full_margin_smoke_warnings.append(f"full-margin endpoint missing: {exc}")


def _plan_offsets(d: dict) -> tuple[float | None, float | None]:
    """Per-plan news window (seconds before / after the release).

    Both are optional: None keeps the module defaults (T-5 s / T+21 s), and
    the range check lives in news.plan_event so every caller gets it.
    """
    try:
        lead = d.get("open_before_s", d.get("open_lead_s"))
        lag = d.get("close_after_s", d.get("close_lag_s"))
        lead = None if lead in (None, "") else float(lead)
        lag = None if lag in (None, "") else float(lag)
    except (TypeError, ValueError):
        raise ValueError("bad open/close timing (seconds)")
    return lead, lag


def _stop_lead(d: dict) -> float | None:
    """Seconds before the release a STOP ORDER bracket is armed.

    None keeps the news default; the range check lives in
    news.plan_event so every caller gets the same one.
    """
    try:
        raw = d.get("stop_before_s", d.get("stop_lead_s"))
        return None if raw in (None, "") else float(raw)
    except (TypeError, ValueError):
        raise ValueError("bad stop-order arming time (seconds)")


def _ok(payload: dict | None = None):

    j = {"ok": True}
    if payload:
        j.update(payload)
    return jsonify(j)

def _lot_check(account: int, broker_symbol: str, lot: float) -> str | None:
    """Reject lots the broker will refuse, using probed volume limits.

    Returns an error string, or None when the lot is fine (or when no
    probe data exists yet - never block trading on missing metadata).
    DISABLED symbols (broker trade_mode=0, retcode 10017 - e.g. HFM's
    unsuffixed base pairs while only the .Z variants trade) are rejected
    here too, so manual /api/trade and /api/order get the same guard the
    scheduler already had.  Observed 2026-10-13 as repeated 10017s.
    """
    try:
        syms = broker_prober.get_prober().report()["terminals"].get(str(account), {})
        info = syms.get(broker_symbol)
        if info is None:
            # case-insensitive fallback (Deriv "Boom 1000 Index" etc.)
            for k, v in syms.items():
                if str(k).upper() == str(broker_symbol).upper():
                    info = v
                    break
    except Exception:
        return None
    if not info:
        return None
    try:
        if int(info.get("trade_mode", 4)) == 0:
            return (f"{broker_symbol} is DISABLED for trading by the broker "
                    f"on account {account} (trade_mode=0, retcode 10017) - "
                    f"pick the tradeable variant (e.g. {broker_symbol}.Z)")
    except (TypeError, ValueError):
        pass
    try:
        vmin = float(info.get("volume_min", 0) or 0)
        vmax = float(info.get("volume_max", 0) or 0)
        step = float(info.get("volume_step", 0) or 0)
    except (TypeError, ValueError):
        return None
    if vmin > 0 and lot < vmin - 1e-9:
        return (f"lot {lot:g} is below the broker minimum {vmin:g} for "
                f"{broker_symbol} on account {account}")
    if vmax > 0 and lot > vmax + 1e-9:
        return (f"lot {lot:g} is above the broker maximum {vmax:g} for "
                f"{broker_symbol} on account {account}")
    if step > 0:
        steps = round(lot / step)
        if abs(steps * step - lot) > 1e-6:
            near = steps * step
            return (f"lot {lot:g} is not a multiple of the broker step "
                    f"{step:g} for {broker_symbol} - nearest: {near:g}")
    return None

def _fail(msg: str, code: int = 400):
    return jsonify({"ok": False, "error": msg}), code

def _cross_gold_guard(symbol: str):
    """Refuse gold priced in a non-USD currency (XAUEUR, XAUGBP, ...).

    Execution is USD gold only; XAUEUR is a different instrument and must
    not be armed in place of XAUUSD.
    """
    try:
        from spot import is_cross_gold
    except Exception:
        return None
    if symbol and is_cross_gold(symbol):
        return _fail(f"{symbol} is cross-currency gold - trade XAUUSD "
                     f"(or this account's XAUUSD variant) instead")
    return None

# ---------------- factory HUD (scheduled-trades sub-section) ----------------
# factory.py draws its HUD with tkinter/PIL, which cannot run inside a
# browser (and needs a display).  The web page renders the same HUD
# client-side instead: the static map geometry is exported once here and
# every frame (clock + globe rotation + hover) is drawn on a canvas with
# requestAnimationFrame, so there is no per-frame server round-trip - that
# is the low-latency path.  Only the slowly-changing news feed is polled.
_factory_map_cache: dict | None = None
# The 5.3x payload is ~1.4 MB of JSON but gzips 10x (coordinate arrays are
# very regular), which is the difference between a globe that appears in
# ~0.8 s and one that takes ~8 s on a phone-grade link.  Compressed once
# with the payload and cached with it.
_factory_map_gzip: bytes | None = None
_factory_map_lock = threading.Lock()
_factory_map_gzip_lock = threading.Lock()
_factory_state_lock = threading.Lock()
_factory_news: dict = {"events": [], "source": "loading", "ts": 0.0,
                       "last_try": 0.0, "busy": False, "error": ""}
# Last good feed on disk.  A restart used to paint the Factory globe and the
# panel's event ladder empty until a ForexFactory round trip (up to the 6 s
# timeout, longer on a bad network) came back.  Loading the previous feed at
# boot means the markers are there on the first frame; the stale age shown in
# the HUD is honest, and the normal refresh replaces it in the background.
_FACTORY_NEWS_CACHE = (Path(__file__).resolve().parent / "data" /
                       "factory_news.json")


def _factory_news_load_cache() -> None:
    try:
        raw = json.loads(_FACTORY_NEWS_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    events = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(events, list):
        return
    rows = [e for e in events if isinstance(e, dict) and e.get("dt")]
    if not rows:
        return
    try:
        ts = float(raw.get("ts") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    with _factory_state_lock:
        _factory_news["events"] = rows
        _factory_news["source"] = f"{raw.get('source') or 'feed'} (cached)"
        _factory_news["ts"] = ts
        _factory_news["error"] = ""


def _factory_news_save_cache(rows: list[dict], source: str, ts: float) -> None:
    try:
        _FACTORY_NEWS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FACTORY_NEWS_CACHE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"events": rows, "source": source, "ts": ts},
                                  separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, _FACTORY_NEWS_CACHE)
    except OSError as exc:
        log.warning(f"factory news: could not persist the feed: {exc}")


_factory_news_load_cache()


def _factory_b64(raw: bytes) -> str:
    import base64
    return base64.b64encode(raw).decode("ascii")


# The factory page asks for a much denser lattice than factory.py's default
# 0.63deg grid: ~200,000 dots.  Dot count scales as 1/step^2, so 5.3x
# density is step/sqrt(5.3) (~0.274deg, ~200k dots measured).  The dense
# lattice is expensive to rebuild with shapely (~2s), so it is cached as
# raw little-endian arrays.
FACTORY_DOT_MULT = 5.3


def _factory_i16(vals) -> bytes:
    """Scale degrees x100 into little-endian int16 (no numpy)."""
    from array import array
    a = array("h")
    for v in vals:
        a.append(max(-32768, min(32767, int(round(float(v) * 100.0)))))
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def _factory_dense_dots(fx) -> tuple[bytes, bytes, bytes, int, str]:
    """Build/load the 5.3x dot lattice (~200k dots) -> (lat, lon, ccy, n, source)."""
    import math
    import struct
    base = float(getattr(fx, "DOT_STEP", 0.63))
    step = base / math.sqrt(FACTORY_DOT_MULT)
    cache = os.path.expanduser(
        f"~/.cache/forex_globe_maps/dots_{FACTORY_DOT_MULT:g}x_{step:.4f}.bin")
    try:
        with open(cache, "rb") as f:
            raw = f.read()
        if raw[:8] == b"MT5FD6X1":
            n = struct.unpack_from("<I", raw, 8)[0]
            off = 12
            lat = raw[off:off + 2 * n]
            off += 2 * n
            lon = raw[off:off + 2 * n]
            off += 2 * n
            ccy = raw[off:off + n]
            off += n
            if n > 0 and off == len(raw):
                return lat, lon, ccy, n, \
                    f"NaturalEarth 50m (cached {FACTORY_DOT_MULT:g}x)"
    except OSError:
        pass

    dots, labels, source = fx.build_accurate_dots(step=step)
    lat = _factory_i16(d[0] for d in dots)
    lon = _factory_i16(d[1] for d in dots)
    from array import array
    ccy_arr = array("b")
    for c in labels:
        ccy_arr.append(fx.CCY_LIST.index(c) if c in fx.CCY_LIST else -1)
    ccy = ccy_arr.tobytes()
    n = len(dots)
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        tmp = cache + ".tmp"
        with open(tmp, "wb") as f:
            f.write(b"MT5FD6X1" + struct.pack("<I", n) + lat + lon + ccy)
        os.replace(tmp, cache)
    except OSError:
        pass
    return lat, lon, ccy, n, f"{source} \u00b7 {FACTORY_DOT_MULT:g}x dots"


def _factory_map_payload() -> dict:
    """Export factory.py's Natural Earth map as compact typed arrays.

    Int16 arrays are scaled x100 (0.01 deg resolution) and base64'd so
    the 5.3x land lattice (~200k dots) + borders ship as one ~1.4 MB response
    that the browser caches.  Everything is derived from factory's own
    cached map files; no downloads happen here after the first import.
    """
    global _factory_map_cache
    if _factory_map_cache is not None:
        return _factory_map_cache
    with _factory_map_lock:
        if _factory_map_cache is not None:
            return _factory_map_cache
        from array import array
        import factory as fx

        fx._ensure_borders()
        ccy_list = list(fx.CCY_LIST)
        lat, lon, ccy, dot_count, dot_source = _factory_dense_dots(fx)

        borders = []
        for entry in getattr(fx, "BORDERS", []):
            try:
                iso, bla, blo = entry[0], entry[1], entry[2]
            except Exception:
                continue
            if len(bla) < 2 or len(bla) != len(blo):
                continue
            pts = array("h")
            for la_v, lo_v in zip(bla, blo):
                pts.append(max(-32768, min(32767, int(round(float(la_v) * 100.0)))))
                pts.append(max(-32768, min(32767, int(round(float(lo_v) * 100.0)))))
            if sys.byteorder == "big":
                pts.byteswap()
            borders.append({"i": str(iso),
                            "p": _factory_b64(pts.tobytes())})

        countries = []
        for iso, name, geom, bounds in getattr(fx, "FULL_GEO", []):
            try:
                p = geom.representative_point()
                clon, clat = float(p.x), float(p.y)
            except Exception:
                clon = (float(bounds[0]) + float(bounds[2])) / 2.0
                clat = (float(bounds[1]) + float(bounds[3])) / 2.0
            countries.append({
                "i": str(iso), "n": str(name),
                "b": [round(float(bounds[0]), 3), round(float(bounds[1]), 3),
                      round(float(bounds[2]), 3), round(float(bounds[3]), 3)],
                "c": [round(clon, 3), round(clat, 3)],
            })

        centers = {}
        for cur, v in getattr(fx, "COUNTRIES", {}).items():
            try:
                centers[str(cur)] = [float(v[0]), float(v[1]), float(v[2]),
                                     str(v[3])]
            except Exception:
                continue
        extra = {}
        for cur, pts in getattr(fx, "EXTRA_CENTERS", {}).items():
            extra[str(cur)] = [[float(a), float(b), float(r)]
                               for a, b, r in pts]

        _factory_map_cache = {
            "ok": True,
            "ccy": ccy_list,
            "iso2ccy": {str(k): str(v)
                        for k, v in getattr(fx, "ISO_TO_CCY", {}).items()},
            "centers": centers,
            "extra": extra,
            "dots": {"lat": _factory_b64(lat),
                     "lon": _factory_b64(lon),
                     "ccy": _factory_b64(ccy)},
            "dot_count": int(dot_count),
            "borders": borders,
            "countries": countries,
            "source": dot_source,
            "generated": dt.datetime.now(dt.timezone.utc)
                            .isoformat(timespec="seconds"),
        }
        return _factory_map_cache


def _factory_map_gzip_bytes(payload: dict) -> bytes:
    """The compressed map payload, built once and shared by all callers.

    Lifted out of the route so the boot-time warm-up thread can build it too:
    the 1.4 MB payload + gzip costs ~1.1 s cold, which was landing on the
    first visitor's request.  The lock stops a request and the warm-up from
    compressing the same payload twice.
    """
    global _factory_map_gzip
    blob = _factory_map_gzip
    if blob is not None:
        return blob
    with _factory_map_gzip_lock:
        blob = _factory_map_gzip
        if blob is None:
            import gzip
            blob = gzip.compress(
                json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                compresslevel=6, mtime=0)
            _factory_map_gzip = blob
    return blob


def _factory_news_worker() -> None:
    rows: list[dict] = []
    source = "unavailable"
    err = ""
    try:
        import factory as fx
        events, source = fx.fetch_ff_events(timeout=6.0)
        for e in events[:800]:
            d = e["dt"]
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            rows.append({
                "dt": d.astimezone(dt.timezone.utc).isoformat(),
                "currency": str(e.get("currency", "?")),
                "impact": str(e.get("impact", "")),
                "title": str(e.get("title", "")),
                "forecast": str(e.get("forecast", "-")),
                "previous": str(e.get("previous", "-")),
            })
    except Exception as exc:
        err = str(exc)
    with _factory_state_lock:
        if not err:
            _factory_news["source"] = source
        if rows:
            _factory_news["events"] = rows
            _factory_news["error"] = ""
        else:
            _factory_news["error"] = err or source or "feed returned no events"
        _factory_news["ts"] = time.time()
        _factory_news["busy"] = False
        ts, kept_source = _factory_news["ts"], _factory_news["source"]
    if rows:
        _factory_news_save_cache(rows, kept_source, ts)


def _factory_news_snapshot(force: bool = False) -> dict:
    """Return the cached feed immediately; refresh in the background.

    A ForexFactory fetch can take >10 s on a bad network, so it must never
    block a request (the page polls this every few seconds).
    """
    now = time.time()
    with _factory_state_lock:
        c = _factory_news
        stale = (not c["events"]) or (now - c["ts"] > 300.0)
        if not c["busy"] and (force or stale) and (now - c["last_try"] > 5.0):
            c["busy"] = True
            c["last_try"] = now
            threading.Thread(target=_factory_news_worker, daemon=True,
                             name="factory-news").start()
        return {"events": list(c["events"]), "source": c["source"],
                "age_s": (round(max(0.0, now - c["ts"]), 1)
                          if c["ts"] else None),
                "loading": c["busy"], "error": c["error"]}


def _factory_warm() -> None:
    """Build the globe payload and prime the calendar off the request path.

    Measured cold on this box before the warm-up existed: /api/factory/map
    took 1.06 s (dense lattice + gzip) and /api/factory/news returned an
    empty event list until the first ForexFactory reply landed.  Both are
    done in a daemon at boot instead, so the Factory page and the globe's
    markers are there on the first frame.
    """
    t0 = time.perf_counter()
    try:
        _factory_news_snapshot(force=True)
    except Exception as exc:                       # noqa: BLE001 - logged
        log.warning(f"factory warm-up: calendar failed: {exc}")
    try:
        payload = _factory_map_payload()
        _factory_map_gzip_bytes(payload)
    except Exception as exc:                       # noqa: BLE001 - logged
        log.warning(f"factory warm-up: globe map failed: {exc}")
        return
    log.info(f"factory warm-up: {payload['dot_count']:,} dots + gzip ready "
             f"in {(time.perf_counter() - t0) * 1000:.0f} ms")

# ---------------- news module (release bracket + closer) ----------------
# The panel's NEWS button slides through the week's calendar (the same
# factory feed the Factory page polls) and arms a StopExe straddle 5 s
# before the release.  All timing lives in news.py; these routes only
# validate what the desk picked and hand it over.

@app.get("/api/news/events")
@rate_limit(max_requests=300, window=60)
def api_news_events():
    snap = _factory_news_snapshot(force=request.args.get("force") == "1")
    high_only = str(request.args.get("impact", "high")).lower() != "all"
    try:
        payload = news_mod.week_events(snap["events"], high_only)
    except Exception as exc:
        log.error(f"news week failed: {exc}")
        return _fail(f"news feed unavailable: {exc}", code=503)
    return jsonify({"ok": True, "now_ms": int(time.time() * 1000),
                    "source": snap["source"], "loading": snap["loading"],
                    "error": snap["error"], **payload})


@app.get("/api/news/map")
@rate_limit(max_requests=120, window=60)
def api_news_map():
    """Mini map of the country behind a news currency (SVG path data)."""
    ccy = str(request.args.get("ccy", "")).strip().upper()
    if not ccy or len(ccy) > 8 or not ccy.isalpha():
        return _fail("ccy is required (e.g. USD)")
    try:
        payload = news_mod.country_map(ccy)
    except Exception as exc:
        return _fail(f"map unavailable: {exc}", code=503)
    resp = jsonify({"ok": True, **payload})
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@app.get("/api/news/quotes")
@rate_limit(max_requests=120, window=60)
def api_news_quotes():
    """Symbols the broker probe says are tradeable AND quoting right now."""
    try:
        account = int(request.args.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    return jsonify({"ok": True, **news_mod.quotes(account)})


@app.get("/api/news/spread")
@rate_limit(max_requests=300, window=60)
def api_news_spread():
    """Live spread + effective stop-bracket gap for one symbol.

    The news STOP ORDER panel shows this so the operator sees the spread the
    broker is quoting NOW and the gap the guard will actually use, instead
    of a number copied from another broker's screen.
    """
    try:
        account = int(request.args.get("account", 0))
        gap = float(request.args.get("gap_pips", 0) or 0)
    except (TypeError, ValueError):
        return _fail("bad account / gap_pips")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(request.args.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    try:
        broker_sym = resolve_symbol(symbol, account)
        side = stopexe_mod.broker_min_distance_pips(broker_sym, account)
        guard = broker_prober.get_prober().spread_guard(
            account, broker_sym, gap if gap > 0 else None, side)
    except Exception as exc:
        return _fail(f"spread probe unavailable: {exc}", code=503)
    return _ok(guard)


@app.get("/api/news/plans")
@rate_limit(max_requests=300, window=60)
def api_news_plans():
    return jsonify({"ok": True, "now_ms": int(time.time() * 1000),
                    "plans": news_mod.plans()})


@app.get("/api/news/margin")
@rate_limit(max_requests=300, window=60)
def api_news_margin():
    """Preview fixed-lot sizing and the auto full-margin plan."""
    try:
        account = int(request.args.get("account", 0))
        lot = float(request.args.get("lot", 0))
    except (TypeError, ValueError):
        return _fail("bad account / lot")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    if not 0 < lot <= 100:
        return _fail("lot out of range")
    symbol = str(request.args.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    side = str(request.args.get("side", "BUY")).upper()
    if side not in ("BUY", "SELL"):
        return _fail("side must be BUY or SELL")
    try:
        return _ok(marketexe.estimate_positions(account, symbol, side, lot))
    except Exception as exc:
        return _fail(f"margin estimate unavailable: {exc}", code=503)


@app.post("/api/news/plan")
@rate_limit(max_requests=30, window=60)
def api_news_plan():
    """Arm an event: market BUY or SELL at T-5 s, mandatory flat at T+21 s."""
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(d.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    _xg = _cross_gold_guard(symbol)
    if _xg:
        return _xg
    side = str(d.get("side", "")).upper()
    if side not in ("BUY", "SELL"):
        return _fail("side must be BUY or SELL (one direction per account)")
    mode = str(d.get("mode", "orders")).lower()
    if mode not in ("orders", "full_margin", "stop_order"):
        return _fail("mode must be orders, full_margin or stop_order")
    try:
        lot = float(d.get("lot", 0))
        positions = int(d.get("positions", d.get("orders", 1)) or 1)
    except (TypeError, ValueError):
        return _fail("bad lot / positions")
    if not 0 < lot <= 100:
        return _fail("lot out of range")
    if mode == "orders" and not 1 <= positions <= marketexe.MAX_POSITIONS:
        return _fail(f"positions must be 1..{marketexe.MAX_POSITIONS}")
    if (mode == "stop_order"
            and not 1 <= positions <= stopexe_mod.STOPEXE_MAX_STRADDLES):
        return _fail("stop-order pairs must be 1.."
                     f"{stopexe_mod.STOPEXE_MAX_STRADDLES}")
    gap_pips = tp_pips = sl_pips = None
    if mode == "stop_order":
        try:
            gap_raw = d.get("gap_pips", d.get("dpips", d.get("distance_pips")))
            gap_pips = 8.0 if gap_raw in (None, "") else float(gap_raw)
            tp_raw = d.get("tp_pips", d.get("tp"))
            tp_pips = 0.0 if tp_raw in (None, "") else float(tp_raw)
            sl_raw = d.get("sl_pips")
            sl_pips = None if sl_raw in (None, "") else float(sl_raw)
        except (TypeError, ValueError):
            return _fail("bad stop gap / TP / SL (pips)")
    try:
        open_lead_s, close_lag_s = _plan_offsets(d)
        stop_lead_s = _stop_lead(d) if mode == "stop_order" else None
    except ValueError as exc:
        return _fail(str(exc))
    event = d.get("event") or {}
    if not isinstance(event, dict) or not event:
        return _fail("event is required (pick one from the calendar)")
    broker_sym = resolve_symbol(symbol, account)
    spots = read_spots()
    if broker_sym not in spots or not spots[broker_sym][0]:
        return _fail("no live quote for " + symbol)
    # The spot feed is shared by both terminals and can still carry the
    # PREVIOUS account's names after a switch, so it cannot say whether this
    # symbol exists on THIS terminal.  A plan armed on the other account's
    # name (XAUUSD on a cent account, or XAUUSDc after switching back) fires
    # "unknown symbol" at the release and never trades - refuse it here.
    try:
        from spot import read_symbol_catalogue
        catalogue = read_symbol_catalogue(account)
        if catalogue and not any(str(k).upper() == broker_sym.upper()
                                 for k in catalogue):
            near = sorted(k for k in catalogue
                          if str(k).upper().startswith(str(symbol)[:3].upper()))[:4]
            return _fail(
                f"{broker_sym} is not quoted on account {account}'s terminal "
                f"- that plan would fire \"unknown symbol\" and never trade"
                + (f" (this account quotes {', '.join(near)})" if near else ""))
    except Exception:
        pass
    try:
        _sym = broker_prober.get_prober().report()["terminals"] \
            .get(str(account), {}).get(broker_sym)
        if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
            return _fail(f"{symbol} is DISABLED for trading by the broker "
                         f"on account {account} (trade_mode=0, retcode 10017)")
    except Exception:
        pass
    if mode in ("orders", "stop_order"):
        lot_err = _lot_check(account, broker_sym, lot)
        if lot_err:
            return _fail(lot_err)
    else:
        try:
            sizing = marketexe.full_margin_sizing(account, symbol, side)
        except Exception as exc:
            return _fail(f"full margin sizing failed: {exc}")
        if (not sizing.get("known")
                or int(sizing.get("positions") or 0) < 1
                or float(sizing.get("lot") or 0.0) <= 0):
            free = sizing.get("free_margin")
            need = sizing.get("min_lot_margin") or 0.0
            unit = sizing.get("min_lot") or sizing.get("volume_min") or 0.01
            cur = sizing.get('currency', '') or 'account units'
            msg = "NO FIT: not enough free margin for the broker minimum lot"
            if free is not None and need:
                msg += (f" - {unit:g} lot needs {need:,.2f} {cur}, "
                        f"free {free:,.2f} {cur}")
            elif free is not None:
                msg += f" (free {free:g} {cur})"
            return _fail(msg)
    try:
        plan = news_mod.plan_event(account, symbol, lot, side, mode,
                                   positions, event,
                                   open_lead_s=open_lead_s,
                                   close_lag_s=close_lag_s,
                                   stop_lead_s=stop_lead_s,
                                   gap_pips=gap_pips,
                                   tp_pips=tp_pips,
                                   sl_pips=sl_pips)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    at = dt.datetime.fromtimestamp(plan["event_ms"] / 1000.0,
                                   dt.timezone.utc)
    if plan["mode"] == "full_margin":
        size = "FULL MARGIN AUTO (whole free margin, up to 5 positions)"
    elif plan["mode"] == "stop_order":
        size = (f"{plan['positions']}x BUY STOP + SELL STOP x{plan['lot']:g} "
                f"gap {float(plan.get('gap_pips') or 0):g}p "
                f"TP {float(plan.get('tp_pips') or 0):g}p")
    else:
        size = f"{plan['positions']}x{plan['lot']:g}"
    lead = float(plan.get("open_lead_s", 5.0))
    lag = float(plan.get("close_lag_s", 21.0))
    if plan["mode"] == "stop_order":
        arm = float(plan.get("stop_lead_s") or 0.0)
        when = f"stops set at T-{arm:g} s"
    else:
        when = f"entry at T-{lead:g} s"
    return _ok({"plan": plan,
                "detail": f"news plan #{plan['id']} armed for {plan['symbol']} "
                          f"{plan['side']} {size} at {at:%H:%M:%S} UTC "
                          f"({when}) - closer ON at T+{lag:g} s"})


@app.post("/api/news/cancel")
@rate_limit(max_requests=60, window=60)
def api_news_cancel():
    d = request.get_json(silent=True) or {}
    pid = str(d.get("id", "")).strip()
    if not pid:
        return _fail("id is required")
    try:
        plan = news_mod.cancel(pid)
    except ValueError as exc:
        return _fail(str(exc))
    return _ok({"plan": plan, "detail": f"news plan #{pid} cancelled"})


# ---------------- account integration engine ----------------

@app.get("/api/engine/status")
@rate_limit(max_requests=240, window=60)
def api_engine_status():
    try:
        return jsonify(account_engine.get_engine().status())
    except Exception as exc:
        return _fail(str(exc), code=500)

@app.get("/api/engine/accounts")
@rate_limit(max_requests=60, window=60)
def api_engine_known():
    try:
        return _ok({"accounts": account_engine.get_engine().known()})
    except Exception as exc:
        return _fail(str(exc), code=500)

@app.post("/api/engine/login")
@rate_limit(max_requests=12, window=60)
def api_engine_login():
    d = request.get_json(silent=True) or {}
    try:
        terminal = int(d.get("terminal", 0))
    except (TypeError, ValueError):
        return _fail("bad terminal")
    try:
        op = account_engine.get_engine().request_login(
            terminal,
            str(d.get("login", "")),
            str(d.get("password", "")),
            str(d.get("server", "")))
    except account_engine.EngineError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"detail": f"terminal {terminal}: logging into "
                          f"{d.get('login')} @ {d.get('server')} ...",
                "op": op})

@app.post("/api/engine/adopt")
@rate_limit(max_requests=12, window=60)
def api_engine_adopt():
    d = request.get_json(silent=True) or {}
    try:
        terminal = int(d.get("terminal", 0))
    except (TypeError, ValueError):
        return _fail("bad terminal")
    try:
        op = account_engine.get_engine().request_adopt(terminal)
    except account_engine.EngineError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"detail": f"terminal {terminal}: adopting the account "
                          f"logged in on it ...", "op": op})

@app.post("/api/engine/logout")
@rate_limit(max_requests=12, window=60)
def api_engine_logout():
    d = request.get_json(silent=True) or {}
    try:
        terminal = int(d.get("terminal", 0))
    except (TypeError, ValueError):
        return _fail("bad terminal")
    try:
        op = account_engine.get_engine().request_logout(terminal)
    except account_engine.EngineError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"detail": f"terminal {terminal}: logging out ...",
                "op": op})

@app.post("/api/engine/restart")
@rate_limit(max_requests=6, window=60)
def api_engine_restart():
    d = request.get_json(silent=True) or {}
    try:
        terminal = int(d.get("terminal", 0))
    except (TypeError, ValueError):
        return _fail("bad terminal")
    try:
        op = account_engine.get_engine().request_restart(terminal)
    except account_engine.EngineError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"detail": f"terminal {terminal}: restarting ...", "op": op})

@app.post("/api/engine/forget")
@rate_limit(max_requests=20, window=60)
def api_engine_forget():
    d = request.get_json(silent=True) or {}
    login_id = str(d.get("login", "")).strip()
    if not login_id:
        return _fail("login is required")
    try:
        removed = account_engine.get_engine().forget(login_id)
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"removed": removed,
                "detail": f"{login_id} "
                          f"{'forgotten' if removed else 'not found'}"})

@app.post("/api/engine/save")
@rate_limit(max_requests=20, window=60)
def api_engine_save():
    """Save (or update) an account's info so it can be logged in later
    with one click - no terminal is touched and no login happens here."""
    d = request.get_json(silent=True) or {}
    login_id = str(d.get("login", "")).strip()
    if not login_id.isdigit():
        return _fail("login must be a plausible MT5 account number")
    try:
        import accounts as _known
        known = _known.get(login_id) or {}
    except Exception:
        known = {}
    server = str(d.get("server", "")).strip() or str(known.get("server", ""))
    if not server:
        return _fail("server is required (e.g. FxPro-MT5 or HFM-Real)")
    password = str(d.get("password", "") or "")
    label = str(d.get("label", "") or "").strip()
    try:
        account_engine.get_engine().remember(login_id, password, server,
                                             label)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    has_pw = bool(password or known.get("password"))
    return _ok({"account": {"login": login_id, "server": server,
                            "label": label or str(known.get("label", "")),
                            "has_password": has_pw},
                "detail": f"{login_id} saved - one click logs it in"})

@app.get("/api/engine/servers")
@rate_limit(max_requests=60, window=60)
def api_engine_servers():
    """Trade servers MT5 can log into by name, plus every access point."""
    try:
        return jsonify(account_engine.get_engine().servers())
    except Exception as exc:
        return _fail(str(exc), code=500)

@app.post("/api/engine/access-point")
@rate_limit(max_requests=20, window=60)
def api_engine_access_point():
    """Remember an access point (host:port) for a trade server.

    The one-step fix for a broker MT5 does not list yet: MT5 only dials a
    server it already knows, so a name it has never seen needs host:port
    once - after that the terminal learns the server and name logins work.
    """
    d = request.get_json(silent=True) or {}
    server = str(d.get("server", "")).strip()
    address = str(d.get("access_point", "") or d.get("address", "")).strip()
    if not server or not address:
        return _fail("server and access_point (host:port) are required")
    try:
        res = account_engine.get_engine().set_access_point(server, address)
    except account_engine.EngineError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    return _ok({"server": res["server"],
                "access_point": res["access_point"],
                "detail": f"access point saved for {res['server']} - log in "
                          f"again and it will be used"})

@app.get("/api/debug")
@rate_limit(max_requests=30, window=60)
def api_debug():
    try:
        snap = snapshot()
        sys_info = _system()
        return jsonify({
            "ok": True,
            "ts": snap["ts"],
            "accounts_keys": list(snap["accounts"].keys()),
            "account1_keys": list(snap["accounts"].get("1", {}).keys()) if "1" in snap["accounts"] else [],
            "account2_keys": list(snap["accounts"].get("2", {}).keys()) if "2" in snap["accounts"] else [],
            "system": sys_info,
            "python_version": sys.version.split()[0],
        })
    except Exception as exc:
        log.error(f"/api/debug error: {exc}")
        return jsonify({"ok": False, "error": str(exc)}), 500

@app.get("/api/dashboard")
@rate_limit(max_requests=600, window=60)
def api_dashboard():
    try:
        snap = snapshot()
        for n in ("1", "2"):
            if n in snap["accounts"]:
                a = snap["accounts"][n]
                try:
                    st = metrics.stats(int(n))
                    a["stats"] = st
                    a["equity_curve"] = metrics.equity_curve(int(n))
                    a["pairs"] = st.get("pairs", {})
                except Exception as exc:
                    log.warning(f"metrics error for account {n}: {exc}")
                    a["stats"] = {"trades_taken": 0, "open": 0, "closed": 0, "wins": 0, "losses": 0, "winrate": 0.0, "net_closed": 0.0, "pairs": {}}
                    a["equity_curve"] = []
                    a["pairs"] = {}
        snap["spots"] = {k: [b, a] for k, (b, a, _t) in read_spots().items() if b}
        return jsonify({"ok": True, "ts": snap["ts"], "accounts": snap["accounts"],
                        "system": _system(), "spots": snap["spots"]})
    except Exception as exc:
        log.error(f"/api/dashboard error: {exc}")
        return jsonify({"ok": False, "error": str(exc), "accounts": {"1": {}, "2": {}}, "system": _system()}), 500

@app.get("/api/panel")
@rate_limit(max_requests=600, window=60)
def api_panel():
    try:
        snap = snapshot()
        for n in ("1", "2"):
            if n in snap["accounts"]:
                snap["accounts"][n] = _acc_panel(snap["accounts"][n], int(n))
                # Positions whose magic is not ours came from another
                # terminal/EA/copy service on the same account; expose them
                # so a rogue book is visible instead of looking like ours.
                _foreign = foreign_positions(int(n))
                if _foreign:
                    snap["accounts"][n]["foreign_positions"] = _foreign
        snap["system"] = _system()
        snap["system"]["foreign_positions"] = {
            n: len(snap["accounts"].get(n, {}).get("foreign_positions") or [])
            for n in ("1", "2")}
        snap["spots"] = read_spots()
        return jsonify({"ok": True, "ts": snap["ts"], "accounts": snap["accounts"],
                        "system": snap["system"],
                        "spots": {k: [b, a] for k, (b, a, _t) in snap["spots"].items() if b}})
    except Exception as exc:
        log.error(f"/api/panel error: {exc}")
        return jsonify({"ok": False, "error": str(exc), "accounts": {"1": {}, "2": {}}, "system": _system()}), 500

@app.get("/api/spots")
@rate_limit(max_requests=300, window=60)
def api_spots():
    spots = read_spots()
    return jsonify({"ok": True,
                    "ts": dt.datetime.now().isoformat(timespec="seconds"),
                    "spots": {k: {"bid": b, "ask": a, "ts": t}
                              for k, (b, a, t) in spots.items()}})

@app.get("/api/charts/symbols")
@rate_limit(max_requests=120, window=60)
def api_chart_symbols():
    """Quoted symbols for the chart page's picker (one read, fresh only)."""
    try:
        symbols = ms_mod.available_symbols()
    except Exception as exc:
        return _fail(f"chart symbols unavailable: {exc}", code=503)
    # Default chart symbol: the gold the account actually quotes.  The
    # unsuffixed name can exist as a dead symbol (bid/ask empty - HFM quotes
    # XAUUSDc/.Z instead), which froze the chart on its last candles.
    gold = next((s for s in ("XAUUSD", "XAUUSD.Z", "XAUUSDc", "XAUUSD247",
                             "XAUUSD247T", "XAUUSD.F", "XAUUSDb", "XAUUSDr")
                 if s in symbols), "")
    default = gold or (symbols[0] if symbols else "")
    return _ok({"symbols": symbols, "default": default})

@app.get("/api/charts")
@rate_limit(max_requests=900, window=60)
def api_charts():
    """Candles for the web chart - the same bars ms.py draws in a terminal.

    One process-wide ChartStore folds the live spot feed into 15 s bars for
    every requested symbol; every timeframe is a resample of that state, so
    switching pair/TF never waits on a round trip.  Older bars come from the
    terminal's own history (ms.py's on-disk HIST cache) and are merged under
    the live window, so 1h/1d open with full context and only the newest bar
    keeps ticking.
    """
    raw_tf = str(request.args.get("tf") or "15").strip().lower()
    labels = {label: sec for label, sec in ms_mod.TFS}
    try:
        tf = int(labels.get(raw_tf, raw_tf))
    except (TypeError, ValueError):
        return _fail("bad timeframe")
    if tf not in labels.values():
        return _fail("timeframe must be one of " + ", ".join(labels))
    try:
        n = int(request.args.get("n", 420))
    except (TypeError, ValueError):
        n = 420
    n = max(60, min(1000, n))
    symbol = str(request.args.get("symbol") or "").strip()
    if not symbol:
        try:
            symbol = (ms_mod.available_symbols() or [""])[0]
        except Exception:
            symbol = ""
    if not symbol:
        return _fail("no quoted symbol to chart", code=503)
    try:
        store = ms_mod.get_store()
        store.ensure(symbol)
        ms_mod.warm_history(symbol)
        bars = store.bars(symbol, tf, n)
    except Exception as exc:
        return _fail(f"chart data unavailable: {exc}", code=503)
    quote = None
    digits = 5
    try:
        spots = read_spots()
        row = spots.get(symbol)
        if row is None:
            up = symbol.upper()
            for key, value in spots.items():
                if str(key).upper() == up:
                    symbol, row = key, value
                    break
        if row and row[0]:
            quote = {"bid": row[0], "ask": row[1] if len(row) > 1 else "",
                     "ts": row[2] if len(row) > 2 else ""}
            digits = stopexe_mod.digits_for(symbol, str(row[0]))
    except Exception:
        pass
    label = ms_mod.TF_LABELS.get(tf, f"{tf}s")
    try:
        history = ms_mod.history_state(symbol, label)
    except Exception:
        history = {"bars": 0, "pending": False, "loaded": False, "error": ""}
    return _ok({"symbol": symbol, "tf": tf, "tf_label": label,
                "tfs": [[lab, sec] for lab, sec in ms_mod.TFS],
                "bars": bars, "digits": int(digits), "quote": quote,
                "history": history, "server_offset": ms_mod.broker_offset(),
                "source": "ms"})

@app.get("/api/accounts")
@rate_limit(max_requests=60, window=60)
def api_accounts():
    acc1 = account_info(1)
    acc2 = account_info(2)
    return jsonify({"ok": True,
                    "ts": dt.datetime.now().isoformat(timespec="seconds"),
                    "accounts": {"1": acc1, "2": acc2}})

@app.post("/api/trade")
@rate_limit(max_requests=300, window=60)
def api_trade():
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(d.get("symbol", "")).strip()
    _xg = _cross_gold_guard(symbol)
    if _xg:
        return _xg
    side = str(d.get("side", "")).upper()
    if side not in ("BUY", "SELL"):
        return _fail("side must be BUY or SELL")
    try:
        lot = float(d.get("lot", 0))
    except (TypeError, ValueError):
        return _fail("bad lot")
    if lot <= 0 or lot > 100:
        return _fail("lot out of range")
    try:
        _raw_n = d.get("n", d.get("count",
                       d.get("n_positions", d.get("orders", 1))))
        if _raw_n is None or (isinstance(_raw_n, str) and not _raw_n.strip()):
            n = 1
        else:
            n = int(_raw_n)
    except (TypeError, ValueError):
        return _fail("bad order count")
    if not 1 <= n <= 50:
        return _fail("orders must be 1..50")
    spots = read_spots()
    broker_sym = resolve_symbol(symbol, account)
    if broker_sym not in spots or not spots[broker_sym][0]:
        return _fail("no live quote for " + symbol)
    lot_err = _lot_check(account, broker_sym, lot)
    if lot_err:
        return _fail(lot_err)
    sender = sender_for(account)
    if n == 1:
        t0 = time.perf_counter()
        ok, detail = sender.open_trade(symbol, side, lot, timeout=8.0)
        order_ms = (time.perf_counter() - t0) * 1000.0
        ticket = detail.split("|")[1] if "|" in detail else ""
        price = detail.split("|")[0] if "|" in detail else ""
        threading.Thread(target=db.log_fired,
                         args=(0, account, symbol, side, lot, "manual", ticket,
                               ok, detail), kwargs={"ms": order_ms},
                         daemon=True, name="manual-trade-log").start()
        if not ok:
            if "10027" in detail:
                detail = ("terminal has ALGO TRADING OFF (retcode 10027) - "
                          "restart it via bridge.py (launches with algo trading ON)")
            return _fail(detail)
        return _ok({"detail": detail, "price": price, "ticket": ticket,
                    "n": 1, "ms": round(order_ms, 1)})
    commands = [("OPEN", broker_sym, side, f"{lot:.2f}", "0", "0",
                 str(777001), "py") for _ in range(n)]
    t0 = time.perf_counter()
    try:
        results = list(sender.send_batch(*commands, timeout=20.0))
    except Exception as exc:
        return _fail(str(exc))
    order_ms = (time.perf_counter() - t0) * 1000.0
    tickets: list[str] = []
    ok_cnt = 0
    first_price = ""
    first_detail = ""
    for ok, detail in results:
        ticket = detail.split("|")[1] if ok and "|" in detail else ""
        price = detail.split("|")[0] if "|" in detail else ""
        if not first_detail:
            first_detail, first_price = detail, price
        if ok:
            ok_cnt += 1
            if ticket:
                tickets.append(ticket)
        threading.Thread(target=db.log_fired,
                         args=(0, account, symbol, side, lot, "manual", ticket,
                               ok, detail), kwargs={"ms": order_ms},
                         daemon=True, name="manual-trade-log").start()
    if ok_cnt == 0:
        detail = first_detail or "all orders rejected"
        if "10027" in detail:
            detail = ("terminal has ALGO TRADING OFF (retcode 10027) - "
                      "restart it via bridge.py (launches with algo trading ON)")
        return _fail(detail)
    return _ok({"detail": f"{ok_cnt}/{n} filled"
                           f"{' - ' + first_detail if first_detail else ''}",
                "price": first_price, "ticket": tickets[0] if tickets else "",
                "tickets": tickets, "ok": ok_cnt, "n": n,
                "ms": round(order_ms, 1)})

def _pending_min_distance(broker_symbol: str, account: int,
                          digits: int) -> float:
    """Broker minimum distance (price) for a resting order on this symbol.

    SYMBOL_TRADE_STOPS_LEVEL / FREEZE_LEVEL are in points; one point is the
    floor even when the broker reports 0, so a level sitting exactly on the
    quote is always refused.
    """
    points = 1
    try:
        from stopexe import symbol_trade_levels
        lv = symbol_trade_levels(broker_symbol, account)
        points = max(1, int(lv.get("stops_level") or 0),
                     int(lv.get("freeze_level") or 0))
    except Exception:
        pass
    return points * (10 ** -max(0, int(digits)))


def pending_level_error(ptype: str, price: float, bid: float, ask: float,
                        min_dist: float = 0.0) -> str | None:
    """Why this pending level would fill the moment it is placed, or None.

    A BUY LIMIT belongs BELOW the ask, a BUY STOP above it, a SELL LIMIT
    above the bid and a SELL STOP below it.  A level on the market side of
    that line (including exactly on it) is accepted by some brokers and
    filled on the next tick - which is how 10 sell limits typed at 3654
    came back as instant trades.  Refuse it here with the side it needs.
    """
    p = str(ptype or "").upper().replace(" ", "").replace("_", "")
    if bid <= 0 or ask <= 0:
        return "no live quote - cannot check the level"
    d = max(0.0, float(min_dist or 0.0))
    if p == "BUYLIMIT" and price > ask - d:
        return (f"BUY LIMIT {price:g} must sit BELOW the ask {ask:g} - at or "
                f"above it the market fills it instantly")
    if p == "BUYSTOP" and price < ask + d:
        return (f"BUY STOP {price:g} must sit ABOVE the ask {ask:g} - at or "
                f"below it the market fills it instantly")
    if p == "SELLLIMIT" and price < bid + d:
        return (f"SELL LIMIT {price:g} must sit ABOVE the bid {bid:g} - at or "
                f"below it the market fills it instantly")
    if p == "SELLSTOP" and price > bid - d:
        return (f"SELL STOP {price:g} must sit BELOW the bid {bid:g} - at or "
                f"above it the market fills it instantly")
    return None


@app.post("/api/order")
@rate_limit(max_requests=300, window=60)
def api_order():
    """Place a PENDING order: BUY LIMIT / BUY STOP / SELL LIMIT / SELL STOP.

    The level is given the way the panel collects it - a whole number plus
    the decimal digits - so `1` + `12165` is 1.12165 on a 5-digit pair.
    """
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(d.get("symbol", "")).strip()
    _xg = _cross_gold_guard(symbol)
    if _xg:
        return _xg
    ptype = (str(d.get("type", "")).upper()
             .replace(" ", "").replace("_", "").replace("-", ""))
    if ptype not in ("BUYLIMIT", "BUYSTOP", "SELLLIMIT", "SELLSTOP"):
        return _fail("type must be BUY LIMIT, BUY STOP, SELL LIMIT or SELL STOP")
    try:
        lot = float(d.get("lot", 0))
    except (TypeError, ValueError):
        return _fail("bad lot")
    if lot <= 0 or lot > 100:
        return _fail("lot out of range")
    try:
        _raw_n = d.get("n", d.get("count",
                       d.get("n_positions", d.get("orders", 1))))
        if _raw_n is None or (isinstance(_raw_n, str) and not _raw_n.strip()):
            n = 1
        else:
            n = int(_raw_n)
    except (TypeError, ValueError):
        return _fail("bad order count")
    if not 1 <= n <= 50:
        return _fail("orders must be 1..50")
    spots = read_spots()
    broker_sym = resolve_symbol(symbol, account)
    if broker_sym not in spots or not spots[broker_sym][0]:
        return _fail("no live quote for " + symbol)
    lot_err = _lot_check(account, broker_sym, lot)
    if lot_err:
        return _fail(lot_err)
    try:
        price = float(d.get("price", 0) or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        # whole + decimal, exactly like the panel/scheduling inputs
        try:
            whole = float(d.get("level_whole", 0) or 0)
        except (TypeError, ValueError):
            return _fail("bad level (whole)")
        frac_s = str(d.get("level_frac", "")).strip().lstrip(".")
        try:
            frac = float("0." + frac_s) if frac_s else 0.0
        except ValueError:
            return _fail("bad level (decimal)")
        price = whole + frac
    bid_s = str(spots[broker_sym][0])
    ask_s = str(spots[broker_sym][1])
    try:
        bid, ask = float(bid_s), float(ask_s)
    except (TypeError, ValueError):
        return _fail("no live quote for " + symbol)
    # Digits come from the QUOTE STRING, not from the float: "1.09150" keeps
    # its trailing zero while float 1.0915 does not, and rounding a 5-digit
    # pair to 4 decimals moves the level a whole pip.
    digits = len(bid_s.split(".")[1]) if "." in bid_s else 0
    if price <= 0:
        return _fail("level required (whole number + decimal)")
    price = round(price, digits)
    min_dist = _pending_min_distance(broker_sym, account, digits)
    why = pending_level_error(ptype, price, bid, ask, min_dist)
    if why:
        return _fail(why)
    # Optional SL/TP on the pending order itself. 0 / missing = none.
    sl = 0.0
    tp = 0.0
    try:
        sl = float(d.get("sl", 0) or 0)
    except (TypeError, ValueError):
        sl = 0.0
    try:
        tp = float(d.get("tp", 0) or 0)
    except (TypeError, ValueError):
        tp = 0.0
    # Also accept whole+frac style for SL/TP (like the level)
    if sl <= 0:
        try:
            sl_whole = float(d.get("sl_whole", 0) or 0)
        except (TypeError, ValueError):
            sl_whole = 0.0
        sl_frac_s = str(d.get("sl_frac", "")).strip().lstrip(".")
        try:
            sl_frac = float("0." + sl_frac_s) if sl_frac_s else 0.0
        except ValueError:
            sl_frac = 0.0
        if sl_whole > 0 or sl_frac > 0:
            sl = round(sl_whole + sl_frac, digits)
    if tp <= 0:
        try:
            tp_whole = float(d.get("tp_whole", 0) or 0)
        except (TypeError, ValueError):
            tp_whole = 0.0
        tp_frac_s = str(d.get("tp_frac", "")).strip().lstrip(".")
        try:
            tp_frac = float("0." + tp_frac_s) if tp_frac_s else 0.0
        except ValueError:
            tp_frac = 0.0
        if tp_whole > 0 or tp_frac > 0:
            tp = round(tp_whole + tp_frac, digits)
    if sl < 0 or tp < 0:
        return _fail("SL/TP must be >= 0")
    if sl > 0:
        sl = round(sl, digits)
    if tp > 0:
        tp = round(tp, digits)
    sender = sender_for(account)
    if n == 1:
        t0 = time.perf_counter()
        try:
            ok, detail = sender.open_pending(symbol, ptype, lot,
                                             price, sl=sl, tp=tp,
                                             timeout=8.0)
        except Exception as exc:
            return _fail(str(exc))
        order_ms = (time.perf_counter() - t0) * 1000.0
        ticket = detail.split("|")[1] if "|" in detail else ""
        fill_price = detail.split("|")[0] if "|" in detail else ""
        threading.Thread(target=db.log_fired,
                         args=(0, account, symbol, ptype, lot, "pending", ticket,
                               ok, detail), kwargs={"ms": order_ms},
                         daemon=True, name="pending-order-log").start()
        if not ok:
            return _fail(detail)
        return _ok({"detail": detail, "price": fill_price, "ticket": ticket,
                    "type": ptype, "n": 1, "ms": round(order_ms, 1)})
    p = ptype.upper().replace(" ", "").replace("_", "")
    commands = [("PENDING", broker_sym, p, f"{lot:.2f}", f"{price:.8f}",
                 f"{sl:.8f}", f"{tp:.8f}", str(777002), "pend") for _ in range(n)]
    t0 = time.perf_counter()
    try:
        results = list(sender.send_batch(*commands, timeout=20.0))
    except Exception as exc:
        return _fail(str(exc))
    order_ms = (time.perf_counter() - t0) * 1000.0
    tickets: list[str] = []
    ok_cnt = 0
    first_detail = ""
    first_price = ""
    for ok, detail in results:
        ticket = detail.split("|")[1] if ok and "|" in detail else ""
        fill_price = detail.split("|")[0] if "|" in detail else ""
        if not first_detail:
            first_detail, first_price = detail, fill_price
        if ok:
            ok_cnt += 1
            if ticket:
                tickets.append(ticket)
        threading.Thread(target=db.log_fired,
                         args=(0, account, symbol, ptype, lot, "pending", ticket,
                               ok, detail), kwargs={"ms": order_ms},
                         daemon=True, name="pending-order-log").start()
    if ok_cnt == 0:
        return _fail(first_detail or "all orders rejected")
    return _ok({"detail": f"{ok_cnt}/{n} placed"
                          f"{' - ' + first_detail if first_detail else ''}",
                "price": first_price, "ticket": tickets[0] if tickets else "",
                "tickets": tickets, "ok": ok_cnt, "n": n,
                "type": ptype, "ms": round(order_ms, 1)})

@app.get("/api/stopexe/preview")
@rate_limit(max_requests=300, window=60)
def api_stopexe_preview():
    """Bracket prices for a StopExe straddle - same math EXECUTE uses."""
    try:
        account = int(request.args.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(request.args.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    try:
        dpips = float(request.args.get(
            "pips", request.args.get("distance_pips",
                                     stopexe_mod.STOPEXE_DISTANCE_PIPS)))
    except (TypeError, ValueError):
        return _fail("bad distance")
    if not 0.5 <= dpips <= 100:
        return _fail("distance must be 0.5..100 pips")
    try:
        slpips = float(request.args.get("sl_pips", request.args.get(
            "sl", stopexe_mod.STOPEXE_SL_PIPS)))
    except (TypeError, ValueError):
        return _fail("bad sl")
    if not 0.5 <= slpips <= 100:
        return _fail("sl must be 0.5..100 pips")
    try:
        scush = float(request.args.get(
            "spread_cushion", stopexe_mod.STOPEXE_SPREAD_CUSHION_PIPS))
    except (TypeError, ValueError):
        return _fail("bad spread cushion")
    if not 0 <= scush <= 100:
        return _fail("spread cushion must be 0..100 pips")
    try:
        lv = stopexe_mod.stopexe_levels(symbol, account, dpips, slpips,
                                        scush)
    except ValueError as exc:
        return _fail(str(exc))
    return _ok(lv)


@app.post("/api/stopexe")
@rate_limit(max_requests=60, window=60)
def api_stopexe():
    """StopExe: open a BUY STOP (ask + 0.5 pips) + SELL STOP (bid - 0.5
    pips) straddle of `lot` around the live price - 1.0 pip bracket total
    (gold at 4150 -> 4150.5 / 4149.5), both legs flighted async in one exec
    command, each leg carrying its protective SL.  The bracket and SL are
    widened automatically to the broker's stops/freeze level for the
    account's symbol (e.g. HFM NZDUSD -> 3.1 pips) and the SL is floored
    just beyond the live spread, plus an optional spread cushion."""
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    symbol = str(d.get("symbol", "")).strip()
    if not symbol:
        return _fail("symbol is required")
    _xg = _cross_gold_guard(symbol)
    if _xg:
        return _xg
    try:
        lot = float(d.get("lot", 0))
    except (TypeError, ValueError):
        return _fail("bad lot")
    if lot <= 0 or lot > 100:
        return _fail("lot out of range")
    try:
        dpips = float(d.get("distance_pips", d.get(
            "pips", stopexe_mod.STOPEXE_DISTANCE_PIPS)))
    except (TypeError, ValueError):
        return _fail("bad distance")
    if not 0.5 <= dpips <= 100:
        return _fail("distance must be 0.5..100 pips")
    try:
        slpips = float(d.get("sl_pips", d.get("sl",
                                              stopexe_mod.STOPEXE_SL_PIPS)))
    except (TypeError, ValueError):
        return _fail("bad sl")
    if not 0.5 <= slpips <= 100:
        return _fail("sl must be 0.5..100 pips")
    try:
        scush = float(d.get("spread_cushion",
                            stopexe_mod.STOPEXE_SPREAD_CUSHION_PIPS))
    except (TypeError, ValueError):
        return _fail("bad spread cushion")
    if not 0 <= scush <= 100:
        return _fail("spread cushion must be 0..100 pips")
    try:
        lv = stopexe_mod.stopexe_levels(symbol, account, dpips, slpips,
                                        scush)
    except ValueError as exc:
        return _fail(str(exc))
    try:
        _sym = broker_prober.get_prober().report()["terminals"] \
            .get(str(account), {}).get(lv["broker_symbol"])
        if _sym is None:
            for _k, _v in broker_prober.get_prober().report()[
                    "terminals"].get(str(account), {}).items():
                if str(_k).upper() == str(lv["broker_symbol"]).upper():
                    _sym = _v
                    break
        if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
            return _fail(f"{symbol} is DISABLED for trading by the broker "
                         f"on account {account} (trade_mode=0, retcode 10017)")
    except Exception:
        pass
    lot_err = _lot_check(account, lv["broker_symbol"], lot)
    if lot_err:
        return _fail(lot_err)
    # NOTE: no second quote gate here.  `stopexe_levels` above (and again
    # inside place_stopexe) already proves the tick from the live spot
    # cache and raises "no live quote for <sym> (resolved broker symbol: ...)"
    # with the reason when it really is missing.  A guard here called a
    # helper that does not exist on the spot module, so the AttributeError
    # was swallowed and EVERY StopExe request - XAUUSD and the other four
    # pairs included - was rejected with "no live quote" while the quotes
    # were on screen (observed on the panel as "REJECTED: no live quote for
    # XAUUSD (resolved broker symbol: XAUUSD)").
    try:
        res = stopexe_mod.place_stopexe(account, symbol, lot, dpips, slpips,
                                        spread_cushion_pips=scush)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(str(exc), code=500)
    log.info(f"stopexe place result account={account} {symbol!r}: {res.get('detail', '')!r}")
    return _ok(res)


def _close_verify_worker(account: int, pair: str) -> None:
    """Prove a flighted close really emptied the book, then re-issue the rest.

    The route answers on the EA's ack because that is what keeps the CLOSE
    button instant (the EA fans every close out async).  What it never did
    was check the fills actually landed: a partial fill or one rejected leg
    left positions standing, with no retry and no record, until someone
    spotted it in the book.  This runs after the response.
    """
    from executor import _book_empty, _close_one
    try:
        if _book_empty(account, pair, timeout=3.0):
            log.info(f"close verify acc{account} {pair}: book empty - done")
            return
        log.warning(f"close verify acc{account} {pair}: positions still open "
                    f"after the ack - re-issuing CLOSEALL")
        ok, detail = _close_one(account, pair)
        if ok:
            log.info(f"close verify acc{account} {pair}: cleared on retry - "
                     f"{detail}")
        else:
            log.error(f"close verify acc{account} {pair}: STILL OPEN - {detail}")
    except Exception as exc:                       # noqa: BLE001 - logged
        log.error(f"close verify acc{account} {pair} failed: {exc}")


@app.post("/api/close")
@rate_limit(max_requests=300, window=60)
def api_close():
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    ticket = str(d.get("ticket", ""))
    symbol = str(d.get("symbol", "")).strip()
    try:
        cmd = sender_for(account)
        t0 = time.perf_counter()
        if ticket:
            ok, detail = cmd.close_position(ticket)
        else:
            # Dispatch, do not wait for the broker.  The EA drains exec_in in
            # one pass, so the close is flighted when the file lands; an 8 s
            # ack wait is what made the red CLOSE button hang on a terminal
            # that was mid-sync and then report a failure for a close that
            # actually went through.  _close_verify_worker proves the book
            # afterwards and re-issues anything left standing.
            from close import close_account_now
            res: dict = {}
            close_account_now(account,
                              None if symbol in ("", "ALL") else symbol, res)
            ok, detail, _ = res.get(account, (False, "close not dispatched", 0.0))
        close_ms = (time.perf_counter() - t0) * 1000.0
        if not ticket and ok:
            # answer now (the EA already flighted the closes), then verify the
            # book off the request path and retry anything left standing
            threading.Thread(target=_close_verify_worker,
                             args=(account, "ALL" if symbol in ("", "ALL")
                                   else symbol),
                             daemon=True,
                             name=f"close-verify-{account}").start()
        if ticket:
            threading.Thread(target=db.log_fired,
                             args=(0, account, symbol or "-", "-", 0.0,
                                   "manual-close", ticket, ok, detail),
                             kwargs={"ms": close_ms}, daemon=True,
                             name="manual-close-log").start()
        resp = {"detail": detail, "ms": round(close_ms, 1)}
        return _ok(resp) if ok else _fail(detail)
    except Exception as exc:
        return _fail(str(exc))

@app.post("/api/stops")
@rate_limit(max_requests=240, window=60)
def api_stops():
    """STOP: move the stop loss of EVERY open position of one account.

    Body: {"account": 1, "symbols": {"XAUUSD": {"mode": "price",
    "value": 4050}, "USDJPY": {"mode": "pips", "value": 10}},
    "dry_run": false}.  One level per pair; a price level applies the same
    absolute stop to every position of that pair, a pip level puts a BUY
    that many pips below the live bid and a SELL that many above the live
    ask.  With dry_run the request only resolves the plan (the panel
    previews with it).  Real runs write one SLPOS per position and one
    MODIFY per resting stop/limit order in one batch, so the whole
    account is re-stopped in a single EA drain.
    """
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    raw_specs = d.get("symbols")
    if not isinstance(raw_specs, dict) or not raw_specs:
        return _fail("name at least one pair")
    specs: dict[str, dict] = {}
    for raw_sym, spec in raw_specs.items():
        sym = str(raw_sym or "").strip()
        if not sym:
            continue
        if not isinstance(spec, dict):
            return _fail(f"bad level for {sym}")
        mode = str(spec.get("mode") or "pips").lower()
        if mode not in ("price", "pips"):
            return _fail(f"bad mode for {sym} - price or pips")
        try:
            value = float(spec.get("value"))
        except (TypeError, ValueError):
            return _fail(f"no level for {sym}")
        specs[sym] = {"mode": mode, "value": value}
    if not specs:
        return _fail("name at least one pair")
    dry_run = bool(d.get("dry_run"))
    try:
        res = stopsl.apply_stops(account, specs, dry_run=dry_run)
    except Exception as exc:
        log.error(f"/api/stops error account={account}: {exc}")
        return _fail(str(exc), code=500)
    if not dry_run:
        for it in res.get("plan") or []:
            try:
                vol = float(it.get("volume") or 0)
            except (TypeError, ValueError):
                vol = 0.0
            threading.Thread(
                target=db.log_fired,
                args=(0, account, it.get("symbol") or "-",
                      it.get("side") or "-", vol, "manual-stop",
                      str(it.get("ticket") or ""), bool(it.get("ok")),
                      str(it.get("detail") or it.get("error") or "")),
                kwargs={"ms": res.get("wall_ms")},
                daemon=True, name="manual-stop-log").start()
    res["ok"] = True
    return jsonify(res)


@app.post("/api/tps")
@rate_limit(max_requests=240, window=60)
def api_tps():
    """TP: move the take profit of EVERY open position of one account.

    Body: {"account": 1, "symbols": {"XAUUSD": {"mode": "price",
    "value": 4150}, "USDJPY": {"mode": "pips", "value": 10}},
    "dry_run": false}.  Mirror image of /api/stops: one target per pair,
    written to every open position of that pair, and the protective stop
    is left untouched.  With dry_run the request only resolves the plan
    (the panel previews with it).  Real runs write one TPPOS per position
    and one MODIFY per resting stop/limit order in one batch, so the whole
    account is re-targeted in a single drain.
    """
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    raw_specs = d.get("symbols")
    if not isinstance(raw_specs, dict) or not raw_specs:
        return _fail("name at least one pair")
    specs: dict[str, dict] = {}
    for raw_sym, spec in raw_specs.items():
        sym = str(raw_sym or "").strip()
        if not sym:
            continue
        if not isinstance(spec, dict):
            return _fail(f"bad level for {sym}")
        mode = str(spec.get("mode") or "pips").lower()
        if mode not in ("price", "pips"):
            return _fail(f"bad mode for {sym} - price or pips")
        try:
            value = float(spec.get("value"))
        except (TypeError, ValueError):
            return _fail(f"no level for {sym}")
        specs[sym] = {"mode": mode, "value": value}
    if not specs:
        return _fail("name at least one pair")
    dry_run = bool(d.get("dry_run"))
    try:
        res = takeprofit.apply_tps(account, specs, dry_run=dry_run)
    except Exception as exc:
        log.error(f"/api/tps error account={account}: {exc}")
        return _fail(str(exc), code=500)
    if not dry_run:
        for it in res.get("plan") or []:
            try:
                vol = float(it.get("volume") or 0)
            except (TypeError, ValueError):
                vol = 0.0
            threading.Thread(
                target=db.log_fired,
                args=(0, account, it.get("symbol") or "-",
                      it.get("side") or "-", vol, "manual-tp",
                      str(it.get("ticket") or ""), bool(it.get("ok")),
                      str(it.get("detail") or it.get("error") or "")),
                kwargs={"ms": res.get("wall_ms")},
                daemon=True, name="manual-tp-log").start()
    res["ok"] = True
    return jsonify(res)


@app.post("/api/close-all")
@rate_limit(max_requests=12, window=60)
def api_close_all():
    """Close ALL positions on BOTH terminals concurrently (close.py)."""
    d = request.get_json(silent=True) or {}
    raw = str(d.get("symbol") or d.get("pair") or "ALL").strip() or "ALL"
    pair = None if raw.upper() == "ALL" else raw
    try:
        import close as closer
        # Hand CLOSEALL to every terminal in the SAME tick: no account waits
        # for another broker's ack before its own close is even written.  The
        # old path replied on the ack (one per terminal), so the slowest
        # reply decided when the request returned and the two books visibly
        # closed in turn.  The proof still happens - just off the request,
        # one verifier per account that re-issues anything left standing.
        res = closer.close_all_now(pair)
    except Exception as exc:
        return _fail(str(exc), code=500)
    for n, row in res.get("accounts", {}).items():
        if row.get("ok"):
            threading.Thread(target=_close_verify_worker,
                             args=(int(n), "ALL" if pair is None else pair),
                             daemon=True,
                             name=f"close-all-verify-{n}").start()
    accs = res.get("accounts", {})
    detail = "  |  ".join(
        f"A{n}: {'CLOSING' if v.get('ok') else v.get('detail', 'failed')}"
        for n, v in sorted(accs.items()))
    payload = {"detail": detail, "wall_ms": res.get("wall_ms", 0.0),
               "accounts": accs}
    return _ok(payload) if any(v.get("ok") for v in accs.values()) \
        else _fail(detail or "nothing closed")

@app.post("/api/restart")
@rate_limit(max_requests=6, window=60)
def api_restart():
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if account not in (0, 1, 2):
        return _fail("account must be 0 (both), 1 or 2")
    from spot import restart_terminal

    def _worker():
        for inst in ((1, 2) if account == 0 else (account,)):
            try:
                restart_terminal(inst)
            except Exception as exc:
                log.error(f"manual restart of terminal {inst} failed: {exc}")
    threading.Thread(target=_worker, daemon=True,
                     name="manual-restart").start()
    return _ok({"detail": f"restarting terminal "
                          f"{account if account else '1+2'}"})

@app.post("/api/schedule")
@rate_limit(max_requests=20, window=60)
def api_schedule():
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 0))
        pair = str(d.get("pair", "")).strip()
        side = str(d.get("side", "BUY")).upper()
        lot = float(d.get("lot", 0))
        n = int(d.get("n", 1))
        ex, cl = d.get("exec") or [0, 0, 0], d.get("close") or [0, 0, 0]
        eh, em, es = (int(x) for x in ex)
        ch, cm, cs = (int(x) for x in cl)
    except (TypeError, ValueError):
        return _fail("bad schedule fields")
    if account not in (1, 2):
        return _fail("account must be 1 or 2")
    if side not in ("BUY", "SELL"):
        return _fail("side must be BUY or SELL")
    if not pair:
        return _fail("pair is required")
    _xg = _cross_gold_guard(pair)
    if _xg:
        return _xg
    if lot <= 0 or lot > 100:
        return _fail("lot out of range")
    if not 1 <= n <= 50:
        return _fail("positions must be 1..50")
    broker_pair = resolve_symbol(pair, account)
    try:
        _sym = broker_prober.get_prober().report()["terminals"].get(str(account), {}).get(broker_pair)
        if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
            return _fail(f"{pair} is DISABLED for trading by the broker on "
                         f"account {account} (trade_mode=0, retcode 10017) - "
                         f"pick a tradeable symbol (e.g. XAUUSD)")
    except Exception:
        pass
    lot_err = _lot_check(account, broker_pair, lot)
    if lot_err:
        return _fail(lot_err)
    for h, m, s in ((eh, em, es), (ch, cm, cs)):
        if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
            return _fail("time out of range")
    try:
        sid = db.add_future_trade(account, pair, side, lot, n, eh, em, es,
                                  ch, cm, cs)
    except db.DuplicateScheduleError as exc:
        return _fail(str(exc), code=409)
    sch = db.get_schedule(sid)
    nf = sch["next_fire"] if sch else "?"
    try:
        nf_local = (dt.datetime.fromisoformat(str(nf)).astimezone()
                    .strftime("%H:%M:%S"))
    except (ValueError, TypeError):
        nf_local = str(nf)
    return _ok({"id": sid, "next_fire": str(nf), "next_fire_local": nf_local})

@app.post("/api/schedule/delete")
@rate_limit(max_requests=30, window=60)
def api_schedule_delete():
    d = request.get_json(silent=True) or {}
    try:
        sid = int(d.get("id", 0))
    except (TypeError, ValueError):
        return _fail("bad id")
    if not db.get_schedule(sid):
        return _fail("no such schedule")
    if d.get("hard"):
        db.delete_schedule(sid)
        return _ok({"detail": f"schedule #{sid} deleted"})
    db.deactivate(sid)
    return _ok()

@app.delete("/api/schedule/<int:sid>")
@rate_limit(max_requests=20, window=60)
def api_delete_schedule(sid: int):
    if not db.get_schedule(sid):
        return _fail("no such schedule")
    db.delete_schedule(sid)
    return _ok({"detail": f"schedule #{sid} deleted"})

@app.post("/api/schedule/update")
@rate_limit(max_requests=40, window=60)
def api_schedule_update():
    d = request.get_json(silent=True) or {}
    try:
        sid = int(d.get("id", 0))
    except (TypeError, ValueError):
        return _fail("bad id")
    cur = db.get_schedule(sid)
    if not cur:
        return _fail("no such schedule")
    updates: dict = {}
    try:
        if "pair" in d:
            pair = str(d["pair"]).strip()
            if not pair:
                return _fail("pair is required")
            _xg = _cross_gold_guard(pair)
            if _xg:
                return _xg
            updates["pair"] = pair
        if "side" in d:
            side = str(d["side"]).upper()
            if side not in ("BUY", "SELL"):
                return _fail("side must be BUY or SELL")
            updates["side"] = side
        if "lot" in d:
            lot = float(d["lot"])
            if lot <= 0 or lot > 100:
                return _fail("lot out of range")
            updates["lot"] = lot
        if "n" in d:
            n = int(d["n"])
            if not 1 <= n <= 50:
                return _fail("positions must be 1..50")
            updates["n_positions"] = n
        for key in ("exec", "close"):
            if key in d and d[key] is not None:
                h, m, s = (int(x) for x in d[key])
                if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
                    return _fail("time out of range")
                if key == "exec":
                    updates.update(exec_h=h, exec_m=m, exec_s=s)
                else:
                    updates.update(close_h=h, close_m=m, close_s=s)
        if "active" in d:
            updates["active"] = bool(d["active"])
    except (TypeError, ValueError):
        return _fail("bad update fields")
    if not updates:
        return _fail("nothing to update")
    if "pair" in updates and updates["pair"] != cur["pair"]:
        try:
            _rsym = resolve_symbol(updates["pair"], int(cur["account"]))
            _sym = broker_prober.get_prober().report()["terminals"] \
                .get(str(cur["account"]), {}).get(_rsym)
            if _sym is not None and int(_sym.get("trade_mode", 4)) == 0:
                return _fail(f"{updates['pair']} is DISABLED for trading by "
                             f"the broker on account {cur['account']} "
                             f"(trade_mode=0, retcode 10017)")
        except Exception:
            pass
    _flot = updates.get("lot", cur["lot"])
    _fpair = resolve_symbol(updates.get("pair", cur["pair"]),
                            int(cur["account"]))
    _lerr = _lot_check(int(cur["account"]), _fpair, float(_flot))
    if _lerr:
        return _fail(_lerr)
    try:
        changed = db.update_schedule(sid, **updates)
    except db.DuplicateScheduleError as exc:
        return _fail(str(exc), code=409)
    if not changed:
        return _fail("update failed")
    sch = db.get_schedule(sid)
    nf = sch["next_fire"] if sch else "?"
    try:
        nf_local = (dt.datetime.fromisoformat(str(nf)).astimezone()
                    .strftime("%H:%M:%S"))
    except (ValueError, TypeError):
        nf_local = str(nf)
    return _ok({"id": sid, "next_fire": str(nf), "next_fire_local": nf_local})

@app.post("/api/history/clear")
@rate_limit(max_requests=6, window=60)
def api_history_clear():
    deleted = db.clear_history()
    return _ok({"deleted": deleted,
                "detail": f"cleared {deleted} rows - history starts afresh"})

@app.get("/api/fired")
@rate_limit(max_requests=600, window=60)
def api_fired():
    return jsonify({"ok": True, "fired": db.list_fired(80)})

@app.get("/api/clock")
@rate_limit(max_requests=120, window=60)
def api_clock():
    now_local = dt.datetime.now().astimezone()
    return _ok({
        "schedule_tz": "UTC",
        "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "local": now_local.isoformat(timespec="seconds"),
        "local_name": now_local.tzname() or "local",
        "utc_offset_minutes": int(now_local.utcoffset().total_seconds() // 60),
    })

@app.get("/api/schedules")
@rate_limit(max_requests=600, window=60)
def api_schedules():
    scheds = db.list_future_trades()
    try:
        retries = getattr(sys.modules[__name__], "_scheduler", None)
        snap = retries.retry_snapshot() if retries else {}
    except Exception:
        snap = {}
    out = []
    for s in scheds:
        r = dict(s)
        st = snap.get(s["id"])
        if st:
            r["slot_retry"] = st
        out.append(r)
    return jsonify({"ok": True, "schedules": out})

@app.get("/api/metrics/<int:acc>")
@rate_limit(max_requests=60, window=60)
def api_metrics(acc: int):
    return _ok({
        "stats": metrics.stats(acc),
        "equity": metrics.equity_curve(acc),
        "pairs": metrics.pairs_traded(acc),
    })

@app.get("/api/broker-probe")
@rate_limit(max_requests=30, window=60)
def api_broker_probe():
    prober = broker_prober.get_prober()
    if not prober.report()["terminals"]:
        prober.probe_all()
    return jsonify(prober.report())

@app.post("/api/broker-probe")
@rate_limit(max_requests=10, window=60)
def api_broker_probe_refresh():
    d = request.get_json(silent=True) or {}
    prober = broker_prober.get_prober()
    try:
        acc = int(d.get("account", 0))
    except (TypeError, ValueError):
        return _fail("bad account")
    if acc == 0:
        prober.probe_all()
    elif acc in (1, 2):
        prober.probe_terminal(acc)
    else:
        return _fail("account must be 0 (both), 1 or 2")
    return jsonify(prober.report())

@app.errorhandler(404)
def page_404(_e):
    return jsonify({"ok": False, "error": "not found"}), 404

@app.errorhandler(500)
def server_error(e):
    log.exception("Internal server error")
    return jsonify({"ok": False, "error": "Internal server error"}), 500

_scheduler = None

def main() -> int:
    global _scheduler
    ap = argparse.ArgumentParser(description="MT5 web trading terminal (Flask)")
    ap.add_argument("--host", default=CONFIG.web_host)
    ap.add_argument("--port", type=int, default=CONFIG.web_port)
    ap.add_argument("--production", action="store_true",
                    help="serve via waitress (production WSGI) instead of the dev server")
    ap.add_argument("--threads", type=int, default=CONFIG.web_threads,
                    help="waitress worker threads (production mode)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    for w in validate_config():
        log.warning(f"config: {w}")

    db.init_db()
    _scheduler = start_scheduler()
    metrics.start_observer()

    broker_prober.start_prober()
    # re-arm news brackets saved before a restart - a release 20 minutes
    # out must not be dropped because the app bounced
    news_mod.start()
    # the Factory page must not pay for the globe payload or the calendar on
    # its first visit - build both here, behind the boot log
    threading.Thread(target=_factory_warm, daemon=True,
                     name="factory-warm").start()

    def _shutdown(*_):
        log.info("shutting down - stopping scheduler + metrics observer...")
        if _scheduler:
            _scheduler.stop_flag.set()
        ms_mod.stop_store()
        metrics.stop_observer()
        broker_prober.stop_prober()
        news_mod.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    log.info(f"MT5 web terminal v2.0 -> http://{args.host}:{args.port} (dashboard) /panel (trading panel)")
    log.info(f"  Health:     http://{args.host}:{args.port}/health")

    if args.production:
        try:
            from waitress import serve
        except ImportError:
            log.error("waitress not installed - falling back to the dev server "
                      "(pip install waitress)")
            app.run(host=args.host, port=args.port, debug=False,
                    threaded=True, use_reloader=False)
        else:
            log.info(f"production WSGI (waitress, {args.threads} threads, "
                     f"{CONFIG.web_connection_limit} conns, "
                     f"{CONFIG.web_channel_timeout} s keep-alive) "
                     f"-> http://{args.host}:{args.port}")
            serve(app, host=args.host, port=args.port, threads=args.threads,
                  connection_limit=CONFIG.web_connection_limit,
                  channel_timeout=CONFIG.web_channel_timeout,
                  ident="MT5-Terminal")
    else:
        app.run(host=args.host, port=args.port, debug=args.debug,
                threaded=True, use_reloader=False)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
