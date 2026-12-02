#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import os
import re
import select
import sys
import threading
import time
import datetime as dt
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from config import CONFIG, setup_logging

from spot import read_spots, candles, feed_age, BOLD, DIM, RESET, BLUE, RED, YELLOW, CYAN

log = setup_logging(__name__)

SEC = CONFIG.ms_candle_seconds
WINDOW_DEFAULT = CONFIG.ms_window
MAX_BARS = CONFIG.ms_max_bars
SYMBOL_DEFAULT = CONFIG.default_symbol

# Switchable timeframes: 15s/30s aggregate live ticks; 1m+ resample the M1
# history (candles.csv) plus the live forming minute.  Labels double as the
# --tf CLI values, the terminal button row and the web chart's timeframe row
# (front.py reads them through /api/charts).  Higher frames warm up from
# the live 15 s bars, because candles.csv only carries M1 history.
TFS: tuple[tuple[str, int], ...] = (
    ("15s", 15), ("30s", 30), ("1m", 60), ("3m", 180), ("5m", 300),
    ("15m", 900), ("30m", 1800), ("1h", 3600), ("2h", 7200),
    ("4h", 14400), ("1d", 86400), ("1w", 604800),
)
TF_SECS = {lab: sec for lab, sec in TFS}
TF_LABELS = {sec: lab for lab, sec in TFS}
DEFAULT_TF = 15

GLYPH_WICK = "│"
GLYPH_BODY = "█"
GLYPH_GRID = "·"

CANDLE_COLORS = {"up": BLUE, "down": RED, "dim": DIM}

# Broker-suffixed quote names (EURUSD.Z, XAUUSDb, XAUUSD247T, USDAEDr, ...)
# share one price history with their base symbol: candles.csv is written
# with base names (EURUSD, GBPUSD) while the feed carries both base and
# suffixed variants at the same price.  Looking history up by every
# candidate keeps every pair rendering from the same bars instead of leaving
# 90 of 92 pairs stuck on "warming up".
_FX_CODES = frozenset({
    "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNH", "CNY",
    "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "ZAR", "MXN", "SGD", "HKD",
    "TRY", "RUB", "AED", "THB", "KES", "UGX", "TZS", "NGN", "GHS", "ZMW",
    "XAU", "XAG",
})


def _history_candidates(symbol: str) -> list[str]:
    """History lookup names for `symbol`, most specific first.

    EURUSD.Z -> [EURUSD.Z, EURUSD]; XAUUSD247 -> [XAUUSD247, XAUUSD];
    XAUUSDb -> [XAUUSDb, XAUUSD]; USDAEDr -> [USDAEDr, USDAED].
    """
    s = str(symbol or "").strip()
    if not s:
        return []
    cands = [s]
    if "." in s:
        head = s.split(".", 1)[0].strip()
        if head and head not in cands:
            cands.append(head)
    for base in (cands[-1], s):
        b = str(base).upper()
        if len(b) >= 6 and b[:3] in _FX_CODES and b[3:6] in _FX_CODES:
            six = str(base)[:6]
            if six not in cands:
                cands.append(six)
            if six.upper() not in cands:
                cands.append(six.upper())
            break
    up = s.upper()
    if up not in cands:
        cands.append(up)
    return cands


def _live_quote(symbol: str) -> tuple[str, str, str]:
    """Live (bid, ask, ts) for `symbol`, exact first then shared history
    candidates (case-insensitive).  ("", "", "") when unquoted."""
    try:
        spots = read_spots()
    except Exception:
        return ("", "", "")
    hit = spots.get(symbol)
    if hit and hit[0]:
        return hit
    up = str(symbol or "").upper()
    for cand in _history_candidates(symbol):
        hit = spots.get(cand)
        if hit and hit[0]:
            return hit
    for k, v in spots.items():
        if v and v[0] and str(k).upper() == up:
            return v
    return ("", "", "")


def _quote_ts_recent(ts: str, max_age_s: float = 120.0) -> bool:
    """Fresh-quote guard (same rule as the broker prober): the feed keeps
    dead symbols with live-looking bids (XAUUSD.FIX from 2024), which must
    not become chart buttons or probe targets.

    The stamp is BROKER wall clock, so it is compared as UTC plus the
    broker delta - parsing it as local time made every symbol look an hour
    stale on a broker whose clock differs from this machine's timezone.
    """
    s = str(ts or "").strip()[:19]
    if not s:
        return True
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            stamp = dt.datetime.strptime(s, fmt).replace(
                tzinfo=dt.timezone.utc).timestamp()
        except ValueError:
            continue
        return (time.time() + broker_offset() - stamp) <= max_age_s
    return True

