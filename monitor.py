#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import re
import shutil
import sys
import threading
import time
import datetime as dt

from config import setup_logging

from spot import (
    BOLD, DIM, RESET, GREEN, RED, YELLOW, read_accounts, pick_terminal, read_header,
    scan_terminals, ensure_terminal, restart_terminal, install_script, setup_terminal2,
    compiled_paths, term_running, feed_age, WINEPREFIX, MT5_DIR2, TERMINALS,
)

log = setup_logging(__name__)

HEADER = (f"{'TICKET':<11} {'SYMBOL':<8} {'SIDE':<5} {'VOL':>6} "
          f"{'OPEN':>10} {'CUR':>10} {'P/L':>10} {'SWAP':>8} {'NET':>10} "
          f"{'OPENED':>20}  MAGIC      COMMENT")

TRADE_MODES = {0: "demo", 1: "contest", 2: "real"}

SEP = "=" * 100

# A resolved terminal binding is reused this long.  scan_terminals() globs
# the prefix and stats every candidate tree, and the monitor runs at 10 Hz.
TERM_TTL_S = 2.0
# Closes this monitor saw itself, kept for the life of this run.
CLOSED_MAX = 200
# How often the SCREEN may be repainted (data is still polled every
# --interval).  _paint() rewrites only the LINES that changed inside
# synchronized output, so four repaints a second never clear or redraw the
# whole frame.
DEFAULT_REFRESH_S = 0.5

def f(v: str) -> float:
    try:
        return float(v)
    except (ValueError, TypeError):
        return 0.0

def parse_trades(raw: str) -> list[dict]:
    """Positions from a trades.csv body (tab separated, EA v1.20+)."""
    rows: list[dict] = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 2 and parts[0] == "NONE":
            continue
        if len(parts) >= 11:
            rows.append({
                "ticket": parts[0], "symbol": parts[1], "side": parts[2],
                "volume": parts[3], "open": parts[4], "cur": parts[5],
                "pl": parts[6], "swap": parts[7], "magic": parts[8],
                "time": parts[9], "comment": parts[10],
                # EA v1.82 appends the position's SL/TP; older EAs end at
                # the comment, so both stay optional for the panel.
                "sl": parts[11] if len(parts) > 11 else "",
                "tp": parts[12] if len(parts) > 12 else "",
            })
    return rows

# Every order this app can send carries one of these magics: executor manual
# orders 777001, manual pendings 777002, stopexe 777003, marketexe 777004,
# and the schedule engine 777000+slot (777001/777002).  A position whose
# magic is anything else - typically 0 with an empty comment - was placed by
# another terminal, EA, phone app or broker copy service logged into the same
# account.  The panel must never present that book as this app's work.
OUR_MAGICS = frozenset((777001, 777002, 777003, 777004))

def is_foreign_position(pos: dict) -> bool:
    try:
        magic = int(str(pos.get("magic", "")).strip() or 0)
    except (TypeError, ValueError):
        magic = 0
    return magic not in OUR_MAGICS

def foreign_positions(inst: int) -> list[dict]:
    """Open positions on this slot that this app did NOT place."""
    return [p for p in read_positions(inst) if is_foreign_position(p)]

def parse_header(raw: str) -> dict:
    """Header line of an already-read trades.csv body.

    Kept beside parse_trades() so a caller can parse the header and the
    rows from the SAME read.  Reading them separately let a torn read pair
    one frame's header with another frame's rows (or an empty body), which
    made the panel flash an empty book while the EA rewrote the file.
    """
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
    return {}


def read_positions(inst: int) -> list[dict]:
    login = read_accounts().get(inst, {}).get("login", "")
    path = _own_trades_path(inst)
    if not path:
        return []
    last_rows: list[dict] = []
    for _ in range(4):
        try:
            raw = path.read_text(encoding="cp1252", errors="replace")
        except OSError:
            return []
        head = parse_header(raw)
        if head:
            if head.get("login") == login:
                rows = parse_trades(raw)
                # The header says how many rows this write contains.  A
                # short body is a torn read (EA mid-rewrite), so retry
                # instead of reporting a book that is momentarily empty.
                if not head.get("positions") or len(rows) >= head["positions"]:
                    return rows
                last_rows = rows
            # A login mismatch is retried too: a terminal finishing a
            # switch can publish one frame with the old login.  A real
            # mismatch persists past the retries.
        time.sleep(0.005)
    return last_rows

