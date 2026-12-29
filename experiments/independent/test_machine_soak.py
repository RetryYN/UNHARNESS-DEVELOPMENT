"""Separate missing Windows observations, bound sample windows and verify queue handoff."""
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing as mp
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
import unittest
from unittest.mock import patch

from machine_soak import PERIOD, ROOT, checkout, host_stats, observe, queued
import soak


def timed_out(slots, result):
    try:
        with slots.occupy(timeout=.03):
            result.put("early")
    except TimeoutError:
        result.put("withdrawn")


class Machine(unittest.TestCase):
    def test_incomplete_frames_and_intervals_between_blocks_do_not_count(self):
        rows = [(0, 3, 0, 0, 9999, 9999, 0),
                (2, 3, 1, 10, 100, 1, 0),
                (4, 6, 3, 20, 110, None, 0),
                (7, 9, 4, 21, 9999, 9999, 0),
                (100, 101, 5, 500, 120, 3, 0),
                (103, 104, 13, 510, 130, 5, 0)]
        data = host_stats(rows, [(2, 8), (100, 105)])
        self.assertEqual((data["samples"], data["flush_errors"]), (4, 1))
        self.assertEqual(data["cpu_percent"], 50)
        self.assertEqual(data["dwm_ms"]["p50"], 3)
        self.assertEqual(data["used_mib"]["max"], 130)

    def test_missing_or_late_is_not_zero_latency(self):
        data = host_stats([(0, PERIOD * 2, 0, 0, 1, None, 0)], [(0, PERIOD * 2)])
        self.assertEqual((data["missed_ticks"], data["flush_errors"]), (2, 1))
        for key in ("cpu_percent", "dwm_ms", "deadline_to_flush_ms"):
            self.assertIsNone(data[key])
        self.assertEqual(host_stats([], [(0, 1)])["samples"], 0)

    def test_spawn_timeout_does_not_remove_the_next_slot(self):
        ctx = mp.get_context("spawn")
        slots, result = soak.Slots(ctx, 1), ctx.Queue()
        with slots.occupy():
            child = ctx.Process(target=timed_out, args=(slots, result))
            child.start()
            child.join(timeout=10)
            self.assertEqual(child.exitcode, 0)
            self.assertEqual(result.get(timeout=1), "withdrawn")
        with slots.occupy(timeout=0):
            pass

    @unittest.skipUnless(sys.platform == "win32", "Windows counters")
    def test_windows_sampling(self):
        with ThreadPoolExecutor(1) as pool:
            stop = Event()
            run = pool.submit(observe, stop)
            sleep(.25)
            stop.set()
            total, rows = run.result(timeout=3)
        self.assertGreater(total, 0)
        self.assertTrue(rows)
        self.assertTrue(all(0 < row[4] <= total and row[1] >= row[0] for row in rows))


class ReceiverTrials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.root = cls.folder / "frozen"
        checkout(cls.root, "HEAD", False)
        with patch.object(sys, "path", [str(ROOT / "unharness"), str(ROOT / "tools"), *sys.path]):
            import runtime
            from process_plan import compile_plan
        cls.rt = runtime
        example = cls.root / "docs/design/examples/local.json"
        cls.plan = compile_plan(json.loads(example.read_text(encoding="utf8")))

    def test_withdrawal_and_expiry_inside_a_full_queue(self):
        with patch.object(self.rt, "ROOT", self.root):
            data = queued(soak, self.rt, self.folder / "real.db", self.plan, self.rt.baseline, 5)
        self.assertEqual(data["cancellation"]["reason"], "authority")
        self.assertEqual(data["expiry"]["reason"], "expired")
        self.assertEqual((data["starts"], data["charges"], data["replay_starts"]), (1, 1, 0))
        self.assertEqual(data["independent"], "finished")

    @unittest.skipUnless(Path("/proc/self/smaps_rollup").is_file(), "Linux PSS required")
    def test_local_slot_changes_through_nine_processes(self):
        with patch.object(self.rt, "ROOT", self.root), \
             patch.object(sys, "path", [str(ROOT / "unharness"), *sys.path]):
            from fixed_digest import FixedDigest
            trial = soak.block(self.rt, self.root, self.folder / "slots.db", self.plan,
                               FixedDigest()(), None, "current", jobs=2, limit=5)
        self.assertLessEqual(trial["admission"]["peak"], 5)
        self.assertEqual(sum(r["starts"] for r in trial["rows"]), 18)


if __name__ == "__main__":
    unittest.main()
