"""Check process attribution, release, wait measurements and ordering independently of machine speed."""
from io import BytesIO
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import machine_soak_matrix as matrix
import machine_soak_process as process
import machine_soak_relay as relay


class ProcessAttribution(unittest.TestCase):
    def test_idle_cpu_is_measured_outside_the_active_window(self):
        def sample(t, cpu):
            return t, t+1, {31: ("code", 0, 2, 5, cpu, t)}
        data = [sample(0, 0), sample(4, 1), sample(8, 2), sample(12, 6), sample(16, 6), sample(20, 8)]
        with patch.object(os, "getpid", return_value=777):
            row = process.summarize(data, (0, 5), (8, 13), (16, 21), None)
        self.assertEqual(row["by_group"]["code"][1], 1)
        self.assertEqual(row["idle_cores"]["code"], [.25, .5])
        self.assertEqual(row["idle_cores"]["relay"], [None, None])

    def test_editor_lineage_and_trial_processes_do_not_overlap(self):
        rows = {}

        def add(pid, name, parent=0):
            rows[pid] = (name, parent, pid, 2**20, 12, 345)
        add(1, "code")
        add(2, "claude", 1)
        add(3, "claude")  # desktop app
        add(4, "codex", 1)
        add(5, "codex-code-mode-host", 4)
        add(6, "other", 1)
        add(7, "codex", 6)  # independent command under the editor
        add(8, "agy", 1)
        add(9, "python", 6)
        add(10, "python", 9)
        add(11, "python", 1)
        add(12, "vmmemwsl")
        with patch.object(os, "getpid", return_value=9999):
            grouped = process.group(rows, 9)
        self.assertEqual({k: len(v) for k, v in grouped.items()},
                         dict(code=1, claude=1, other=3, codex=2, ag=1, relay=2, python_other=1, wsl=1))
        self.assertEqual(sum(map(len, grouped.values())), len(rows))

    def test_cpu_reused_pid_and_missing_observations(self):
        def read(birth, elapsed, cpu):
            return {(77, birth): (2**20, cpu, elapsed)}
        active = [read(1, 1, 23), read(1, 11, 28), read(2, 12, 1), read(2, 22, 11)]
        self.assertEqual(process.usage([], active, [{}]), [1, .75, None, 1., 0.])
        self.assertEqual(process.usage([], [], []), [None]*5)
        self.assertIsNone(process.usage([], [active[0], {}, active[-1]], [])[1])

    def test_orphan_is_still_counted_after_reparenting(self):
        old = {13: ("python", 0, 1, 1, 2, 20), 14: ("python", 13, 2, 3, 5, 20)}
        after = {14: ("python", 0, 2, 3, 6, 30)}
        samples = [(0, 1, {}), (1, 2, old), (2, 3, after)]
        result = process.summarize(samples, (0, 1), (1, 2), (2, 3), 13)
        self.assertEqual(result["relay_left"], 1)
        self.assertEqual(result["samples"], [1, 1, 1])
        self.assertIsNone(process.summarize(samples, (0, 1), (1, 2), (4, 5), 13)["relay_left"])

    def test_peak_uses_nearest_sample_not_independent_group_maxima(self):
        frames = [(10, 11, 0, 0, 123, 0, 0), (19, 20, 0, 0, 100, 0, 0)]
        raw = [(11, 12, {29: ("vmmemwsl", 0, 1, 2**20, 0, 15)}),
               (17, 18, {29: ("vmmemwsl", 0, 1, 4*2**20, 0, 32)})]
        with patch.object(os, "getpid", return_value=999):
            data = process.at_peak(raw, frames, (10, 20), None)
            self.assertEqual(data["used_mib"], 123)
            self.assertEqual(data["private_mib"]["wsl"], 1)
            self.assertIsNone(process.at_peak(raw, frames, (10, 11), None))