def _own_trades_path(inst: int):
    """This slot's OWN terminal file: slot 1 is terminal 1, slot 2 terminal 2.

    Resolving a slot by pick_terminal(login) is wrong: the same login can be
    running on the OTHER terminal (both slots on one server mid-switch), and
    the panel then reported the sibling's balance under this slot number.
    """
    try:
        return TERMINALS[int(inst)]["dir"] / "MQL5" / "Files" / "trades.csv"
    except Exception:
        return None


def account_info(inst: int) -> dict:
    login = read_accounts().get(inst, {}).get("login", "")
    path = _own_trades_path(inst)
    head = read_header(path) if path else {}
    switch_note = ""
    if head and str(head.get("login", "")) != login:
        # The slot was re-pointed (account switch) but this terminal is still
        # finishing its restart into the new login: report what it is really
        # running right now instead of "EA not running" for the target.
        switch_note = (f"terminal is on {head.get('login')} - slot expects "
                       f"{login or '?'}")
        login = str(head.get("login", ""))
    if not head or str(head.get("login", "")) != login:
        # No EA header for this account.  MT5 itself may be logged in (its
        # journal says so) on a server that never delivers bars/ticks - that
        # is an EA that never started, NOT an "ECN/raw leverage quirk" and
        # not a logged-out slot.  Report exactly that so the panel can say so.
        age = 999.0
        ea_missing = False
        try:
            import time as _time
            import spot as _spot
            age = _spot.feed_age(inst)
            if login:
                ea_missing = bool(_spot.last_auth_success(
                    inst, login, _time.time() - 1800.0))
        except Exception:
            ea_missing = False
        stored = read_accounts().get(inst, {})
        server = stored.get("server", "")
        note = ""
        if ea_missing:
            note = (f"MT5 accepted {login} on {server or '?'} but the terminal "
                    f"sends no bars/ticks, so SpotDump never started: no "
                    f"balance, no positions, no trading")
        no_data = "EA not running - no data" if ea_missing else ""
        return {"login": login or "", "server": server,
                "balance": 0.0, "equity": 0.0,
                "profit": 0.0, "margin": 0.0, "margin_free": 0.0,
                "margin_level": 0.0, "positions": 0,
                "trade_allowed": "1", "mql_allowed": "1",
                "holder": no_data, "broker": no_data,
                "leverage": ("EA not running (no data)" if ea_missing else ""),
                "currency": "",
                "ea_missing": ea_missing,
                "syncing": ea_missing,
                "note": note,
                "live": False,
                "age_s": round(age, 2),
                "identity_ok": False,
                "trade_disabled": False}
    head = read_header(path)
    out = {"login": head.get("login", ""), "server": head.get("server", ""),
            "currency": head.get("currency", "") or "",
            "ea_missing": False, "syncing": False, "note": "",
            "live": True, "age_s": 0.0, "identity_ok": True,
            "trade_disabled": head.get("account_trade_allowed", "1") == "0",
            "balance": f(head.get("balance", "")),
            "equity": f(head.get("equity", "")),
            "profit": f(head.get("profit", "")),
            "margin": f(head.get("margin", "")),
            "margin_free": f(head.get("margin_free", "")),
            "margin_level": f(head.get("margin_level", "")),
            "positions": head.get("positions", 0),
            "trade_allowed": head.get("account_trade_allowed", "1"),
            "mql_allowed": head.get("mql_allowed", "1"),
            "holder": head.get("holder", "") or "",
            "broker": head.get("broker", "") or "",
            "leverage": head.get("leverage", "") or ""}
    if switch_note:
        out["note"] = switch_note
        out["identity_ok"] = False
    return out