class CandleBuilder:

    __slots__ = ("bars", "cur", "last_mid", "symbol", "m1")

    def __init__(self, symbol: str):
        self.bars: list[dict] = []   # live 15 s bars (SEC buckets)
        self.m1: list[dict] = []     # M1 history seed (minute buckets)
        self.cur: dict | None = None
        self.last_mid = 0.0
        self.symbol = symbol

    def tick_mid(self, mid: float, now: float | None = None) -> bool:
        """Fold one mid price into the live 15 s bars.  No I/O: the caller
        supplies the quote, so one spots read feeds every pair."""
        try:
            mid = float(mid)
        except (TypeError, ValueError):
            return False
        if mid <= 0:
            return False
        now = time.time() if now is None else now
        bucket = int(now // SEC) * SEC
        changed = False

        if self.cur and bucket != self.cur["t"]:
            self.bars.append(self.cur)
            self.bars = self.bars[-MAX_BARS:]
            self.cur = None
            changed = True

        if self.cur is None:
            self.cur = {"t": bucket, "o": mid, "h": mid, "l": mid,
                        "c": mid, "v": 1}
            changed = True
        elif mid != self.last_mid:
            self.cur["h"] = max(self.cur["h"], mid)
            self.cur["l"] = min(self.cur["l"], mid)
            self.cur["c"] = mid
            self.cur["v"] += 1
            changed = True

        self.last_mid = mid
        return changed

    def tick(self) -> bool:
        bid, ask, _ = _live_quote(self.symbol)
        if not bid or not ask:
            return False
        try:
            mid = (float(bid) + float(ask)) / 2.0
        except ValueError:
            return False
        return self.tick_mid(mid)

    def window(self, n: int) -> list[dict]:
        all_bars = self.bars + ([self.cur] if self.cur else [])
        return all_bars[-max(1, n):]

    def view(self, tf: int, n: int) -> list[dict]:
        """Bars for timeframe `tf` (seconds), oldest-first, at most `n`.

        tf < 60 resamples the live 15 s bars, fronted by M1 history older
        than the session (same mixed-resolution context as before, so a
        fresh launch still paints instantly); tf >= 60 resamples the M1
        history merged with the live forming minutes (seed minutes at or
        after the first live minute are dropped so nothing double-counts).
        """
        n = max(1, n)
        live = self.bars + ([self.cur] if self.cur else [])
        # D1 and above must sit on the broker's calendar: bars are already
        # shifted onto the machine clock, so shift the bucket grid by the
        # same delta (weeks also start Monday, not the epoch's Thursday).
        # Everything up to 4h divides the delta, so nothing else moves.
        shift = _grid_shift(tf)
        if tf < 60:
            if not live:
                return []
            try:
                first_min = (min(int(b["t"]) for b in live) // 60) * 60
            except (TypeError, ValueError, KeyError):
                return resample(live, tf, shift)[-n:]
            # The context is stored as M1, so it has to be folded onto THIS
            # timeframe's grid, and it must be capped to the time the view
            # actually spans: taking MAX_BARS of minutes made a 15 s chart
            # ~11 h wide (700 one-minute bars) instead of the ~3 h that 700
            # 15 s bars cover, so every bar on screen was really a minute.
            need = max(1, (n * tf) // 60)
            ctx = [b for b in self.m1
                   if int(b.get("t", 0)) < first_min][-need:]
            return (resample(ctx, tf, shift)
                    + resample(live, tf, shift))[-n:]
        full = _m1_with_live(self.m1, live)
        return resample(full, tf, shift)[-n:]


def resample(bars: list[dict], tf: int, shift: int = 0) -> list[dict]:
    """Bucket `bars` (ascending t, seconds) into `tf`-second candles.

    Exchange-style alignment: bucket = t // tf * tf, so 15m bars align to
    hour quarters on every pair identically.  `shift` moves the grid to the
    broker's clock (daily/weekly bars start at the broker's midnight, not
    this machine's), which keeps a live D1 bar in the same bucket as the
    history bar for that day instead of one bar offset from it.
    """
    tf = max(1, int(tf))
    shift = int(shift) % tf
    out: list[dict] = []
    for b in bars:
        try:
            bucket = ((int(b["t"]) + shift) // tf) * tf - shift
        except (TypeError, ValueError, KeyError):
            continue
        if out and out[-1]["t"] == bucket:
            o = out[-1]
            try:
                o["h"] = max(o["h"], b["h"])
                o["l"] = min(o["l"], b["l"])
                o["c"] = b["c"]
                o["v"] = int(o.get("v", 0)) + int(b.get("v", 0))
            except (TypeError, ValueError, KeyError):
                continue
        else:
            try:
                out.append({"t": bucket, "o": float(b["o"]),
                            "h": float(b["h"]), "l": float(b["l"]),
                            "c": float(b["c"]), "v": int(b.get("v", 0))})
            except (TypeError, ValueError, KeyError):
                continue
    return out


def _m1_with_live(seed_m1: list[dict], live15: list[dict]) -> list[dict]:
    """M1 history with live forming minutes appended (no double-count)."""
    if not live15:
        return list(seed_m1)
    try:
        first_min = min((int(b["t"]) // 60) * 60 for b in live15)
    except (TypeError, ValueError, KeyError):
        return list(seed_m1)
    mins: dict[int, dict] = {}
    for b in live15:
        try:
            m = (int(b["t"]) // 60) * 60
        except (TypeError, ValueError, KeyError):
            continue
        o = mins.get(m)
        if o is None:
            try:
                mins[m] = {"t": m, "o": float(b["o"]), "h": float(b["h"]),
                           "l": float(b["l"]), "c": float(b["c"]),
                           "v": int(b.get("v", 0))}
            except (TypeError, ValueError, KeyError):
                continue
        else:
            try:
                o["h"] = max(o["h"], b["h"])
                o["l"] = min(o["l"], b["l"])
                o["c"] = b["c"]
                o["v"] = int(o.get("v", 0)) + int(b.get("v", 0))
            except (TypeError, ValueError, KeyError):
                continue
    full = [b for b in seed_m1 if int(b.get("t", 0)) < first_min]
    full.extend(mins[m] for m in sorted(mins))
    return full


def merge_history(hist: list[dict], live: list[dict], n: int) -> list[dict]:
    """One bar per bucket: history underneath, live on top.

    Closed buckets keep the terminal's own bar (complete and tick-accurate),
    the newest live bucket is merged with the history bar of the same bucket
    so the forming candle keeps its opening print instead of snapping back
    when history arrives mid-candle.
    """
    n = max(1, int(n))
    if not hist:
        return live[-n:]
    out = {int(b["t"]): dict(b) for b in hist}
    cur_t = int(live[-1]["t"]) if live else None
    for b in live:
        t = int(b["t"])
        have = out.get(t)
        if have is None:
            out[t] = dict(b)
        elif t == cur_t:
            out[t] = {"t": t, "o": have["o"],
                      "h": max(have["h"], b["h"]),
                      "l": min(have["l"], b["l"]), "c": b["c"],
                      "v": max(int(have.get("v") or 0),
                               int(b.get("v") or 0))}
    return [out[k] for k in sorted(out)][-n:]


class ChartStore:
    """All pairs, all timeframes, kept live concurrently.

    One CandleBuilder per symbol holds the M1 seed + live 15 s bars; every
    timeframe resamples from that shared state, so switching pair or TF is
    instant and every view agrees by construction.  A background ticker
    folds each feed update into EVERY builder (one spots read per cycle),
    while M1 seeds load in a thread pool so a slow candles.csv parse never
    stalls the first paint.  Each builder has its own lock; snapshots for
    rendering never race the ticker.
    """

    def __init__(self, interval: float = 0.1, seed_workers: int = 4):
        self._states: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._interval = max(0.02, float(interval))
        self._pool = ThreadPoolExecutor(max_workers=seed_workers,
                                        thread_name_prefix="ms-seed")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def ensure(self, symbol: str) -> None:
        """Create the builder if missing and seed its M1 history (pooled)."""
        symbol = str(symbol or "").strip()
        if not symbol:
            return
        with self._lock:
            st = self._states.get(symbol)
            if st is None:
                st = {"cb": CandleBuilder(symbol), "lock": threading.Lock(),
                      "seeding": False, "seeded": False}
                self._states[symbol] = st
            if st["seeded"] or st["seeding"]:
                return
            st["seeding"] = True
        self._pool.submit(self._seed_one, symbol)

    def _seed_one(self, symbol: str) -> None:
        try:
            with self._lock:
                st = self._states.get(symbol)
            if st is None:
                return
            cb = st["cb"]
            m1: list[dict] = []
            rows: list = []
            for cand in _history_candidates(symbol):
                try:
                    rows = candles(cand, limit=MAX_BARS)
                except Exception:
                    rows = []
                if rows:
                    break
            for b in rows:
                try:
                    m1.append({
                        "t": int(b["t"]) * 60,
                        "o": float(b["o"]), "h": float(b["h"]),
                        "l": float(b["l"]), "c": float(b["c"]),
                        "v": int(b["v"]),
                    })
                except (TypeError, ValueError, KeyError):
                    continue
            # candles.csv is written in BROKER time while the live bars use
            # the machine clock.  Slide the seed onto the machine clock so
            # both streams bucket identically (quarter-hour precision is
            # plenty: an offset is always a whole timezone delta).
            if m1:
                skew = int(round((time.time() - m1[-1]["t"]) / 900.0)) * 900
                if 0 < abs(skew) <= 50400:
                    for b in m1:
                        b["t"] = int(b["t"]) + skew
            with st["lock"]:
                cb.m1 = m1
                st["seeded"] = True
        except Exception as exc:
            log.debug(f"ms seed {symbol} failed: {exc}")
        finally:
            try:
                with self._lock:
                    if symbol in self._states:
                        self._states[symbol]["seeding"] = False
            except Exception:
                pass

    def seed_blocking(self, symbol: str) -> None:
        """Synchronous M1 seed (for --once: no threads needed)."""
        self.ensure(symbol)
        with self._lock:
            st = self._states.get(symbol)
        if st is not None and not st["seeded"]:
            self._seed_one(symbol)

    def tick_all(self) -> int:
        """Fold the current feed into every builder.  Returns builders fed."""
        try:
            spots = read_spots()
        except Exception:
            return 0
        now = time.time()
        fed = 0
        with self._lock:
            items = list(self._states.items())
        for symbol, st in items:
            try:
                q = spots.get(symbol)
                if not q or not q[0]:
                    for cand in _history_candidates(symbol):
                        q = spots.get(cand)
                        if q and q[0]:
                            break
                    else:
                        up = symbol.upper()
                        for k, v in spots.items():
                            if v and v[0] and str(k).upper() == up:
                                q = v
                                break
                if not q or not q[0] or not q[1]:
                    continue
                mid = (float(q[0]) + float(q[1])) / 2.0
            except (TypeError, ValueError, IndexError):
                continue
            try:
                with st["lock"]:
                    if st["cb"].tick_mid(mid, now):
                        fed += 1
            except Exception:
                continue
        return fed

    def bars(self, symbol: str, tf: int, n: int) -> list[dict]:
        """Resampled view for (symbol, tf); empty when nothing yet.

        The live window is the source of truth for the newest bars; deeper
        history (terminal HIST window, cached on disk) is laid underneath so
        a 1d chart opens with years of context instead of one bar, and a
        timeframe switch is a merge rather than a download.
        """
        with self._lock:
            st = self._states.get(symbol)
        if st is None:
            return []
        try:
            with st["lock"]:
                live = st["cb"].view(tf, n)
        except Exception:
            return []
        hist = history_bars(symbol, TF_LABELS.get(tf, ""), max(n, HIST_BARS))
        out = merge_history(hist, live, n)
        if tf < 60:
            # 15s/30s only exist from process start, so a fresh page would
            # open on a handful of bars.  The terminal's M1 window folded
            # down to this frame gives immediate context (no extra request:
            # it is the same cache the 1m chart uses).
            minute = history_bars(symbol, "1m", HIST_BARS)
            if minute:
                # only the minutes this view can actually span: folding the
                # whole 700-minute cache into 15 s buckets painted ~12 h of
                # one-minute bars on a 15 s chart (all of them minute-aligned)
                # instead of the ~3 h that 700 15 s bars cover
                need = max(1, (n * tf) // 60)
                out = merge_history(
                    resample(minute[-need:], tf, _grid_shift(tf)), out, n)
        return out

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="ms-ticker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._thread:
                self._thread.join(timeout=2.0)
        except Exception:
            pass
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick_all()
            except Exception as exc:
                log.debug(f"ms ticker: {exc}")
            self._stop.wait(self._interval)

def _row_of(p: float, hi: float, lo: float, rows: int) -> int:
    r = int((hi - p) / (hi - lo) * (rows - 1))
    return max(0, min(rows - 1, r))

def _base_key(symbol: str) -> str:
    """Ranking key: normalised base name so EURUSD and EURUSD.Z sort as one
    group (majors-first keeps working for suffixed broker symbols)."""
    u = str(symbol or "").upper().split(".", 1)[0]
    if len(u) >= 6 and u[:3] in _FX_CODES and u[3:6] in _FX_CODES:
        return u[:6]
    return u


def _disabled_symbols() -> set[str]:
    """Broker-disabled symbols (trade_mode=0), upper-cased.  Best effort:
    empty when the prober has no data yet - ordering just skips the
    tradeable-first preference then."""
    try:
        import broker_prober
        p = broker_prober.get_prober()
        rep = p.report().get("terminals", {})
        if not rep:
            # Fresh process: prime from the catalogue file (zero round
            # trips) so the first frame already prefers tradeable variants.
            for inst in (1, 2):
                try:
                    p.load_catalogue(inst)
                except Exception:
                    continue
            rep = p.report().get("terminals", {})
        out: set[str] = set()
        for _inst, syms in rep.items():
            for k, v in syms.items():
                try:
                    if int((v or {}).get("trade_mode", 4)) == 0:
                        out.add(str(k).upper())
                except (TypeError, ValueError):
                    continue
        return out
    except Exception:
        return set()


_WEB_STORE: "ChartStore | None" = None
_WEB_STORE_LOCK = threading.Lock()


def get_store(interval: float = 0.1) -> "ChartStore":
    """Process-wide live store, started on first use.

    The web charts and the terminal chart both need the same tick-to-bar
    fold; one store per process means one spots read per cycle and one set
    of bars, so a timeframe switch is pure resampling with no round trip.
    """
    global _WEB_STORE
    if _WEB_STORE is None:
        with _WEB_STORE_LOCK:
            if _WEB_STORE is None:
                store = ChartStore(interval=interval)
                store.start()
                _WEB_STORE = store
    return _WEB_STORE


def stop_store() -> None:
    """Stop the shared store (app shutdown / tests)."""
    global _WEB_STORE
    with _WEB_STORE_LOCK:
        store, _WEB_STORE = _WEB_STORE, None
    if store is not None:
        store.stop()


# ---------------------------------------------------------------------------
# Deep history
#
# The live store only knows bars from process start, so 15m/1h/1d would sit
# empty for hours.  The EA already holds years of M1..W1 bars, so the chart
# asks the terminal for exactly the window it needs (HIST exec command) and
# caches it on disk.  One fetch per (symbol, timeframe) then serves every
# later view - including after a restart - while the 15 s stream keeps the
# newest bar ticking in real time.  Nothing here ever blocks a request: the
# fetch runs on a small pool and the chart fills in on the next poll.
# ---------------------------------------------------------------------------
HIST_DIR = Path(__file__).resolve().parent / "data" / "chart_cache"
HIST_TFS: tuple[str, ...] = ("1m", "3m", "5m", "15m", "30m",
                             "1h", "2h", "4h", "1d", "1w")
HIST_BARS = 700              # window asked from the terminal
HIST_REFRESH_S = 20.0        # min seconds between refetches of one window
HIST_RETRY_S = 10.0          # retry delay after a failed fetch

_HIST: dict[tuple[str, str], dict] = {}
_HIST_LOCK = threading.Lock()
_HIST_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ms-hist")
_BROKER_OFFSET_S: int | None = None   # broker clock - machine clock, seconds


def _hist_key(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(symbol).strip()) or "_"


def hist_cache_path(symbol: str, label: str) -> Path:
    return HIST_DIR / _hist_key(symbol) / f"{label}.csv"


def broker_offset() -> int:
    """Seconds between the broker's clock and this machine's.

    Bar times leave MT5 in server time (UTC on most brokers, GMT+2/+3 on
    others) while the live bars are stamped with `time.time()`.  Calibrated
    from the newest quote stamp on first use (a tick carries the broker's
    own clock to the second), then refined by every HIST reply, so the two
    streams are aligned by measurement instead of a guessed timezone.
    """
    global _BROKER_OFFSET_S
    if _BROKER_OFFSET_S is None:
        _BROKER_OFFSET_S = _offset_from_feed()
    return _BROKER_OFFSET_S


def _offset_from_feed() -> int:
    """Broker-vs-machine delta read off the newest live quote stamp."""
    try:
        spots = read_spots()
    except Exception:
        return 0
    now = time.time()
    for row in spots.values():
        try:
            stamp = _parse_hist_time(row[2]) if len(row) > 2 else 0
        except Exception:
            stamp = 0
        if not stamp or abs(stamp - now) > 50400:
            continue
        # timezone deltas are whole quarter hours; a live tick is seconds old
        return int(round((stamp - now) / 900.0)) * 900
    return 0


def _set_broker_offset(server_epoch: int) -> None:
    global _BROKER_OFFSET_S
    try:
        off = int(server_epoch) - int(time.time())
    except (TypeError, ValueError):
        return
    if -50400 <= off <= 50400:          # plausible: -14h .. +14h
        _BROKER_OFFSET_S = off
        return
    # A wildly wrong clock means the header was garbage; drop the shift.
    _BROKER_OFFSET_S = 0


def _parse_hist_time(text: str) -> int:
    """Broker wall-clock string -> epoch seconds (server time)."""
    s = str(text).strip()[:19]
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return int(dt.datetime.strptime(s, fmt).replace(
                tzinfo=dt.timezone.utc).timestamp())
        except ValueError:
            continue
    return 0


def _read_hist_file(path: Path) -> tuple[list[dict], int]:
    """Parse one hist.csv: (bars in server time, broker clock)."""
    try:
        raw = path.read_text(encoding="cp1252", errors="replace")
    except OSError:
        return [], 0
    bars: list[dict] = []
    server = 0
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) == 4:                      # header line
            try:
                server = int(parts[3])
            except ValueError:
                server = 0
            continue
        if len(parts) < 6:
            continue
        try:
            t = _parse_hist_time(parts[0])
            if not t:
                continue
            bars.append({"t": t, "o": float(parts[1]), "h": float(parts[2]),
                         "l": float(parts[3]), "c": float(parts[4]),
                         "v": int(float(parts[5]))})
        except (TypeError, ValueError):
            continue
    bars.sort(key=lambda b: b["t"])
    return bars, server


def _fetch_from_terminal(symbol: str, label: str, n: int) -> tuple[list[dict], int]:
    """One HIST round trip, trying the terminal that holds the symbol."""
    try:
        import executor
        import spot
    except Exception:
        return [], 0
    for account in (1, 2):
        try:
            ok, detail = executor.sender_for(account).send(
                "HIST", symbol, label, str(int(n)), timeout=5.0)
        except Exception:
            continue
        if not ok:
            continue
        try:
            path = spot.exec_in_path(account) / "hist.csv"
        except Exception:
            continue
        # the file survives a failed request, so only trust a window the EA
        # wrote for THIS symbol and THIS timeframe
        if not _hist_matches(path, symbol, label):
            continue
        bars, server = _read_hist_file(path)
        if bars:
            return bars, server
    return [], 0


def _hist_matches(path: Path, symbol: str, label: str) -> bool:
    """True when hist.csv's header describes the window asked for."""
    try:
        with path.open(encoding="cp1252", errors="replace") as fh:
            head = fh.readline().strip()
    except OSError:
        return False
    parts = [p.strip() for p in head.split("\t")]
    if len(parts) < 2 or parts[1].lower() != str(label).lower():
        return False
    got, want = parts[0].upper(), str(symbol).upper()
    # the EA writes the broker's own name (EURUSD for a EURUSD.Z request)
    return got == want or got.startswith(want) or want.startswith(got)



def _load_history(symbol: str, label: str, n: int) -> None:
    """Background fetch: disk cache first, terminal when it is stale."""
    key = (symbol, label)
    tf = TF_SECS.get(label, 60)
    now = time.time()
    path = hist_cache_path(symbol, label)
    bars, server = _read_hist_file(path)
    if server:
        _set_broker_offset(server)
    fresh = bool(bars) and bars[-1]["t"] >= now + broker_offset() - 3 * tf
    if not fresh:
        got, server2 = _fetch_from_terminal(symbol, label, n)
        if got:
            if server2:
                _set_broker_offset(server2)
            bars = got
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                with tmp.open("w", encoding="utf-8") as fh:
                    # broker clock, not this machine's: a restart with no
                    # feed yet must still align the cached window
                    fh.write(f"{symbol}\t{label}\t{len(bars)}\t"
                             f"{int(time.time()) + broker_offset()}"
                             f"\t{broker_offset()}\n")
                    for b in bars:
                        fh.write(f"{b['t']}\t{b['o']}\t{b['h']}\t{b['l']}"
                                 f"\t{b['c']}\t{b['v']}\n")
                tmp.replace(path)
            except OSError:
                pass
    with _HIST_LOCK:
        ent = _HIST.get(key) or {}
        ent.update({"bars": bars, "loaded": time.time(), "busy": False,
                    "err": "" if bars else "no history"})
        _HIST[key] = ent


def history_bars(symbol: str, label: str, n: int = HIST_BARS) -> list[dict]:
    """Cached deep bars for (symbol, timeframe) in MACHINE time.

    Returns whatever is cached immediately and schedules a terminal fetch
    when the window is missing or older than a few bars, so the chart never
    waits on an exec round trip.  Bars are shifted out of broker time here,
    which keeps the cache reusable across broker-timezone changes.
    """
    if label not in HIST_TFS:
        return []
    key = (symbol, label)
    now = time.time()
    tf = TF_SECS.get(label, 60)
    with _HIST_LOCK:
        ent = _HIST.get(key)
        if ent is None:
            ent = {"bars": [], "loaded": 0.0, "busy": False, "err": ""}
            _HIST[key] = ent
    if label == "1w":
        # Brokers disagree on where a week starts (MT5's W1 opens on the
        # broker's Sunday for some feeds), so a terminal window would sit one
        # day off the live weekly bucket.  Folding the daily window keeps one
        # convention everywhere: Monday 00:00 broker time.
        daily = history_bars(symbol, "1d", max(n * 3, HIST_BARS))
        return _resample_weeks(daily)[-n:] if daily else []
    bars = list(ent.get("bars") or [])
    off = broker_offset()
    newest = bars[-1]["t"] + off if bars else 0
    stale = newest < now - 2 * tf
    # failures back off, otherwise a 250 ms poll would fire a doomed
    # terminal round trip every frame
    wait = HIST_REFRESH_S if bars else HIST_RETRY_S
    if not ent.get("busy") and (not bars or stale):
        if now - float(ent.get("loaded") or 0) > wait:
            ent["busy"] = True
            _HIST_POOL.submit(_load_history, symbol, label, n)
    if not bars:
        return []
    # bar stamps leave MT5 in broker time; subtract the broker-vs-machine
    # delta so they bucket exactly like the live 15 s stream
    return [dict(b, t=b["t"] - off) for b in bars]


def _grid_shift(tf: int) -> int:
    """Bucket-grid offset that puts `tf` bars on the broker's calendar.

    Epoch day 0 was a Thursday, so weekly bars are also moved 4 days to
    start on Monday - the same boundary MT5 draws in the terminal.
    """
    tf = max(1, int(tf))
    if tf >= 604800:
        return (broker_offset() - 4 * 86400) % tf
    if tf >= 86400:
        return broker_offset() % tf
    return 0


def _resample_weeks(daily: list[dict]) -> list[dict]:
    """Daily bars (machine time) folded into Monday-start broker weeks."""
    shift = _grid_shift(604800)
    out: list[dict] = []
    for b in daily:
        try:
            bucket = ((int(b["t"]) + shift) // 604800) * 604800 - shift
            if out and out[-1]["t"] == bucket:
                o = out[-1]
                o["h"] = max(o["h"], b["h"])
                o["l"] = min(o["l"], b["l"])
                o["c"] = b["c"]
                o["v"] = int(o.get("v", 0)) + int(b.get("v", 0))
            else:
                out.append({"t": bucket, "o": float(b["o"]),
                            "h": float(b["h"]), "l": float(b["l"]),
                            "c": float(b["c"]), "v": int(b.get("v", 0))})
        except (TypeError, ValueError, KeyError):
            continue
    return out


_WARMED: set[str] = set()


def warm_history(symbol: str,
                 labels: tuple[str, ...] = ("1m", "5m", "15m", "1h", "1d")) -> None:
    """Prefetch the windows a chart normally opens on, in the background.

    Called once per symbol, so pressing 15m then 1h then 1d on the web chart
    is a merge out of the cache rather than three terminal round trips.
    """
    symbol = str(symbol or "").strip()
    if not symbol:
        return
    with _HIST_LOCK:
        if symbol in _WARMED:
            return
        _WARMED.add(symbol)
    for lab in labels:
        try:
            _HIST_POOL.submit(history_bars, symbol, lab, HIST_BARS)
        except Exception:
            continue



def history_state(symbol: str, label: str) -> dict:
    """What the chart should say about its history window."""
    if label == "1w":
        # weekly bars are folded out of the daily window, so count those
        with _HIST_LOCK:
            ent = _HIST.get((symbol, "1d")) or {}
        weeks = _resample_weeks(list(ent.get("bars") or []))
        return {"bars": len(weeks), "pending": bool(ent.get("busy")),
                "loaded": bool(weeks), "error": ent.get("err", "")}
    with _HIST_LOCK:
        ent = _HIST.get((symbol, label)) or {}
    bars = ent.get("bars") or []
    return {"bars": len(bars), "pending": bool(ent.get("busy")),
            "loaded": bool(bars), "error": ent.get("err", "")}


def available_symbols(prefer: str = "") -> list[str]:
    """Quoted symbols, stable order (preferred + majors first).

    Uniform across pairs: only freshly-quoted symbols become buttons (dead
    2024 quotes excluded), each base group ranks together, and the broker's
    tradeable variant sorts before its disabled twin (EURUSD.Z before
    EURUSD) so the first press always lands on a live chart."""
    try:
        spots = read_spots()
    except Exception:
        spots = {}
    live: list[str] = []
    for s, q in spots.items():
        try:
            if float(q[0]) > 0 and _quote_ts_recent(q[2] if len(q) > 2 else ""):
                live.append(s)
        except (TypeError, ValueError, IndexError):
            continue
    if not live:
        return [prefer or SYMBOL_DEFAULT]
    majors = ("EURUSD", "XAUUSD247", "XAUUSD", "GBPUSD", "USDJPY",
              "GBPJPY", "AUDUSD", "USDCAD", "XAGUSD")
    rank = {s: i for i, s in enumerate(majors)}
    disabled = _disabled_symbols()

    def _key(s: str) -> tuple:
        u = str(s).upper()
        base = _base_key(s)
        r = rank.get(u, rank.get(base, 99))
        return (r, 0 if u not in disabled else 1, base, u)

    live.sort(key=_key)
    if prefer and prefer in live:
        live.remove(prefer)
        live.insert(0, prefer)
    elif prefer and prefer not in live:
        live.insert(0, prefer)
    return live


def digits_for(symbol: str) -> int:
    """Quote precision off a live price (right for suffixed variants).

    Live quote first (exact, then shared candidates), so USDJPY.Z reads 3
    off its own bid just like USDJPY does - every pair formats uniformly.
    Static fallback only when unquoted: XAG 3, XAU 2, JPY 3, else 5."""
    try:
        bid = (_live_quote(symbol)[0]) or ""
        if "." in str(bid):
            return max(0, len(str(bid).split(".")[1]))
    except Exception:
        pass
    s = symbol.upper()
    if s.startswith("XAG"):
        return 3
    if s.startswith("XAU"):
        return 2
    if "JPY" in s:
        return 3
    return 5

def _key_for(i: int) -> str:
    """Button shortcut: 1-9,0 for the first ten, then a-z.  Uniform with the
    input handler below (which used to stop at 10 and left 80+ pairs
    key-less)."""
    if i < 9:
        return str(i + 1)
    if i == 9:
        return "0"
    n = i - 10
    if 0 <= n < 26:
        return chr(ord("a") + n)
    return "-"


def render_bar(symbols: list[str], sel: int,
               width: int) -> tuple[list[str], list[tuple[int, int, int, str, str]]]:
    """Symbol buttons.  Returns (lines, [(line, x0, x1, kind, value), ...])
    with plain-text coordinates for click mapping (kind is "sym")."""
    lines: list[str] = []
    mapping: list[tuple[int, int, int, str, str]] = []
    parts: list[str] = []
    plain = ""
    li = 0
    for i, s in enumerate(symbols):
        key = _key_for(i)
        label = f"[{key}]{s}"
        if plain and len(plain) + len(label) + 1 > width:
            lines.append("".join(parts))
            parts, plain = [], ""
            li += 1
        x0 = len(plain)
        parts.append((f"{BOLD}{BLUE}{label}{RESET}" if i == sel
                      else f"{DIM}{label}{RESET}") + " ")
        mapping.append((li, x0, x0 + len(label), "sym", s))
        plain += label + " "
    if parts:
        lines.append("".join(parts))
    return lines, mapping


def render_tf_row(tf: int, width: int) -> tuple[list[str], list[tuple[int, int, int, str, int]]]:
    """Timeframe buttons (15s..1w), one row.  Selected TF highlighted;
    mapping entries are (line, x0, x1, "tf", seconds)."""
    line = ""
    plain = ""
    mapping: list[tuple[int, int, int, str, int]] = []
    for lab, sec in TFS:
        label = f"[{lab}]"
        if len(plain) + len(label) + 1 > width:
            break  # 7 short buttons always fit any sane width; guard anyway
        x0 = len(plain)
        line += ((f"{BOLD}{BLUE}{label}{RESET}" if sec == tf
                  else f"{DIM}{label}{RESET}") + " ")
        plain += label + " "
        mapping.append((0, x0, x0 + len(label), "tf", sec))
    return ([line] if line else [], mapping)

_MOUSE_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([mM])")

def parse_clicks(buf: str) -> tuple[list[tuple[int, int]], str]:
    """Pull xterm SGR mouse presses out of `buf`; return (clicks, rest)."""
    clicks: list[tuple[int, int]] = []

    def _sub(m: re.Match) -> str:
        if m.group(4) == "M" and int(m.group(1)) in (0, 1, 2):
            clicks.append((int(m.group(2)), int(m.group(3))))
        return ""

    return clicks, _MOUSE_RE.sub(_sub, buf)

class UiInput:
    """Non-blocking keyboard + xterm mouse clicks.  Silent no-op when
    stdin is not a tty (piped/--once use)."""

    def __init__(self) -> None:
        self.ok = False
        self._old = None
        try:
            if sys.stdin.isatty():
                import termios
                import tty
                self._old = termios.tcgetattr(sys.stdin.fileno())
                tty.setcbreak(sys.stdin.fileno())
                sys.stdout.write("\033[?1000h\033[?1006h")
                sys.stdout.flush()
                self.ok = True
        except Exception:
            self.ok = False

    def close(self) -> None:
        try:
            if self.ok:
                sys.stdout.write("\033[?1000l\033[?1006l")
                sys.stdout.flush()
                if self._old is not None:
                    import termios
                    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN,
                                      self._old)
        except Exception:
            pass
        self.ok = False

    def drain(self) -> str:
        if not self.ok:
            return ""
        try:
            out = ""
            for _ in range(8):
                r, _, _ = select.select([sys.stdin], [], [], 0)
                if not r:
                    break
                chunk = os.read(sys.stdin.fileno(), 256).decode(
                    errors="replace")
                if not chunk:
                    break
                out += chunk
            return out
        except Exception:
            return ""

def render_candles(bars: list[dict], width: int, height: int,
                   digits: int = 5) -> str:
    if not bars:
        return f"{DIM}  collecting data...{RESET}"

    rows = max(6, height)
    gutter = 10
    chart_w = max(12, width - gutter)

    hi = max(b["h"] for b in bars)
    lo = min(b["l"] for b in bars)
    if hi - lo < 1e-9:
        band = max(abs(hi) * 1e-6, 1e-6)
        hi += band
        lo -= band
    pad = (hi - lo) * 0.06
    hi += pad
    lo -= pad
    span = hi - lo

    n = len(bars)
    slot = chart_w / n
    # Floor 1 (was 2): with 30 narrow candles a 2-wide body bleeds into the
    # neighbours; proportional width keeps wide candles wide when few bars.
    # Forced ODD so the wick column is the exact centre of the body: an even
    # body has no single centre column (centre falls between two cells) and
    # the wick rendered 0.5 cells off-centre on every candle.
    body_w = max(1, int(slot * 0.62))
    if body_w % 2 == 0:
        body_w = max(1, body_w - 1)

    grid: list[list[tuple[str, str]]] = [
        [(" ", "") for _ in range(chart_w)] for _ in range(rows)]

    for gy in range(0, rows, max(3, rows // 5)):
        for x in range(chart_w):
            grid[gy][x] = (GLYPH_GRID, "dim")

    for i, b in enumerate(bars):
        col = "up" if b["c"] >= b["o"] else "down"
        # Body span centred on the wick column.  body_w is odd so the wick
        # is the exact middle cell.  The span is clamped into the chart and
        # the wick follows the body centre, so edge candles keep full width
        # AND a centred wick (clipping the body instead would narrow edge
        # candles; shifting the body without the wick would de-centre it).
        cx_slot = min(chart_w - 1, int(i * slot + slot / 2))
        x0 = max(0, min(cx_slot - body_w // 2, chart_w - body_w))
        x1 = x0 + body_w - 1
        cx = x0 + body_w // 2

        r_top, r_bot = _row_of(b["h"], hi, lo, rows), _row_of(b["l"], hi, lo, rows)
        r_ob = _row_of(max(b["o"], b["c"]), hi, lo, rows)
        r_oc = _row_of(min(b["o"], b["c"]), hi, lo, rows)

        for r in range(r_top, r_bot + 1):
            ch, _ = grid[r][cx]
            if ch != GLYPH_BODY:
                grid[r][cx] = (GLYPH_WICK, col)
        for r in range(r_ob, r_oc + 1):
            for x in range(x0, x1 + 1):
                grid[r][x] = (GLYPH_BODY, col)

    last = bars[-1]
    last_col = "up" if last["c"] >= last["o"] else "down"
    last_row = _row_of(last["c"], hi, lo, rows)

    def cell(ch: str, tag: str) -> str:
        if ch == " " or not tag:
            return ch
        return f"{CANDLE_COLORS[tag]}{ch}{RESET}"

    lines: list[str] = []
    for r in range(rows):
        p = hi - r * span / (rows - 1)
        if r == last_row:
            lab = f"{BOLD}{CANDLE_COLORS[last_col]}{p:>9.{digits}f} {RESET}"
        else:
            lab = f"{DIM}{p:>9.{digits}f} {RESET}"
        lines.append(lab + "".join(cell(ch, tag) for ch, tag in grid[r]))
    return "\n".join(lines)

def draw(store: ChartStore, symbol: str, tf: int, width: int, height: int,
         window_n: int, symbols: list[str],
         sel: int) -> tuple[str, list[tuple[int, int, int, str, object]]]:
    bars = store.bars(symbol, tf, window_n)
    # Spots merge both terminals: live when EITHER feed is fresh (was
    # feed_age(1) only, so a stale T1 masked a live T2 for every pair).
    try:
        age = min(feed_age(1), feed_age(2))
    except Exception:
        age = feed_age(1)
    now = dt.datetime.now().strftime("%H:%M:%S")
    tf_lab = TF_LABELS.get(tf, f"{tf}s")

    if age > 30:
        status = f"{RED}STALE {age:.0f}s{RESET}"
    elif age > 5:
        status = f"{YELLOW}LAG {age:.0f}s{RESET}"
    else:
        status = f"{BLUE}LIVE {age*1000:.0f}ms{RESET}"

    digits = digits_for(symbol)
    tf_lines, tf_map = render_tf_row(tf, width)
    bar_lines, bar_map = render_bar(symbols, sel, width)
    # Layout: 3 head lines, then the TF row, then symbol rows - absolute
    # line numbers so clicks land on the right button.
    mapping = [(li + 3, x0, x1, kind, val) for li, x0, x1, kind, val in tf_map]
    mapping += [(li + 3 + len(tf_lines), x0, x1, kind, val)
                for li, x0, x1, kind, val in bar_map]
    bar_txt = "\n".join(tf_lines + bar_lines)
    hint = (f"{DIM}click a button or press 1-9,0,a-z · t/T timeframe · "
            f"[ ] cycle · q quit{RESET}"
            if symbols else "")

    if len(bars) < 1:
        return ((f"{BOLD}{CYAN}┌─ MS {tf_lab} ─────────────────────────────────────────┐{RESET}\n"
                 f"{BOLD}{CYAN}│{RESET} {symbol:<7} {DIM}{now}{RESET}  {status}  "
                 f"{DIM}warming up...{RESET}\n"
                 f"{BOLD}{CYAN}└──────────────────────────────────────────────────┘{RESET}\n"
                 f"{bar_txt}\n{hint}"), mapping)

    last, first = bars[-1], bars[0]
    delta = last["c"] - first["o"]
    dcol = BLUE if delta >= 0 else RED

    head = (f"{BOLD}{CYAN}┌─ MS {tf_lab} ─────────────────────────────────────────┐{RESET}\n"
            f"{BOLD}{CYAN}│{RESET} {CYAN}{symbol:<7}{RESET} {DIM}{now}{RESET}  {status}  "
            f"last {BOLD}{last['c']:.{digits}f}{RESET}  "
            f"{dcol}{delta:+.{digits}f}{RESET}  "
            f"{DIM}{len(bars)}/{window_n} bars{RESET}\n"
            f"{BOLD}{CYAN}└──────────────────────────────────────────────────┘{RESET}")

    return (head + "\n" + bar_txt + "\n" + hint + "\n"
            + render_candles(bars, width, height, digits), mapping)

def main() -> int:
    ap = argparse.ArgumentParser(description="Live multi-timeframe candlestick terminal chart")
    ap.add_argument("--symbol", default=SYMBOL_DEFAULT)
    ap.add_argument("--tf", "--timeframe", default="15s",
                    help="initial timeframe: 15s,30s,1m,2m,3m,5m,15m (default 15s)")
    ap.add_argument("--once", action="store_true", help="draw one frame and exit")
    ap.add_argument("--interval", type=float, default=0.1,
                    help="tick poll seconds (default 0.1)")
    ap.add_argument("--width", type=int, default=110, help="chart columns")
    ap.add_argument("--height", type=int, default=22, help="chart rows")
    ap.add_argument("--window", type=int, default=WINDOW_DEFAULT,
                    help=f"candles shown (default {WINDOW_DEFAULT})")
    args = ap.parse_args()
    window_n = max(2, args.window)
    tf = TF_SECS.get(str(args.tf).strip().lower(), DEFAULT_TF)

    store = ChartStore(interval=args.interval)

    symbols = available_symbols(args.symbol)
    try:
        sel = symbols.index(args.symbol)
    except ValueError:
        sel = 0
        symbols.insert(0, args.symbol)
    symbol = symbols[sel]
    for s in symbols:
        store.ensure(s)

    if args.once:
        store.seed_blocking(symbol)
        store.tick_all()
        frame, _ = draw(store, symbol, tf, args.width, args.height,
                        window_n, symbols, sel)
        print(frame)
        store.stop()
        return 0

    log.info(f"MS {TF_LABELS[tf]} {symbol} chart starting ({window_n}-candle window)")
    if not CONFIG.wineprefix.exists():
        log.warning(f"no MT5 wine prefix found at {CONFIG.wineprefix} - waiting for the bridge")

    store.start()
    ui = UiInput()
    bar_map: list[tuple[int, int, int, str, object]] = []
    last_frame = ""
    first = True
    no_data_warned = False
    last_relist = 0.0
    tf_order = [sec for _lab, sec in TFS]

    def switch(ns: int) -> None:
        nonlocal sel, symbol, last_frame
        if not symbols:
            return
        sel = ns % len(symbols)
        symbol = symbols[sel]
        store.ensure(symbol)
        last_frame = ""          # force full redraw on switch

    def switch_tf(ntf: int) -> None:
        nonlocal tf, last_frame
        if ntf == tf:
            return
        tf = ntf
        last_frame = ""          # same data, new resampling - redraw

    def cycle_tf(step: int) -> None:
        try:
            i = tf_order.index(tf)
        except ValueError:
            i = 0
        switch_tf(tf_order[(i + step) % len(tf_order)])

    try:
        while True:
            # --- input: clicks + keys (bounded, non-blocking) ---
            data = ui.drain()
            if data:
                clicks, data = parse_clicks(data)
                for x, y in clicks:
                    for li, x0, x1, kind, val in bar_map:
                        if li == y - 1 and x0 <= x - 1 <= x1:
                            if kind == "tf":
                                switch_tf(int(val))
                            else:
                                try:
                                    switch(symbols.index(str(val)))
                                except ValueError:
                                    pass
                            break
                for ch in data:
                    if ch in ("q", "Q", "\x03"):
                        raise KeyboardInterrupt
                    elif ch in "1234567890":
                        idx = (int(ch) - 1) % 10
                        if idx < len(symbols):
                            switch(idx)
                    elif "a" <= ch <= "z" and ch != "q":
                        idx = 10 + (ord(ch) - ord("a"))
                        if idx < len(symbols):
                            switch(idx)
                    elif ch == "t":
                        cycle_tf(1)
                    elif ch == "T":
                        cycle_tf(-1)
                    elif ch == "[":
                        switch(sel - 1)
                    elif ch == "]":
                        switch(sel + 1)
            # --- symbol list refresh (new broker symbols appear) ---
            now_m = time.monotonic()
            if now_m - last_relist > 5.0:
                last_relist = now_m
                fresh = available_symbols(symbol)
                if fresh != symbols:
                    symbols = fresh
                    for s in symbols:
                        store.ensure(s)
                    try:
                        sel = symbols.index(symbol)
                    except ValueError:
                        sel = 0
                        symbol = symbols[0]
                    last_frame = ""
            # Ticks run in the background thread for every pair; render the
            # selected pair/TF from shared state (instant on switch).
            frame, bar_map = draw(store, symbol, tf, args.width, args.height,
                                  window_n, symbols, sel)

            if "warming up" in frame and not no_data_warned:
                log.warning("no live quote data - ensure MT5 terminals are running with SpotDump EA attached")
                no_data_warned = True

            if frame != last_frame:
                if first:
                    sys.stdout.write("\033[2J\033[H" + frame + "\033[?25l")
                    first = False
                else:
                    sys.stdout.write("\033[H" + frame + "\033[J")
                sys.stdout.flush()
                last_frame = frame
            time.sleep(max(args.interval, 0.02))
    except KeyboardInterrupt:
        log.info("MS chart stopped")
        sys.stdout.write("\033[?25h\nbye!\n")
    finally:
        ui.close()
        store.stop()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
