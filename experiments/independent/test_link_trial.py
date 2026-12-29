"""AT-33: the original terminal A never shares a process or a DB with B."""
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from link_trial import run, terminal, tr, valid_for


class Clock(TestCase):
    def test_clock_bound_and_expiry(self):
        # Supervisor can be ahead of this terminal by up to 250 ms.
        self.assertTrue(valid_for(1000, 1251, 250))
        self.assertFalse(valid_for(1000, 1250, 250))
        self.assertFalse(valid_for(1000, 1251, None))
        self.assertFalse(valid_for(1000, 1251, -1))
        self.assertFalse(valid_for(1000, 1251, True))


@skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring") and hasattr(socket, "send_fds"),
            "Linux and CPython 3.12+")
class Disconnect(TestCase):
    def test_short_lease_on_clock_ahead(self):
        _, b = tr.tickets()
        with TemporaryDirectory() as tmp, terminal(Path(tmp), "B", "normal") as peer:
            expires = tr.rt.now_ms() + 600
            self.assertEqual(peer("install", b, expires=expires)(), "installed")
            self.assertEqual(peer("launch", b, expires=expires)(), "clock")
            self.assertFalse((Path(tmp) / "B" / "observed.jsonl").exists())

    def test_truncated_request(self):
        with TemporaryDirectory() as tmp:
            result = run(Path(tmp), "partial")
            self.assertEqual((result["starts"], result["settled"]), ([0, 0], [0, 0]))
            self.assertEqual(result["recovery"], 1)

    def test_loss_on_either_side_of_persistence(self):
        for mode, expected in (("before", 0), ("after", 1)):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                result = run(Path(tmp), mode)
                self.assertEqual(result["starts"], [1, expected])
                self.assertEqual(result["settled"], [expected, expected])
                self.assertEqual(result["recovery"], 1)
                self.assertEqual(result["saved"], 1 + expected)
                self.assertEqual(result["retry"], "existing")
