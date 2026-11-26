#!/usr/bin/env python3.12

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from executor import _close_one, sender_for
from spot import read_accounts
from config import setup_logging

log = setup_logging(__name__)

# Fast close: fire CLOSEALL and return on the EA's ack without waiting for
# the book to report empty.  _close_one polls the position + pending book
# for up to MT5_CLOSE_VERIFY_TIMEOUT (15 s) because the red CLOSE bar must
# PROVE the book is flat; the news closer fires on its own fixed deadline
# (T+21 s) and runs a fast verify/retry loop there (news._close), so it uses
# this path instead.
NEWS_CLOSE_TIMEOUT_S = 3.0

def close_account(acc_num: int, results: dict) -> None:
    t0 = time.perf_counter()
    ok, detail = _close_one(acc_num, "ALL")
    results[acc_num] = (ok, detail, (time.perf_counter() - t0) * 1000.0)

def close_account_pair(acc_num: int, pair: str, results: dict) -> None:
    t0 = time.perf_counter()
    ok, detail = _close_one(acc_num, pair)
    results[acc_num] = (ok, detail, (time.perf_counter() - t0) * 1000.0)

def close_account_fast(acc_num: int, pair: str | None, results: dict,
                       timeout: float = NEWS_CLOSE_TIMEOUT_S) -> None:
    """Send CLOSEALL and report the EA's ack - no book verification.

    The EA fans the closes out asynchronously, so the ack already means
    "every close is flighted"; skipping the up-to-15 s verify is what keeps
    this inside the news closer's 5-second window.
    """
    t0 = time.perf_counter()
    try:
        ok, detail = sender_for(acc_num).close_all(pair, timeout=timeout)
    except Exception as exc:            # a close must never abort the thread
        ok, detail = False, f"exception: {exc}"
    results[acc_num] = (ok, detail, (time.perf_counter() - t0) * 1000.0)


def close_account_now(acc_num: int, pair: str | None,
                      results: dict) -> None:
    """Hand CLOSEALL to this terminal and return at once - no ack wait.

    The EA drains exec_in.*.txt in one pass, so the close is flighted when
    the file lands.  Waiting for the broker's reply here is what made the
    red CLOSE bar close one account before it even addressed the other.
    """
    t0 = time.perf_counter()
    try:
        from spot import resolve_symbol as _resolve
        target = _resolve(pair, acc_num) if pair else "ALL"
        ok, detail = sender_for(acc_num).dispatch("CLOSEALL", target)
    except Exception as exc:            # a close must never abort the thread
        ok, detail = False, f"exception: {exc}"
    results[acc_num] = (ok, detail, (time.perf_counter() - t0) * 1000.0)


def close_all_now(pair: str | None = None,
                  accounts: list[int] | None = None) -> dict:
    """Send CLOSEALL to every terminal in the SAME tick, no ack wait.

    Both command files are written before either broker reply is read, so
    no account can take its turn after another.  The caller verifies the
    book afterwards (app._close_verify_worker re-issues anything left).
    """
    known = read_accounts()
    wanted = [n for n in (1, 2) if accounts is None or n in accounts]
    active = [n for n in wanted if known.get(n, {}).get("login")]
    results: dict[int, tuple[bool, str, float]] = {}
    threads = [threading.Thread(target=close_account_now,
                                args=(n, pair, results),
                                daemon=True, name=f"close-now-{n}")
               for n in active]
    wall0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall_ms = (time.perf_counter() - wall0) * 1000.0
    out: dict[int, dict] = {}
    for n in (1, 2):
        if n not in active:
            out[n] = {"ok": False, "detail": "not logged in", "ms": 0.0}
            continue
        ok, detail, ms = results.get(n, (False, "no result", 0.0))
        out[n] = {"ok": ok, "detail": detail, "ms": round(ms, 1)}
    return {"accounts": out, "wall_ms": round(wall_ms, 1)}


