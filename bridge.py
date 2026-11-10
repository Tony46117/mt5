#!/usr/bin/env python3.12

from __future__ import annotations

import argparse
import sys
import time
import datetime as dt
import threading

from config import CONFIG, setup_logging

from spot import (
    BOLD, DIM, RESET, GREEN, RED, YELLOW,
    TERMINALS, MT5_DIR2, read_accounts, read_header, scan_terminals,
    term_running, launch_terminal, restart_terminal, stop_terminal,
    setup_terminal2, install_script, feed_age, scrub_start_cfg,
    ensure_autotrading, pick_terminal, restart_in_progress,
)
import session
import accounts as known_accounts

log = setup_logging(__name__)

GRACE_S = CONFIG.bridge_grace_seconds
STALE_S = CONFIG.bridge_stale_seconds
COOLDOWN_S = CONFIG.bridge_cooldown_seconds
MAX_EVENTS = 10
RELAUNCH_COOLDOWN_S = 10.0

POLL_FAST = 1.0
POLL_NORMAL = 3.0
POLL_SLOW = 5.0

now_ts = lambda: dt.datetime.now().strftime("%H:%M:%S")

def _session_accounts() -> dict[int, dict[str, str]]:
    accs = read_accounts()
    for inst, a in list(accs.items()):
        lg = str(a.get("login", "")).strip()
        if lg in ("", "0", "?", "LOGIN"):
            accs[inst] = {k: v for k, v in a.items() if k != "login"}
    return accs

LOGIN_VERIFY_TIMEOUT_S = 90.0
SCRUB_AFTER_LIVE_S = 8.0
SYNC_DEAD_S = 45.0
# A terminal that is freshly booted but not yet logged in (login 0, no
# currency) is usually still STARTING, not broken: cold wine boots need
# 60-90 s+ (EA attach, history sync, 20 s+ broker network scan) before the
# first authorization.  Restarting it at 45 s murders healthy boots in a
# kill-restart loop that looks exactly like "login takes forever".
SYNC_HEAL_GRACE_S = 120.0
# After the session file changes, an intentional login is in flight and the
# terminal is restarting.  trades.csv still holds the PREVIOUS account for a
# while, so following it here would adopt the old account back and undo the
# login.  Stay hands-off for this long after any session change.
ADOPT_QUIET_S = 150.0

# A terminal this fresh is already serving orders/quotes: adopt it instead
# of rebooting.  A cold wine + MT5 boot costs 40-90 s and turns ALGO OFF on
# the way (the toolbar state is only restored as the terminal comes up), so
# "already live" is always the fast and safe path.
ADOPT_FEED_S = 5.0


def _own_header(inst: int) -> dict:
    try:
        return read_header(TERMINALS[inst]["dir"] / "MQL5" / "Files"
                           / "trades.csv")
    except Exception:
        return {}


def _adoptable(inst: int, expected: str) -> bool:
    """Running with a live EA feed AND already on the intended login?"""
    if not expected:
        return False
    try:
        if not term_running(inst, max_age=0):
            return False
        if feed_age(inst) >= ADOPT_FEED_S:
            return False
        return str(_own_header(inst).get("login", "")) == expected
    except Exception:
        return False


