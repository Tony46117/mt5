#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import datetime as dt
from pathlib import Path

import config
import session
from config import CONFIG, setup_logging

log = setup_logging(__name__, level=logging.WARNING)

WINEPREFIX = CONFIG.wineprefix
MT5_DIR = CONFIG.mt5_dir
MT5_DIR2 = CONFIG.mt5_dir2
APPDATA = WINEPREFIX / "drive_c" / "users"
SCRIPT_SRC = CONFIG.spot_dump_src
STARTUP_INI = MT5_DIR / "config_spot.ini"
ENV_FILE = CONFIG.env_file

TERMINALS = {1: dict(config.TERMINALS[1]), 2: dict(config.TERMINALS[2])}

PAIRS = config.CLASSIC_PAIRS
COLORS = {"EURUSD": "\033[96m", "GBPUSD": "\033[95m", "XAUUSD": "\033[93m"}
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
WHITE = "\033[97m"
BLUE = "\033[94m"

_NOTAB_RES = {
    "EURUSD": re.compile(r"^EURUSD(\d+\.\d{5})(\d+\.\d{5})\s*(.*)$"),
    "GBPUSD": re.compile(r"^GBPUSD(\d+\.\d{5})(\d+\.\d{5})\s*(.*)$"),
    "XAUUSD": re.compile(r"^XAUUSD(\d+\.\d{2})(\d+\.\d{2})\s*(.*)$"),
}

def read_accounts() -> dict[int, dict[str, str]]:
    return session.load()

def _scan_data_roots() -> list[Path]:
    roots: list[Path] = []
    pf = WINEPREFIX / "drive_c" / "Program Files"
    for term_dir in sorted(pf.glob("MetaTrader 5*")):
        if (term_dir / "MQL5").is_dir():
            roots.append(term_dir / "MQL5")
    for user in APPDATA.glob("*"):
        for term in (user / "AppData" / "Roaming" / "MetaQuotes" / "Terminal").glob("*"):
            if (term / "MQL5").is_dir():
                roots.append(term / "MQL5")
    return roots

_DATA_ROOTS_CACHE: tuple[float, list[Path]] | None = None
DATA_ROOTS_TTL_S = 5.0

def data_roots() -> list[Path]:
    """Every MQL5 data tree under the prefix (memoized).

    This used to walk two directory trees on EVERY call, and the exec
    path resolution calls it several times per order - pure overhead in
    the hot path.  A 5 s memo removes that cost while still picking up a
    freshly created terminal almost immediately.
    """
    global _DATA_ROOTS_CACHE
    now = time.monotonic()
    if _DATA_ROOTS_CACHE and now - _DATA_ROOTS_CACHE[0] < DATA_ROOTS_TTL_S:
        return list(_DATA_ROOTS_CACHE[1])
    roots = _scan_data_roots()
    _DATA_ROOTS_CACHE = (now, roots)
    return list(roots)

def spots_csv_paths() -> list[Path]:
    return [root / "Files" / "spots.csv" for root in data_roots()]

def trades_csv_paths() -> list[Path]:
    return [root / "Files" / "trades.csv" for root in data_roots()]

def candles_csv_paths() -> list[Path]:
    return [root / "Files" / "candles.csv" for root in data_roots()]

# cache is keyed on the file's (mtime_ns, size), so an unchanged catalogue
# is never re-parsed no matter how often the prober asks for it.  The last
# good copy is only served for SYMBOL_CAT_STALE_S once the file stops being
# readable, so a stopped/removed terminal cannot report its old broker's
# symbols forever.
_SYMBOL_CAT_CACHE: dict[int, tuple[tuple | None, dict, float]] = {}
SYMBOL_CAT_STALE_S = 120.0
# The EA rewrites symbols.csv every SYMBOL_DUMP_SEC (60 s) while the trade
# account is authorized.  A catalogue that has not been rewritten for this
# long is therefore NOT this account's, and MUST NOT be served: a file left
# behind by the previous broker kept being reported as the new account's
# quote universe (observed: HFM cent "EURUSDc.Z" pairs shown for a different
# broker's account after a switch, and on the panel as if they were live).
SYMBOL_CAT_MAX_AGE_S = float(os.getenv("MT5_SYMBOL_CAT_MAX_AGE_S", "180"))
# inst -> (login the catalogue was last known to belong to, mtime_ns floor)
_SYMBOL_CAT_OWNER: dict[int, tuple[str, int]] = {}

def catalogue_path(inst: int) -> Path:
    """The symbols.csv THIS terminal writes (never a sibling's)."""
    return exec_in_path(inst) / "symbols.csv"

def _catalogue_trusted(inst: int, stamp: tuple | None,
                       age: float | None) -> bool:
    """Does THIS symbols.csv really describe the account the terminal is in?

    Two ways it can lie: it belongs to the login the terminal was in before
    the switch (different broker, entirely different symbol universe), or it
    has simply stopped being rewritten (only an AUTHORIZED account makes the
    EA dump, so silence means the terminal is not connected to a broker).
    """
    mtime_ns = stamp[0] if stamp else None
    if age is not None and age > SYMBOL_CAT_MAX_AGE_S:
        return False
    try:
        own = str(read_header(catalogue_path(inst).with_name("trades.csv"))
                  .get("login", "") or "")
    except Exception:
        own = ""
    if not own or own in ("0", "?"):
        return stamp is not None          # nobody logged in - trust freshness
    owner = _SYMBOL_CAT_OWNER.get(inst)
    if owner is None:
        # First look in this process: trust a fresh file, otherwise require
        # the EA to rewrite it before any of it is reported.
        fresh = age is not None and age <= SYMBOL_CAT_MAX_AGE_S
        _SYMBOL_CAT_OWNER[inst] = (own, 0 if fresh else (mtime_ns or 0))
    elif owner[0] != own:
        # The terminal changed account: everything on disk is the previous
        # broker's.  Serve nothing until the EA writes the new one.
        _SYMBOL_CAT_OWNER[inst] = (own, mtime_ns or 0)
        _SYMBOL_CAT_CACHE.pop(inst, None)
        return False
    floor = _SYMBOL_CAT_OWNER[inst][1]
    return mtime_ns is not None and mtime_ns > floor

def read_symbol_catalogue(inst: int) -> dict[str, list[str]]:
    """Every symbol `inst`'s account can see, as {broker_symbol: fields}.

    Written by the EA (symbols.csv) with the same field layout a PROBE
    reply carries - name, digits, filling mode, execution mode, trade
    mode, order mode, stops, freeze, volume min/max/step, spread,
    contract size, tick value, tick size, bid, ask.  This is the whole
    quote universe (Boom/Crash/Jump/Volatility on Deriv, cent variants,
    suffixed ECN pairs, ...), not just the watchlist in spots.csv, and it
    costs no exec round trips to read.

    Only the terminal's OWN file is read (a sibling terminal's catalogue
    lists an entirely different broker's symbols) and it is re-parsed
    only when it actually changes.
    """
    path = catalogue_path(inst)
    try:
        st = path.stat()
        stamp: tuple | None = (st.st_mtime_ns, st.st_size)
        age: float | None = time.time() - st.st_mtime
    except OSError:
        stamp = None
        age = None
    now = time.monotonic()
    cached = _SYMBOL_CAT_CACHE.get(inst)
    if cached and cached[0] == stamp and stamp is not None:
        return cached[1] if _catalogue_trusted(inst, stamp, age) else {}
    if not _catalogue_trusted(inst, stamp, age):
        # Wrong account or stale: report nothing rather than another broker's
        # quotes.  The cache is left alone so a rewrite is picked up at once.
        return {}
    rows = _parse_catalogue(path) if stamp else {}
    if not rows and cached and now - cached[2] < SYMBOL_CAT_STALE_S:
        # torn read (EA mid-rewrite), or the file went away a moment ago -
        # keep serving the last good copy, but only briefly
        return cached[1]
    # NOTE: never fall back to another install's symbols.csv.  The sibling
    # terminal trades a different broker, so its catalogue is a completely
    # different symbol universe - serving it here would silently report the
    # wrong broker's quotes.  No file (or a stale one) means "unknown".
    _SYMBOL_CAT_CACHE[inst] = (stamp, rows, now)
    return rows

def _parse_catalogue(path: Path) -> dict[str, list[str]]:
    try:
        raw = path.read_text(encoding="cp1252", errors="replace")
    except OSError:
        return {}
    rows: dict[str, list[str]] = {}
    for line in raw.splitlines():
        parts = [q.strip() for q in line.split("\t")]
        if len(parts) < 15 or not parts[0]:
            continue
        rows[parts[0]] = parts
    return rows

def exec_in_path(inst: int = 1) -> Path:
    return _exec_dir(inst)

def exec_out_path(inst: int = 1) -> Path:
    return _exec_dir(inst) / "exec_out.csv"

_EXEC_DIR_CACHE: dict[int, tuple[float, tuple, Path]] = {}
EXEC_DIR_TTL_S = 2.0

def _exec_dir(inst: int) -> Path:
    """Resolve the MQL5\\Files directory the EA of `inst` writes to.

    pick_terminal() walks every terminal tree, and this was resolved on
    EVERY command (open/close/ping) - measurable per-order latency.  The
    answer only changes when the session login changes, which the cache
    keys on, plus a short TTL as a safety net.
    """
    hint = TERMINALS[inst]["dir"] / "MQL5" / "Files"
    login = str(read_accounts().get(inst, {}).get("login", "")).strip()
    try:
        stamp = (login, session.file_stamp())
    except Exception:
        stamp = (login, None)
    now = time.monotonic()
    cached = _EXEC_DIR_CACHE.get(inst)
    if cached and cached[1] == stamp and now < cached[0]:
        return cached[2]
    resolved = hint
    if login:
        term = pick_terminal(login)
        if term:
            resolved = term["root"] / "Files"
    _EXEC_DIR_CACHE[inst] = (now + EXEC_DIR_TTL_S, stamp, resolved)
    return resolved

