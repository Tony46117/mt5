#!/usr/bin/env python3

"""Regression tests for the account book and the login session.

These cover the data-loss bugs behind "account switching is broken":

* known_accounts.json is written by the web app AND the bridge.  A
  read-modify-write under a per-process lock lost whichever account the
  other process saved in between.
* session.json has the same two writers, one per terminal slot; writing
  back a stale copy of the other slot reverted an in-flight switch.
* MT5 echoes an access point (host:port) as the account server when it
  boots through one.  Storing that in the session made later logins fall
  back to a default server name and never connect.

Run with:  python3 -m unittest -v test_account_state
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent
PY = sys.executable


def _run(code: str, *args: str, env: dict | None = None) -> None:
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    res = subprocess.run([PY, "-c", code, *args], cwd=str(ROOT),
                         env=full_env, capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(f"child failed: {res.stderr or res.stdout}")


class AccountBookTest(unittest.TestCase):
    def test_concurrent_processes_keep_every_account(self):
        with tempfile.TemporaryDirectory() as td:
            book = pathlib.Path(td) / "known_accounts.json"
            env = {"MT5_KNOWN_ACCOUNTS_FILE": str(book)}
            code = (
                "import sys, accounts\n"
                "base, n = int(sys.argv[1]), int(sys.argv[2])\n"
                "for i in range(n):\n"
                "    accounts.remember(str(base + i), 'pw', 'Test-Server')\n"
            )
            procs = [
                subprocess.Popen([PY, "-c", code, str(100000 + w * 1000), "12"],
                                 cwd=str(ROOT),
                                 env={**os.environ, **env},
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True)
                for w in range(4)
            ]
            errors = []
            for p in procs:
                _, err = p.communicate(timeout=60)
                if p.returncode:
                    errors.append(err or f"exit {p.returncode}")
            self.assertEqual(errors, [])
            doc = json.loads(book.read_text())
            logins = {a["login"] for a in doc["accounts"]}
            self.assertEqual(len(logins), 48)

    def test_blank_remember_keeps_saved_password(self):
        with tempfile.TemporaryDirectory() as td:
            book = pathlib.Path(td) / "known_accounts.json"
            env = {"MT5_KNOWN_ACCOUNTS_FILE": str(book)}
            code = (
                "import accounts\n"
                "accounts.remember('123456', 'secret', 'Server-A')\n"
                "accounts.remember('123456', '', 'Server-A')\n"
                "assert accounts.get('123456')['password'] == 'secret'\n"
            )
            _run(code, env=env)


class LoginRequestTest(unittest.TestCase):
    def test_identity_is_saved_before_the_terminal_is_touched(self):
        with tempfile.TemporaryDirectory() as td:
            import account_engine
            import accounts
            old_file = accounts.BOOK_FILE
            old_cache = accounts._BOOK_CACHE
            try:
                accounts.BOOK_FILE = pathlib.Path(td) / "known_accounts.json"
                accounts._BOOK_CACHE = None
                eng = account_engine.AccountEngine()
                # Do not start workers / touch a terminal in this test.
                eng._enqueue = lambda op: op
                eng.request_login(1, "777777", "pw", "Brand-New-Server")
                saved = accounts.get("777777")
                self.assertIsNotNone(saved)
                self.assertEqual(saved["server"], "Brand-New-Server")
            finally:
                accounts.BOOK_FILE = old_file
                accounts._BOOK_CACHE = old_cache


class SessionTest(unittest.TestCase):
    def test_parallel_slot_updates_never_revert_each_other(self):
        with tempfile.TemporaryDirectory() as td:
            sess = pathlib.Path(td) / "session.json"
            env = {"MT5_SESSION_FILE": str(sess),
                   "MT5_MACHINE_KEY": "unit-test-key"}
            code = (
                "import sys, session\n"
                "inst, base = int(sys.argv[1]), int(sys.argv[2])\n"
                "for i in range(15):\n"
                "    session.update_accounts({inst: {\n"
                "        'login': str(base + i), 'password': 'pw',\n"
                "        'server': 'Server-%d' % inst}})\n"
            )
            procs = [
                subprocess.Popen([PY, "-c", code, str(inst), str(500000 + inst * 100)],
                                 cwd=str(ROOT),
                                 env={**os.environ, **env},
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True)
                for inst in (1, 2)
            ]
            errors = []
            for p in procs:
                _, err = p.communicate(timeout=60)
                if p.returncode:
                    errors.append(err or f"exit {p.returncode}")
            self.assertEqual(errors, [])
            import session
            old_file = session.SESSION_FILE
            old_mem, old_stat = session._MEM, session._CACHE_STAT
            old_key = os.environ.get("MT5_MACHINE_KEY")
            try:
                os.environ["MT5_MACHINE_KEY"] = "unit-test-key"
                session.SESSION_FILE = sess
                session._MEM = None
                session._CACHE_STAT = None
                accs = session.load()
            finally:
                session.SESSION_FILE = old_file
                session._MEM, session._CACHE_STAT = old_mem, old_stat
                if old_key is None:
                    os.environ.pop("MT5_MACHINE_KEY", None)
                else:
                    os.environ["MT5_MACHINE_KEY"] = old_key
            self.assertEqual(str(accs[1]["login"]), str(500000 + 1 * 100 + 14))
            self.assertEqual(str(accs[2]["login"]), str(500000 + 2 * 100 + 14))
            self.assertEqual(accs[1]["server"], "Server-1")
            self.assertEqual(accs[2]["server"], "Server-2")

    def test_access_point_server_is_resolved_to_trade_server_name(self):
        import config
        import session
        ap = "mt5-europe2.dcglobalfarm.com:1952"
        self.assertEqual(config.server_for_access_point(ap),
                         "HFMarketsKE-Live2")
        self.assertEqual(session.sanitize_server("999999", ap),
                         "HFMarketsKE-Live2")
        self.assertEqual(session.sanitize_server("999999", "Server-Name"),
                         "Server-Name")


if __name__ == "__main__":
    unittest.main()