class Monitor:

    def __init__(self, account_no: int, strict_identity: bool = True):
        self.account_no = account_no
        self.inst = account_no
        self.strict_identity = strict_identity
        self.prev_tickets: set[str] | None = None
        self.prev_pl: float | None = None
        self.prev_bal = self.prev_eq = None
        self.prev_mtime = 0.0
        self.last_head: dict = {}
        # parsed trades.csv, reused while the file is unchanged
        self._rows: list[dict] | None = None
        self._stamp: tuple[int, int] | None = None
        self._term: dict | None = None
        self._term_at = 0.0
        # tickets open at the previous poll -> detected closes
        self._seen: dict[str, dict] = {}
        self._closed: list[dict] | None = None
        # balance on this run's first frame: the session's P/L baseline
        self._base_bal: float | None = None
        # Set the first time a login switch lands so load() can tell the
        # difference between a fresh monitor and an ongoing switch.
        self._switch_was_pending = False
        self._switch_start = 0.0

    def acc_env(self) -> dict:
        return read_accounts().get(self.account_no, {})

    def identity_status(self, head: dict) -> str:
        expected = self.acc_env().get("login", "")
        got = head.get("login", "")
        if got and expected:
            return "verified" if got == expected else "mismatch"
        return "unverified"

    def identity_error_frame(self, status: str) -> str:
        a = self.acc_env()
        expected = a.get("login", "?")
        lines = [f"{BOLD}ACCOUNT {expected}  ({a.get('server', '?')}){RESET}  "
                 f"{RED}identity NOT confirmed{RESET}  "
                 f"{DIM}{dt.datetime.now():%H:%M:%S}{RESET}", ""]
        if status == "mismatch":
            lines.append(f"{RED}[!] the visible terminal is logged into a "
                         f"different account - showing nothing.{RESET}")
        else:
            lines.append(f"{RED}[!] no terminal reports "
                         f"login {expected} yet.{RESET}")
            lines.append("    (EA header is pre-v1.20 or terminal2 is not set up)")
        lines.append("")
        lines.append(f"{BOLD}visible terminals:{RESET}")
        terms = scan_terminals()
        if not terms:
            lines.append(f"  {DIM}(none - is any MT5 terminal running with "
                         f"the SpotDump EA?){RESET}")
        for t in terms:
            h = t["header"]
            try:
                rel = t["root"].relative_to(WINEPREFIX)
            except ValueError:
                rel = t["root"]
            lines.append(f"  {rel}  login={h.get('login', '? (EA < v1.20)')}  "
                         f"server={h.get('server', '?')}")
        lines.append("")
        lines.append(f"{DIM}set up terminal2 for account2 (run: "
                     f"python monitor.py --setup2), or:  python monitor.py --restart 2{RESET}")
        return "\n".join(lines)

    def _term_for(self, login: str) -> dict | None:
        """Terminal that publishes `login`, re-resolved every TERM_TTL_S.

        The identity check still runs on every frame, so a terminal that
        switches account is caught even inside the cache window.
        """
        now = time.monotonic()
        if self._term is not None and now - self._term_at < TERM_TTL_S:
            return self._term
        term = pick_terminal(login) if login else None
        if term is not self._term:
            self._rows = None
            self._stamp = None
        self._term = term
        self._term_at = now
        return term

    def _parse_header(self, raw: str) -> dict:
        """Header line of an already-read trades.csv body.

        load() reads the file once and feeds the same text to this and to
        parse_trades(), so the header and the rows always come from the
        same write - never a balance from one frame and positions from the
        next.
        """
        return parse_header(raw)

    def _last_good(self, status: str) -> tuple[dict, list[dict], float, str]:
        """Hold the last verified frame through a transient file miss.

        pick_terminal/stat can fail for one poll while a terminal or the EA
        is rewriting a file.  Returning an empty frame made the monitor
        flash the identity-error screen and jump back - the flicker.  A
        real login mismatch still fails the identity check below.
        """
        if self.last_head and self.identity_status(self.last_head) == "verified":
            return self.last_head, self._rows or [], self.prev_mtime, "verified"
        return {}, [], 0.0, status

    def load(self) -> tuple[dict, list[dict], float, str]:
        login = self.acc_env().get("login", "")
        term = self._term_for(login)
        if not term:
            return self._last_good("unverified")
        path = term["trades_path"]
        try:
            st = path.stat()
        except OSError:
            return self._last_good("unverified")
        mtime = st.st_mtime
        stamp = (st.st_mtime_ns, st.st_size)
        # A login switch just happened: the terminal's header changed to the
        # NEW account, but trades.csv is still the OLD account's file that
        # the terminal is in the middle of draining.  If we take `last_head`
        # (the previous account's balances) the monitor shows the wrong
        # balance, flickers a "sync pending" banner and then reports a delta
        # on the next frame while the file is unchanged.  Re-read the header.
        # The file body keeps its own mtime-based cache (parse_trades is the
        # expensive part); only the one-line header is re-read here.
        # Objectively: the terminal's own trades.csv is ALWAYS this terminal's
        # truth.  A switch is only "pending" while the session wants a login
        # the terminal has NOT yet confirmed - MT5 echoes the configured login
        # from its start config even when the trade server never answered, so
        # a matching number with no account details is NOT logged in.  Flag
        # it pending until the terminal's own header carries `currency`.
        if self.strict_identity and self.prev_tickets is None and self.prev_bal is None:
            # first frame of a fresh monitor: no switch was pending yet
            self._switch_was_pending = False
        elif self._term is not None:
            h = self._term.get("header", {})
            h_login = h.get("login", "")
            h_cur = h.get("currency", "")
            if h_login and h_login != login and h_cur:
                # the terminal confirmed a different account with broker
                # credentials: a switch is in flight and this monitor's
                # session wants the other one.
                self._switch_was_pending = True
                self._switch_start = time.monotonic()
        # file unchanged AND no pending switch in the last STALE window:
        # reuse the header, do not blow the header change on a
        # milliseconds-old trades.csv (the EA writes every second).
        pending = (self._switch_was_pending
                   and time.monotonic() - self._switch_start < TERM_TTL_S)
        if stamp == self._stamp and self._rows is not None and not pending:
            head = self.last_head
        else:
            try:
                raw = path.read_text(encoding="cp1252", errors="replace")
            except OSError:
                raw = ""
            head = self._parse_header(raw)
            self.last_head = head or self.last_head
            if stamp != self._stamp or self._rows is None:
                # feed changed: the position rows are what the monitor is
                # for, so parse them here (the file is only re-read when
                # mtime/size move, not on every 10 Hz poll).
                self._rows = parse_trades(raw)
                self._stamp = stamp
            else:
                self._switch_was_pending = False
        if not head:
            head = self.last_head
        # A switch just landed: keep the NEW header and its balances, drop the
        # old floating totals and position set so the change detection does
        # not re-derive the old account's numbers against the new one.
        if self._switch_was_pending:
            self._switch_was_pending = False
            self.prev_tickets = None
            self.prev_pl = None
            self.prev_bal = self.prev_eq = None
            self.prev_mtime = 0.0
            # a different login's balance is not this run's baseline
            self._base_bal = None
            self._closed = None
            self._seen = {}
        head = head or self.last_head
        status = self.identity_status(head)
        if self.strict_identity and status != "verified":
            return head, [], mtime, status
        return head, self._rows or [], mtime, status

    def closed_today(self) -> list[dict]:
        """Positions this monitor has seen close since it started.

        In memory only: a fresh run starts with an empty list, so the screen
        reports this session's closes instead of replaying the ones an
        earlier run already booked.
        """
        if self._closed is None:
            self._closed = []
        return self._closed

    def _record_closed(self, gone: list[dict]) -> None:
        if not gone:
            return
        rows = self.closed_today()
        now = dt.datetime.now().strftime("%H:%M:%S")
        for r in gone:
            rows.append({"ticket": r["ticket"], "symbol": r["symbol"],
                         "side": r["side"], "lot": r.get("volume", "0"),
                         "net": round(f(r["pl"]) + f(r["swap"]), 2),
                         "time": now})
        del rows[:-CLOSED_MAX]

    def realized(self, head: dict) -> float | None:
        """Closed P/L since this monitor started, or None without a balance.

        The broker's own balance is the authority: balance minus the balance
        on this run's first frame is the closed P/L with swap and commission
        already in it.  The baseline lives in memory only, so starting the
        monitor afresh always opens at CLOSED 0.00 and NET = floating - it
        never replays a previous run's booked result.  Net then adds the
        floating P/L, so the header and the position table cannot disagree.
        """
        bal = f(head.get("balance", ""))
        if not head or not bal:
            return None
        if self._base_bal is None:
            self._base_bal = bal
        return bal - self._base_bal

    def detect_changes(self, head: dict, trades: list[dict], mtime: float) -> bool:
        changed = False
        seen = {t["ticket"]: t for t in trades}
        # a ticket that was open last poll and is gone now has closed: keep
        # its last floating P/L as the trade's realized result
        self._record_closed([r for t, r in self._seen.items() if t not in seen])
        self._seen = seen
        tickets = set(seen)
        if self.prev_tickets is None:
            self.prev_tickets = tickets
        elif tickets != self.prev_tickets:
            changed = True
            self.prev_tickets = tickets

        pl = sum(f(t["pl"]) for t in trades)
        if self.prev_pl is None or abs(pl - self.prev_pl) >= 0.005:
            changed = changed or self.prev_pl is not None
            self.prev_pl = pl

        bal = f(head.get("balance", ""))
        eq = f(head.get("equity", ""))
        if head and (self.prev_bal is None or self.prev_eq is None
                     or bal != self.prev_bal or eq != self.prev_eq):
            changed = changed or self.prev_bal is not None
            self.prev_bal, self.prev_eq = bal, eq

        if mtime != self.prev_mtime:
            self.prev_mtime = mtime
            changed = True
        return changed

    def render(self, head: dict, trades: list[dict], mtime: float) -> str:
        a = self.acc_env()
        login = head.get("login") or a.get("login", "?")
        server = head.get("server") or a.get("server", "?")

        age = time.time() - mtime if mtime else 999
        # A monotonic clock keeps the "live" stamp from changing every second
        # and redrawing the whole header for no reason; it only flips when
        # the feed actually goes stale or the app restarts.
        stale = age > 2.0
        if not hasattr(self, "_now"):
            self._now = time.monotonic()
        self._now = time.monotonic()
        link = (f"{RED}STALE ({age:.0f}s - EA not writing, try --restart {self.inst}){RESET}"
                if stale else f"{DIM}live{RESET}")

        bal, eq = self.prev_bal or 0.0, self.prev_eq or 0.0
        pl = self.prev_pl or 0.0
        floating = pl + sum(f(t["swap"]) for t in trades)
        realized = self.realized(head)
        if realized is None:
            # header without a balance (SpotDump < v1.20): fall back to
            # what this monitor actually saw close today
            seen_closed = self.closed_today()
            realized = sum(c["net"] for c in seen_closed) if seen_closed else 0.0
        net = floating + realized
        pl_c = GREEN if floating > 0 else (RED if floating < 0 else "")
        net_c = GREEN if net > 0 else (RED if net < 0 else "")
        rl_c = GREEN if realized > 0 else (RED if realized < 0 else "")
        eq_c = GREEN if eq > bal else (RED if eq < bal else "")

        out = [f"{BOLD}ACCOUNT {login}  ({server}){RESET}  {link}  "
               f"{DIM}{dt.datetime.now():%H:%M:%S}{RESET}"]
        syncing = bool(head.get("login") and head.get("login") == a.get("login")
                       and not head.get("currency"))
        if bal or eq:
            out.append(f"{BOLD}BAL {bal:>10.2f}{RESET}  "
                       f"{BOLD}EQUITY {eq_c}{eq:>10.2f}{RESET}  "
                       f"{BOLD}FLOAT {pl_c}{floating:>+10.2f}{RESET}  "
                       f"{BOLD}CLOSED {rl_c}{realized:>+10.2f}{RESET}  "
                       f"{BOLD}NET {net_c}{net:>+10.2f}{RESET}")
        else:
            out.append(f"{YELLOW}broker sync pending - login verified, "
                       f"balances fill in shortly{RESET}"
                       if syncing else
                       f"{DIM}balance/equity need SpotDump v1.20 "
                       f"(python monitor.py --restart {self.inst} recompiles it){RESET}")
        seen_closed = self.closed_today()
        if seen_closed:
            wins = sum(1 for c in seen_closed if c["net"] > 0)
            last = seen_closed[-1]
            out.append(f"{DIM}closed this run {len(seen_closed)} "
                       f"({wins}W/{len(seen_closed) - wins}L)   last "
                       f"{last['symbol']} {last['side']} {last['lot']} "
                       f"{last['net']:>+8.2f} at {last['time']}{RESET}")
        # Trading permission warnings
        trade_allowed = head.get("account_trade_allowed", "1")
        mql_allowed = head.get("mql_allowed", "1")
        if trade_allowed == "0":
            out.append("")
            out.append(f"  {RED}{BOLD}[!] ACCOUNT TRADE DISABLED{RESET}")
            out.append(f"  {RED}    The MT5 server has blocked trading on this account.{RESET}")
            out.append(f"  {RED}    Contact HF Markets to enable trading rights.{RESET}")
        elif mql_allowed == "0":
            out.append("")
            out.append(f"  {YELLOW}[!] MQL TRADE DISABLED{RESET}")
            out.append(f"  {YELLOW}    EA/automated trading is blocked on this account.{RESET}")
        # Missing holder/broker warning for live accounts
        if not head.get("holder") and not head.get("broker"):
            tmode = head.get("trade_mode", "")
            try:
                tmode_name = TRADE_MODES.get(int(tmode), "")
            except (ValueError, TypeError):
                tmode_name = ""
            if tmode_name == "real":
                out.append(f"  {YELLOW}[!] Holder and Broker not reported by live server{RESET}")
        out.append("")

        if not trades:
            out.append(f"{DIM}no open positions{RESET}")
            return "\n".join(out)

        out.append(HEADER)
        for t in trades:
            p, swap = f(t["pl"]), f(t["swap"])
            n = p + swap
            p_c = GREEN if p > 0 else (RED if p < 0 else "")
            n_c = GREEN if n > 0 else (RED if n < 0 else "")
            out.append(f"{t['ticket']:<11} {t['symbol']:<8} {t['side']:<5} "
                       f"{t['volume']:>6} {t['open']:>10} {t['cur']:>10} "
                       f"{p_c}{p:>+10.2f}{RESET} {swap:>+8.2f} {n_c}{n:>+10.2f}{RESET} "
                       f"{t['time']:>20}  {t['magic']:<10} {DIM}{t['comment']}{RESET}")

        out.append("-" * len(HEADER))
        n = len(trades)
        out.append(f"{BOLD}{n} position{'s' if n != 1 else ''}{RESET}   "
                   f"floating {pl_c}{floating:>+10.2f}{RESET}   "
                   f"net {net_c}{net:>+10.2f}{RESET}")
        return "\n".join(out)

