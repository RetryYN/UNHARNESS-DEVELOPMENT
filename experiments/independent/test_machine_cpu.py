"""Small counterexamples. No workload, driver, device or GUI is required."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy
import multiprocessing as mp
from threading import Barrier
import unittest

import machine_cpu as trial


class Measurements(unittest.TestCase):
    def test_order_balances_positions(self):
        runs = list(trial.rotations())
        self.assertEqual(len(runs), 9)
        for pos in range(3):
            self.assertEqual(set(runs[3*pos:3*pos+3]), {4, 6, 8})
            self.assertEqual(set(runs[pos::3]), {4, 6, 8})

    def test_fixed_lanes_survive_a_failed_job_without_retaining_a_slot(self):
        shared = trial.OrderedSlots(mp.get_context("spawn"))
        six = Barrier(trial.WIDTH)
        def run(lane):
            local = copy(shared)
            local.ticket = lane
            for i in range(2):
                try:
                    with local.occupy():
                        if not i and lane < trial.WIDTH:
                            six.wait(timeout=4)
                        if lane == 1:
                            raise ValueError("simulated failure")
                except ValueError:
                    pass
            return local.ticket
        with ThreadPoolExecutor(trial.LANES) as pool:
            final = list(pool.map(run, reversed(range(trial.LANES))))
        self.assertEqual(final, [n + 2*trial.LANES for n in reversed(range(trial.LANES))])
        self.assertEqual((shared.peak.value, shared.next.value, shared.active.value), (6, 18, 0))

    def test_receipt_boundaries_duplicates_and_different_projects(self):
        a = dict(project="first", op="one", starts=1, reply=dict(state="finished", code=0),
                 submitted=2, end=1_000_000_002)
        b = a | dict(project="second", end=a["end"]+1)
        rows = [a, b]
        ledger = {(r["project"], "one"): ("finished", 0, "one") for r in rows}
        result = trial.compare(rows, ledger)
        self.assertEqual((result["unique"], result["within_1s"]), (2, 1))
        duplicate = trial.compare([*rows, a], ledger)
        self.assertEqual((duplicate["unique"], duplicate["duplicate_ids"]), (1, 1))
        ledger["first", "one"] = ("running", None, "one")
        result = trial.compare([a, b | {"starts": 2}], ledger)
        self.assertEqual((result["unique"], result["unsettled"], result["extra_starts"]), (0, 1, 1))
        self.assertEqual(trial.compare([a | {"reply": {"state": "reconcile"}}], {})["reconcile"], 1)

    def test_io_pid_reuse_and_gaps_do_not_count(self):
        def sample(t, birth, n):
            data = {77: ("code", 0, birth, 1, 2, t, n*2**20, n*3*2**20)}
            return t, t+1, data
        rows = [sample(0, 1, 3), sample(1, 1, 9), sample(2, 2, 80), (3, 4, {}), sample(4, 2, 86)]
        self.assertEqual(trial.io_mib(rows, (0, 5))["code"], [6, 18])
        self.assertIsNone(trial.io_mib(rows, (1, 5))["code"])
        self.assertIsNone(trial.io_mib(rows, (0, 5))["wsl"])

    def test_unavailable_gpu_sensor_never_becomes_zero(self):
        data = trial.parse_gpu("2, 201, 8192, 45, [N/A], 1400")
        self.assertIsNone(data["power.draw"])
        self.assertIsNone(trial.parse_gpu("N/A, nan, 1, 2, -1, 1")["memory.used"])
        self.assertEqual(trial.select_gpu([], (2, 4))["samples"], 0)
        with self.assertRaises(ValueError):
            trial.parse_gpu("2, 201, 8192")
        self.assertEqual(trial.stats([None, *range(1, 21)])["p95"], 19)
        self.assertIsNone(trial.stats([None]))