_SUFFIX_CACHE: dict[int, tuple[float, str]] = {}
SUFFIX_CACHE_TTL_S = 30.0

def detect_suffix(inst: int) -> str:
    """Broker symbol suffix for terminal `inst` (e.g. `.raw`, `m`),
    auto-detected from the live feed.  '' when undetectable - callers
    must pass symbols through in that case."""
    now = time.monotonic()
    cached = _SUFFIX_CACHE.get(inst)
    if cached and now - cached[0] < SUFFIX_CACHE_TTL_S:
        return cached[1]
    suffix = _detect_suffix_uncached(inst)
    _SUFFIX_CACHE[inst] = (now, suffix)
    return suffix

def _detect_suffix_uncached(inst: int) -> str:
    try:
        spots = read_spots(max_age=5.0)
    except Exception:
        return ""
    names = [s for s, (b, _a, _t) in spots.items() if b]
    if not names:
        return ""
    name_set = set(names)
    votes: dict[str, int] = {}
    for base in config.CLASSIC_PAIRS_RAW:
        variants = [s for s in names
                    if s != base and s.startswith(base)]
        if base in name_set and not variants:
            votes[""] = votes.get("", 0) + 1
        elif variants and base not in name_set:
            extras = {s[len(base):] for s in variants}
            if len(extras) == 1:
                extra = next(iter(extras))
                votes[extra] = votes.get(extra, 0) + 1
    if not votes:
        return ""
    best, n = max(votes.items(), key=lambda kv: kv[1])
    if n >= 2 and n > sum(votes.values()) / 2:
        return best
    return ""

def _catalogue_tradeable(fields: list[str] | None) -> bool:
    try:
        return int(fields[4]) != 0
    except (TypeError, ValueError, IndexError):
        return True

def _catalogue_quoted(fields: list[str] | None) -> bool:
    try:
        return float(fields[15]) > 0.0
    except (TypeError, ValueError, IndexError):
        return False

# ---------------------------------------------------------------- gold ----
# Gold is quoted under many names.  Only the USD book (XAUUSD and the
# broker's suffixed variants, FxPro's GOLD/GOLDoz) is the execution gold this
# app trades; XAUEUR / XAUGBP / GOLDEURO are gold priced in ANOTHER currency
# and are not interchangeable.  The panel used to default to whichever XAU*
# name sorted first, so a euro-gold quote could be armed instead of XAUUSD.
_GOLD_CCY = ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD",
             "CNH", "CNY", "ZAR", "MXN", "TRY", "SEK", "NOK", "DKK")


def _gold_key(symbol: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(symbol or "").upper())


def is_gold_family(symbol: str) -> bool:
    key = _gold_key(symbol)
    return key.startswith("XAU") or key.startswith("GOLD")


def is_usd_gold(symbol: str) -> bool:
    """True for the USD gold book only (XAUUSD*, GOLD/GOLDoz)."""
    key = _gold_key(symbol)
    if key.startswith("XAUUSD") or key == "XAU":
        return True
    if key.startswith("GOLD"):
        rest = key[4:]
        return not any(rest.startswith(ccy) and ccy != "USD"
                       for ccy in _GOLD_CCY)
    return False


def is_cross_gold(symbol: str) -> bool:
    """Gold priced in a non-USD currency (XAUEUR, XAUGBP, GOLDEURO...)."""
    return is_gold_family(symbol) and not is_usd_gold(symbol)


def gold_rank(symbol: str) -> int:
    """Sort key: exact XAUUSD first, its broker variants next."""
    key = _gold_key(symbol)
    if not is_gold_family(key):
        return 50
    if is_cross_gold(key):
        return 40
    if key in ("XAUUSD", "XAU", "GOLD", "GOLDOZ"):
        return 0
    return 1


def execution_symbols(symbols) -> list[str]:
    """Execution universe: USD gold first, cross-currency gold removed.

    Everything else keeps its feed order, so EURUSD/GBPUSD/USDJPY are not
    reshuffled behind the gold names.
    """
    rows = [(gold_rank(str(s)), i, str(s))
            for i, s in enumerate(symbols or []) if str(s).strip()]
    rows.sort(key=lambda r: (r[0], r[1]))
    return [s for _rank, _i, s in rows if not is_cross_gold(s)]


def resolve_symbol(symbol: str, inst: int) -> str:
    """Broker-exact symbol for `symbol` on terminal `inst`.

    The account's own catalogue is authoritative when it is available: a
    cent account lists XAUUSDc / USDCADc.Z while the standard XAUUSD /
    USDCAD names are absent or disabled, and the feed is shared across
    terminals (so the standard demo symbol must not leak into a live cent
    order).  Exact tradeable catalogue hit wins, then the configured /
    detected suffix, then a tradeable prefix variant (cent variants first).
    With no catalogue (startup / old EA) the live feed is used as before.
    """
    sym = str(symbol or "").strip()
    if not sym:
        return sym
    try:
        cat = read_symbol_catalogue(inst)
    except Exception:
        cat = {}
    if cat:
        upper = {str(k).upper(): k for k in cat}
        try:
            env_mapped = config.map_symbol(sym, inst)
        except Exception:
            env_mapped = sym
        if env_mapped != sym:
            hit = upper.get(str(env_mapped).upper())
            if hit and _catalogue_tradeable(cat.get(hit)):
                return hit
        exact = upper.get(sym.upper())
        if exact and _catalogue_tradeable(cat.get(exact)):
            return exact
        suffix = detect_suffix(inst)
        if suffix:
            hit = upper.get((sym + suffix).upper())
            if hit and _catalogue_tradeable(cat.get(hit)):
                return hit
        up = sym.upper()
        cands = [name for name in cat
                 if name.upper().startswith(up) and len(name) > len(sym)
                 and _catalogue_tradeable(cat.get(name))]
        if is_gold_family(sym):
            cands = [n for n in cands if not is_cross_gold(n)] or cands
        if cands:
            def _score(name: str) -> tuple:
                extra = name[len(sym):]
                return (0 if _catalogue_quoted(cat.get(name)) else 1,
                        0 if extra.lower().startswith("c") else 1,
                        len(extra), name)
            return min(cands, key=_score)
        if exact:
            return exact
        if env_mapped != sym:
            hit = upper.get(str(env_mapped).upper())
            if hit:
                return hit
        return sym + suffix if suffix else sym
    try:
        live = _live_spots()
    except Exception:
        live = {}
    if sym in live:
        return sym
    try:
        env_mapped = config.map_symbol(sym, inst)
    except Exception:
        env_mapped = sym
    if env_mapped != sym and env_mapped in live:
        return env_mapped
    suffix = detect_suffix(inst)
    if suffix and (sym + suffix) in live:
        return sym + suffix
    cands = [s for s in live if s.startswith(sym) and len(s) > len(sym)]
    if is_gold_family(sym):
        cands = [s for s in cands if not is_cross_gold(s)] or cands
    if len(cands) == 1:
        return cands[0]
    up = sym.upper()
    ci = [s for s in live if s.upper() == up]
    if ci:
        return ci[0]
    ci_pre = [s for s in live
              if s.upper().startswith(up) and len(s) > len(sym)]
    if len(ci_pre) == 1:
        return ci_pre[0]
    return sym + suffix if suffix else sym

def compiled_paths(inst: int | None = None) -> list[Path]:
    if inst:
        return [TERMINALS[inst]["dir"] / "MQL5" / "Experts" / "SpotDump.ex5"]
    return [root / "Experts" / "SpotDump.ex5" for root in data_roots()]

# (monotonic_refresh_ts, spots)
_SPOTS_CACHE: tuple[float, dict] | None = None
# Derived map of QUOTED symbols only, rebuilt once per read_spots refresh.
# resolve_symbol runs on every order path (up to ~5x per open/close) and used
# to rebuild a 300-12000 entry dict of the whole feed on every call.
_LIVE_SPOTS_CACHE: tuple[dict, dict[str, tuple[str, str, str]]] | None = None
# Parsed rows per spots.csv, keyed on the file's (mtime_ns, size): the EA
# rewrites the file every 50 ms, so an unchanged file is never re-parsed.
_SPOTS_FILE_CACHE: dict[Path, tuple[tuple[int, int], list[tuple[str, str, str]]]] = {}
_SPOTS_LOCK = threading.Lock()
# (expiry_monotonic, mtime, size, header)
#
# The expiry MUST be compared against time.monotonic(), never against the
# file's st_mtime.  The old code stored time.monotonic()+0.05 and compared
# that with st_mtime (a wall-clock epoch ~1.7e9), so `cached[0] > mtime` was
# false on every single call: read_header() re-opened and re-parsed the whole
# trades.csv hundreds of times a second.  That was the single biggest source
# of the UI/bridge/executor lag.
_HEADER_CACHE: dict[Path, tuple[float, float, int, dict]] = {}
_TERM_RUNNING_CACHE: dict[int, tuple[float, bool]] = {}
HEADER_CACHE_TTL_S = 0.04
HEADER_MISS_TTL_S = 0.01

def read_header(path: Path) -> dict:
    try:
        st = path.stat()
        mtime, size = st.st_mtime, st.st_size
    except OSError:
        return {}
    cached = _HEADER_CACHE.get(path)
    if cached:
        expiry, c_mtime, c_size, h = cached
        if c_mtime == mtime and c_size == size and time.monotonic() < expiry:
            return h
    h = _read_header_uncached(path)
    # negative results are cached too (very briefly) so a torn read during an
    # EA rewrite does not stampede the file on every caller
    ttl = HEADER_CACHE_TTL_S if h else HEADER_MISS_TTL_S
    _HEADER_CACHE[path] = (time.monotonic() + ttl, mtime, size, h)
    return h

