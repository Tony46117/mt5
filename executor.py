#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import threading
import time
import uuid
import datetime as dt
import os
import sys

from config import CONFIG, setup_logging

from pathlib import Path

from spot import exec_in_path, exec_out_path, feed_age, resolve_symbol, BOLD, DIM, RESET, GREEN, RED
import database as db

log = setup_logging(__name__)

# Durable record of every command handed to a terminal.  The EA deletes each
# exec_in.*.txt as it drains it, and exec_out.csv is overwritten by the EA's
# own reads, so without this line an order that appeared on the account left
# no evidence of which client sent it.  One append per command, no fsync, off
# the latency-critical write path.  Gitignored via *.log.
AUDIT_FILE = Path(__file__).with_name("exec_audit.log")
_AUDIT_LOCK = threading.Lock()

def _audit_command(inst: int, cid: str, parts: tuple[str, ...]) -> None:
    try:
        caller = sys._getframe(2).f_code.co_name
    except Exception:
        caller = "?"
    try:
        line = (f"{dt.datetime.now().isoformat(timespec='milliseconds')}\t"
                f"t{inst}\t{cid}\t{caller}\t"
                + "\t".join(str(p) for p in parts) + "\n")
        with _AUDIT_LOCK:
            with open(AUDIT_FILE, "a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        pass  # an audit failure must never block an order


# Magic is how an order proves it came from this bridge.  Magic 0 is never
# ours: a position carrying it is indistinguishable from one opened by a
# different terminal signed into the same account.  On 2026-11-30 a burst of
# 0.10-lot XAUUSD positions with magic=0 and no comment was initially blamed
# on the app; it could not be, and this guard exists so it never can be.
# Field index of the magic argument for each command that places an order.
_MAGIC_FIELD = {"OPEN": 6, "PENDING": 7}


def _check_magic(parts: tuple[str, ...]) -> None:
    """Refuse an order command whose magic is 0/blank before it reaches disk."""
    if not parts:
        return
    idx = _MAGIC_FIELD.get(str(parts[0]).upper())
    if idx is None:
        return
    if len(parts) <= idx:
        # Older callers omit the field entirely; the EA then applies its own
        # non-zero default (MAGIC_PY), so there is nothing unsafe to send.
        return
    raw = str(parts[idx]).strip()
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError(
            f"refusing {parts[0]} with magic {raw!r}: every order this app "
            f"sends must carry a non-zero bridge magic (777001..777004)")

# The EA consumes the pointer target AND drains every other pending
# exec_in.*.txt in the same pass, so re-pointing faster than that is pure
# syscall churn (3 calls every millisecond, per in-flight order).
EXEC_REASSERT_INTERVAL = 0.005
SCHEDULER_POLL_IDLE = 0.250
SCHEDULER_POLL_NEAR = 0.005
SCHEDULER_NEAR_WINDOW = 2.0
FIRE_SPIN_WINDOW = 0.020
STAGGER_MS = 0.0
MAX_FIRE_LATE = 120.0
# How often a due-but-not-yet-fireable schedule says so.  The loop polls at
# 4 Hz; repeating the same warning every poll drowned the log while a
# terminal was down for an hour.
HELD_LOG_EVERY_S = 30.0
FIRE_DEADLINE = 20.0
RETRY_DELAY_S = 0.5
RETRY_MAX = 3
# How long a fire waits for the broker book to confirm fills it was never
# told about.  Only ever spent when acks were lost, never on a clean batch.
RECONCILE_WAIT_S = 1.5
# How long a close waits for the broker to report the book empty before it
# counts as failed.  Observed fills on a slow live/demo server run 8-9 s
# (the EA journals "done in 8804 ms"), so a 5 s verify declared success a
# failure and re-sent CLOSEALL on positions that were already filling.
# The poll returns the instant the book empties, so a generous ceiling
# costs nothing when fills are fast.
CLOSE_VERIFY_TIMEOUT_S = float(os.getenv("MT5_CLOSE_VERIFY_TIMEOUT", "15"))
RETCODE_HINTS = {
    "10004": "requote", "10006": "rejected by broker", "10013": "invalid request",
    "10014": "invalid volume", "10015": "invalid price", "10016": "invalid stops",
    "10017": "trade disabled by broker (symbol/account)",
    "10018": "market closed", "10019": "not enough money",
    "10020": "price changed", "10021": "no quotes",
    "10026": "autotrading disabled by SERVER", "10027": "autotrading disabled by TERMINAL",
    "10028": "position locked", "10030": "unsupported filling mode",
    "10031": "no connection to broker",
}

def _explain(detail: str) -> str:
    for code, hint in RETCODE_HINTS.items():
        if code in detail and hint not in detail:
            return f"{detail} - {hint}"
    return detail
ALWAYS_ON_MARKERS = ("247", "BOOM", "CRASH", "JUMP", "VOLATILITY",
                      "RANGE BREAK", "STEP INDEX", "DERIV")

def is_always_on_symbol(pair: str) -> bool:
    p = (pair or "").upper()
    return any(m in p for m in ALWAYS_ON_MARKERS)
HORIZON_CACHE = 0.1
# Must exceed the longest command round-trip (FIRE_DEADLINE 20 s + book
# reconcile + retries - up to ~65 s): sweeping earlier deleted in-flight
# order files mid-fill and triggered a spurious terminal restart on slow
# live fills.  Fires run in their own threads now, so this sweep does run
# while a batch is still in the channel - the ceiling has to cover it.
EXEC_IN_TTL = 90.0
HEAL_COOLDOWN_S = 600.0
HEAL_BOOT_GRACE_S = 120.0
TRADING_DAYS = tuple(int(x) for x in
                     os.getenv("MT5_TRADING_DAYS", "0,1,2,3,4,5,6").split(",")
                     if x.strip()) or (0, 1, 2, 3, 4, 5, 6)

EXEC_NEXT_FILE = "exec_next.txt"

# A write command is flighted the instant its file is renamed into place and
# exec_next.txt points at it; the broker ack only confirms the fill.  Wait
# this long for that confirmation (a healthy EA round trip is ~1 ms), then
# return without blocking the caller on an ack that may never arrive.  The
# command is already in the terminal either way.  Read-only commands
# (PING/PROBE/HIST/MARGIN) still wait their full timeout: their whole purpose
# is the answer.
FAST_ACK_GRACE_S = float(os.getenv("MT5_FAST_ACK_GRACE", "0.25"))

class _OutReader:
    """Reader for the EA's exec_out.csv.

    The EA does NOT append in place: MQL5 cannot truncate, so AppendOut()
    rewrites exec_out.csv by deleting and recreating it - for EVERY result.
    A byte offset carried across that recreate points into a different
    file, and advancing it to a size that was only stat'd (the EA can be
    mid-write) dropped results entirely.  A dropped ack is never retried,
    so the caller sat out its whole timeout (8 s for one order, 20 s for a
    batch) while the position was already open - the "execution lag" that
    looked like a slow broker.

    Results are keyed by command id, so this watches (mtime, size, inode)
    and re-reads the WHOLE file whenever it changes.  AppendOut() drops its
    history past 4000 chars, so the file is a few KB at most: nothing can
    be skipped and re-reading can never double-count a fill.
    """

    __slots__ = ("path", "stamp")

    def __init__(self, path, offset: int = 0):
        # `offset` is accepted for call-site compatibility; results are
        # matched by command id, so there is nothing to skip past.
        self.path = path
        self.stamp = None

    def _stamp(self):
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def poll(self) -> list[bytes]:
        """Every line in the file, or [] when it has not changed."""
        stamp = self._stamp()
        if stamp is None or stamp == self.stamp:
            return []
        self.stamp = stamp
        return self.rescan()

    def rescan(self) -> list[bytes]:
        """Every line in the file, ignoring the previous read."""
        try:
            raw = self.path.read_bytes()
        except OSError:
            return []
        return [line for line in raw.split(b"\n") if line]

def _poll_sleep(elapsed: float) -> None:
    """Adaptive backoff for the exec poll loop.

    A flat 0.2 ms sleep is effectively a busy-wait: it burns a whole CPU
    core for the entire order round-trip and steals cycles from wine/MT5
    running on the same box.  Broker fills land in tens of milliseconds,
    so a tight first ~2 ms catches essentially everything, then we back
    off so the rest of the software stays responsive.
    """
    if elapsed < 0.002:
        time.sleep(0)
    elif elapsed < 0.05:
        time.sleep(0.0005)
    elif elapsed < 0.5:
        time.sleep(0.002)
    else:
        time.sleep(0.01)

def _current_exec_dir(inst: int):
    return exec_in_path(inst)

def _current_out_path(inst: int):
    return exec_out_path(inst)

_MKDIR_DONE: set = set()
_MKDIR_LOCK = threading.Lock()

def _ensure_files_dir(files_dir) -> None:
    key = str(files_dir)
    with _MKDIR_LOCK:
        if key in _MKDIR_DONE:
            return
    try:
        files_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise
    with _MKDIR_LOCK:
        _MKDIR_DONE.add(key)

# Read-only EA requests can wait for a response without blocking trades.  Keep
# them serialized with each other (HIST uses a shared hist.csv), and keep all
# other commands serialized to preserve order and avoid overlapping trades.
_READ_ONLY_COMMANDS = frozenset({"PING", "PROBE", "HIST", "MARGIN"})

class SendCommand:

    __slots__ = ('inst', 'lock', 'read_lock', 'timeout')

    def __init__(self, inst: int, timeout: float = 3.0):
        self.inst = inst
        self.timeout = timeout
        self.lock = threading.Lock()
        self.read_lock = threading.Lock()

    def _command_lock(self, commands):
        if all(parts and str(parts[0]).upper() in _READ_ONLY_COMMANDS
               for parts in commands):
            return self.read_lock
        return self.lock

    def _get_paths(self):
        files_dir = _current_exec_dir(self.inst)
        out_path = _current_out_path(self.inst)
        ptr_file = files_dir / EXEC_NEXT_FILE
        return files_dir, out_path, ptr_file

    @staticmethod
    def _parse_out(raw: bytes, want: str) -> tuple[str, str] | None:
        want_bytes = want.encode() + b"\t"
        found = None
        for line in reversed(raw.splitlines()):
            if line.startswith(want_bytes):
                parts = line.split(b"\t")
                if len(parts) >= 3:
                    found = (parts[1].decode(), parts[2].decode())
                    break
        return found

    def _write_cmd(self, files_dir, parts: tuple[str, ...]) -> tuple[str, Path]:
        _check_magic(parts)
        cid = uuid.uuid4().hex[:12]
        cmd_file = files_dir / f"exec_in.{cid}.txt"
        tmp_file = files_dir / f"exec_in.{cid}.tmp"
        line = ("\t".join((cid, *parts)) + "\n").encode("ascii")
        # NOTE: no O_SYNC - forcing an fsync on every order cost real
        # milliseconds of latency per trade.  Instead the command is built
        # under a .tmp name and RENAMED into place, which is atomic: the EA
        # drains every exec_in.*.txt it finds in one pass, so it must never
        # see a half-written one.  (.tmp does not match its *.txt glob.)
        fd = os.open(str(tmp_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        os.replace(tmp_file, cmd_file)
        _audit_command(self.inst, cid, parts)
        return cid, cmd_file

    def _await_result(self, cid: str, cmd_file, files_dir, out_path,
                      ptr_file, deadline: float,
                      diagnose: bool = True) -> tuple[bool | None, str]:
        t0 = time.monotonic()
        next_assert = 0.0
        ptr_tmp = files_dir / f"exec_next.{cid}.tmp"
        reader = _OutReader(out_path)
        try:
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now >= next_assert and cmd_file.exists():
                    try:
                        ptr_tmp.write_text(cmd_file.name, encoding="ascii")
                        ptr_tmp.rename(ptr_file)
                    except OSError:
                        ptr_tmp.unlink(missing_ok=True)
                    next_assert = now + EXEC_REASSERT_INTERVAL

                lines = reader.poll()
                if lines:
                    res = self._parse_out(b"\n".join(lines), cid)
                    if res is not None:
                        return res[0] == "OK", res[1]

                _poll_sleep(now - t0)
        finally:
            ptr_tmp.unlink(missing_ok=True)
        # Last look before declaring the terminal dead: our answer can land
        # in the same instant the deadline expires.
        res = self._parse_out(b"\n".join(reader.rescan()), cid)
        if res is not None:
            return res[0] == "OK", res[1]
        if not diagnose:
            # None means "no ack yet", NOT a rejection: the command file was
            # written and the EA was pointed at it before this wait began.
            return None, ""
        return self._not_responding(cid)

    def _not_responding(self, cid: str) -> tuple[bool, str]:
        return False, self._diagnose_unresponsive(cid)

    def _diagnose_unresponsive(self, cid: str) -> str:
        out_path = self._current_out_path()
        msg = [f"terminal {self.inst} not responding "
               f"(is the terminal running with the SpotDump EA attached?)"]
        if out_path.exists():
            try:
                with open(out_path, "rb") as fh:
                    try:
                        fh.seek(0, 2)
                        size = fh.tell()
                        fh.seek(max(0, size - 8192))
                    except OSError:
                        pass
                    raw = fh.read()
                if raw:
                    nuls = sum(1 for b in raw if b == 0)
                    ratio = nuls / len(raw)
                    if ratio > 0.5:
                        msg.append(f" -- exec_out.csv is corrupted "
                                   f"({nuls}/{len(raw)} bytes are NUL, "
                                   f"ratio {ratio:.0%}); "
                                   f"the EA may have crashed or written binary data")
                    ascii_lines = [l for l in raw.splitlines()
                                   if l and not l.startswith(b'\x00')]
                    if ascii_lines:
                        tail = b'\n'.join(ascii_lines[-3:]).decode('ascii', errors='replace')
                        msg.append(f" -- last readable lines in exec_out.csv:\n"
                                   f"    {tail.replace(chr(10), chr(10) + '    ')}")
            except OSError:
                pass
        try:
            from spot import read_accounts
            accs = read_accounts()
            login = accs.get(self.inst, {}).get('login', '?')
            if login and login != '?':
                from spot import pick_terminal, read_header, read_spots
                term = pick_terminal(login)
                if term:
                    head = read_header(term['trades_path'])
                    trade_allowed = head.get('account_trade_allowed', '1')
                    mql_allowed = head.get('mql_allowed', '1')
                    if trade_allowed == '0':
                        msg.append(" -- account_trade_allowed=0 "
                                   "(server blocked trading on this account)")
                    if mql_allowed == '0':
                        msg.append(" -- mql_allowed=0 "
                                   "(EA/automated trading blocked on this account)")
                    # If the error was "unknown symbol", list available symbols
                    spots = read_spots()
                    known = sorted(s for s, v in spots.items() if v[0])
                    if known:
                        msg.append(f" -- broker feed has {len(known)} symbols; "
                                   f"first 12: {', '.join(known[:12])}")
        except Exception:
            pass
        return ' '.join(msg)

    def _current_out_path(self) -> Path:
        return _current_out_path(self.inst)

    def send(self, *parts: str, timeout: float | None = None) -> tuple[bool, str]:
        to = self.timeout if timeout is None else timeout
        read_only = bool(parts) and str(parts[0]).upper() in _READ_ONLY_COMMANDS
        with self._command_lock((parts,)):
            files_dir, out_path, ptr_file = self._get_paths()
            try:
                _ensure_files_dir(files_dir)
            except OSError as exc:
                return False, f"terminal {self.inst} files dir unavailable: {exc}"
            try:
                cid, cmd_file = self._write_cmd(files_dir, parts)
            except OSError as exc:
                return False, f"cannot write command file: {exc}"
            # Point the EA at the file NOW.  Without this pointer the command
            # sits until the terminal's next timer tick - the exact lag a
            # "return immediately" patch introduced.  The pointer costs
            # microseconds and the EA consumes the file in the same pass.
            try:
                ptr_tmp = files_dir / f"exec_next.{cid}.tmp"
                ptr_tmp.write_text(cmd_file.name, encoding="ascii")
                ptr_tmp.replace(ptr_file)
            except OSError:
                pass
            if read_only:
                return self._await_result(cid, cmd_file, files_dir, out_path,
                                          ptr_file, time.monotonic() + to)
            # A write is already in the terminal; never wait out a lost ack.
            # A healthy ack still arrives in ~1 ms, so price/ticket come back
            # when the EA is answering.
            ok, detail = self._await_result(
                cid, cmd_file, files_dir, out_path, ptr_file,
                time.monotonic() + min(to, FAST_ACK_GRACE_S), diagnose=False)
        if ok is None:
            return True, "sent"
        return ok, detail

    @staticmethod
    def _match_lines(lines, queued, got) -> None:
        """Fold exec_out lines into `got`, matching each ack to its command."""
        for line in lines:
            parts = line.split(b"\t")
            if len(parts) < 3:
                continue
            done_cid = parts[0].decode(errors="replace")
            for i, (cid, _cf, _err) in enumerate(queued):
                if got[i] is None and cid == done_cid:
                    got[i] = (parts[1].decode() == "OK",
                              parts[2].decode(errors="replace"))
                    break

    def dispatch(self, *parts: str) -> tuple[bool, str]:
        """Hand a command to the EA and return without waiting for its ack.

        The EA drains every exec_in.*.txt in one pass, so a command is
        flighted the moment its file lands; the reply only confirms it.  A
        close must not sit on one broker's reply before the other terminal
        is even addressed - that is what made the red CLOSE bar look like it
        closed account 1 and then account 2.  Callers use the ack-free path
        when they verify the book right after (close.py does).
        """
        with self._command_lock((parts,)):
            files_dir, _out_path, ptr_file = self._get_paths()
            try:
                _ensure_files_dir(files_dir)
            except OSError as exc:
                return False, f"terminal {self.inst} files dir unavailable: {exc}"
            try:
                cid, cmd_file = self._write_cmd(files_dir, parts)
            except OSError as exc:
                return False, f"cannot write command file: {exc}"
            try:
                ptr_tmp = files_dir / f"exec_next.{cid}.tmp"
                ptr_tmp.write_text(cmd_file.name, encoding="ascii")
                ptr_tmp.replace(ptr_file)
            except OSError:
                pass
        return True, ""

    def send_batch(self, *commands: tuple[str, ...],
                   timeout: float | None = None,
                   grace: float | None = None) -> list[tuple[bool, str]]:
        """Write every command file, point the EA at the first, then wait.

        All files are in the channel before the first wait, so the whole
        basket is handed to the broker in one drain - batching is what makes
        it fast, not what makes it slow.  For order commands the ack wait is
        capped at `grace` (default FAST_ACK_GRACE_S); a missing ack means
        "flighted, not confirmed", never "rejected".  Read-only commands
        still wait their full timeout because their data is the answer.
        """
        results: list[tuple[bool, str]] = [(False, "no command")] * len(commands)
        if not commands:
            return results
        to = self.timeout if timeout is None else timeout
        read_only = all(parts and str(parts[0]).upper() in _READ_ONLY_COMMANDS
                        for parts in commands)
        if not read_only:
            cap = FAST_ACK_GRACE_S if grace is None else max(0.0, float(grace))
            to = min(to, cap)
        with self._command_lock(commands):
            files_dir, out_path, ptr_file = self._get_paths()
            try:
                _ensure_files_dir(files_dir)
            except OSError as exc:
                return ([(False, f"terminal {self.inst} files dir unavailable: {exc}")]
                        * len(commands))
            queued: list[tuple[str | None, object, OSError | None]] = []
            for parts in commands:
                try:
                    cid, cmd_file = self._write_cmd(files_dir, tuple(parts))
                    queued.append((cid, cmd_file, None))
                except OSError as exc:
                    queued.append((None, None, exc))

            deadline = time.monotonic() + to
            t0 = time.monotonic()
            next_assert = 0.0
            got: list[tuple[bool, str] | None] = [None] * len(queued)
            ptr_tmp = files_dir / f"exec_next.batch.{uuid.uuid4().hex[:6]}.tmp"
            reader = _OutReader(out_path)
            try:
                # Point at the first file even when the grace is zero: the
                # pointer is what makes the EA drain this pass, not the next.
                first = next((cf for _cid, cf, err in queued
                              if cf is not None and err is None), None)
                if first is not None:
                    try:
                        ptr_tmp.write_text(first.name, encoding="ascii")
                        ptr_tmp.replace(ptr_file)
                        next_assert = time.monotonic() + EXEC_REASSERT_INTERVAL
                    except OSError:
                        pass
                while time.monotonic() < deadline and any(r is None for r in got):
                    now = time.monotonic()
                    pending = [cf for (cid, cf, err), r in zip(queued, got)
                               if r is None and cf is not None and cf.exists()]
                    if pending and now >= next_assert:
                        try:
                            ptr_tmp.write_text(pending[0].name, encoding="ascii")
                            ptr_tmp.rename(ptr_file)
                        except OSError:
                            pass
                        next_assert = now + EXEC_REASSERT_INTERVAL

                    self._match_lines(reader.poll(), queued, got)
                    if not any(r is None for r in got):
                        break
                    _poll_sleep(time.monotonic() - t0)
            finally:
                ptr_tmp.unlink(missing_ok=True)
            if any(r is None for r in got):
                # Last look: an ack can land as the loop gives up.  Without
                # this, a lost read report made a filled batch look like a
                # dead terminal after the full timeout.
                self._match_lines(reader.rescan(), queued, got)

            for i, (cid, cf, err) in enumerate(queued):
                if got[i] is not None:
                    results[i] = got[i]
                elif err is not None:
                    results[i] = (False, f"cannot write command file: {err}")
                elif read_only:
                    results[i] = (False, self._diagnose_unresponsive(cid))
                else:
                    # The file is in the terminal; a missing ack is not a
                    # rejection.  The caller's book check decides the truth.
                    results[i] = (True, "sent")
        return results

    def dispatch_batch(self, *commands: tuple[str, ...],
                       timeout: float | None = None) -> list[tuple[bool, str]]:
        """Write a whole basket and return at once, with no ack wait."""
        return self.send_batch(*commands, timeout=timeout, grace=0.0)

    def open_trade(self, symbol: str, side: str, lot: float,
                   magic: int = 777001, comment: str = "py",
                   timeout: float | None = None) -> tuple[bool, str]:
        # Symbol case is significant (e.g. "Boom 1000 Index") - pass through
        # exactly as given, only stripping whitespace.
        mapped = resolve_symbol(symbol, self.inst)
        return self.send("OPEN", mapped, side.upper(), f"{lot:.2f}",
                         "0", "0", str(magic), comment, timeout=timeout)

    def open_pending(self, symbol: str, ptype: str, lot: float, price: float,
                     sl: float = 0.0, tp: float = 0.0,
                     magic: int = 777002, comment: str = "pend",
                     timeout: float | None = None) -> tuple[bool, str]:
        """Place a pending order: type is BUYLIMIT / BUYSTOP / SELLLIMIT /
        SELLSTOP and `price` is the trigger level.  `sl` and `tp` are the
        stop loss and take profit prices (0 = none).  The result detail is
        `price|order_ticket|volume`, same shape as a market fill."""
        mapped = resolve_symbol(symbol, self.inst)
        p = ptype.upper().replace(" ", "").replace("_", "")
        sl_s = (f"{sl:.8f}" if sl and sl > 0 else "0")
        tp_s = (f"{tp:.8f}" if tp and tp > 0 else "0")
        return self.send("PENDING", mapped, p, f"{lot:.2f}", f"{price:.8f}",
                         sl_s, tp_s, str(magic), comment, timeout=timeout)

    def close_position(self, ticket: str) -> tuple[bool, str]:
        return self.send("CLOSE", str(ticket))

    def close_all(self, symbol: str | None = None,
                  timeout: float | None = None) -> tuple[bool, str]:
        mapped = resolve_symbol(symbol, self.inst) if symbol else "ALL"
        return self.send("CLOSEALL", mapped, timeout=timeout)

    def ping(self) -> tuple[bool, str]:
        return self.send("PING", timeout=1.0)

CMD1 = SendCommand(1, timeout=CONFIG.exec_timeout_seconds)
CMD2 = SendCommand(2, timeout=CONFIG.exec_timeout_seconds)

def sender_for(account: int) -> SendCommand:
    return CMD1 if account == 1 else CMD2


def diagnose_terminal(inst: int) -> dict:
    """Return a structured diagnostic of why a terminal may not be responding."""
    from spot import (read_accounts, pick_terminal, read_header, read_spots,
                     term_running, feed_age, exec_out_path)
    accs = read_accounts()
    login = accs.get(inst, {}).get('login', '')
    result: dict = {
        'inst': inst,
        'login': login,
        'running': term_running(inst),
        'feed_age_s': feed_age(inst),
        'issues': [],
    }
    if not login or login in ('0', '?', ''):
        result['issues'].append('no login configured for this terminal')
        return result
    if not result['running']:
        result['issues'].append('terminal process is not running')
    if result['feed_age_s'] > 5:
        result['issues'].append(f"feed is stale ({result['feed_age_s']:.1f}s old)")
    term = pick_terminal(login)
    if term:
        head = read_header(term['trades_path'])
        trade_allowed = head.get('account_trade_allowed', '1')
        mql_allowed = head.get('mql_allowed', '1')
        if trade_allowed == '0':
            result['issues'].append(
                'account_trade_allowed=0: the MT5 server has blocked trading '
                'on this account (contact your broker)')
        if mql_allowed == '0':
            result['issues'].append(
                'mql_allowed=0: EA/automated trading is blocked on this account')
        if head.get('login') != login:
            result['issues'].append(
                f"EA reports login {head.get('login')!r} but session expects "
                f"{login!r} - account mismatch")
    fout = exec_out_path(inst)
    if fout.exists():
        try:
            raw = fout.read_bytes()
            if raw:
                nuls = sum(1 for b in raw if b == 0)
                if nuls / len(raw) > 0.5:
                    result['issues'].append(
                        f"exec_out.csv is corrupted "
                        f"({nuls}/{len(raw)} bytes are NUL, "
                        f"{nuls/len(raw):.0%})")
        except OSError:
            pass
    spots = read_spots()
    known = sorted(s for s, v in spots.items() if v[0])
    if known:
        result['known_symbols'] = known
    return result


def print_diagnosis(inst: int) -> None:
    d = diagnose_terminal(inst)
    print(f"\n{BOLD}TERMINAL {inst} DIAGNOSTIC{RESET}")
    print(f"  login: {d['login'] or '-'}")
    print(f"  running: {d['running']}")
    print(f"  feed_age: {d['feed_age_s']:.2f}s")
    if d['issues']:
        print(f"  ISSUES ({len(d['issues'])}):")
        for iss in d['issues']:
            print(f"    - {iss}")
    if 'known_symbols' in d:
        syms = d['known_symbols']
        print(f"  broker feed has {len(syms)} symbols; first 12: "
              f"{', '.join(syms[:12])}")
    else:
        print("  broker feed: no symbols available")
    print()

def _open_count(acc: int, pair: str | None) -> int | None:
    """Open positions for (acc, pair) right now, or None when unknown.

    None (identity mismatch / no feed) must NEVER read as "empty" - a
    close verified against a veil would declare victory while positions
    stand.  Callers keep waiting/retrying on None.
    """
    from spot import read_accounts, pick_terminal, read_header
    from monitor import read_positions
    login = read_accounts().get(acc, {}).get("login", "")
    term = pick_terminal(login) if login else None
    if not term:
        return None
    try:
        head = read_header(term["trades_path"])
    except Exception:
        return None
    if not head or head.get("login") != login:
        return None
    if pair in (None, "ALL"):
        try:
            return int(head.get("positions", 0))
        except (TypeError, ValueError):
            return None
    try:
        rows = read_positions(acc)
    except Exception:
        return None
    # The schedule stores the pair the user typed ("XAUUSD"); the broker may
    # trade a suffixed variant ("XAUUSD.Z") and MT5 reports the SUFFIXED name
    # in the book.  Matching the raw string alone read zero while positions
    # stood, which made a close "verify" as empty without closing anything.
    try:
        want = resolve_symbol(pair, acc)
    except Exception:
        want = pair
    names = {str(pair), str(want)}
    names_up = {n.upper() for n in names if n}
    return sum(1 for r in rows
               if r.get("symbol") in names
               or str(r.get("symbol", "")).upper() in names_up)

def _positions_empty(acc: int, pair: str | None,
                     timeout: float = CLOSE_VERIFY_TIMEOUT_S) -> bool:
    """Poll until the broker reports zero open positions (or timeout).

    The EA fans CLOSEALL out asynchronously, so the command ack only means
    "closes flighted" - this poll is the actual truth, and it costs one
    50 ms tick past the fills instead of serializing N blocking closes.
    """
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        n = _open_count(acc, pair)
        if n == 0:
            return True
        time.sleep(0.05)
    return _open_count(acc, pair) == 0

def _pending_count(acc: int, pair: str | None) -> int | None:
    """Open pending stop/limit orders for (acc, pair), or None when unknown.

    Same veil rule as _open_count: None is never "empty" - the red CLOSE
    bar must keep retrying while a StopExe straddle may still rest on the
    broker.  Orders the old EA never dumped (pre-v1.76) read as 0 once the
    file exists; a missing file with an unverified identity reads as None.
    """
    from spot import (read_accounts, pick_terminal, read_header,
                      read_pending_orders, resolve_symbol)
    login = read_accounts().get(acc, {}).get("login", "")
    term = pick_terminal(login) if login else None
    if not term:
        return None
    try:
        head = read_header(term["trades_path"])
    except Exception:
        return None
    if not head or head.get("login") != login:
        return None
    try:
        rows = read_pending_orders(acc)
    except Exception:
        return None
    if pair in (None, "ALL"):
        return len(rows)
    try:
        want = resolve_symbol(pair, acc)
    except Exception:
        want = pair
    wup = str(want or "").upper()
    return sum(1 for r in rows
               if r.get("symbol") == pair or r.get("symbol") == want
               or str(r.get("symbol", "")).upper() == wup)

def _book_empty(acc: int, pair: str | None,
                timeout: float = CLOSE_VERIFY_TIMEOUT_S) -> bool:
    """Poll until BOTH positions and pending stop/limit orders are gone.

    The red CLOSE bar deletes the StopExe straddle too, so verifying only
    the position book would declare victory while stops still rest on the
    broker.  Unknown (None) on either side never reads as empty.
    """
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        n = _open_count(acc, pair)
        m = _pending_count(acc, pair)
        if n == 0 and m == 0:
            return True
        time.sleep(0.02)
    return _open_count(acc, pair) == 0 and _pending_count(acc, pair) == 0

def _close_one(acc: int, pair: str, attempts: int = RETRY_MAX) -> tuple[bool, str]:
    ok, detail = False, ""
    for attempt in range(1, max(1, attempts) + 1):
        try:
            ok, detail = sender_for(acc).close_all(pair, timeout=8.0)
        except Exception as exc:
            detail = f"exception: {exc}"
        # The ack only proves the closes were flighted (async fan-out);
        # verify against the position book AND the pending-order book
        # (StopExe straddle) before claiming success.
        if _book_empty(acc, pair, timeout=CLOSE_VERIFY_TIMEOUT_S):
            if attempt > 1:
                log.info(f"close acc{acc} {pair}: verified empty on retry "
                         f"{attempt} - {detail}")
            return True, detail
        left_p = _open_count(acc, pair)
        left_o = _pending_count(acc, pair)
        if (left_p == 0 and (left_o or 0) > 0
                and "pend" not in detail.lower()
                and "delet" not in detail.lower()):
            # Old EA (pre-v1.76): positions are flat but it cannot delete
            # pendings - retrying the same command is pointless, fail fast
            # with the fix instead of burning 2 more 15 s verifies.
            detail = (f"{detail} - {left_o} pending stop/limit order(s) "
                      f"still on the broker (restart terminal {acc} to pick "
                      f"up the pending-aware EA, then CLOSE again)")
            log.error(f"close acc{acc} {pair} FAILED (old EA, no retry): "
                      f"{detail}")
            return False, detail
        if attempt < attempts:
            log.warning(f"close acc{acc} {pair} not empty after attempt "
                        f"{attempt} ({detail}) - positions={left_p} "
                        f"pendings={left_o} - "
                        f"retry {attempt + 1}/{attempts} in {RETRY_DELAY_S * 1000:.0f} ms")
            time.sleep(RETRY_DELAY_S)
    leftover = _pending_count(acc, pair)
    if leftover:
        detail = (f"{detail} - {leftover} pending stop/limit order(s) still "
                  f"on the broker (restart terminal {acc} to pick up EA "
                  f"v1.76, which deletes pendings on CLOSE)")
    log.error(f"close acc{acc} {pair} FAILED after {attempts} attempts: {detail}")
    return False, detail

def _restart_terminal_async(inst: int) -> None:
    def _worker():
        try:
            from spot import restart_terminal
            restart_terminal(inst)
        except Exception as exc:
            log.error(f"terminal {inst} restart failed: {exc}")
    threading.Thread(target=_worker, daemon=True,
                     name=f"restart-terminal-{inst}").start()

class FutureTradeScheduler(threading.Thread):

    __slots__ = ('stop_flag', '_closes', '_closes_lock',
                 '_hz_ts', '_hz_val', '_janitor_ts', '_heal_ts', '_boot_ts',
                 '_fires', '_fires_lock', '_held_ts')

    def __init__(self):
        super().__init__(daemon=True, name="future-trade-scheduler")
        self.stop_flag = threading.Event()
        self._hz_ts = 0.0
        self._hz_val: float | None = None
        # Keyed by schedule id: two schedules on the same account+symbol with
        # different close times must each arm their own close.  The old
        # account:pair key silently dropped every close but the earliest.
        # Values are (when, schedule id, account, pair).
        self._closes: dict[str, tuple[dt.datetime, int, int, str]] = {}
        self._closes_lock = threading.Lock()
        self._janitor_ts = 0.0
        self._heal_ts = {1: 0.0, 2: 0.0}
        self._boot_ts = time.monotonic()
        # In-flight fires, keyed by schedule id.  They are deliberately NOT
        # joined by the loop: see _fire_concurrently.
        self._fires: dict[int, threading.Thread] = {}
        self._fires_lock = threading.Lock()
        # Last time a "held" warning was logged, keyed by schedule id.
        self._held_ts: dict[int, float] = {}

    @staticmethod
    def _is_trading_day(dt_obj: dt.datetime) -> bool:
        return dt_obj.weekday() in TRADING_DAYS

    def _next_trading_day(self, dt_obj: dt.datetime) -> dt.datetime:
        while not self._is_trading_day(dt_obj):
            dt_obj += dt.timedelta(days=1)
        return dt_obj

    def _close_dt(self, sch: dict) -> dt.datetime:
        """End of the trade window for ONE fire of `sch`, in UTC.

        Anchored to the SCHEDULED fire, not to "now": a slot recovered
        after a restart keeps the window it was created with instead of
        getting a fresh one.  This is the raw end (no extension for
        weekends, no bump into the future), so it can also answer "has this
        window already closed?" for a slot that passed while we were off.
        """
        ch, cm, cs = int(sch["close_h"]), int(sch["close_m"]), int(sch["close_s"])
        base = self._fire_dt(sch) or dt.datetime.now(dt.timezone.utc)
        base_local = base.astimezone()
        close_local = base_local.replace(hour=ch, minute=cm, second=cs,
                                         microsecond=0)
        if close_local <= base_local:
            close_local += dt.timedelta(days=1)
        return close_local.astimezone(dt.timezone.utc)

    def _register_close(self, sch: dict) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        close = self._close_dt(sch)
        if close <= now:
            close = now + dt.timedelta(seconds=1)
        if not is_always_on_symbol(sch.get("pair", "")):
            close = self._next_trading_day(close)
        key = f"sch#{sch['id']}"
        with self._closes_lock:
            self._closes[key] = (close, int(sch["id"]), int(sch["account"]),
                                 sch.get("pair", ""))
        # Persisted too: if the software is shut before the close, the next
        # start still closes the basket instead of leaving it open.
        try:
            db.set_close_fire(sch["id"], close)
        except Exception as exc:
            log.warning(f"schedule #{sch['id']}: auto-close armed in memory "
                        f"only - could not persist it ({exc})")

    def _recover_pending_closes(self) -> None:
        """Re-arm every auto-close the database still owes (called on boot)."""
        try:
            rows = db.list_pending_closes()
        except Exception as exc:
            log.warning(f"auto-close recovery skipped: {exc}")
            return
        if not rows:
            return
        now = dt.datetime.now(dt.timezone.utc)
        for r in rows:
            when = self._parse_utc(r.get("close_fire"))
            if when is None:
                log.warning(f"schedule #{r.get('id')}: unparsable close_fire "
                            f"{r.get('close_fire')!r} - ignored")
                continue
            key = f"sch#{r['id']}"
            with self._closes_lock:
                self._closes[key] = (when, int(r["id"]), int(r["account"]),
                                     r.get("pair", ""))
            if when <= now:
                log.warning(f"schedule #{r['id']} acc{r['account']} "
                            f"{r.get('pair')}: auto-close was due "
                            f"{when.isoformat()} while the software was off "
                            f"- closing now")
            else:
                log.info(f"schedule #{r['id']} acc{r['account']} "
                         f"{r.get('pair')}: auto-close re-armed for "
                         f"{when.isoformat()}")

    def _due_closes(self) -> list[tuple[int, int, str]]:
        now = dt.datetime.now(dt.timezone.utc)
        due: list[tuple[int, int, str]] = []
        with self._closes_lock:
            for key, (when, sid, acc, pair) in list(self._closes.items()):
                if now >= when:
                    due.append((int(sid), int(acc), pair))
                    del self._closes[key]
        return due

    def _sweep_stale_exec_in(self) -> None:
        now_m = time.monotonic()
        if now_m - self._janitor_ts < 5.0:
            return
        self._janitor_ts = now_m
        try:
            pruned = db.prune_fired(24)
            if pruned:
                log.info(f"retention: pruned {pruned} fired rows older than 24 h")
            pruned = db.prune_inactive_schedules(1)
            if pruned:
                log.info(f"retention: pruned {pruned} inactive schedules older than 1 d")
        except Exception as exc:
            log.warning(f"retention prune failed (non-fatal): {exc}")
        cutoff = time.time() - EXEC_IN_TTL
        stalled: list[int] = []
        for inst in (1, 2):
            try:
                d = exec_in_path(inst)
                for p in d.glob("exec_in.*.txt"):
                    try:
                        if p.stat().st_mtime < cutoff:
                            p.unlink()
                            if now_m - self._boot_ts < HEAL_BOOT_GRACE_S:
                                log.info(f"terminal {inst}: purged pre-boot exec "
                                         f"command {p.name} (boot grace - "
                                         f"not a stall)")
                            else:
                                log.warning(f"terminal {inst}: swept stale exec "
                                            f"command {p.name}")
                                stalled.append(inst)
                    except OSError:
                        pass
            except OSError:
                pass
            # Check exec_out.csv for NUL corruption.  Only the recent tail
            # matters (same 8 KB window _diagnose_unresponsive uses): the
            # file grows all day, so a whole-file read gets slower every
            # hour, and ancient bytes say nothing about channel health now.
            try:
                out_path = exec_out_path(inst)
                if out_path.exists():
                    with open(out_path, "rb") as fh:
                        try:
                            fh.seek(0, 2)
                            size = fh.tell()
                            fh.seek(max(0, size - 8192))
                        except OSError:
                            pass
                        raw = fh.read()
                    if raw:
                        nuls = sum(1 for b in raw if b == 0)
                        if nuls / len(raw) > 0.5:
                            log.error(f"terminal {inst}: exec_out.csv is "
                                      f"corrupted ({nuls}/{len(raw)} bytes NUL) "
                                      f"- purging and restarting")
                            try:
                                out_path.unlink()
                            except OSError:
                                pass
                            for p in d.glob("exec_in.*.txt"):
                                try:
                                    p.unlink()
                                except OSError:
                                    pass
                            stalled.append(inst)
            except OSError:
                pass
        for inst in set(stalled):
            if (now_m - self._boot_ts < HEAL_BOOT_GRACE_S
                    or now_m - self._heal_ts.get(inst, 0.0) < HEAL_COOLDOWN_S):
                continue
            self._heal_ts[inst] = now_m
            log.error(f"terminal {inst} exec channel stalled/corrupted - "
                      f"auto-restarting it")
            _restart_terminal_async(inst)

    @staticmethod
    def _parse_utc(value) -> dt.datetime | None:
        if not value:
            return None
        if isinstance(value, str):
            try:
                value = dt.datetime.fromisoformat(value)
            except ValueError:
                return None
        if getattr(value, "tzinfo", None) is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value.astimezone(dt.timezone.utc)

    @classmethod
    def _fire_dt(cls, sch: dict) -> dt.datetime | None:
        return cls._parse_utc(sch.get("next_fire"))

    def _window_expired(self, sch: dict) -> bool:
        """Did this slot's whole trade window close while it was pending?"""
        nf = self._fire_dt(sch)
        if nf is None:
            return False
        now = dt.datetime.now(dt.timezone.utc)
        return ((now - nf).total_seconds() > MAX_FIRE_LATE
                and now >= self._close_dt(sch))

    def _claim(self, sch: dict) -> bool:
        nf = self._fire_dt(sch)
        now = dt.datetime.now(dt.timezone.utc)
        if nf is None:
            log.warning(f"schedule #{sch['id']} has unparsable next_fire "
                        f"{sch.get('next_fire')!r} - skipped (delete + recreate it)")
            return False
        if nf > now:
            return False
        late = (now - nf).total_seconds()
        if late > MAX_FIRE_LATE:
            # The slot passed while the software was not running (shut down,
            # crashed, restarting).  A stored schedule is a promise: fire it
            # on the next start as long as its own trade window - up to the
            # close time - is still open.  A window that already closed is
            # recorded as missed and retired instead of being dropped.
            close = self._close_dt(sch)
            weekend = (not self._is_trading_day(now)
                       and not is_always_on_symbol(sch.get("pair", "")))
            if now < close and not weekend:
                log.warning(f"schedule #{sch['id']} acc{sch.get('account')} "
                            f"{sch.get('pair')}: slot missed by {late:.0f}s "
                            f"while the software was off; its close window "
                            f"is still open until {close.isoformat()} - "
                            f"firing it now")
                return db.claim_schedule(sch["id"], sch["next_fire"])
            reason = ("its close time already passed" if now >= close
                      else "it is outside this pair's trading days")
            log.warning(f"schedule #{sch['id']} missed its slot by {late:.0f}s "
                        f"and {reason} - NOT fired late, marked missed")
            try:
                db.log_fired(sch["id"], sch["account"], sch.get("pair", ""),
                             sch.get("side", ""), sch["lot"], "missed", "",
                             False,
                             f"missed: slot passed {late:.0f}s before the "
                             f"software was running and {reason} - nothing "
                             f"opened")
            except Exception as exc:
                log.warning(f"schedule #{sch['id']}: could not log the miss: "
                            f"{exc}")
            db.deactivate(sch["id"])
            return False
        return db.claim_schedule(sch["id"], sch["next_fire"])

    def _process_due(self, sch: dict) -> None:
        if self._claim(sch):
            self._fire(sch)

    @staticmethod
    def _terminal_ready(acc: int) -> tuple[bool, str]:
        """Is terminal `acc` up and fed enough to take a scheduled fire?

        Checked BEFORE claiming a slot so a reboot/boot window does not eat
        one-shot schedules: unready terminals leave the slot for the next
        loop iteration (still bounded by MAX_FIRE_LATE).
        """
        try:
            from spot import term_running, feed_age
            if not term_running(acc):
                return False, "terminal not running"
            if feed_age(acc) > 30.0:
                return False, "feed stale"
        except Exception as exc:
            return False, f"readiness check failed: {exc}"
        return True, ""

    def _fire(self, sch: dict) -> None:
        if (not self._is_trading_day(dt.datetime.now(dt.timezone.utc))
                and not is_always_on_symbol(sch.get("pair", ""))):
            log.info(f"schedule #{sch['id']} skipped - not a trading day "
                     f"for {sch.get('pair')}")
            try:
                db.log_fired(sch["id"], sch["account"], sch.get("pair", ""),
                             sch.get("side", ""), sch["lot"], "skip", "",
                             False, "skipped - not a trading day for this "
                                    "pair (weekend guard; MT5_TRADING_DAYS "
                                    "overrides)")
            except Exception as exc:
                log.warning(f"schedule #{sch['id']}: could not log the "
                            f"trading-day skip: {exc}")
            return
        opened = {"ok": 0}
        try:
            self._fire_inner(sch, opened)
        except Exception as exc:
            if opened["ok"] > 0:
                log.error(f"schedule #{sch['id']} fire crashed AFTER "
                          f"{opened['ok']} opens ({exc}) - slot consumed, "
                          f"NOT re-fired (duplicates)")
                try:
                    self._register_close(sch)
                except Exception:
                    log.error(f"schedule #{sch['id']}: could not arm the "
                              f"auto-close after the crash")
            else:
                log.error(f"schedule #{sch['id']} fire crashed before any "
                          f"open ({exc}) - slot consumed (no retries)")
        db.deactivate(sch["id"])

    def _fire_inner(self, sch: dict, opened: dict | None = None) -> None:
        acc = sch["account"]
        pair, side, lot = sch["pair"], sch["side"], sch["lot"]
        n = max(1, int(sch["n_positions"]))
        cmd = sender_for(acc)
        # same broker-symbol mapping as every other order path
        # Broker-exact symbol on this terminal (exact feed hit, suffix,
        # unique variant, else passthrough - see spot.resolve_symbol).
        # Case is significant ("Boom 1000 Index") - never uppercase.
        mapped = resolve_symbol(pair, acc)
        try:
            from spot import read_spots
            spots = read_spots()
            if mapped not in spots or not spots[mapped][0]:
                log.warning(f"schedule #{sch['id']} acc{acc} {pair}: no live "
                            f"quote for {mapped} - firing anyway, the broker "
                            f"decides (manual orders would reject here)")
        except Exception as exc:
            log.warning(f"schedule #{sch['id']}: quote pre-check failed: {exc}")

        # Pre-flight: broker-disabled symbol?  HFM keeps unsuffixed base
        # pairs quoted but DISABLED (trade_mode=0) while only the .Z
        # variants trade - firing those burns retries into retcode 10017
        # (observed 2026-10-13 x15).  Never fire what the broker forbids.
        try:
            import broker_prober as _bp
            _rep = _bp.get_prober().report()["terminals"].get(str(acc), {})
            _info = _rep.get(mapped)
            if _info is None:
                for _k, _v in _rep.items():
                    if str(_k).upper() == str(mapped).upper():
                        _info = _v
                        break
            if _info is not None and int(_info.get("trade_mode", 4)) == 0:
                reason = (f"{mapped} is DISABLED by the broker "
                          f"(trade_mode=0, retcode 10017)")
                log.error(f"schedule #{sch['id']} acc{acc} {pair}: NOT firing "
                          f"- {reason}")
                db.log_fired(sch["id"], acc, pair, side, lot, "open",
                             "", False, f"blocked: {reason}", ms=0.0)
                return
        except Exception as exc:
            log.debug(f"schedule #{sch['id']}: disabled-symbol check failed: {exc}")

        # Pre-flight: check account trading permission from the EA header
        try:
            from spot import read_accounts, pick_terminal, read_header
            accs = read_accounts()
            login = accs.get(acc, {}).get('login', '')
            if login:
                term = pick_terminal(login)
                if term:
                    head = read_header(term['trades_path'])
                    trade_allowed = head.get('account_trade_allowed', '1')
                    mql_allowed = head.get('mql_allowed', '1')
                    if trade_allowed == '0' or mql_allowed == '0':
                        reason = ("account_trade_allowed=0 (server blocked)"
                                  if trade_allowed == '0'
                                  else "mql_allowed=0 (EA trading blocked)")
                        log.error(f"schedule #{sch['id']} acc{acc} {pair}: "
                                  f"NOT firing - {reason}")
                        db.log_fired(sch["id"], acc, pair, side, lot, "open",
                                     "", False, f"blocked: {reason}", ms=0.0)
                        return
        except Exception as exc:
            log.warning(f"schedule #{sch['id']}: pre-flight permission check failed: {exc}")

        commands = [("OPEN", mapped, side, f"{lot:.2f}", "0", "0",
                     str(777000 + acc), f"sch#{sch['id']}")
                    for _ in range(n)]
        # Position count BEFORE the batch.  The retry loop and the tally below
        # compare against it, so a fill whose ack never arrived still counts
        # as opened - execution must never depend on every ack coming back.
        before = _open_count(acc, pair)
        # Retry loop: transient broker rejects (requote/price changed/no
        # quotes) get a 500 ms retry; partial fills are never retried (that
        # would duplicate positions).  Total loss still deactivates the slot.
        results: list[tuple[bool, str]] = []
        fire_ms = 0.0
        recovered = 0
        for attempt in range(1, max(1, RETRY_MAX) + 1):
            t0 = time.perf_counter()
            results = list(cmd.send_batch(*commands, timeout=FIRE_DEADLINE))
            fire_ms = (time.perf_counter() - t0) * 1000.0
            ok_cnt = sum(1 for ok, _ in results if ok)
            if ok_cnt > 0 or attempt >= max(1, RETRY_MAX):
                break
            silent = sum(1 for ok, detail in results
                         if not ok and "retcode" not in str(detail).lower())
            if silent:
                # No ack is NOT "no fill": the EA answers asynchronously and
                # a result can be lost while the position itself stands.  Ask
                # the broker book, and only re-send when it is still flat -
                # a blind retry would double the basket.
                recovered = self._opened_since(acc, pair, before, n)
                if recovered:
                    log.warning(
                        f"schedule #{sch['id']} acc{acc} {pair}: "
                        f"{silent}/{len(results)} open ack(s) lost, but the "
                        f"position book shows {recovered} new position(s) - "
                        f"counting them instead of re-sending")
                    break
            first = results[0][1] if results else ""
            log.warning(f"schedule #{sch['id']} acc{acc} {pair}: open attempt "
                        f"{attempt}/{RETRY_MAX} failed ({first}) - retry in "
                        f"{RETRY_DELAY_S * 1000:.0f} ms")
            time.sleep(RETRY_DELAY_S)

        ok_cnt = 0
        blocked_10027 = 0
        for ok, detail in results:
            ticket = detail.split("|")[1] if ok and "|" in detail else ""
            db.log_fired(sch["id"], acc, pair, side, lot, "open",
                         ticket, ok, _explain(detail), ms=fire_ms)
            if ok:
                ok_cnt += 1
                if opened is not None:
                    opened["ok"] = ok_cnt
            elif "10027" in detail:
                blocked_10027 += 1

        # The book already counts the acked fills, so it replaces (never adds
        # to) the ack tally when it saw more.  That is what makes a 4-of-5
        # fill - or a whole batch on a margin mismatch - a success path.
        if recovered > ok_cnt:
            ok_cnt = recovered
            if opened is not None:
                opened["ok"] = ok_cnt
            db.log_fired(sch["id"], acc, pair, side, lot, "open", "", True,
                         f"book-verified: {recovered}/{n} position(s) open "
                         f"although only {sum(1 for ok, _ in results if ok)} "
                         f"ack(s) arrived", ms=fire_ms)

        if blocked_10027 >= 2:
            log.error(f"schedule #{sch['id']}: terminal {acc} has "
                      f"ALGO TRADING OFF (10027) - restarting it")
            _restart_terminal_async(acc)

        if ok_cnt > 0:
            # Any opened position arms the close - 1 of 5 arms it just like
            # 5 of 5.  A short basket is a normal outcome, not a failure.
            self._register_close(sch)
        else:
            log.info(f"schedule #{sch['id']} acc{acc} {pair}: no position "
                     f"opened (broker book and acks agree) - auto-close not "
                     f"armed")
        partial = " - partial fill accepted" if 0 < ok_cnt < n else ""
        log.info(f"schedule #{sch['id']} acc{acc} {pair} {side} {lot} x{n}: "
                 f"{ok_cnt}/{n} opened in {fire_ms:.1f} ms{partial}")
        return results

    @staticmethod
    def _opened_since(acc: int, pair: str, before: int | None,
                      want: int, timeout: float | None = None) -> int:
        """New positions in the broker book since `before`, or 0.

        The EA reports each fill asynchronously, so the result for an order
        can be lost (deadline, restarted EA, discarded file) while the
        position itself is live.  The book is the truth in that case.
        Returns 0 when the count is UNKNOWN (no feed, identity mismatch): an
        unreadable book never counts as a fill.
        """
        if before is None or want <= 0:
            return 0
        deadline = time.monotonic() + max(0.0, RECONCILE_WAIT_S
                                           if timeout is None else timeout)
        while True:
            now_n = _open_count(acc, pair)
            if now_n is not None and now_n > before:
                return min(int(want), int(now_n - before))
            if time.monotonic() >= deadline:
                return 0
            time.sleep(0.05)

    def _fire_concurrently(self, schedules: list[dict]) -> None:
        """Dispatch every claimed slot in its own thread and return at once.

        Firing is asynchronous by nature: a batch can sit in the broker for
        seconds.  The loop that owns the closes and the remaining slots must
        never wait for it, so this does not join.  Different accounts write
        to different terminals and genuinely overlap; schedules on the same
        account serialize on that channel's lock.  A slow or failing fire on
        one account therefore cannot delay or cancel another one.
        """
        with self._fires_lock:
            for sid, thread in list(self._fires.items()):
                if not thread.is_alive():
                    del self._fires[sid]
        for sch in schedules:
            thread = threading.Thread(target=self._fire, args=(sch,),
                                      daemon=True, name=f"fire-{sch['id']}")
            with self._fires_lock:
                self._fires[sch["id"]] = thread
            thread.start()
            log.info(f"schedule #{sch['id']} acc{sch.get('account')} "
                     f"{sch.get('pair')} dispatched (fire thread "
                     f"{thread.name})")

    def _close_concurrently(self, due: list[tuple[int, int, str]]) -> None:
        for sid, acc, pair in due:
            threading.Thread(target=self._close_then_clear,
                             args=(sid, acc, pair), daemon=True,
                             name=f"close-{acc}-{pair}").start()

    def _close_then_clear(self, sid: int, acc: int, pair: str) -> None:
        """Close the basket, then forget the persisted deadline.

        A failed close keeps its deadline in the database so the next start
        retries it (positions must never be left open because a close ran
        into a dead terminal).
        """
        ok, detail = _close_one(acc, pair)
        if not ok:
            log.error(f"schedule #{sid} auto-close failed for acc{acc} {pair}: "
                      f"{detail} - deadline kept, the next start retries it")
            return
        try:
            db.clear_close_fire(sid)
        except Exception as exc:
            log.warning(f"schedule #{sid}: closed, but could not clear the "
                        f"stored auto-close deadline ({exc})")

    def _nearest_fire_seconds(self) -> float | None:
        now_m = time.monotonic()
        if now_m - self._hz_ts < HORIZON_CACHE:
            return self._hz_val
        val = self._nearest_fire_seconds_uncached()
        self._hz_ts, self._hz_val = now_m, val
        return val

    def _nearest_fire_seconds_uncached(self) -> float | None:
        try:
            rows = db.list_future_trades(active_only=True)
        except Exception:
            return None
        now = dt.datetime.now(dt.timezone.utc)
        best: float | None = None
        for r in rows:
            nf = r.get("next_fire")
            if not nf:
                continue
            if isinstance(nf, str):
                try:
                    nf = dt.datetime.fromisoformat(nf)
                except ValueError:
                    continue
            if getattr(nf, "tzinfo", None) is None:
                nf = nf.replace(tzinfo=dt.timezone.utc)
            d = (nf - now).total_seconds()
            if d >= 0 and (best is None or d < best):
                best = d
        return best

    def run(self) -> None:
        log.info(f"future-trade scheduler running "
                 f"(idle {SCHEDULER_POLL_IDLE * 1000:.0f} ms, "
                 f"fine {SCHEDULER_POLL_NEAR * 1000:.0f} ms inside "
                 f"{SCHEDULER_NEAR_WINDOW:.0f} s, spin {FIRE_SPIN_WINDOW * 1000:.0f} ms, "
                 f"{STAGGER_MS * 1000:.1f} ms stagger)")
        # Stored schedules are already visible to the loop below; re-arm the
        # auto-closes that were owed when the software last stopped.
        self._recover_pending_closes()
        while not self.stop_flag.is_set():
            try:
                due_closes = self._due_closes()
                if due_closes:
                    self._close_concurrently(due_closes)

                claimed: list[dict] = []
                for sch in db.due_schedules():
                    ready, why = self._terminal_ready(int(sch.get("account", 0)))
                    if not ready:
                        # Never fire into an unready terminal - but do not
                        # keep a slot whose window has closed alive forever
                        # either; _claim retires it as missed (it cannot take
                        # the recover path once the window is past).
                        if self._window_expired(sch):
                            self._claim(sch)
                            continue
                        sid = int(sch["id"])
                        now_m = time.monotonic()
                        if now_m - self._held_ts.get(sid, 0.0) >= HELD_LOG_EVERY_S:
                            self._held_ts[sid] = now_m
                            log.warning(f"schedule #{sid} due but {why} - "
                                        f"slot held for retry until its close "
                                        f"time or the terminal recovers")
                        continue
                    if self._claim(sch):
                        claimed.append(sch)
                if claimed:
                    self._fire_concurrently(claimed)

                self._sweep_stale_exec_in()

                nearest = self._nearest_fire_seconds()
                if nearest is None:
                    sleep = SCHEDULER_POLL_IDLE
                elif nearest <= SCHEDULER_NEAR_WINDOW:
                    if nearest <= FIRE_SPIN_WINDOW:
                        val = self._nearest_fire_seconds_uncached()
                        if val is not None and val <= FIRE_SPIN_WINDOW:
                            target = time.time() + max(0.0, val)
                            # SLEEP until the last ~2 ms, then spin.  A full
                            # busy-wait for the whole spin window pegged a
                            # CPU core right before every fire - exactly when
                            # the broker round-trip needs that CPU.
                            while not self.stop_flag.is_set():
                                left = target - time.time()
                                if left <= 0.002:
                                    break
                                time.sleep(min(max(left - 0.002, 0.0), 0.005))
                            while (not self.stop_flag.is_set()
                                   and time.time() < target):
                                time.sleep(0)
                        sleep = 0.0
                    else:
                        sleep = SCHEDULER_POLL_NEAR
                else:
                    sleep = min(SCHEDULER_POLL_IDLE,
                                max(SCHEDULER_POLL_NEAR, nearest / 8))
            except Exception as exc:
                log.error(f"executor error: {exc}")
                sleep = 0.5
            if sleep > 0:
                self.stop_flag.wait(sleep)

def start_scheduler() -> FutureTradeScheduler:
    global _scheduler_instance
    if _scheduler_instance and _scheduler_instance.is_alive():
        return _scheduler_instance
    sch = FutureTradeScheduler()
    sch.start()
    _scheduler_instance = sch
    return sch

def stop_scheduler() -> None:
    global _scheduler_instance
    if _scheduler_instance:
        _scheduler_instance.stop_flag.set()
        _scheduler_instance.join(timeout=2.0)
        _scheduler_instance = None

_scheduler_instance: FutureTradeScheduler | None = None


def main() -> int:
    ap = argparse.ArgumentParser(description="manual / debug CLI for the MT5 bridge")
    ap.add_argument("--ping", action="store_true",
                    help="ping both terminals and show feed age")
    ap.add_argument("--open", nargs=4, metavar=("ACC", "PAIR", "SIDE", "LOT"),
                    help="open a trade: acc pair side lot")
    ap.add_argument("--closeall", nargs=2, metavar=("ACC", "PAIR"),
                    help="close all positions for acc (pair or ALL)")
    ap.add_argument("--status", action="store_true", help="show schedule + fired log")
    args = ap.parse_args()

    if args.ping:
        for acc in (1, 2):
            ok, detail = sender_for(acc).ping()
            feed = feed_age(acc)
            print(f"terminal {acc}: {'OK' if ok else 'FAIL'} ({detail})"
                  f"  feed {feed:.1f}s")
        print()
        for acc in (1, 2):
            print_diagnosis(acc)
        return 0

    if args.open:
        acc, pair, side, lot = args.open
        ok, detail = sender_for(int(acc)).open_trade(pair, side, float(lot))
        print(f"{'OK' if ok else 'FAIL'}: {detail}")
        return 0 if ok else 1

    if args.closeall:
        acc, pair = args.closeall
        ok, detail = sender_for(int(acc)).close_all(None if pair.upper() == "ALL" else pair)
        print(f"{'OK' if ok else 'FAIL'}: {detail}")
        return 0 if ok else 1

    if args.status:
        scheds = db.list_future_trades()
        fired = db.list_fired(20)
        print(f"{BOLD}SCHEDULED TRADES{RESET} ({len(scheds)})")
        for s in scheds:
            active = f"{GREEN}active{RESET}" if s.get("active", 1) else f"{RED}off{RESET}"
            print(f"  #{s['id']:<3} acc{s['account']} {s['pair']:<7} {s['side']:<4} "
                  f"{s['lot']} x{s['n_positions']}  exec {s['exec_h']:02d}:{s['exec_m']:02d}:{s['exec_s']:02d}"
                  f"  close {s['close_h']:02d}:{s['close_m']:02d}:{s['close_s']:02d}  "
                  f"{active}  next {s['next_fire']}")
        print(f"\n{BOLD}FIRED LOG{RESET} (last 20)")
        for r in fired:
            mark = f"{GREEN}OK{RESET}" if r["ok"] else f"{RED}ERR{RESET}"
            print(f"  {r['at']}  acc{r['account']} {r['kind']:<5} {r['pair']:<7} "
                  f"{r['side']:<4} {r['lot']}  {mark} {DIM}{r['detail']}{RESET}")
        if not scheds and not fired:
            print(f"  {DIM}nothing scheduled yet{RESET}")
        return 0

    ap.print_help()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