def close_all_fast(pair: str | None = None,
                   accounts: list[int] | None = None,
                   timeout: float = NEWS_CLOSE_TIMEOUT_S) -> dict:
    """Close on every terminal CONCURRENTLY and return the moment they ack.

    Same result shape as close_all_accounts_results, but no per-terminal
    verify loop (see close_account_fast) - built for the news closer, which
    must have the book gone on its T+21 s deadline and verifies right after.
    """
    known = read_accounts()
    wanted = [n for n in (1, 2) if accounts is None or n in accounts]
    active = [n for n in wanted if known.get(n, {}).get("login")]
    results: dict[int, tuple[bool, str, float]] = {}
    threads = [threading.Thread(target=close_account_fast,
                                args=(n, pair, results, timeout),
                                daemon=True, name=f"close-fast-{n}")
               for n in active]
    wall0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall_ms = (time.perf_counter() - wall0) * 1000.0
    out: dict[int, dict] = {}
    for n in (1, 2):
        if n not in active:
            out[n] = {"ok": False, "detail": "not logged in", "ms": 0.0}
            continue
        ok, detail, ms = results.get(n, (False, "no result", 0.0))
        out[n] = {"ok": ok, "detail": detail, "ms": round(ms, 1)}
    return {"accounts": out, "wall_ms": round(wall_ms, 1)}

def close_all_accounts_results(pair: str | None = None) -> dict:
    """Close every position on every logged-in terminal CONCURRENTLY.

    Returns a JSON-friendly result the web panel can use directly:
      {"accounts": {1: {"ok", "detail", "ms"}, 2: {...}}, "wall_ms": ...}
    One thread per terminal, joined - so wall time is the slowest terminal,
    not the sum.
    """
    accounts = read_accounts()
    active = [n for n in (1, 2) if accounts.get(n, {}).get("login")]
    results: dict[int, tuple[bool, str, float]] = {}
    is_all = pair is None or (isinstance(pair, str) and pair.strip().upper() == "ALL")
    target = close_account if is_all else close_account_pair
    args_by = (lambda n: (n, results)) if is_all \
        else (lambda n: (n, pair, results))
    threads = [threading.Thread(target=target, args=args_by(n),
                                daemon=True, name=f"close-all-{n}")
               for n in active]
    wall0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall_ms = (time.perf_counter() - wall0) * 1000.0

    out: dict[int, dict] = {}
    for n in (1, 2):
        if n not in active:
            out[n] = {"ok": False, "detail": "not logged in", "ms": 0.0}
            continue
        ok, detail, ms = results.get(n, (False, "no result", 0.0))
        out[n] = {"ok": ok, "detail": detail, "ms": round(ms, 1)}
    return {"accounts": out, "wall_ms": round(wall_ms, 1)}

def _fan_out(active: list[int], pair: str | None) -> float:
    data = close_all_accounts_results(pair)
    accounts = read_accounts()
    for n in active:
        r = data["accounts"].get(n, {"ok": False, "detail": "no result", "ms": 0.0})
        mark = "OK" if r["ok"] else "FAILED"
        print(f"Account {n} (login: {accounts[n]['login']}): {mark} - "
              f"{r['detail']}  [command {r['ms']:.1f} ms]")
    return data["wall_ms"]

def close_all_accounts(pair: str | None = None) -> float:
    accounts = read_accounts()
    active = [n for n in (1, 2) if accounts.get(n, {}).get("login")]
    for n in (1, 2):
        if n not in active:
            print(f"Account {n}: not logged in, skipping")
    return _fan_out(active, pair)

def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Close positions concurrently across accounts")
    ap.add_argument("--pair", type=str, default="ALL",
                    help="close only this symbol (e.g. XAUUSD247); default ALL")
    args = ap.parse_args()
    _pair = args.pair.strip()
    print(f"Closing {'ALL positions' if _pair.upper() == 'ALL' else _pair} "
          f"across ALL accounts - CONCURRENTLY...")
    wall_ms = close_all_accounts(None if _pair.upper() == "ALL" else _pair)
    print(f"\nDone in {wall_ms:.1f} ms wall time.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