def _read_header_uncached(path: Path) -> dict:
    if not path.exists():
        return {}
    # a couple of quick re-reads only: a torn read (EA mid-rewrite) is
    # retried almost immediately, and a genuinely absent header is now
    # negative-cached by read_header() so we never block in this loop
    for _ in range(3):
        try:
            raw = path.read_text(encoding="cp1252", errors="replace")
        except OSError:
            return {}
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split("\t")]
            if parts and parts[0] == "NONE":
                h: dict = {"positions": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0}
                if len(parts) > 4:
                    h["login"] = parts[2]
                    h["server"] = parts[3]
                if len(parts) > 5:
                    h["balance"] = parts[4]
                    h["equity"] = parts[5]
                if len(parts) > 15:
                    h["currency"] = parts[6] or ""
                    h["leverage"] = parts[7] or ""
                    h["margin"] = parts[8] or ""
                    h["margin_free"] = parts[9] or ""
                    h["margin_level"] = parts[10] or ""
                    h["profit"] = parts[11] or ""
                    h["broker"] = parts[12] or ""
                    h["holder"] = parts[13] or ""
                    h["margin_mode"] = parts[14] or ""
                    h["trade_mode"] = parts[15] or ""
                if len(parts) > 18:
                    h["trade_allowed"] = parts[16] or ""
                    h["mql_allowed"] = parts[17] or ""
                    h["account_trade_allowed"] = parts[18] or ""
                return h
        time.sleep(0.01)
    return {}

def scan_terminals() -> list[dict]:
    out: list[dict] = []
    for root in data_roots():
        tp = root / "Files" / "trades.csv"
        if not tp.exists():
            continue
        entry = {"root": root, "trades_path": tp, "spots_path": root / "Files" / "spots.csv",
                 "mtime": 0.0, "header": {}}
        try:
            entry["mtime"] = tp.stat().st_mtime
        except OSError:
            pass
        entry["header"] = read_header(tp)
        out.append(entry)
    return out

def pick_terminal(login: str) -> dict | None:
    terms = scan_terminals()
    now = time.time()
    for t in sorted(terms, key=lambda t: t["mtime"], reverse=True):
        if (t["header"].get("login") == login
                and now - t["mtime"] < HEADER_PROOF_MAX_AGE_S):
            return t
    if login:
        for inst in (1, 2):
            if session.expected_login(inst) == login:
                hint = TERMINALS[inst]["dir"] / "MQL5"
                for t in terms:
                    if t["root"] == hint:
                        return t
                break
        return None
    return terms[0] if terms else None

def wait_for_bridge(inst: int = 1, timeout: float = 120) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if feed_age(inst) < 5:
            return True
        time.sleep(1)
    return False

FEED_AGE_CACHE_TTL_S = 0.5
_TERM_RUNNING_DEFAULT_TTL_S = 0.5

def feed_age(inst: int = 1) -> float:
    """Seconds since THIS terminal's EA last wrote.  Scoped to the own
    install tree (a dead terminal reads STALE even with a live sibling);
    global scan only when the tree itself is absent."""
    now = time.time()
    cached = _FEED_AGE_CACHE.get(inst)
    if cached and now - cached[0] < FEED_AGE_CACHE_TTL_S:
        return cached[1]
    try:
        own = TERMINALS[inst]["dir"] / "MQL5" / "Files"
    except (KeyError, TypeError):
        own = None
    if own is not None and own.is_dir():
        newest = 0.0
        for name in ("spots.csv", "trades.csv", "candles.csv"):
            try:
                newest = max(newest, (own / name).stat().st_mtime)
            except OSError:
                pass
        # Tree exists: its own freshness is the answer (999 = dead), even
        # if the sibling is live.  Falling back to the global newest here
        # is exactly what masked one-sided deaths.
        age = now - newest if newest else 999.0
        _FEED_AGE_CACHE[inst] = (now, age)
        return age
    roots = data_roots()
    files: list[Path] = []
    for root in roots:
        files += [root / "Files" / "spots.csv", root / "Files" / "trades.csv",
                  root / "Files" / "candles.csv"]
    newest = 0.0
    for p in files:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    age = now - newest if newest else 999.0
    _FEED_AGE_CACHE[inst] = (now, age)
    return age

_FEED_AGE_CACHE: dict[int, tuple[float, float]] = {}

HEADER_PROOF_MAX_AGE_S = 10.0

def wine_bin() -> str:
    for cand in ("/usr/bin/wine", "/usr/bin/wine64",
                 shutil.which("wine"), shutil.which("wine64"),
                 "/usr/lib/wine/wine64"):
        if cand and os.path.exists(cand):
            return cand
    return "wine"

def term_running(inst: int = 1, max_age: float = 0.5) -> bool:
    cached = _TERM_RUNNING_CACHE.get(inst)
    now = time.monotonic()
    if cached and now - cached[0] < max_age:
        return cached[1]
    pat = re.escape(TERMINALS[inst]["dir"].name) + r"[\\/]+terminal64\.exe"
    try:
        r = subprocess.run(["pgrep", "-f", pat],
                           capture_output=True, text=True, timeout=5)
        running = r.returncode == 0
    except Exception:
        running = False
    _TERM_RUNNING_CACHE[inst] = (now, running)
    return running

def sanitize_charts(inst: int = 1) -> None:
    charts_roots = [TERMINALS[inst]["dir"] / "Profiles" / "Charts",
                    TERMINALS[inst]["dir"] / "MQL5" / "Profiles" / "Charts"]
    for charts_root in charts_roots:
        try:
            if not charts_root.exists():
                charts_root.mkdir(parents=True, exist_ok=True)
            for prof in charts_root.iterdir():
                if not prof.is_dir():
                    continue
                for old in prof.glob("chart*.chr"):
                    try:
                        old.unlink()
                    except OSError:
                        pass
        except OSError as exc:
            log.debug(f"terminal {inst}: chart sanitize skipped ({charts_root}): {exc}")

def ensure_minimal_profile(inst: int) -> None:
    """Force boot profile SpotBridgeN to one clean EURUSD chart (prevents
    MT5 rebuilding a cluttered default profile per install)."""
    try:
        import make_bridge_tpl
        tpl = make_bridge_tpl.minimal_chart_text()
    except Exception as exc:
        log.debug(f"terminal {inst}: minimal profile skipped: {exc}")
        return
    for charts_root in (TERMINALS[inst]["dir"] / "Profiles" / "Charts",
                        TERMINALS[inst]["dir"] / "MQL5" / "Profiles" / "Charts"):
        prof = charts_root / f"SpotBridge{inst}"
        try:
            prof.mkdir(parents=True, exist_ok=True)
            for old in prof.glob("chart*.chr"):
                try:
                    old.unlink()
                except OSError:
                    pass
            (prof / "chart01.chr").write_text(tpl, encoding="utf-16")
        except OSError as exc:
            log.debug(f"terminal {inst}: minimal profile write skipped "
                      f"({prof}): {exc}")

def force_profile(inst: int = 1) -> None:
    ini = TERMINALS[inst]["dir"] / "Config" / "common.ini"
    want = f"SpotBridge{inst}"
    text = _read_ini(ini)
    if not text:
        _write_ini_atomic(ini, "\ufeff[Common]\r\nAutoTrading=1\r\n"
                                f"[Charts]\r\nProfileLast={want}\r\n")
        return
    new = text
    if re.search(r"(?im)^ProfileLast\s*=", new):
        new = re.sub(r"(?im)^ProfileLast\s*=\S*", f"ProfileLast={want}", new)
    else:
        new = new.rstrip("\r\n") + f"\r\n[Charts]\r\nProfileLast={want}\r\n"
    if new != text:
        _write_ini_atomic(ini, new)

def _write_start_cfg(inst: int, with_login: bool = True,
                     login_block: dict | None = None) -> str:
    """Write the terminal's boot config.  Returns the login written ('' if
    the login block was skipped).

    `login_block` carries the intended credentials explicitly so a restart
    cannot boot the wrong account when the session is stale underneath it.
    Returns the login written ('' if the login block was skipped).
    """
    ini = TERMINALS[inst]["ini"]
    written = ""
    try:
        common = ""
        if with_login:
            a = dict(login_block) if login_block else read_accounts().get(inst, {})
            lg = str(a.get("login", "")).strip()
            if lg in ("", "0", "?", "LOGIN") or not lg.isdigit():
                log.warning(f"terminal {inst}: session login {lg!r} is not a "
                            f"plausible account - booting WITHOUT the login block")
                with_login = False
        if with_login:
            # A server MT5 has never seen must be given as an access point
            # (host:port); booting it by bare name silently never connects
            # and the terminal falls back to whatever account it had last.
            server_name = str(a.get("server", ""))
            ap = config.access_point_for(server_name)
            server_field = ap or server_name
            if ap:
                log.info(f"terminal {inst}: booting {server_name} via access "
                         f"point {ap} (server not in MT5's list)")
            common = ("[Common]\r\n"
                      f"Login={a.get('login', '')}\r\n"
                      f"Password={a.get('password', '')}\r\n"
                      f"Server={server_field}\r\n"
                      f"Profile=SpotBridge{inst}\r\n")
        # NOTE: no Symbol/Period under [StartUp] on purpose.  MT5 opens an
        # ADDITIONAL chart for [StartUp] Symbol, which is exactly why the
        # terminals came up with two charts instead of one.  With no Symbol,
        # MT5 opens no extra chart and starts the EA on the first (and only)
        # chart of the profile - one clean chart, no clutter.
        body = ("[Experts]\r\n"
                "AllowLiveTrading=1\r\n"
                "Enabled=1\r\n"
                "Account=0\r\n"
                f"Profile=SpotBridge{inst}\r\n"
                "[StartUp]\r\nExpert=SpotDump.ex5\r\n"
                f"Profile=SpotBridge{inst}\r\n")
        fd = os.open(str(ini), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (common + body).encode("ascii"))
        finally:
            os.close(fd)
        os.chmod(ini, 0o600)
        if with_login:
            written = str(a.get("login", "")).strip()
    except OSError:
        pass
    return written