class Measurements(unittest.TestCase):
    def test_count_long_waits_and_keep_missing_samples_distinct(self):
        row = dict(series=dict(total=[998, 1000, 1002], read=[]))
        samples = matrix.compact(row)
        self.assertEqual(row["above_1s"], dict(total=1, read=0))
        self.assertEqual(row["counts"], dict(total=3, read=0))
        self.assertEqual(row["ms"], dict(total=[1002, 1002], read=None))
        self.assertEqual(samples["total"], [998, 1000, 1002])

    def test_paired_order_matches_width_and_reverses_policy(self):
        args = SimpleNamespace(observer="paired", modes=["receiver", "together", "relay"], rounds=3)
        steps = list(matrix.plan(args))
        self.assertEqual(len(steps), 18)
        for i in range(3):
            group = [(name, widths) for round_no, name, widths in steps if round_no == i]
            for left, right in zip(group[::2], group[1::2]):
                original, candidate = (right, left) if i == 1 else (left, right)
                self.assertEqual(candidate, (original[0]+"-candidate", original[1]))

    def test_candidate_counts_one_wait_across_two_attempts_and_restores(self):
        import contention
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"busy.db"
            owner = sqlite3.connect(path, isolation_level=None)
            try:
                def lock_step(db, key=None, *, short=False):
                    self.assertTrue(short)
                    with self.assertRaises(sqlite3.OperationalError):
                        db.execute("BEGIN IMMEDIATE")
                    owner.rollback()
                    return db.execute("BEGIN IMMEDIATE")

                runtime = SimpleNamespace(lock_step=lock_step, sqlite3=sqlite3)
                driver = SimpleNamespace(rt=runtime, Timed=contention.Timed, Adapter=type("Adapter", (), {}),
                                         sample=dict(mode="rust-current", wait=0, retries=0, locks=0, held=0))
                with (patch.dict(sys.modules, {"soak": SimpleNamespace(c=driver, init=lambda: None)}),
                      patch.object(contention, "sample", driver.sample, create=True),
                      patch("multiprocessing.util.Finalize") as cleanup):
                    matrix.start_worker(product=True, candidate=True)
                    owner.execute("BEGIN EXCLUSIVE")
                    worker = driver.Adapter.connect(path, timeout=0)
                    try:
                        with worker:
                            runtime.lock_step(worker)
                    finally:
                        worker.close()
                    self.assertNotIn("db_error", driver.sample)
                    self.assertEqual((driver.sample["locks"], driver.sample["retries"]), (1, 1))
                    self.assertGreater(driver.sample["wait"], 0)
                    cleanup.call_args.args[1](*cleanup.call_args.kwargs["args"])
                    self.assertIs(runtime.lock_step, lock_step)

                owner.execute("BEGIN EXCLUSIVE")
                log = BytesIO()
                with patch.dict(sys.modules, {"runtime": runtime}), relay.trial_meter(log, "candidate"):
                    actor = runtime.sqlite3.connect(path, timeout=0)
                    try:
                        with actor:
                            runtime.lock_step(actor)
                    finally:
                        actor.close()
                self.assertIs(runtime.lock_step, lock_step)
                self.assertIs(runtime.sqlite3, sqlite3)
                self.assertEqual(relay.ROW.unpack(log.getvalue())[3], 1)
            finally:
                owner.close()

    def test_comparison_overrides_the_wait_chosen_by_the_receiver(self):
        for candidate in (False, True):
            step = Mock()
            runtime = SimpleNamespace(lock_step=step)
            driver = SimpleNamespace(rt=runtime, Timed=sqlite3.Connection, Adapter=type("Adapter", (), {}),
                                     sample=dict(wait=0))
            with (self.subTest(candidate=candidate), patch("multiprocessing.util.Finalize"),
                  patch.dict(sys.modules, {"soak": SimpleNamespace(c=driver, init=lambda: None)})):
                matrix.start_worker(product=True, candidate=candidate)
                db = SimpleNamespace(acquired=0)
                runtime.lock_step(db, short=True)
                step.assert_called_once_with(db, None, short=candidate)

    def test_triplet_order(self):
        steps = tuple(matrix.plan(SimpleNamespace(modes=matrix.MODES, rounds=3)))
        for mode in matrix.MODES:
            rows = [order for i, selected, order in steps if selected == mode]
            self.assertEqual(len(rows), 3)
            for column in zip(*rows):
                self.assertEqual(sorted(column), [5, 6, 9])

    def test_busy_read_and_busy_start_are_recorded_and_reraised(self):
        driver = SimpleNamespace(Timed=sqlite3.Connection, Adapter=type("Adapter", (), {}), sample={})
        with patch.dict(sys.modules, {"soak": SimpleNamespace(c=driver, init=lambda: None)}):
            matrix.start_worker()
        with TemporaryDirectory() as tmp:
            db = Path(tmp)/"locked.db"
            writer = sqlite3.connect(db)
            reader = driver.Adapter.connect(db, timeout=0)
            try:
                writer.execute("CREATE TABLE live(binding,enabled,expires)")
                writer.execute("BEGIN EXCLUSIVE")
                for sql, stage in (("SELECT binding,enabled,expires FROM live", "wait-child"),
                                   ("BEGIN IMMEDIATE", "BEGIN")):
                    with self.assertRaises(sqlite3.OperationalError):
                        reader.execute(sql)
                    self.assertEqual(driver.sample["db_error"], [stage, "SQLITE_BUSY"])
                writer.rollback()
                self.assertEqual(reader.execute("SELECT * FROM live").fetchall(), [])
            finally:
                writer.close()
                reader.close()

    def test_wait_meter_preserves_rollback_and_counts_transactions(self):
        for short in (False, True):
            with self.subTest(short=short), patch.dict(sys.modules, {"runtime": SimpleNamespace()}):
                dst = BytesIO()
                relay.meter(dst, short)
                db = sys.modules["runtime"].sqlite3.connect(":memory:", isolation_level=None)
                self.addCleanup(db.close)
                db.execute("CREATE TABLE sample(n INTEGER)")
                with self.assertRaisesRegex(ValueError, "rollback"), db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("INSERT INTO sample VALUES(1)")
                    raise ValueError("rollback")
                self.assertEqual(db.execute("SELECT * FROM sample").fetchall(), [])
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("INSERT INTO sample VALUES(2)")
                self.assertEqual(db.execute("SELECT * FROM sample").fetchall(), [(2,)])
                self.assertEqual(len(list(relay.ROW.iter_unpack(dst.getvalue()))), 2)
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone(), (5000,))

    def test_wait_meter_excludes_setup_and_rejects_loss(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "one.timing"
            valid = relay.ROW.pack(1000, 1100, 1400, 1)
            path.write_bytes(valid*6 + relay.ROW.pack(10, 20, 30, 0))
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                relay.measure(Path(folder), (999, 1999), [1])
            path.write_bytes(path.read_bytes() + valid)
            data = relay.measure(Path(folder), (999, 1999), [1])
            self.assertEqual(data["retries"], 7)
            self.assertEqual(data["db_ms"], [.0001]*7)


if __name__ == "__main__":
    unittest.main()
