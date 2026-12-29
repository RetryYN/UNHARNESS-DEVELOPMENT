"""AT-33. Check real launches separately from the restored coordinator and terminal."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import unittest

from late_transfer import Fence, run, rt, tr


class FenceTests(unittest.TestCase):
    def test_single_admission_and_exact_binding(self):
        with TemporaryDirectory() as tmp:
            t, _ = tr.tickets()
            end = rt.now_ms()+60000
            fence = Fence(Path(tmp)/"independent.db")
            fence.install(t, end)
            self.assertFalse(fence.take(t, end))
            self.assertTrue(fence.issue(t, end))
            self.assertFalse(fence.issue(t, end))
            self.assertFalse(fence.take(t, end+1))
            for name in ("actor", "assignment", "reservation", "target", "operation"):
                self.assertFalse(fence.take(replace(t, **{name: "other"}), end))
            with ThreadPoolExecutor(4) as pool:
                self.assertEqual(sum(pool.map(lambda _: fence.take(t, end), range(4))), 1)
            self.assertTrue(fence.stop(t, end))
            self.assertFalse(fence.take(t, end))
            self.assertFalse(fence.release(t, end))

    def test_missing_record_is_never_recreated(self):
        with TemporaryDirectory() as tmp:
            t, _ = tr.tickets()
            end = rt.now_ms()+60000
            path = Path(tmp)/"absent.db"
            fence = Fence(path)
            for attempt in (fence.issue, fence.take, fence.stop, fence.release):
                self.assertFalse(attempt(t, end))
            self.assertFalse(path.exists())


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring") and hasattr(socket, "send_fds"),
                     "Linux and CPython 3.12+")
class DelayedTransfer(unittest.TestCase):
    def trial(self, case, starts, returned=0, settled=(0, 0)):
        with TemporaryDirectory() as tmp:
            result = run(Path(tmp), case)
        self.assertEqual(result["starts"], starts)
        self.assertEqual(result["returned"], returned)
        self.assertEqual(result["settled"], list(settled))
        self.assertEqual(result["recovery"], 1)
        return result

    def test_withdrawal_beats_delayed_permit(self):
        self.trial("unsafe-delay", [1, 0])
        self.trial("withdrawn", [0, 0])
        self.trial("expired", [0, 0])

    def test_both_exits_still_allow_reassignment(self):
        self.trial("confirmed-exits", [1, 1], settled=(1, 1))

    def test_restored_terminal_and_manager(self):
        self.trial("unsafe-restore", [1, 1], returned=1, settled=(0, 1))
        for case in ("restored", "missing", "before-send"):
            with self.subTest(case=case):
                result = self.trial(case, [1, 0])
                self.assertTrue(result["misleading_proof"])
                self.assertEqual(result["replay"], "held")

    def test_no_permit_returns_only_once_across_restore(self):
        self.trial("unused", [0, 1], returned=1, settled=(0, 1))