def scrub_start_cfg(inst: int) -> None:
    ini = TERMINALS[inst]["ini"]
    try:
        if not ini.exists():
            return
        lines = [l for l in ini.read_text(encoding="ascii", errors="replace").splitlines()
                 if not l.strip().lower().startswith(("login=", "password=", "server="))]
        ini.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
    except OSError as exc:
        log.debug(f"terminal {inst}: start-config scrub skipped: {exc}")

_INI_LOCK = threading.Lock()

def _read_ini(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    # MT5 commonly writes UTF-16LE with a single BOM. Some installs/patches
    # double the BOM bytes, which makes raw.decode("utf-16") silently include
    # an extra U+FEFF inside the file and corrupt key/value matching.
    if raw[:2] == b"\xff\xfe":
        body = raw[2:]
        if body[:2] == b"\xff\xfe":
            body = body[2:]
        return body.decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-16", errors="replace")
    except (UnicodeError, ValueError):
        return raw.decode("utf-8", errors="replace")

def _write_ini_atomic(path: Path, text: str) -> None:
    with _INI_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".ini.tmp")
            tmp.write_text(text, encoding="utf-16")
            os.replace(tmp, path)
        except OSError as exc:
            log.debug(f"ini write failed for {path.name}: {exc}")

def _drop_ini_lines(text: str, prefixes: tuple[str, ...]) -> str:
    return "\r\n".join(
        l for l in text.splitlines()
        if not l.strip().lower().startswith(prefixes)) + "\r\n"

def scrub_terminal2_credentials() -> None:
    slot2 = read_accounts().get(2, {})
    if slot2.get("login") and not slot2.get("password"):
        log.debug("terminal 2: wallet-managed login - keeping saved credentials")
        return
    ini = MT5_DIR2 / "Config" / "common.ini"
    if not ini.exists():
        return
    text = _read_ini(ini)
    if not text:
        return
    cleaned = _drop_ini_lines(text, ("login=", "server="))
    if not cleaned.strip():
        return
    cleaned_text = cleaned
    if cleaned_text.startswith("\ufeff"):
        cleaned_text = cleaned_text[len("\ufeff"):]
    cleaned_text = "\ufeff" + cleaned_text
    if cleaned != text:
        _write_ini_atomic(ini, cleaned_text)

def scrub_common_ini_login(inst: int) -> None:
    ini = TERMINALS[inst]["dir"] / "Config" / "common.ini"
    if not ini.exists():
        return
    text = _read_ini(ini)
    if not text:
        return
    cleaned = _drop_ini_lines(text, ("login=", "password=", "server="))
    if not cleaned.strip():
        return
    cleaned_text = cleaned
    if cleaned_text.startswith("\ufeff"):
        cleaned_text = cleaned_text[len("\ufeff"):]
    cleaned_text = "\ufeff" + cleaned_text
    if cleaned != text:
        _write_ini_atomic(ini, cleaned_text)

def repair_common_ini(inst: int) -> None:
    ini = TERMINALS[inst]["dir"] / "Config" / "common.ini"
    text = _read_ini(ini)
    if not text:
        _write_ini_atomic(ini, "\ufeff[Common]\r\nAutoTrading=1\r\n"
                                f"[Charts]\r\nProfileLast=SpotBridge{inst}\r\n")
        return
    lines = text.splitlines()
    out: list[str] = []
    seen_section = False
    seen: set[str] = set()
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("[") and s.endswith("]"):
            seen_section = True
            if s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
        elif re.match(r"^[A-Za-z0-9_]+\s*=", s):
            if not seen_section:
                continue
            key = s.split("=", 1)[0].strip().lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(s)
    body = "\r\n".join(out)
    if not re.search(r"(?im)^AutoTrading\s*=", body):
        body = "[Common]\r\nAutoTrading=1\r\n" + body
    elif not re.search(r"(?im)^\[Common\]", body):
        body = "[Common]\r\n" + body
    want = f"SpotBridge{inst}"
    if re.search(r"(?im)^ProfileLast\s*=", body):
        body = re.sub(r"(?im)^ProfileLast\s*=\S*", f"ProfileLast={want}", body)
    else:
        body += f"\r\n[Charts]\r\nProfileLast={want}\r\n"
    repaired = body + "\r\n"
    if repaired.strip() + "\r\n" != text.strip() + "\r\n":
        _write_ini_atomic(ini, repaired)
        log.info(f"terminal {inst}: repaired corrupted {ini.name}")

def ensure_autotrading(inst: int = 1) -> bool:
    ini = TERMINALS[inst]["dir"] / "Config" / "common.ini"
    text = _read_ini(ini)
    if not text:
        _write_ini_atomic(ini, "\ufeff[Common]\r\nAutoTrading=1\r\n")
        return True
    m = re.search(r"(?im)^AutoTrading\s*=\s*(\S+)", text)
    if m and m.group(1).strip() == "1":
        return True
    if m:
        text = re.sub(r"(?im)^AutoTrading\s*=\s*\S+", "AutoTrading=1", text)
    else:
        text = text.rstrip("\r\n") + "\r\nAutoTrading=1\r\n"
    _write_ini_atomic(ini, text)
    log.info(f"terminal {inst}: forced AutoTrading=1 in {ini.name}")
    return True

def ensure_bridge_template(inst: int) -> None:
    try:
        import make_bridge_tpl
        make_bridge_tpl.install()
    except Exception as exc:
        log.debug(f"terminal {inst}: Bridge template ensure skipped: {exc}")

# Small-window geometry for both terminals (side by side, never fullscreen).
# T1 -> (10,10)-(460,340)  ~= 450x330, T2 -> (480,10)-(930,340).
# Terminal 1 was coming up maximized (Type=3, RSave=1924) while terminal 2
# stayed small (Type=1) - Type/Maximized were never pinned, so the maximized
# state was sticky across restarts.
WIN_GEOM = {1: (10, 10, 460, 340), 2: (480, 10, 930, 340)}

def window_geom(inst: int) -> tuple[int, int, int, int]:
    return WIN_GEOM.get(inst, WIN_GEOM[1])

def pin_window_geometry(inst: int) -> None:
    ini = TERMINALS[inst]["dir"] / "Config" / "terminal.ini"
    L, T, R, B = window_geom(inst)
    W, H = R - L, B - T
    try:
        text = _read_ini(ini)
        if not text:
            return
        lines = text.splitlines()
        out: list[str] = []
        in_win = False
        # Force everything that can maximize/fullscreen the window off,
        # and pin a small geometry.  Type=3 is MT5's maximized marker
        # (observed: T1 Type=3 = fullscreen 1920x1054, T2 Type=1 = small).
        replaced = {"Left": False, "Top": False, "Right": False,
                    "Bottom": False, "Fullscreen": False, "Type": False,
                    "Maximized": False, "Minimized": False,
                    "LSave": False, "TSave": False,
                    "RSave": False, "BSave": False}
        for ln in lines:
            if ln.strip().startswith("["):
                in_win = ln.strip().lower() == "[window]"
                out.append(ln)
                continue
            if in_win and "=" in ln:
                key = ln.split("=", 1)[0].strip()
                if key == "Fullscreen":
                    out.append("Fullscreen=0")
                    replaced["Fullscreen"] = True
                    continue
                if key == "Type":
                    out.append("Type=1")
                    replaced["Type"] = True
                    continue
                if key == "Maximized":
                    out.append("Maximized=0")
                    replaced["Maximized"] = True
                    continue
                if key == "Minimized":
                    out.append("Minimized=0")
                    replaced["Minimized"] = True
                    continue
                if key == "Left":
                    out.append(f"Left={L}")
                    replaced["Left"] = True
                    continue
                if key == "Top":
                    out.append(f"Top={T}")
                    replaced["Top"] = True
                    continue
                if key == "Right":
                    out.append(f"Right={R}")
                    replaced["Right"] = True
                    continue
                if key == "Bottom":
                    out.append(f"Bottom={B}")
                    replaced["Bottom"] = True
                    continue
                if key == "LSave":
                    out.append(f"LSave={L}")
                    replaced["LSave"] = True
                    continue
                if key == "TSave":
                    out.append(f"TSave={T}")
                    replaced["TSave"] = True
                    continue
                if key == "RSave":
                    out.append(f"RSave={R}")
                    replaced["RSave"] = True
                    continue
                if key == "BSave":
                    out.append(f"BSave={B}")
                    replaced["BSave"] = True
                    continue
            out.append(ln)
        if not all(replaced.values()):
            new_lines: list[str] = []
            injected = False
            for ln in out:
                new_lines.append(ln)
                if not injected and ln.strip().lower() == "[window]":
                    if not replaced["Fullscreen"]:
                        new_lines.append("Fullscreen=0")
                    if not replaced["Type"]:
                        new_lines.append("Type=1")
                    if not replaced["Maximized"]:
                        new_lines.append("Maximized=0")
                    if not replaced["Left"]:
                        new_lines.append(f"Left={L}")
                    if not replaced["Top"]:
                        new_lines.append(f"Top={T}")
                    if not replaced["Right"]:
                        new_lines.append(f"Right={R}")
                    if not replaced["Bottom"]:
                        new_lines.append(f"Bottom={B}")
                    if not replaced["LSave"]:
                        new_lines.append(f"LSave={L}")
                    if not replaced["TSave"]:
                        new_lines.append(f"TSave={T}")
                    if not replaced["RSave"]:
                        new_lines.append(f"RSave={R}")
                    if not replaced["BSave"]:
                        new_lines.append(f"BSave={B}")
                    injected = True
            # no [Window] section at all - append one
            if not injected:
                new_lines.append("[Window]")
                new_lines.append("Fullscreen=0")
                new_lines.append("Type=1")
                new_lines.append("Maximized=0")
                new_lines.append(f"Left={L}")
                new_lines.append(f"Top={T}")
                new_lines.append(f"Right={R}")
                new_lines.append(f"Bottom={B}")
            out = new_lines
        _write_ini_atomic(ini, "\r\n".join(out) + "\r\n")
        log.debug(f"terminal {inst}: window pinned to {W}x{H} at ({L},{T}) Type=1")
    except OSError as exc:
        log.debug(f"terminal {inst}: window pin skipped: {exc}")

