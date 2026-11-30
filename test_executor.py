import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import executor


class CommandConcurrencyTest(unittest.TestCase):
    def test_background_wait_does_not_block_close(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            root = Path(tmp)
            out = root / "exec_out.csv"
            out.touch()
            sender = executor.SendCommand(1)
            history_seen = threading.Event()
            release_history = threading.Event()
            stop = threading.Event()
            commands = []
            responders = []

            def reply(cid, command):
                if command == "HIST":
                    history_seen.set()
                    release_history.wait(3)
                with out.open("ab") as f:
                    f.write(f"{cid}\tOK\t{command}\n".encode())

            def fake_ea():
                while not stop.is_set():
                    for path in root.glob("exec_in.*.txt"):
                        try:
                            parts = path.read_text().strip().split("\t")
                            path.unlink()
                        except FileNotFoundError:
                            continue
                        commands.append(parts[1])
                        thread = threading.Thread(target=reply, args=(parts[0], parts[1]))
                        responders.append(thread)
                        thread.start()
                    time.sleep(0.001)

            ea = threading.Thread(target=fake_ea)
            ea.start()
            try:
                with patch.object(executor.SendCommand, "_get_paths",
                                  return_value=(root, out, root / "exec_next.txt")):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        history = pool.submit(sender.send, "HIST", "EURUSD", "1m", timeout=3)
                        try:
                            self.assertTrue(history_seen.wait(1))
                            close = pool.submit(sender.send, "CLOSEALL", "ALL", timeout=2)
                            self.assertEqual(close.result(timeout=1), (True, "CLOSEALL"))
                        finally:
                            release_history.set()
                        self.assertEqual(history.result(timeout=2), (True, "HIST"))
                    self.assertEqual(commands.count("HIST"), 1)
                    self.assertEqual(commands.count("CLOSEALL"), 1)
                    self.assertEqual(sender.send_batch(("PING",), ("PROBE", "EURUSD"),
                                                       timeout=2),
                                     [(True, "PING"), (True, "PROBE")])
            finally:
                release_history.set()
                stop.set()
                ea.join()
                for thread in responders:
                    thread.join()

    def test_trades_and_mixed_batches_remain_serialized(self):
        sender = executor.SendCommand(1)
        self.assertIs(sender._command_lock((("OPEN",),)), sender.lock)
        self.assertIs(sender._command_lock((("PROBE",), ("OPEN",))), sender.lock)
        self.assertIs(sender._command_lock((("PING",), ("PROBE",))), sender.read_lock)
        with sender.lock:
            self.assertFalse(sender._command_lock((("CLOSEALL",),)).acquire(blocking=False))
            self.assertTrue(sender._command_lock((("HIST",),)).acquire(blocking=False))
            sender.read_lock.release()


class ResultReaderTest(unittest.TestCase):
    """exec_out.csv is recreated, not appended to, on every EA result.

    A byte offset carried across that recreate lost the ack for the last
    order of a batch; the caller then waited out its entire timeout (8-20 s)
    with the position already open, which read as a lagging broker.
    """

    def test_recreated_result_file_is_read_from_the_start(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            out = Path(tmp) / "exec_out.csv"
            out.write_bytes(b"aaa\tOK\tfirst\n")
            reader = executor._OutReader(out)
            self.assertEqual(reader.poll(), [b"aaa\tOK\tfirst"])
            self.assertEqual(reader.poll(), [], "unchanged file must not be re-read")
            # AppendOut(): write a temp, delete the old file, rename into place
            tmpf = out.with_name("exec_out.tmp")
            tmpf.write_bytes(b"bbb\tOK\tsecond\n")
            tmpf.replace(out)
            self.assertEqual(reader.poll(), [b"bbb\tOK\tsecond"])

    def test_result_written_after_an_empty_snapshot_is_seen(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            out = Path(tmp) / "exec_out.csv"
            out.write_bytes(b"")
            reader = executor._OutReader(out)
            self.assertEqual(reader.poll(), [])
            out.write_bytes(b"ccc\tOK\tthird\n")
            self.assertEqual(reader.poll(), [b"ccc\tOK\tthird"])

    def test_batch_acks_survive_result_file_recreation(self):
        """A batch must not sit on its deadline when the EA rewrites the file."""
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            root = Path(tmp)
            out = root / "exec_out.csv"
            out.write_bytes(b"")
            sender = executor.SendCommand(2)
            stop = threading.Event()
            history = b""

            def fake_ea():
                nonlocal history
                while not stop.is_set():
                    for path in root.glob("exec_in.*.txt"):
                        try:
                            parts = path.read_text().strip().split("\t")
                            path.unlink()
                        except FileNotFoundError:
                            continue
                        history += f"{parts[0]}\tOK\tfill\n".encode()
                        # Same shape as AppendOut: recreate, and drop history
                        # once it passes 4000 chars.
                        body = b"" if len(history) > 4000 else history
                        tmpf = root / "exec_out.tmp"
                        tmpf.write_bytes(body)
                        tmpf.replace(out)
                    time.sleep(0.002)

            ea = threading.Thread(target=fake_ea)
            ea.start()
            commands = tuple(("OPEN", f"SYM{i}", "BUY", "0.01") for i in range(8))
            try:
                with patch.object(executor.SendCommand, "_get_paths",
                                  return_value=(root, out, root / "exec_next.txt")):
                    t0 = time.monotonic()
                    results = sender.send_batch(*commands, timeout=5.0)
                    elapsed = time.monotonic() - t0
            finally:
                stop.set()
                ea.join()
            self.assertEqual(len(results), len(commands))
            self.assertTrue(all(ok for ok, _ in results), results)
            self.assertLess(elapsed, 1.5, f"batch waited {elapsed:.2f}s for acks")



class OrderMagicTest(unittest.TestCase):
    """Every order command must carry a non-zero bridge magic."""

    def setUp(self):
        self.sender = executor.SendCommand(1)
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, parts):
        return self.sender._write_cmd(self.root, parts)

    def test_open_with_magic_zero_is_refused_before_write(self):
        with self.assertRaises(ValueError):
            self._write(("OPEN", "XAUUSD", "BUY", "0.10", "0", "0", "0", "py"))
        self.assertEqual(list(self.root.glob("exec_in.*.txt")), [])

    def test_pending_with_blank_magic_is_refused(self):
        with self.assertRaises(ValueError):
            self._write(("PENDING", "XAUUSD", "BUYSTOP", "0.01", "3700",
                         "0", "0", "", "pend"))
        self.assertEqual(list(self.root.glob("exec_in.*.txt")), [])

    def test_open_with_bridge_magic_is_written(self):
        cid, path = self._write(("OPEN", "XAUUSD", "BUY", "0.10",
                                 "0", "0", "777001", "py"))
        self.assertTrue(path.exists())
        body = path.read_text(encoding="ascii")
        self.assertIn("\t777001\tpy", body)

    def test_legacy_open_without_magic_field_is_allowed(self):
        # The EA applies MAGIC_PY when the field is absent, so this stays safe.
        cid, path = self._write(("OPEN", "XAUUSD", "BUY", "0.01"))
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