def wait_for_login_feed(inst: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if term_running(inst) and feed_age(inst) < 5.0:
            return True
        # 0.1 s: the old 0.5 s poll added up to half a second of pure
        # latency to every login verify (and to each boot's "ready" print)
        time.sleep(0.1)
    return False

def verify_login(inst: int) -> tuple[bool, str, str]:
    expected = session.expected_login(inst)
    got = header_for(inst).get("login", "")
    return (bool(got) and got == expected, got, expected)

def login_and_boot() -> tuple[bool, list[int]]:
    launched: list[int] = []
    st_last_start: dict[int, float] = {}

    if not (MT5_DIR2 / "terminal64.exe").exists():
        print("terminal 2 install missing - creating it (one-time copy)...")
        if not setup_terminal2():
            print(f"{RED}could not create terminal 2 install{RESET}")
            return False, launched

    if not session.is_logged_in():
        print(f"{RED}no stored session (session.json) - seed one with: "
              f"python session.py --seed{RESET}")
        return False, launched
    accs = session.load()
    for inst in (1, 2):
        a = accs.get(inst, {})
        print(f"  terminal {inst}: login={a.get('login', '-')} "
              f"server={a.get('server', '-')}")

    boot_res: dict[int, bool] = {}

    def boot_one(inst: int) -> None:
        try:
            if not (TERMINALS[inst]["dir"] / "terminal64.exe").exists():
                print(f"{RED}terminal {inst} executable missing{RESET}")
                boot_res[inst] = False
                return
            expected = str(accs.get(inst, {}).get("login", "")).strip()
            if _adoptable(inst, expected):
                # Already logged in with a live EA feed: no stop, no launch,
                # no login verify wait.  ALGO ON is set for the next cold
                # boot; a freshly compiled EA still needs one reload (MT5
                # keeps the old .ex5 in memory), and only that reload pays
                # the boot cost.
                if install_script(inst):
                    print(f"  terminal {inst}: EA source changed - reloading "
                          f"the terminal to load it")
                else:
                    ensure_autotrading(inst)
                    print(f"  terminal {inst} already live as {expected} - "
                          f"adopted (ALGO ON, no reboot)")
                    boot_res[inst] = True
                    return
            if term_running(inst):
                print(f"  terminal {inst} is running - stopping it for a clean boot...")
                stop_terminal(inst)
            install_script(inst)
            ensure_autotrading(inst)
            # Boot with the session credentials explicitly.  A bare
            # launch_terminal(inst) re-read the session inside the launch,
            # and if the session had drifted (or the profile's last-used
            # account differed) the cold boot landed on the wrong login.
            blk = dict(accs.get(inst) or {})
            launch_terminal(inst,
                            login_block=blk if blk.get("login") else None)
            st_last_start[inst] = time.monotonic()
            launched.append(inst)
            boot_res[inst] = True
        except Exception as exc:
            print(f"{RED}terminal {inst} boot failed: {exc}{RESET}")
            boot_res[inst] = False

    print("booting both terminals CONCURRENTLY into the stored accounts (ALGO ON)...")
    threads = [threading.Thread(target=boot_one, args=(i,), daemon=True,
                                name=f"boot-{i}") for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if not all(boot_res.get(i, False) for i in (1, 2)):
        return False, launched

    accs = session.load()
    for inst in (1, 2):
        a = accs.get(inst, {})
        print(f"  terminal {inst}: login={a.get('login', '-')} server={a.get('server', '-')}")

    verify_res: dict[int, bool] = {}

    def verify_one(inst: int) -> None:
        expected = str(accs.get(inst, {}).get("login", "")).strip()
        if not wait_for_login_feed(inst, LOGIN_VERIFY_TIMEOUT_S):
            # No EA feed.  The journal can still prove MT5 logged in: some
            # servers (CXMDirect-Live) authorize and sync while delivering no
            # bars/ticks, so the chart never starts the EA.  That is not a
            # login failure and no reboot can fix it, so never relaunch for it.
            try:
                from spot import last_auth_success
                proof = bool(expected) and bool(
                    last_auth_success(inst, expected, time.time() - 600.0))
            except Exception:
                proof = False
            if proof:
                scrub_start_cfg(inst)
                print(f"{YELLOW}terminal {inst} authorized as {expected} but "
                      f"the broker sends no bars/ticks - EA feed missing{RESET}")
                verify_res[inst] = True
                return
            print(f"{RED}terminal {inst} produced no live feed within "
                  f"{LOGIN_VERIFY_TIMEOUT_S:.0f}s{RESET}")
            verify_res[inst] = False
            return
        install_script(inst)
        ok, got, expected = verify_login(inst)
        if not ok:
            print(f"{YELLOW}terminal {inst} is still on {got or '?'} "
                  f"(this boot targets {expected}) - relaunching once{RESET}")
            restart_terminal(inst)
            if wait_for_login_feed(inst, LOGIN_VERIFY_TIMEOUT_S):
                ok, got, expected = verify_login(inst)
        if ok:
            scrub_start_cfg(inst)
            print(f"{GREEN}terminal {inst} logged in as {got} - "
                  f"ALGO ON, login config scrubbed{RESET}")
        else:
            print(f"{RED}terminal {inst} identity NOT confirmed "
                  f"(reports {got or '?'}, wrong account){RESET}")
        verify_res[inst] = ok

    threads = [threading.Thread(target=verify_one, args=(i,), daemon=True,
                                name=f"verify-{i}") for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return all(verify_res.get(i, False) for i in (1, 2)), launched

def header_for(inst: int) -> dict:
    # Own install tree first: during a login switch the session already
    # carries the WANT login while the terminal still reports the old one.
    # Resolving via pick_terminal(want) would miss and fall back to another
    # terminal's tree.  The terminal's own file is always authoritative for
    # "what is THIS terminal reporting right now".
    own = read_header(TERMINALS[inst]["dir"] / "MQL5" / "Files" / "trades.csv")
    login = session.expected_login(inst)
    if not login:
        if own:
            return own
    elif own and str(own.get("login", "")) == login:
        return own
    elif own and own.get("login"):
        # Own tree reports *something* (old login mid-switch, or a manual
        # UI switch the session has not adopted yet) - that is still this
        # terminal's truth; return it so verification/adoption sees reality.
        # Only fall through to the global pick when the own file is empty.
        return own
    if login:
        # Never borrow the sibling terminal's header while this slot has an
        # expected login: during a switch the target account is often ALREADY
        # logged in on the other slot, so pick_terminal(want) returns that
        # sibling and its fresh header made a switch that had not even
        # finished report "logged into <login> [live] (matched in 1s)" while
        # this terminal was still restarting on the old account (observed
        # live on T1 -> 55073041).  The own tree is the only truth here: an
        # empty file means "keep waiting", not "ask the other terminal".
        return own or {}
    if inst == 1 and not login:
        # Only fall back to "whatever a terminal is showing" when the session
        # has no expected account.  With an expected login, a foreign or stale
        # header must never be read as this terminal's identity.
        if own:
            return own
        terms = _cached_scan()
        terms = [t for t in terms if t["root"] != MT5_DIR2 / "MQL5"]
        terms.sort(key=lambda t: t["mtime"], reverse=True)
        return terms[0]["header"] if terms else {}
    return own

class TermState:
    __slots__ = ('inst', 'running', 'age_bucket', 'login', 'last_start',
                 'last_heal', 'last_check', 'ever_session', 'header',
                 'header_ts', 'launch_fails', 'heal_fails',
                 'sync_dead_since', 'heal_sync_fails')

    def __init__(self, inst: int):
        self.inst = inst
        self.running = False
        self.age_bucket = ""
        self.login = ""
        self.last_start = 0.0
        self.last_heal = 0.0
        self.last_check = 0.0
        self.ever_session = False
        self.header: dict = {}
        self.header_ts = 0.0
        self.launch_fails = 0
        self.heal_fails = 0
        self.sync_dead_since = 0.0
        self.heal_sync_fails = 0

    def bucket(self) -> str:
        if not self.running:
            return "down"
        a = feed_age(self.inst)
        if a < 2:
            return "live"
        if a < STALE_S:
            return "laggy"
        return "stale"

    def color(self) -> str:
        return {"live": GREEN, "laggy": YELLOW, "stale": RED,
                "down": RED}.get(self.bucket(), DIM)

_scan_cache: list[dict] = []
_scan_cache_ts = 0.0

def _cached_scan() -> list[dict]:
    global _scan_cache, _scan_cache_ts
    now = time.monotonic()
    if now - _scan_cache_ts > 30.0:
        _scan_cache = scan_terminals()
        _scan_cache_ts = now
    return _scan_cache

class Supervisor:
    def __init__(self):
        self.terms = {1: TermState(1), 2: TermState(2)}
        self.events: list[str] = []
        self._poll_interval = POLL_NORMAL
        self._terminal2_ready = (MT5_DIR2 / "terminal64.exe").exists()
        self._live_since: dict[int, float] = {}
        self._scrubbed_for_start: dict[int, float] = {}
        self._sess_stamp = session.file_stamp()
        self._sess_changed_at = 0.0
        self._sess_write_scheduled = False
        self._sess_write_at = 0.0
        self._fast_frame = False
        self._restart_noticed: set[int] = set()
        self._warned_srv: set[tuple[int, str]] = set()

    def log(self, text: str) -> None:
        self.events.insert(0, f"{DIM}{now_ts()}{RESET}  {text}")
        self.events = self.events[:MAX_EVENTS]
        clean = text.replace(GREEN, "").replace(RED, "").replace(YELLOW, "").replace(DIM, "").replace(RESET, "").replace(BOLD, "")
        log.info(clean)

    def _ea_feed_impossible(self, inst: int, expected: str) -> bool:
        """MT5 is genuinely on `expected` but delivers no bars/ticks for it.

        CXMDirect-Live authorizes (journal proof) while the terminal's own
        ticks/history stores stay empty, so the chart never leaves MT5's
        no-data state, the EA is never initialised and no feed appears.
        Rebooting cannot fix a broker-side data hole - it only drops ALGO for
        40-90 s per attempt - so stand the feed-heal down while the journal
        keeps proving the login.
        """
        if not expected:
            return False
        try:
            from spot import last_auth_success
            return bool(last_auth_success(inst, expected, time.time() - 900.0))
        except Exception:
            return False

    def _server_reachable(self, inst: int, acc: dict) -> bool:
        """Can MT5 dial this account's trade server AT ALL?

        False only when the server is missing from this install's own list
        AND no access point is configured - a state in which no amount of
        restarting the terminal can ever produce a connection (MT5 just
        echoes the configured login).  "Cannot tell" returns True so healing
        is never suppressed on a guess.
        """
        server = str(acc.get("server", "") or "")
        if not server:
            return True
        try:
            import config
            from spot import server_known
            return (server_known(inst, server)
                    or bool(config.access_point_for(server)))
        except Exception:
            return True

    def _warn_unreachable_server(self, inst: int, acc: dict) -> None:
        """Tell the operator ONCE when a stored account cannot connect at all.

        MT5 does not dial a trade server that is missing from its own list
        unless it is handed an access point (host:port), and without one it
        silently echoes the requested login forever - the terminal looks
        live, the EA keeps writing, and nothing ever connects.
        """
        server = str(acc.get("server", "") or "")
        login = str(acc.get("login", "") or "")
        if not login or not server:
            return
        reachable = self._server_reachable(inst, acc)
        key = (inst, server)
        if reachable:
            self._warned_srv.discard(key)
            return
        if key in self._warned_srv:
            return
        self._warned_srv.add(key)
        self.log(f"{YELLOW}terminal {inst}: {login} @ {server} cannot connect "
                 f"- MT5 has never seen that server and it has no access "
                 f"point. Add \"{server} = host:port\" to access_points.env "
                 f"(or log in once by hand inside MT5 and press ADOPT){RESET}")

    def _adjust_poll_interval(self) -> None:
        buckets = {st.bucket() for st in self.terms.values()}
        if "down" in buckets or "stale" in buckets:
            self._poll_interval = POLL_FAST
        elif "laggy" in buckets:
            self._poll_interval = POLL_NORMAL
        else:
            self._poll_interval = POLL_SLOW

    def poll(self) -> None:
        try:
            self._poll()
        except Exception as exc:
            log.error(f"supervisor poll error: {exc}")

    def _poll(self) -> None:
        accs = _session_accounts()
        
        if not self._terminal2_ready and not (MT5_DIR2 / "terminal64.exe").exists():
            self.log(f"{YELLOW}terminal 2 install missing - creating it{RESET}")
            if setup_terminal2():
                self._terminal2_ready = True
                self.log(f"{GREEN}terminal 2 created successfully{RESET}")
            else:
                self.log(f"{RED}could not create terminal 2 install{RESET}")

        now = time.monotonic()
        for inst, st in self.terms.items():
            expected = accs.get(inst, {}).get("login", "?")
            self._warn_unreachable_server(inst, accs.get(inst, {}))
            exe_ok = (TERMINALS[inst]["dir"] / "terminal64.exe").exists()
            
            running = term_running(inst)
            if running != st.running:
                if running:
                    self.log(f"terminal {inst} is {GREEN}UP{RESET}")
                    st.last_start = time.monotonic()
                    st.launch_fails = 0
                    install_script(inst)
                else:
                    self.log(f"terminal {inst} is {RED}DOWN{RESET}")
                    if (st.last_start
                            and 0 < time.monotonic() - st.last_start < 60.0):
                        st.launch_fails += 1
                st.running = running

            if not running:
                # An intentional restart (engine login/logout/switch or a
                # heal) stops the process on purpose: relaunching here
                # would start a RIVAL instance whose boot config may predate
                # the switch, and the engine's own launch then no-ops -
                # the classic "live but stuck on the old login".
                if restart_in_progress(inst):
                    if inst not in self._restart_noticed:
                        self._restart_noticed.add(inst)
                        self.log(f"terminal {inst} restarting (intentional) - "
                                 f"supervisor standing by")
                    continue
                self._restart_noticed.discard(inst)
                credless = expected in ("", "?")
                may_launch = exe_ok and (not credless or st.last_start == 0.0)
                cooldown = min(RELAUNCH_COOLDOWN_S * (2 ** min(st.launch_fails, 5)), 300.0)
                if may_launch and now - st.last_start > cooldown:
                    self.log(f"terminal {inst} not running - {DIM}starting{RESET}")
                    install_script(inst)
                    launch_terminal(inst)
                    st.last_start = time.monotonic()
                    st.running = True
                continue

            b = st.bucket()
            if b != st.age_bucket:
                if b == "live":
                    self.log(f"terminal {inst} bridge is {GREEN}LIVE{RESET}")
                    st.launch_fails = 0
                    st.heal_fails = 0
                elif b == "stale":
                    self.log(f"terminal {inst} bridge {RED}STALE{RESET}")
                elif b == "laggy":
                    self.log(f"terminal {inst} bridge {YELLOW}laggy{RESET}")
                st.age_bucket = b
                self._fast_frame = True

            if b == "live":
                since = self._live_since.setdefault(inst, time.monotonic())
                if (time.monotonic() - since > SCRUB_AFTER_LIVE_S
                        and self._scrubbed_for_start.get(inst) != st.last_start):
                    scrub_start_cfg(inst)
                    self._scrubbed_for_start[inst] = st.last_start
                    log.info(f"terminal {inst}: start-config login scrubbed "
                             f"(antidetect)")
            else:
                self._live_since.pop(inst, None)

            if b == "stale":
                in_grace = time.monotonic() - st.last_start < GRACE_S
                heal_gap = min(COOLDOWN_S * (2 ** min(st.heal_fails, 4)), 900.0)
                cooled = time.monotonic() - st.last_heal > heal_gap
                if not in_grace and cooled and not self._ea_feed_impossible(inst, expected):
                    self.log(f"{YELLOW}healing terminal {inst} "
                             f"(restart to re-attach EA){RESET}")
                    st.last_heal = time.monotonic()
                    if restart_terminal(inst):
                        st.last_start = time.monotonic()
                        st.running = True
                    else:
                        self.log(f"{RED}heal of terminal {inst} failed{RESET}")
                    st.heal_fails += 1

            # header_for() reads the full trades.csv header: expensive and
            # already populated in st.header by the previous poll.  Re-read
            # only when the cached one is empty so the state handler below
            # (login/switch detection) always has a header to work with.
            if not st.header:
                h = header_for(inst)
                if h:
                    st.header = h
            h_now = st.header
            h_login = h_now.get("login", "")
            no_identity = ((not h_now.get("currency"))
                           or h_login in ("", "0"))
            if (b == "live" and h_now and no_identity
                    and expected not in ("", "?")
                    # A server MT5 cannot dial never syncs, no matter how
                    # many times the terminal is rebooted: stand the sync-heal
                    # down instead of cycling a healthy terminal every few
                    # minutes.  The operator already got the exact fix.
                    and self._server_reachable(inst, accs.get(inst, {}))):
                if st.sync_dead_since == 0.0:
                    st.sync_dead_since = time.monotonic()
                if (time.monotonic() - st.sync_dead_since > SYNC_DEAD_S
                        and time.monotonic() - self._sess_changed_at > ADOPT_QUIET_S
                        and time.monotonic() - st.last_start > max(GRACE_S, SYNC_HEAL_GRACE_S)
                        and time.monotonic() - st.last_heal > COOLDOWN_S
                        and st.heal_sync_fails < 3):
                    self.log(f"{YELLOW}terminal {inst} feed live but LOGGED OUT "
                             f"(login 0) / never synchronized - restarting into "
                             f"session account {expected}{RESET}")
                    st.last_heal = time.monotonic()
                    if restart_terminal(inst):
                        st.last_start = time.monotonic()
                        st.running = True
                    st.heal_fails += 1
                    st.heal_sync_fails += 1
                    st.sync_dead_since = 0.0
                    if st.heal_sync_fails >= 3:
                        import re as _re
                        srv = accs.get(inst, {}).get("server", "") or "?"
                        ap_key = ("MT5_AP_"
                                  + _re.sub(r"\W+", "_", srv).upper().strip("_"))
                        self.log(f"{RED}terminal {inst} still unsynced after 3 "
                                 f"restarts - auto-heal standing down (no more "
                                 f"reboots). Get {srv} onboarded: log in once "
                                 f"manually inside MT5, then ADOPT (or set "
                                 f"{ap_key}=host:port and restart).{RESET}")
                        log.error(f"terminal {inst}: sync-heal capped - needs "
                                  f"manual onboarding of {srv}")
            else:
                st.sync_dead_since = 0.0
                # Only a broker-synced account clears the cap.  Resetting it
                # on every laggy/stale frame let the sync-heal restart a
                # terminal whose account can never connect, forever.
                if h_now.get("currency"):
                    st.heal_sync_fails = 0

            if time.monotonic() - st.last_check > (1.0 if (not st.login or st.login != expected) else 5.0):
                st.last_check = time.monotonic()
                h = st.header
                login = (h or {}).get("login", "")
                if login == "0":
                    login = ""
                if login and login != st.login:
                    if st.login:
                        col = GREEN if login == expected else RED
                        self.log(f"terminal {inst} account: {st.login} -> "
                                 f"{col}{login}{RESET}"
                                 + ("" if login == expected else
                                    f"  {RED}(wrong account!){RESET}"))
                    elif login != expected:
                        self.log(f"{RED}terminal {inst} is on a different "
                                 f"account than this session{RESET}")
                    st.login = login

                fresh_session = session.file_stamp() != self._sess_stamp
                if fresh_session:
                    # Someone else (the engine, a login, an operator pin)
                    # wrote the session: stay hands-off briefly so this slot
                    # does not adopt half-written state.
                    # The old code ALSO queued a write-back of its own
                    # snapshot 0.6 s later.  That write was the pin drift:
                    # a fresh live pin was reverted to the demo login in the
                    # same second because the supervisor echoed the file it
                    # had read before the pin.  A process must never write
                    # back a file it did not own - the adoptions below write
                    # directly, so the echo is gone for good.
                    self._sess_changed_at = time.monotonic()

                if login == expected:
                    st.ever_session = True
                elif not expected and login:
                    accs = _session_accounts()
                    a = accs.get(inst, {})
                    a["login"] = login
                    if h.get("server"):
                        a["server"] = h["server"]
                    known = known_accounts.get(login)
                    if known:
                        a["password"] = known["password"]
                        if known.get("server"):
                            a["server"] = known["server"]
                    else:
                        try:
                            known_accounts.remember(login, "", a.get("server", ""))
                        except ValueError:
                            pass
                    accs[inst] = a
                    session.set_accounts(accs, persist=True)
                    try:
                        known_accounts.remember(login, a.get("password", ""),
                                                a.get("server", ""))
                    except ValueError:
                        pass
                    self.log(f"{YELLOW}terminal {inst} live in account {login} - "
                             f"session adopted (was unset), whole software follows{RESET}")
                    log.warning(f"terminal {inst}: adopted account {login} "
                                f"(server {a.get('server')}) - password unknown; "
                                f"run 'python session.py --seed' if auto-relogin "
                                f"into it is ever needed")
                    st.login = login
                    st.ever_session = True
                    self._fast_frame = True
                elif expected and login:
                    # The terminal is the authority on which account a slot
                    # is really in.  The old guard required st.ever_session,
                    # so a slot whose session had drifted (failed switch, a
                    # saved demo selection, a crash mid-login) never adopted
                    # reality: the expectation stayed wrong forever, and the
                    # panel read the slot as the other account (a zero-balance
                    # demo reads as "no margin").  A live feed plus the quiet
                    # period after a session write is enough.
                    if (b == "live" and not fresh_session
                            and time.monotonic() - self._sess_changed_at > ADOPT_QUIET_S):
                        accs = _session_accounts()
                        a = accs.get(inst, {})
                        # Adopt ONLY an empty slot.  Rewriting a filled slot
                        # to whatever the terminal happens to be showing is
                        # how a demo login left behind by a test run became
                        # the operator's "pinned" account: the session must
                        # express intent, and a wrong terminal must show as
                        # wrong (identity_ok false) instead of silently
                        # becoming the truth.
                        if not a.get("login") and login:
                            a["login"] = login
                            if h.get("server"):
                                a["server"] = h["server"]
                            known = known_accounts.get(login)
                            if known:
                                a["password"] = known["password"]
                                if known.get("server"):
                                    a["server"] = known["server"]
                            session.set_accounts(accs, persist=True)
                            try:
                                known_accounts.remember(login, a.get("password", ""),
                                                        a.get("server", ""))
                            except ValueError:
                                pass
                            self.log(f"{YELLOW}terminal {inst} switched to "
                                     f"account {login} - session adopted, "
                                     f"whole software follows{RESET}")
                            log.warning(f"terminal {inst}: adopted account "
                                        f"{login} (server {a.get('server')}) - "
                                        f"password unknown; run 'python session.py "
                                        f"--seed' if auto-relogin is needed")
                            st.login = login
                            st.ever_session = False
                            self._fast_frame = True
                    elif (expected not in ("", "?")
                          # Never yank a terminal that is delivering a live
                          # feed into a stale session expectation: that is
                          # the heal-restart loop that flapped slots between
                          # accounts.  Only a dead/echoing terminal follows
                          # the session.
                          and b != "live"
                          # Only a dead/echoing terminal follows the session.
                          # A stale trades.csv left in the tree still carries
                          # the previous account, so we key off the session
                          # expectation + known credentials instead of a header
                          # nobody is writing (seen on the CXM slots, which
                          # never get a feed at all).
                          and known_accounts.has_credentials(expected)
                          and time.monotonic() - self._sess_changed_at > ADOPT_QUIET_S
                          and time.monotonic() - st.last_start > GRACE_S
                          and time.monotonic() - st.last_heal > COOLDOWN_S):
                        self.log(f"{YELLOW}terminal {inst} is in {login} - "
                                 f"reconnecting into session account "
                                 f"{expected}{RESET}")
                        st.last_heal = time.monotonic()
                        if restart_terminal(inst):
                            st.last_start = time.monotonic()
                            st.running = True
                        self._fast_frame = True
                self._sess_stamp = session.file_stamp()

        self._adjust_poll_interval()

    def frame(self) -> str:
        accs = _session_accounts()
        out = [f"{BOLD}MT5 BRIDGE SUPERVISOR{RESET}  {DIM}2 terminals, "
               f"SpotDump EA feeds, auto-heal{RESET}  "
               f"{DIM}{now_ts()}{RESET}  poll={self._poll_interval:.1f}s{RESET}", ""]

        for inst, st in self.terms.items():
            a = accs.get(inst, {})
            exp = a.get("login", "?")
            h = st.header
            if not h:
                # Nothing read yet this poll: the header_for() call above
                # knows where the terminal's own trades.csv lives, so ask
                # it once for this slot instead of hitting the global
                # pick_terminal() path (which scans every terminal tree).
                h = header_for(inst)
            raw_login = h.get("login", "")
            logged_out = raw_login in ("", "0")
            login = "-" if logged_out else raw_login
            # "logged in" must mean the BROKER accepted it.  MT5 echoes the
            # configured login even when the trade server is unknown and
            # nothing was ever dialled, so a matching number with no account
            # details is NOT ok - show (no broker) instead of a reassuring
            # (ok) over an account that cannot trade.
            authorized = bool(h.get("currency"))
            ok = (not logged_out and login == exp and authorized)
            if ok:
                mark = f"{GREEN}(ok){RESET}"
            elif login != exp:
                mark = f"{RED}(wrong account){RESET}"
            else:
                mark = f"{YELLOW}(no broker){RESET}"
            age = feed_age(inst)
            age_s = f"{age*1000:.0f} ms" if age < 5 else f"{age:.0f} s"
            bal = "-" if logged_out else h.get("balance", "-")
            eq = "-" if logged_out else h.get("equity", "-")
            algo = h.get("trade_allowed", "")
            if algo == "1":
                algo_s = f"{GREEN}ALGO ON {RESET}"
            elif algo == "0":
                algo_s = f"{RED}ALGO OFF{RESET}"
            else:
                algo_s = f"{DIM}ALGO ?  {RESET}"
            b = st.bucket()
            btxt = "LOGOUT" if (logged_out and b == "live" and exp not in ("", "?")) \
                else b.upper()
            bcol = RED if btxt == "LOGOUT" else st.color()
            out.append(
                f"  T{inst}  {bcol}{btxt:<6}{RESET}  "
                f"feed {age_s:>8}  {algo_s}  "
                f"login {login:<11}"
                f"{mark}  "
                f"{DIM}bal {bal}  eq {eq}{RESET}")

        out.append("")
        out.append(f"{BOLD}EVENTS{RESET}  {DIM}(only changes are logged){RESET}")
        if self.events:
            out.extend(f"  {e}" for e in self.events)
        else:
            out.append(f"  {DIM}quiet - everything nominal{RESET}")
        return "\n".join(out)

def main() -> int:
    ap = argparse.ArgumentParser(description="Keep both MT5 terminals and "
                                              "their EA bridges alive")
    ap.add_argument("--once", action="store_true", help="one frame and exit")
    ap.add_argument("--interval", type=float, default=5.0,
                    help="base poll interval seconds (default 5 - gentle)")
    ap.add_argument("--logout", action="store_true",
                    help="forget the stored session and exit")
    args = ap.parse_args()

    if args.logout:
        session.clear()
        print("session cleared - bridge.py will ask for logins again")
        return 0

    print(f"{BOLD}MT5 Bridge Supervisor{RESET}  {DIM}"
          f"login -> launch both terminals ALGO ON + antidetect -> "
          f"maintain the EA bridges...{RESET}")

    sup = Supervisor()
    for ghost in ("LOGIN", "0", "?"):
        try:
            if known_accounts.forget(ghost):
                log.warning(f"removed invalid known-account entry {ghost!r} "
                            f"(placeholder garbage)")
        except Exception:
            pass
    ok_boot, launched_boot = login_and_boot()
    for inst, st in sup.terms.items():
        if inst in launched_boot:
            st.last_start = time.monotonic()
            st.running = True
    if not ok_boot:
        print(f"{YELLOW}continuing to supervise anyway - the screen shows "
              f"what is wrong{RESET}")

    for inst, st in sup.terms.items():
        if inst in launched_boot:
            continue
        if (TERMINALS[inst]["dir"] / "terminal64.exe").exists() and not term_running(inst):
            launch_terminal(inst)
            st.last_start = time.monotonic()
            st.running = True
            launched_boot.append(inst)
    if launched_boot:
        log.info(f"launched terminals {launched_boot} in parallel")
    sup.poll()

    last_frame = ""
    first = True
    try:
        while True:
            sup.poll()
            frame = sup.frame()
            if args.once:
                print(frame)
                break
            fast = sup._fast_frame
            sup._fast_frame = False
            if frame != last_frame:
                if first:
                    sys.stdout.write("\033[2J\033[H" + frame + "\033[?25l")
                    first = False
                else:
                    sys.stdout.write("\033[H" + frame + "\033[J")
                sys.stdout.flush()
                last_frame = frame
                time.sleep(max(sup._poll_interval, 0.5))
            elif fast:
                time.sleep(1.0)
            else:
                time.sleep(max(sup._poll_interval, 0.5))
    except KeyboardInterrupt:
        sys.stdout.write("\033[?25h\nbye!\n")
    return 0

if __name__ == "__main__":
    sys.exit(main())