def purge_exec_channel(inst: int) -> None:
    files_dir = TERMINALS[inst]["dir"] / "MQL5" / "Files"
    try:
        if not files_dir.exists():
            return
        for pat in ("exec_in.*.txt", "exec_next*.txt", "exec_next*.tmp"):
            for p in files_dir.glob(pat):
                try:
                    p.unlink()
                except OSError:
                    pass
    except OSError as exc:
        log.debug(f"terminal {inst}: exec purge skipped: {exc}")

JOURNAL_TAIL_BYTES = 131072
_JOURNAL_TEXT_CACHE: dict[str, tuple[int, int, str]] = {}
_TS_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3}$")


def _journal_files(inst: int) -> list[Path]:
    """The newest (at most two) MT5 journal files for terminal `inst`."""
    try:
        return sorted((TERMINALS[inst]["dir"] / "logs").glob("*.log"),
                      key=lambda p: p.stat().st_mtime)[-2:]
    except (OSError, KeyError, TypeError):
        return []


def _journal_text(path: Path) -> str:
    """Decoded tail of one journal file, memoized on (mtime, size).

    Verification polls the journal up to ~7x/second while a login is in
    flight; re-reading and re-decoding 128 KB of UTF-16 each time was pure
    overhead, so an unchanged file is decoded once.  The BOM lives at the
    START of the file, never at the tail we read - checking raw[:2] after
    seeking picked the wrong codec and decoded UTF-16 into noise.
    """
    try:
        st = path.stat()
    except OSError:
        return ""
    cached = _JOURNAL_TEXT_CACHE.get(str(path))
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        with open(path, "rb") as fh:
            head = fh.read(2)
            fh.seek(0, 2)
            size = fh.tell()
            start = max(0, size - JOURNAL_TAIL_BYTES)
            if head == b"\xff\xfe" and start % 2:      # keep UTF-16 alignment
                start += 1
            fh.seek(start)
            raw = fh.read()
    except OSError:
        return ""
    text = raw.decode("utf-16-le" if head == b"\xff\xfe" else "utf-8",
                      errors="replace")
    _JOURNAL_TEXT_CACHE[str(path)] = (st.st_mtime_ns, st.st_size, text)
    return text


def _journal_day(path: Path) -> float:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", path.stem)
    if not m:
        return 0.0
    try:
        return dt.datetime(int(m.group(1)), int(m.group(2)),
                           int(m.group(3))).timestamp()
    except ValueError:
        return 0.0


def _journal_line_stamp(line: str, day: float) -> float:
    for field in line.split("\t"):
        field = field.strip()
        if _TS_RE.match(field):
            try:
                t = dt.datetime.strptime(field, "%H:%M:%S.%f")
            except ValueError:
                return 0.0
            return (day + t.hour * 3600 + t.minute * 60 + t.second
                    + t.microsecond / 1e6)
    return 0.0


def last_login_event(inst: int, login: str,
                     since: float = 0.0) -> tuple[str, str]:
    """Newest MT5 network event for `login`: (kind, detail).

    `kind` is one of:

      * ``"authorized"``   - `'<login>': authorized on <server>`: the trade
        server ACCEPTED the credentials.  This is the only proof that a
        login actually happened (the EA header echoes the login the start
        config asked for even when MT5 never connected).
      * ``"rejected"``     - `'<login>': authorization ... failed (...)`: the
        trade server refused it (bad password, expired demo, wrong server).
      * ``"no_connection"``- `'<login>': no connection to <access point>`: a
        connection was attempted and did not come up (server known, host
        unreachable).
      * ``""``             - nothing at all: MT5 never attempted this login
        (the trade server name is not in this install's server list and no
        access point was supplied).

    ``since`` (wall-clock epoch) ignores older attempts.  A journal is read
    per (mtime, size) so the hot polling loop stays cheap.
    """
    login = str(login or "").strip()
    if not login:
        return "", ""
    needle = f"'{login}'"
    for path in reversed(_journal_files(inst)):
        text = _journal_text(path)
        if not text or needle not in text:
            continue
        day = _journal_day(path)
        for line in reversed(text.splitlines()):
            if needle not in line:
                continue
            low = line.lower()
            if "authorized on" in low:
                kind = "authorized"
            elif "authorization" in low and "failed" in low:
                kind = "rejected"
            elif "no connection to" in low:
                kind = "no_connection"
            else:
                continue
            stamp = _journal_line_stamp(line, day)
            if since and stamp and stamp < since - 2.0:
                continue                          # an older attempt
            parts = line.split("\t")
            return kind, (parts[-1].strip() if parts else line.strip())
    return "", ""


def last_auth_failure(inst: int, login: str, since: float = 0.0) -> str:
    """Tail MT5's own journal for a broker AUTHORIZATION REJECTION of
    `login` at or after `since` (wall-clock epoch).  Returns the broker's
    line, or '' when the login was never refused.

    This is how a bad password / wrong server is reported in seconds
    instead of looking like a terminal that "is still syncing" for 90 s:
    MT5 logs `'<login>': authorization on <server> failed (Invalid
    account)` the moment the trade server says no.
    """
    kind, detail = last_login_event(inst, login, since)
    return detail if kind == "rejected" else ""


def last_auth_success(inst: int, login: str, since: float = 0.0) -> str:
    """MT5's own `'<login>': authorized on <server>` line, or ''.

    An EA header reporting `login` is NOT proof of a login: MT5 fills
    `ACCOUNT_LOGIN`/`ACCOUNT_SERVER` from the start config even when the
    trade server is unknown and no connection happens.  This journal line is
    that proof, and it is what lets "broker still syncing" be told apart
    from "MT5 never even tried".
    """
    kind, detail = last_login_event(inst, login, since)
    return detail if kind == "authorized" else ""

def _xdo_env() -> tuple[str | None, dict]:
    xdo = shutil.which("xdotool")
    if not xdo:
        return None, {}
    display = (os.environ.get("MT5_DISPLAY")
               or os.environ.get("DISPLAY") or "").strip()
    if not display:
        display = ":1"
    return xdo, dict(os.environ, DISPLAY=display)


def _list_window_ids(env: dict) -> list[str]:
    xdo, _ = _xdo_env()
    if not xdo:
        return []
    try:
        out = subprocess.run([xdo, "search", "--name", ""],
                             capture_output=True, text=True,
                             timeout=5, env=env).stdout.split()
        return out
    except Exception:
        return []


def _window_name(wid: str, env: dict) -> str:
    xdo, _ = _xdo_env()
    if not xdo:
        return ""
    try:
        return subprocess.run([xdo, "getwindowname", wid],
                              capture_output=True, text=True,
                              timeout=3, env=env).stdout.strip()
    except Exception:
        return ""


def _is_mt5_name(name: str) -> bool:
    if not name:
        return False
    keys = ("MetaTrader", "MetaQuotes", "HFMarkets", "HFM ", " - Hedge",
            "Demo Account", "Live")
    return any(k in name for k in keys)


def shrink_mt5_window(wid: str, L: int, T: int, W: int, H: int,
                      env: dict, do_minimize: bool = True) -> bool:
    """Force one window small: unmaximize -> resize -> move -> minimize.

    Returns True if any step succeeded.  Never raises.
    """
    xdo, _ = _xdo_env()
    if not xdo:
        return False
    ok = False
    try:
        subprocess.run([xdo, "windowunmaximize", wid],
                       capture_output=True, timeout=3, env=env)
        ok = True
    except Exception:
        pass
    for args in (["windowsize", wid, str(W), str(H)],
                 ["windowmove", wid, str(L), str(T)]):
        try:
            subprocess.run([xdo, *args],
                           capture_output=True, timeout=3, env=env)
            ok = True
        except Exception:
            pass
    if do_minimize:
        try:
            subprocess.run([xdo, "windowminimize", wid],
                           capture_output=True, timeout=3, env=env)
            ok = True
        except Exception:
            pass
    return ok


def _enforce_small_windows_once(inst: int, do_minimize: bool = True) -> int:
    """One pass: shrink terminal `inst`'s window(s) to its small geometry.

    Matches by login/server title first so T1 and T2 get their own
    side-by-side slots.  Falls back to any MT5 window when the title does
    not carry the login yet (still booting).  Returns windows handled.
    """
    xdo, env = _xdo_env()
    if not xdo:
        return 0
    L, T, R, B = window_geom(inst)
    W, H = R - L, B - T
    slot = read_accounts().get(inst, {})
    needles = [str(slot.get(k, "")).strip()
               for k in ("login", "server") if str(slot.get(k, "")).strip()]
    handled = 0
    for wid in _list_window_ids(env):
        name = _window_name(wid, env)
        if not name:
            continue
        match = any(n in name for n in needles) if needles else False
        if not match:
            continue
        if shrink_mt5_window(wid, L, T, W, H, env, do_minimize):
            handled += 1
    if handled:
        return handled
    # boot-phase fallback: no login in the title yet - shrink any MT5
    # window so it never sits fullscreen while we wait for login
    for wid in _list_window_ids(env):
        name = _window_name(wid, env)
        if _is_mt5_name(name):
            if shrink_mt5_window(wid, L, T, W, H, env, do_minimize):
                handled += 1
                break  # one per pass; next pass catches the other terminal
    return handled