def build_frame(monitors: dict[int, Monitor], once: bool = False) -> str:
    frames: list[str] = []
    for inst in (1, 2):
        m = monitors[inst]
        head, trades, mtime, status = m.load()
        if status != "verified":
            frames.append(m.identity_error_frame(status))
            m.prev_tickets, m.prev_pl = None, None
            m.prev_bal = m.prev_eq = None
            m.prev_mtime = 0.0
            m._seen = {}
        else:
            m.detect_changes(head, trades, mtime)
            frames.append(m.render(head, trades, mtime))
    return f"\n{SEP}\n".join(frames)

def check() -> int:
    print(f"{BOLD}monitor --check{RESET}\n")
    terms = scan_terminals()
    if not terms:
        print(f"  {DIM}no trades.csv found - no terminal with the SpotDump "
              f"EA is running{RESET}")
        return 1
    accs = read_accounts()
    for n in (1, 2):
        login = accs.get(n, {}).get("login", "?")
        found = False
        for t in terms:
            h = t["header"]
            if h.get("login") == login:
                found = True
                print(f"  account{n} ({login}) -> terminal at {t['root']}"
                      f"  server={h.get('server', '?')}")
        if not found:
            print(f"  account{n} ({login}) -> {RED}no terminal reports this login{RESET}")
    return 0

