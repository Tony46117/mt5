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


if __name__ == "__main__":
    unittest.main()