def shrink_all_mt5_windows(do_minimize: bool = True) -> int:
    """Shrink EVERY MT5 window to small side-by-side slots.

    Used as a safety net after boot: T1 -> slot 1, T2 -> slot 2, so even
    windows we could not attribute by title end up small, never fullscreen.
    """
    xdo, env = _xdo_env()
    if not xdo:
        return 0
    wids = [w for w in _list_window_ids(env) if _is_mt5_name(_window_name(w, env))]
    # stable order so T1/T2 mapping does not flip between passes
    wids.sort(key=int, reverse=False)
    handled = 0
    for i, wid in enumerate(wids[:2]):
        inst = i + 1
        L, T, R, B = window_geom(inst)
        if shrink_mt5_window(wid, L, T, R - L, B - T, env, do_minimize):
            handled += 1
    return handled

def _sync_minimize_once(inst: int, do_minimize: bool = True,
                        timeout: float = 30.0) -> int:
    """Block until an MT5 window maps, then shrink/minimize it at once.

    `xdotool search --sync` sleeps inside the X server instead of polling,
    so this wakes the instant a matching window appears and the terminal
    never visibly sits fullscreen.  Returns windows handled.
    """
    xdo, env = _xdo_env()
    if not xdo:
        return 0
    try:
        out = subprocess.run(
            [xdo, "search", "--sync", "--onlyvisible", "--limit", "4",
             "--name", "MetaTrader|MetaQuotes|HFMarkets|HFM"],
            capture_output=True, text=True, timeout=timeout + 5,
            env=env).stdout.split()
    except Exception:
        return 0
    handled = 0
    L, T, R, B = window_geom(inst)
    for wid in out:
        try:
            if shrink_mt5_window(wid, L, T, R - L, B - T, env, do_minimize):
                handled += 1
        except Exception:
            pass
    if not handled:
        try:
            handled = _enforce_small_windows_once(inst, do_minimize)
        except Exception:
            pass
    return handled

def minimize_terminal(inst: int, tries: int = 60,
                      delay: float = 0.5) -> None:
    """Shrink terminal `inst` to its small slot as soon as it appears
    (event-driven wait, then re-pins; cosmetic, never raises/blocks).
    """
    keep = os.getenv("MT5_KEEP_WINDOWS", "") == "1"

    def _worker() -> None:
        try:
            _sync_minimize_once(inst, do_minimize=not keep, timeout=30.0)
        except Exception:
            pass
        hits = 0
        for i in range(max(1, tries)):
            try:
                if _enforce_small_windows_once(inst, do_minimize=not keep):
                    hits += 1
                    log.debug(f"terminal {inst}: window shrunk small "
                              f"({hits}x)")
                    if hits >= 5:
                        return
                elif hits:
                    # window was small, disappeared (restart?) - keep watching
                    pass
            except Exception:
                pass
            time.sleep(delay)
        # final safety net: make sure BOTH terminals are small, never
        # fullscreen, even if title matching missed one
        try:
            shrink_all_mt5_windows(do_minimize=not keep)
        except Exception:
            pass
    threading.Thread(target=_worker, daemon=True,
                     name=f"minimize-t{inst}").start()