def setup2() -> int:
    if not setup_terminal2():
        return 1
    print(f"{BOLD}terminal2 ready:{RESET} {MT5_DIR2}")
    print(f"{DIM}It will auto-login account2 (acc.env) and auto-attach the "
          f"SpotDump EA when launched.{RESET}")
    return 0

def _wait_bridges(insts: tuple[int, ...], timeout: float) -> dict[int, bool]:
    res: dict[int, bool] = {i: False for i in insts}

    def w(inst: int) -> None:
        deadline = time.time() + timeout
        next_progress = time.time() + 15.0
        while time.time() < deadline:
            if feed_age(inst) < 5:
                res[inst] = True
                return
            if time.time() >= next_progress:
                log.info(f"  still waiting for terminal {inst} feed... "
                         f"{int(deadline - time.time())} s left")
                next_progress = time.time() + 15.0
            time.sleep(1)

    threads = [threading.Thread(target=w, args=(i,), daemon=True,
                                name=f"wait-bridge-{i}") for i in insts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return res

def run(once: bool, interval: float, restart: int | None,
        refresh: float = DEFAULT_REFRESH_S) -> int:
    log.info("MT5 DUAL ACCOUNT MONITOR starting - account1 + account2, one screen, strict identity")

    if not once:
        for inst in (1, 2):
            if inst == 2 and not (MT5_DIR2 / "terminal64.exe").exists():
                if not setup_terminal2():
                    return 1
            if restart == inst or restart == 0:
                install_script(inst)
                if not restart_terminal(inst):
                    return 1
            elif not term_running(inst):
                install_script(inst)
                if not ensure_terminal(inst):
                    return 1
            else:
                install_script(inst)
            if not any(p.exists() for p in compiled_paths(inst)):
                log.error(f"SpotDump.ex5 missing for terminal {inst} - compilation failed.")
                return 1

        log.info("waiting for the EA bridges (both terminals, 45 s max)...")
        ok = _wait_bridges((1, 2), timeout=45.0)
        dead = [i for i in (1, 2) if not ok[i]]
        if dead:
            for inst in dead:
                log.warning(f"terminal {inst} has no EA feed after 45 s - "
                            f"restarting it once (self-heal)")
                restart_terminal(inst)
            ok.update(_wait_bridges(tuple(dead), timeout=45.0))
        for inst in (1, 2):
            if not ok[inst]:
                log.error(f"bridge of terminal {inst} is not producing data - SpotDump EA is not attached.")
                log.error(f"Run:  python monitor.py --restart {inst}")
                print()
                print(f"{RED}terminal {inst} EA feed missing:{RESET}"
                      f" the EA is not writing trades.csv, or the terminal is not running.")
                print(f"  terminal {inst} exe: {(TERMINALS[inst]['dir'] / 'terminal64.exe').exists()}")
                print(f"  terminal {inst} running (pgrep): {term_running(inst)}")
                print(f"  terminal {inst} feed_age: {feed_age(inst):.1f} s")
                for p in compiled_paths(inst):
                    print(f"  {p}: exists={p.exists()}  mtime={p.stat().st_mtime if p.exists() else '-'}")
                for p in [TERMINALS[inst]['dir'] / 'MQL5' / 'Files' / f
                          for f in ('spots.csv', 'trades.csv', 'candles.csv')]:
                    print(f"  {p.name}: exists={p.exists()}  mtime={p.stat().st_mtime if p.exists() else '-'}")
                print()
                return 1

    monitors = {1: Monitor(1), 2: Monitor(2)}
    if once:
        print(build_frame(monitors))
        return 0
    try:
        _watch(monitors, interval, refresh)
    except KeyboardInterrupt:
        sys.stdout.write("\033[?25h\nbye!\n")
    finally:
        sys.stdout.write("\033[?25h\n")
    return 0

def _watch(monitors: dict[int, Monitor], interval: float,
           refresh: float = DEFAULT_REFRESH_S) -> None:
    """Poll at `interval`, repaint at most every `refresh` seconds.

    The poll and the repaint are deliberately decoupled.  A 10 Hz poll is
    enough for the EA bridge to notice a real feed drop within a second;
    repainting the same 40-line frame ten times a second only makes the
    terminal redraw pixels that did not change and reads as flicker.
    - `interval`: how often the feed is re-checked (bottom of this loop)
    - `refresh`: how often the screen is actually rewritten

    The sleep is split into small slices so it can be interrupted by a
    stdin/tty read and so the repaint cadence is wall-clock, not a
    busy-loop count: a 0.1 s frame rate plus a 0.5 s repaints to 5 s of
    stale pixels sitting in the scrollback when the last write lagged.
    """
    prev_lines: list[str] = []
    size = None
    last_paint = 0.0
    sys.stdout.write("\033[?25l")
    while True:
        frame = build_frame(monitors)
        now = time.monotonic()
        new_size = shutil.get_terminal_size((100, 40))
        resized = new_size != size
        if resized:
            # a resize leaves stale characters behind: repaint from scratch
            size, prev_lines = new_size, []
        lines = _layout(frame, new_size)
        if lines != prev_lines and (resized or now - last_paint >= refresh):
            body = "".join(_paint(lines, prev_lines))
            if body:
                # ONE write per repaint, inside synchronized output (DEC
                # 2026): supporting terminals apply the batch atomically, so
                # a frame is never visible half-drawn.  Others ignore it.
                sys.stdout.write("\033[?2026h" + body + "\033[?2026l")
                sys.stdout.flush()
            prev_lines = lines
            last_paint = now
        # sleep in small slices so the wall-clock repaint cadence below is
        # not inherited from a busy-loop count and the loop can answer a
        # tty read without being buried in the scheduler.
        deadline = now + interval
        while time.monotonic() < deadline:
            time.sleep(min(0.02, deadline - time.monotonic()))

def _layout(frame: str, size) -> list[str]:
    """Clip a frame to the window so nothing wraps or scrolls.

    A line wider than the terminal wraps, and a frame taller than the
    terminal makes the next absolute write scroll the screen - both shuffle
    every other line while you are looking at it.
    """
    cols = max(size.columns, 20)
    lines = [_fit(line, cols) for line in frame.split("\n")]
    rows = max(size.lines, 5)
    if len(lines) > rows:
        hidden = len(lines) - (rows - 1)
        marker = _fit(f"{DIM}... +{hidden} more line(s){RESET}", cols)
        lines = lines[:rows - 1] + [marker]
    return lines

_ANSI_RE = re.compile(r"\033\[[0-9;?]*[A-Za-z]")

def _fit(line: str, width: int) -> str:
    """Clip a coloured line to `width` visible columns, escapes intact."""
    if width <= 0:
        return ""
    out: list[str] = []
    visible = 0
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\033":
            m = _ANSI_RE.match(line, i)
            if m:
                out.append(m.group())
                i = m.end()
                continue
            i += 1
            continue
        if visible >= width:
            out.append(RESET)
            break
        out.append(ch)
        visible += 1
        i += 1
    return "".join(out)

def _paint(lines: list[str], prev: list[str]) -> list[str]:
    """Cursor-move to each line that changed and rewrite just that line.

    Repainting the whole frame ten times a second is what made the monitor
    flicker; a diff of the rendered text keeps the terminal still and cuts
    the bytes written to almost nothing while nothing is happening.
    """
    out: list[str] = [] if prev else ["\033[2J"]
    for i, line in enumerate(lines):
        if i < len(prev) and prev[i] == line:
            continue
        out.append(f"\033[{i + 1};1H{line}\033[K")
    if len(lines) < len(prev):
        out.append(f"\033[{len(lines) + 1};1H\033[J")
    return out

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Merged monitor for both MT5 accounts (one screen)")
    ap.add_argument("--once", action="store_true", help="single frame and exit")
    ap.add_argument("--check", action="store_true",
                    help="show which terminal reports which account")
    ap.add_argument("--setup2", action="store_true",
                    help="one-time: create the second MT5 install")
    ap.add_argument("--restart", type=int, choices=(0, 1, 2), metavar="N",
                    help="restart terminal N (0 = both) to re-attach the EA")
    ap.add_argument("--interval", type=float, default=0.1,
                    help="poll seconds (default 0.1)")
    ap.add_argument("--refresh", type=float, default=DEFAULT_REFRESH_S,
                    help="screen repaint seconds (default 0.5)")
    args = ap.parse_args()

    if sys.version_info < (3, 10):
        sys.exit("python 3.10+ required")
    if args.check:
        sys.exit(check())
    if args.setup2:
        sys.exit(setup2())
    sys.exit(run(args.once, args.interval, args.restart,
                 max(args.refresh, 0.05)))

if __name__ == "__main__":
    raise SystemExit(main())