def launch_terminal(inst: int = 1, jitter: float | None = None,
                    with_login: bool = True,
                    login_block: dict | None = None,
                    allow_when_restarting: bool = False) -> bool:
    """Launch terminal `inst`; True when launched with the intended login
    in the boot config.  Explicit `login_block` bypasses the session
    read; rival launches during an in-flight restart are refused unless
    `allow_when_restarting` (restart_terminal only).
    """
    if not allow_when_restarting and restart_in_progress(inst):
        log.info(f"terminal {inst}: launch skipped - a restart is already "
                 f"in flight (not launching a rival instance)")
        return False
    # NOTE: `is not None` (not truthiness): an explicit empty block means
    # "boot logged out" and must NOT fall back to reading the session.
    slot = dict(login_block) if login_block is not None else read_accounts().get(inst, {})
    slot_login = str(slot.get("login", "")).strip()
    if slot_login in ("", "0", "?", "LOGIN") or not slot_login.isdigit():
        slot = {}
    wallet_reconnect = bool(with_login and slot.get("login")
                            and not slot.get("password"))
    if wallet_reconnect:
        log.info(f"terminal {inst}: no stored password - booting without "
                 f"login block (terminal wallet reconnects account "
                 f"{slot.get('login')})")
        with_login = False
    if not wallet_reconnect:
        scrub_common_ini_login(inst)
    repair_common_ini(inst)
    written = _write_start_cfg(inst, with_login=with_login,
                               login_block=dict(login_block) if login_block is not None else None)
    if login_block is not None and with_login and not wallet_reconnect:
        want = str(login_block.get("login", "")).strip()
        if written != want:
            log.error(f"terminal {inst}: boot config carries login "
                      f"{written!r}, expected {want!r} - NOT launching into "
                      f"the wrong account")
            return False
    ensure_autotrading(inst)
    scrub_terminal2_credentials()
    sanitize_charts(inst)
    ensure_minimal_profile(inst)
    force_profile(inst)
    ensure_bridge_template(inst)
    pin_window_geometry(inst)
    purge_exec_channel(inst)
    if jitter is None:
        jitter = 0.0 if os.getenv("MT5_NO_LAUNCH_JITTER") else random.uniform(0.05, 0.6)
    if jitter > 0:
        time.sleep(jitter)
    d = TERMINALS[inst]["dir"]
    env = os.environ.copy()
    env["WINEPREFIX"] = str(WINEPREFIX)
    env["WINEDEBUG"] = "-all"
    env["WINEESYNC"] = "1"
    env["WINEFSYNC"] = "1"
    cfg_win = str(TERMINALS[inst]["ini"].relative_to(WINEPREFIX / "drive_c")).replace("/", "\\")
    cmd = [wine_bin(), str(d / "terminal64.exe"), "/portable",
           f"/config:C:\\{cfg_win}"]
    subprocess.Popen(
        cmd, cwd=d, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    _LAST_LAUNCH_TS[inst] = time.monotonic()
    # ALWAYS enforce the small window (both terminals).  MT5_KEEP_WINDOWS=1
    # only skips the minimize step - the resize-to-small still runs so no
    # terminal ever sits fullscreen covering the screen.
    minimize_terminal(inst)
    return True

_BASES_NAMES_CACHE: dict[int, tuple[float, dict[str, str] | None]] = {}
BASES_CACHE_TTL_S = 10.0


def _bases_names(inst: int) -> dict[str, str] | None:
    """Trade servers this install has ever used: lowercase -> real name.

    `None` means "cannot tell" (no Bases dir / unreadable), which callers
    treat as "do not block the login".  Cached because the account engine
    asks on every status poll: a fresh directory walk per request was pure
    I/O on the panel's hot path.
    """
    now = time.monotonic()
    cached = _BASES_NAMES_CACHE.get(inst)
    if cached and now - cached[0] < BASES_CACHE_TTL_S:
        return cached[1]
    names: dict[str, str] | None = None
    try:
        inst_dir = TERMINALS[inst]["dir"]
        bases = inst_dir / "Bases"
        if not bases.is_dir():
            # wine masks case; the second install uses lowercase "bases"
            bases = inst_dir / "bases"
        if bases.is_dir():
            names = {p.name.lower(): p.name
                     for p in bases.iterdir() if p.is_dir()}
    except (OSError, KeyError, TypeError):
        names = None
    _BASES_NAMES_CACHE[inst] = (now, names)
    return names


# Bases/ subdirectories that are MT5's own bookkeeping, not trade servers.
_NON_SERVER_BASES = frozenset({"custom", "default", "signals", "mail",
                               "news", "symbols", "history", "ticks",
                               "trades", "subscriptions"})


def known_servers() -> list[str]:
    """Every trade server either install has connected to at least once.

    These are the names MT5 can log into WITHOUT an access point, so the
    panel/CLI can show the operator what already works and what still
    needs one.  MT5's own Bases subdirectories are filtered out.
    """
    out: dict[str, str] = {}
    for inst in (1, 2):
        for low, real in (_bases_names(inst) or {}).items():
            if low in _NON_SERVER_BASES:
                continue
            out.setdefault(low, real)
    return sorted(out.values())


def server_known(inst: int, server: str) -> bool:
    """Has this terminal's MT5 install ever seen trade server `server`
    (Bases/ dir)?  Unknown-by-name boots silently keep the last account."""
    name = str(server or "").strip()
    if not name:
        return False
    try:
        if session._looks_like_access_point(name):
            return True
    except Exception:
        pass
    names = _bases_names(inst)
    if names is None:
        return True                      # cannot tell - do not block
    return name.lower() in names


def server_known_anywhere(server: str) -> bool:
    """Has ANY terminal install on this box ever seen `server`?

    Used to grade unknown-server logins: known here -> go; known only
    on the sibling install -> attempt anyway with a warning (MT5 may
    still resolve it); known nowhere and no access point -> the login
    needs an access point or one manual login first.
    """
    name = str(server or "").strip()
    if not name:
        return False
    try:
        if session._looks_like_access_point(name):
            return True
    except Exception:
        pass
    low = name.lower()
    for inst in (1, 2):
        names = _bases_names(inst)
        if names is None:
            return True                  # cannot tell - do not block
        if low in names:
            return True
    return False

RESTART_MARK_TTL_S = 180.0
_LAST_LAUNCH_TS: dict[int, float] = {}

def last_launch_ts(inst: int) -> float:
    """Monotonic timestamp of this box's most recent launch of `inst`
    (0.0 if unknown - e.g. started before this process).  Lets waiters
    grant a booting terminal patience instead of mistaking a slow cold
    boot for a rejected login."""
    return _LAST_LAUNCH_TS.get(inst, 0.0)

def restart_marker_path(inst: int) -> Path:
    return TERMINALS[inst]["ini"].parent / f"restarting.{inst}.mark"

def mark_restart_begin(inst: int) -> None:
    try:
        p = restart_marker_path(inst)
        p.write_text(f"{time.time():.3f}\n{os.getpid()}\n", encoding="ascii")
    except OSError as exc:
        log.debug(f"terminal {inst}: restart marker write skipped: {exc}")

def mark_restart_end(inst: int) -> None:
    try:
        restart_marker_path(inst).unlink(missing_ok=True)
    except OSError:
        pass

def restart_in_progress(inst: int, ttl: float = RESTART_MARK_TTL_S) -> bool:
    """Is an intentional restart of `inst` in flight?  The supervisor's
    DOWN-relaunch stands down while marked (marker file, 180 s TTL)."""
    try:
        text = restart_marker_path(inst).read_text(encoding="ascii",
                                                   errors="replace")
        age = time.time() - float(text.split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if age < ttl:
        return True
    mark_restart_end(inst)
    return False

def _terminal_pat(inst: int) -> str:
    """pgrep/pkill regex for terminal `inst`.

    Both separators must match: wine sometimes reports the Windows form
    ("C:\\Program Files\\MetaTrader 5\\terminal64.exe").  A forward-slash
    only pattern silently missed that instance, so a wedged terminal
    survived every stop and every relaunch was absorbed by it - the boot
    looked "not fully launched" with one account dead.
    """
    return re.escape(TERMINALS[inst]["dir"].name) + r"[\\/]+terminal64\.exe"

def _terminal_pids(inst: int) -> set[int]:
    """Live PIDs of terminal `inst` (fresh pgrep, never cached).

    Used to prove a restart actually cycled the process: if every PID
    from before the stop is still alive afterwards, the "restart" never
    happened and reporting success would leave the old login in place.
    """
    try:
        pat = _terminal_pat(inst)
        r = subprocess.run(["pgrep", "-f", pat],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return set()
    if r.returncode != 0:
        return set()
    out: set[int] = set()
    for tok in r.stdout.split():
        try:
            out.add(int(tok))
        except ValueError:
            continue
    # pgrep -f can match our own short-lived wrapper shell when the
    # pattern literal appears in its command line - never count ourselves.
    out.discard(os.getpid())
    try:
        out.discard(os.getppid())
    except OSError:
        pass
    return out

def ensure_terminal(inst: int = 1) -> bool:
    exe = TERMINALS[inst]["dir"] / "terminal64.exe"
    if not exe.exists():
        log.error(f"{exe} does not exist." +
              ("" if inst == 1 else
               "  Create it once with:  python monitor.py --setup2"))
        return False
    if term_running(inst):
        return True
    log.info(f"MT5 terminal {inst} not running - starting it...")
    launch_terminal(inst)
    deadline = time.time() + 120
    while time.time() < deadline:
        if term_running(inst):
            log.info(f"terminal {inst} is up")
            return True
        time.sleep(0.5)
    log.error(f"terminal {inst} did not start within 120 s - launch it manually")
    return False

def stop_terminal(inst: int = 1) -> bool:
    pat = _terminal_pat(inst)
    try:
        subprocess.run(["pkill", "-f", pat], capture_output=True, timeout=10)
    except Exception:
        pass
    for _ in range(25):
        if not term_running(inst):
            return True
        time.sleep(0.2)
    try:
        subprocess.run(["pkill", "-9", "-f", pat], capture_output=True, timeout=10)
    except Exception:
        pass
    time.sleep(2)
    # Final verdict must be UNCACHED: a cached "running" from before the
    # kill would falsely report failure (and a cached "stopped" would
    # falsely report success while the old process still holds the login).
    return not term_running(inst, max_age=0)

_EA_OUTPUT_FILES = ("trades.csv", "spots.csv", "orders.csv",
                    "candles.csv", "symbols.csv")


def _clear_stale_ea_outputs(inst: int) -> None:
    files = TERMINALS[inst]["dir"] / "MQL5" / "Files"
    for name in _EA_OUTPUT_FILES:
        try:
            (files / name).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.debug(f"terminal {inst}: could not clear {name}: {exc}")


def restart_terminal(inst: int = 1,
                     login_block: dict | None = None) -> bool:
    """Stop + relaunch terminal `inst` into its intended account.
    Success requires proof the process actually cycled (no pre-stop PID
    may survive) - a phantom restart would leave the old login in place.
    """
    log.info(f"restarting MT5 terminal {inst}...")
    mark_restart_begin(inst)
    try:
        before = _terminal_pids(inst)
        stop_terminal(inst)
        if term_running(inst, max_age=0):
            log.error(f"could not stop terminal {inst} - close it manually and retry")
            return False
        survivors = _terminal_pids(inst) & before
        if survivors:
            log.error(f"terminal {inst}: old PIDs {sorted(survivors)} survived "
                      f"the stop - refusing to launch a rival instance that "
                      f"would no-op while the survivor keeps the old login")
            return False
        _clear_stale_ea_outputs(inst)
        if not launch_terminal(inst, login_block=login_block,
                               allow_when_restarting=True):
            return False
        deadline = time.time() + 120
        while time.time() < deadline:
            if term_running(inst, max_age=0):
                break
            time.sleep(0.5)
        else:
            log.error(f"terminal {inst} did not start")
            return False
        after = _terminal_pids(inst)
        if before and after and after <= before:
            log.error(f"terminal {inst}: no new process appeared "
                      f"(PIDs still {sorted(after)}) - the old instance "
                      f"survived, login unchanged")
            return False
        log.info(f"terminal {inst} is up")
        return True
    finally:
        mark_restart_end(inst)

def setup_terminal2() -> bool:
    d2 = TERMINALS[2]["dir"]
    if (d2 / "terminal64.exe").exists():
        return True
    if not MT5_DIR.exists():
        log.error("primary MT5 install not found - nothing to copy")
        return False
    log.info("creating second MT5 install (one-time copy)...")
    t0 = time.time()
    shutil.copytree(
        MT5_DIR, d2,
        ignore=shutil.ignore_patterns("logs", "Logs", "Tester", "Bases",
                                      "*.log", "Temp", "temp", "Files",
                                      "liveupdate"),
    )
    log.info(f"copy done in {time.time() - t0:.0f}s")
    return True

def install_script(inst: int = 1) -> bool:
    """Copy the EA source in and compile it when out of date.

    Returns True when the EA was (re)installed/recompiled - the caller must
    then RESTART the terminal to load it, since a running terminal keeps the
    old .ex5 in memory.  False means the terminal already has this build.
    """
    experts_dir = TERMINALS[inst]["dir"] / "MQL5" / "Experts"
    experts_dir.mkdir(parents=True, exist_ok=True)
    if not SCRIPT_SRC.exists():
        log.error(f"{SCRIPT_SRC} not found next to spot.py")
        return False
    dst = experts_dir / "SpotDump.mq5"
    changed = True
    if dst.exists():
        changed = dst.read_text(encoding="cp1252", errors="replace") != SCRIPT_SRC.read_text()
    stale_ex5 = False
    ex5 = dst.with_suffix(".ex5")
    if ex5.exists() and dst.exists():
        stale_ex5 = ex5.stat().st_mtime < dst.stat().st_mtime
    elif not ex5.exists():
        stale_ex5 = True
    if not changed and not stale_ex5:
        return False
    shutil.copy2(SCRIPT_SRC, dst)
    compile_mq5(dst, inst)
    return True

def compile_mq5(dst_mq5: Path, inst: int = 1) -> bool:
    if not os.path.exists(wine_bin()):
        return False
    mt5_dir = TERMINALS[inst]["dir"]
    rel = dst_mq5.relative_to(mt5_dir).as_posix()
    win_path = rel.replace("/", "\\")
    env = os.environ.copy()
    env["WINEPREFIX"] = str(WINEPREFIX)
    env["WINEDEBUG"] = "-all"
    ex5 = dst_mq5.with_suffix(".ex5")
    old_mtime = ex5.stat().st_mtime if ex5.exists() else 0.0
    try:
        subprocess.run(
            [wine_bin(), "cmd", "/c",
             f"start /wait MetaEditor64.exe /skin:0 /portable /compile:{win_path} /log"],
            cwd=mt5_dir, env=env, timeout=45,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        log.error(f"compile attempt failed: {exc}")
        return False
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            if ex5.exists() and ex5.stat().st_mtime > old_mtime:
                break
        except OSError:
            pass
        time.sleep(0.5)
    log_path = dst_mq5.with_suffix(".log")
    if log_path.exists():
        text = log_path.read_text(encoding="utf-16", errors="replace")
        result = [l for l in text.splitlines() if "Result" in l or "error" in l.lower()]
        if result:
            log.info(" | ".join(result))
    try:
        return ex5.exists() and ex5.stat().st_mtime > old_mtime
    except OSError:
        return False

def _newest_text(paths: list[Path]) -> str | None:
    files = [p for p in paths if p.exists()]
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    try:
        return files[0].read_text(encoding="cp1252", errors="replace")
    except OSError:
        return None

def _parse_spots_file(path: Path) -> list[tuple[str, str, str, str]]:
    """Rows of one spots.csv as (symbol, bid, ask, stamp), file order.

    Pure parsing, no caching: unchanged files are served from
    _SPOTS_FILE_CACHE in read_spots()."""
    raw = path.read_text(encoding="cp1252", errors="replace")
    rows: list[tuple[str, str, str, str]] = []
    for line in raw.splitlines():
        parts = [q.strip() for q in line.split("\t")]
        if len(parts) < 4:
            s = line.strip()
            for sym, rx in _NOTAB_RES.items():
                m = rx.match(s)
                if m:
                    parts = [sym, m.group(1), m.group(2), m.group(3)]
                    break
            else:
                continue
        try:
            if float(parts[1]) > 0.0:
                rows.append((parts[0], parts[1], parts[2], parts[3]))
        except ValueError:
            continue
    return rows


def read_spots(max_age: float = 0.1) -> dict[str, tuple[str, str, str]]:
    """Live quotes: {symbol: (bid, ask, stamp)} across every terminal tree.

    The 0.1 s memo keeps the panel's poll off the disk, and each file is
    parsed only when its (mtime_ns, size) moves - the previous code
    re-read and re-split the whole feed on every refresh (several times a
    second once the panel polls `/api/panel`), which held the GIL in the
    same process that has to fire orders.  Later files still win, exactly
    as before the cache, and only one thread repopulates at a time.
    """
    global _SPOTS_CACHE
    cached = _SPOTS_CACHE
    now = time.monotonic()
    if max_age > 0 and cached and now - cached[0] < max_age:
        return cached[1]
    # A single writer: without the lock every waitress thread that passed
    # the memo check would parse the same files again (thundering herd).
    # max_age=0 callers (the order path wants the freshest quote) never
    # queue behind a refresh in progress - they take what is on disk now.
    if not _SPOTS_LOCK.acquire(blocking=max_age > 0):
        return cached[1] if cached else {s: ("", "", "") for s in PAIRS}
    try:
        cached = _SPOTS_CACHE
        now = time.monotonic()
        if max_age > 0 and cached and now - cached[0] < max_age:
            return cached[1]
        files: list[tuple[float, Path, tuple[int, int]]] = []
        for p in spots_csv_paths():
            try:
                st = p.stat()
            except OSError:
                continue
            files.append((st.st_mtime, p, (st.st_mtime_ns, st.st_size)))
        files.sort(key=lambda entry: entry[0])
        spots: dict[str, tuple[str, str, str]] = {}
        for _mtime, p, stamp in files:
            entry = _SPOTS_FILE_CACHE.get(p)
            if entry is not None and entry[0] == stamp:
                rows = entry[1]
            else:
                try:
                    rows = _parse_spots_file(p)
                except OSError:
                    continue
                # The EA rewrites spots.csv in place (truncate, then rows), so
                # a read can land after the truncate and before the first row.
                # Never replace a full snapshot with an empty one - hold the
                # last complete rows until the next write.
                if not rows and entry is not None and entry[1]:
                    rows = entry[1]
                else:
                    if len(_SPOTS_FILE_CACHE) > 64:
                        _SPOTS_FILE_CACHE.clear()
                    _SPOTS_FILE_CACHE[p] = (stamp, rows)
            for name, bid, ask, ts in rows:
                spots[name] = (bid, ask, ts)
        for s in PAIRS:
            spots.setdefault(s, ("", "", ""))
        _SPOTS_CACHE = (now, spots)
        return spots
    finally:
        _SPOTS_LOCK.release()


def _live_spots() -> dict[str, tuple[str, str, str]]:
    """Quoted symbols only, derived once per read_spots refresh.

    Keyed on the exact feed dict object (which stays alive in
    _SPOTS_CACHE), so a new feed can never be served a stale derived map.
    """
    global _LIVE_SPOTS_CACHE
    spots = read_spots(max_age=5.0)
    cached = _LIVE_SPOTS_CACHE
    if cached is not None and cached[0] is spots:
        return cached[1]
    live = {s: q for s, q in spots.items() if q and q[0]}
    _LIVE_SPOTS_CACHE = (spots, live)
    return live

def read_pending_orders(inst: int) -> list[dict]:
    """Pending stop/limit orders on terminal `inst` (StopExe straddle, ORDER
    tickets), from the EA's orders.csv (SpotDump v1.76+).

    Returns [] when the file is absent (old EA / no pendings) or the
    terminal identity is not verified - never raise on the panel hot path.
    Row: ticket, symbol, type, volume, price_open, sl, tp, magic, time,
    comment.
    """
    try:
        login = read_accounts().get(inst, {}).get("login", "")
        term = pick_terminal(login) if login else None
        if not term:
            return []
        head = read_header(term["trades_path"])
        if not head or head.get("login") != login:
            return []
        opath = term["trades_path"].with_name("orders.csv")
        raw = opath.read_text(encoding="cp1252", errors="replace")
    except OSError:
        return []
    except Exception:
        return []
    rows: list[dict] = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 2 and parts[0] == "NONE":
            continue
        if len(parts) >= 10:
            rows.append({
                "ticket": parts[0], "symbol": parts[1], "type": parts[2],
                "volume": parts[3], "price": parts[4], "sl": parts[5],
                "tp": parts[6], "magic": parts[7], "time": parts[8],
                "comment": parts[9],
            })
        elif len(parts) >= 5:
            rows.append({
                "ticket": parts[0], "symbol": parts[1], "type": parts[2],
                "volume": parts[3], "price": parts[4],
                "sl": parts[5] if len(parts) > 5 else "",
                "tp": parts[6] if len(parts) > 6 else "",
                "magic": parts[7] if len(parts) > 7 else "",
                "time": parts[8] if len(parts) > 8 else "",
                "comment": parts[9] if len(parts) > 9 else "",
            })
    return rows


def _parse_msc(s: str) -> int:
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return int(dt.datetime.strptime(s[:19], fmt).timestamp())
        except ValueError:
            continue
    return 0

CANDLE_MEMO: dict[str, dict[int, dict]] = {}

def candles(symbol: str = "EURUSD", limit: int = 300) -> list[dict]:
    memo = CANDLE_MEMO.setdefault(symbol, {})
    raw = _newest_text(candles_csv_paths())
    if raw:
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split("\t")]
            if len(parts) < 7 or parts[0] != symbol:
                continue
            try:
                t = _parse_msc(parts[1]) // 60
                if not t:
                    continue
                memo[t] = {"t": t, "o": float(parts[2]), "h": float(parts[3]),
                           "l": float(parts[4]), "c": float(parts[5]),
                           "v": int(float(parts[6]))}
            except ValueError:
                continue
    return [memo[k] for k in sorted(memo)[-limit:]]

def render_line(sym: str, bid: str, ask: str, ts: str, prev: dict) -> str:
    digits = 2 if sym == "XAUUSD" else (3 if sym == "XAGUSD" else 5)
    try:
        b, a = float(bid), float(ask)
        b_prev = float(prev[sym][0]) if prev.get(sym, ("",))[0] else b
        arrow = "\u25b2" if b > b_prev else ("\u25bc" if b < b_prev else " ")
        return (f"{COLORS.get(sym, CYAN)}{sym:<8}{RESET} "
                f"{BOLD}{b:>10.{digits}f}{RESET} / {a:>10.{digits}f}{RESET} "
                f"{arrow}  {DIM}{ts}{RESET}")
    except ValueError:
        return f"{sym:<8} {bid or 'no data'} / {ask or 'no data'}  {ts}"

def render_dashboard(spots: dict, prev: dict) -> str:
    order = [s for s in PAIRS if s in spots] + sorted(
        s for s in spots if s not in PAIRS)
    out = [f"{BOLD}FX SPOT{RESET} {DIM}live - every symbol with a quote "
           f"({len(order)} symbols){RESET}  {DIM}{dt.datetime.now():%H:%M:%S}{RESET}", ""]
    for sym in order:
        bid, ask, ts = spots[sym]
        if bid:
            out.append(render_line(sym, bid, ask, ts, prev))
        else:
            out.append(f"{COLORS.get(sym, CYAN)}{sym:<8}{RESET} {DIM}no data{RESET}")
    return "\n".join(out)

def print_accounts() -> None:
    accs = read_accounts()
    print(f"{BOLD}acc.env{RESET}")
    for n in (1, 2):
        a = accs.get(n, {})
        print(f"  account{n}  login={a.get('login', '?'):<12} "
              f"server={a.get('server', '?')}")
    print(f"\n{BOLD}terminals / bridge files{RESET}")
    terms = scan_terminals()
    if not terms:
        print(f"  {DIM}no trades.csv found - run spot.py --restart{RESET}")
    for t in terms:
        h = t["header"]
        rel = t["root"]
        try:
            rel = t["root"].relative_to(WINEPREFIX)
        except ValueError:
            pass
        print(f"  {rel}  mtime={t['mtime']:.0f}  "
              f"login={h.get('login', '? (EA < v1.20)')}  server={h.get('server', '?')}")

def main() -> int:
    ap = argparse.ArgumentParser(description="Live FX spot-only dashboard via MT5 (Wine)")
    ap.add_argument("--once", action="store_true", help="print one frame and exit")
    ap.add_argument("--list", action="store_true",
                    help="print one frame and exit (alias of --once)")
    ap.add_argument("--interval", type=float, default=0.1,
                    help="refresh interval seconds (default 0.1)")
    ap.add_argument("--restart", action="store_true",
                    help="restart the terminal (re-attaches the SpotDump EA)")
    ap.add_argument("--accounts", action="store_true",
                    help="show acc.env entries and which account each terminal is in")
    args = ap.parse_args()

    if args.accounts:
        print_accounts()
        return 0

    if args.list:
        args.once = True

    log.info("FX Spot Dashboard starting (spot prices only - positions are monitor.py's job)")

    if args.restart:
        if not restart_terminal():
            return 1
    elif not ensure_terminal():
        return 1
    install_script()

    if not any(p.exists() for p in compiled_paths()):
        log.error("SpotDump.ex5 not found in MQL5/Experts - compilation failed.")
        return 1

    log.info("waiting for the EA bridge...")
    if not wait_for_bridge():
        log.error("EA bridge is not producing data - SpotDump is not attached to any chart.")
        log.error("Run:  python spot.py --restart   (auto-attaches it on relaunch)")
        return 1

    prev: dict[str, tuple[str, str, str]] = {}
    first = True
    try:
        while True:
            spots = read_spots()
            frame = render_dashboard(spots, prev)
            if args.once:
                print(frame)
                break
            if first:
                sys.stdout.write("\033[2J\033[H" + frame + "\033[?25l")
                first = False
            else:
                sys.stdout.write("\033[H" + frame + "\033[J")
            sys.stdout.flush()
            prev = spots
            time.sleep(max(args.interval, 0.05))
    except KeyboardInterrupt:
        log.info("spot dashboard stopped")
        sys.stdout.write("\033[?25h\nbye!\n")
    return 0

if __name__ == "__main__":
    sys.exit(main())
