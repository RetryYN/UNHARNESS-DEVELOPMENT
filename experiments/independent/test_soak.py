"""Check sustained-load observations independently of host speed."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing as mp
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from soak import Slots, diagnostic_connect, stats, unrecorded, verify


class Continuous(unittest.TestCase):
    def test_unrecorded_distinguishes_open_and_begin_failures(self):
        import contention
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]/"unharness"), *sys.path]):
            import runtime

        key = (json.dumps(["lab", "local", "project-1"]), "op-1-0")
        with (TemporaryDirectory() as temp,
              patch.object(contention, "sample", {}, create=True),
              patch.object(contention, "rt", runtime, create=True),
              patch.object(contention, "barrier", SimpleNamespace(wait=lambda **kw: None), create=True),
              patch.object(contention, "worker_clock", None, create=True),
              patch.object(runtime, "sqlite3", contention.Adapter),
              patch.object(contention.Adapter, "connect", diagnostic_connect(contention))):
            path = Path(temp)/"ledger.db"
            runtime.Control(path)
            with closing(sqlite3.connect(path, isolation_level=None)) as owner:
                owner.execute("BEGIN IMMEDIATE")
                for target, error in ((path, ["BEGIN", "SQLITE_BUSY"]),
                                      (path/"missing", ["connect", "SQLITE_CANTOPEN"])):
                    with self.subTest(error=error):
                        row = contention.worker((target, "project-1", key[1], "current"))
                        seen = unrecorded({key}, {}, [row])["first"][0][2]
                        self.assertEqual((seen["state"], seen["starts"], seen["locks"]),
                                         ("reconcile", 0, 0))
                        self.assertEqual(seen["db_error"], error)
                        self.assertEqual(owner.execute("SELECT count(*) FROM launches").fetchone()[0], 0)
                owner.rollback()
                other = contention.worker((path, "project-1", "other", "current"))
                self.assertEqual((other["reply"]["state"], other["locks"]), ("not_found", 1))
                self.assertNotIn("db_error", other)

    def test_wait_timeout_does_not_spend_or_release_a_slot(self):
        slots = Slots(mp.get_context("spawn"), 1)
        with slots.occupy():
            for _ in range(12):
                with self.assertRaises(TimeoutError), slots.occupy(timeout=0):
                    self.fail("still occupied")
        with slots.occupy(timeout=0):
            pass

    def test_timeout_behind_a_waiter_does_not_admit_it_early(self):
        slots = Slots(mp.get_context("spawn"), 1)

        def wait():
            with slots.occupy(timeout=5):
                return "admitted"

        with ThreadPoolExecutor(1) as pool:
            with slots.occupy():
                first = pool.submit(wait)
                until = monotonic() + 5
                while slots.sequence.value < 2 and monotonic() < until:
                    sleep(.001)
                self.assertEqual(slots.sequence.value, 2)
                with self.assertRaises(TimeoutError), slots.occupy(timeout=0):
                    self.fail("still occupied")
                self.assertFalse(first.done())
            self.assertEqual(first.result(timeout=5), "admitted")
        with slots.occupy(timeout=0):
            pass

    def test_queue_order_and_release_on_error(self):
        slots = Slots(mp.get_context("spawn"), 1)
        entered = []

        def submit(index):
            with slots.occupy():
                entered.append(index)
                if index == 1:
                    raise ValueError("aborted")

        with ThreadPoolExecutor(2) as workers:
            with slots.occupy():
                first = workers.submit(submit, 1)
                until = monotonic()+5
                while slots.sequence.value < 2 and monotonic() < until:
                    sleep(.001)
                self.assertEqual(slots.sequence.value, 2)
                second = workers.submit(submit, 2)
                self.assertFalse(entered)
            with self.assertRaisesRegex(ValueError, "aborted"):
                first.result(timeout=5)
            second.result(timeout=5)
            self.assertEqual(entered, [1, 2])

    def test_tail_and_absent_observations(self):
        self.assertEqual(stats(list(range(20, 0, -1))),
                         dict(p50=10.5, p90=18, p99=20, max=20))
        self.assertIsNone(stats([]))

    def test_duplicate_start_and_late_finish_invalidate_observation(self):
        with TemporaryDirectory() as temp:
            owner = SimpleNamespace(path=Path(temp)/"ledger.db")
            ns = json.dumps(["lab", "local", "p"])
            key = ns, "task"
            issued = {key: SimpleNamespace(namespace=ns, operation="task")}
            with closing(sqlite3.connect(owner.path, isolation_level=None)) as db:
                db.execute("CREATE TABLE launches(ns,op,state,code,reservation)")
                db.execute("INSERT INTO launches VALUES(?, 'task','finished',0,'task')", (ns,))
            row = dict(project="p", op="task", starts=1, locks=3,
                       reply=dict(state="finished", code=0, finished=101))
            verify(None, owner, issued, [row], {})
            with self.assertRaisesRegex(RuntimeError, "unexpected outcome"):
                verify(None, owner, issued, [dict(row, starts=2)], {})
            with self.assertRaisesRegex(RuntimeError, "finished after authority withdrawal"):
                verify(None, owner, issued, [row], {key: (1, 2, 100)})

    def test_missing_ledger_entries_report_what_each_request_returned(self):
        with TemporaryDirectory() as temp:
            owner = SimpleNamespace(path=Path(temp)/"ledger.db")
            with closing(sqlite3.connect(owner.path, isolation_level=None)) as db:
                db.execute("CREATE TABLE launches(ns,op,state,code,reservation)")
            ns = json.dumps(["lab", "local", "project-0"])
            issued = {(ns, f"op-{i}"): SimpleNamespace(namespace=ns, operation=f"op-{i}")
                      for i in range(18)}
            rows = [dict(project="project-0", op=op, starts=0, locks=0, start=0, end=3_226_000_000,
                         reply=dict(state="reconcile")) for _, op in issued]
            rows[1]["reply"] = dict(state="held", reason="target_changed")
            with self.assertRaises(RuntimeError) as caught:
                verify(None, owner, issued, rows, {})
            reason, detail = caught.exception.args[0]
            self.assertEqual(reason, "ledger mismatch")
            self.assertEqual({k: detail[k] for k in ("expected", "returned", "missing", "extra")},
                             dict(expected=18, returned=18, missing=18, extra=0))
            self.assertEqual(detail["first"][:2], [
                ("project-0", "op-0", dict(state="reconcile", reason=None, starts=0, locks=0, ms=3226)),
                ("project-0", "op-1", dict(state="held", reason="target_changed", starts=0, locks=0, ms=3226))])
            self.assertLess(len(str(caught.exception)), 1300)
            # Seven lost launches among requests that never started: none may be crowded out unseen.
            for row in rows[-7:]:
                row.update(starts=1, locks=3, reply=dict(state="finished"))
            with self.assertRaises(RuntimeError) as caught:
                verify(None, owner, issued, rows, {})
            detail = caught.exception.args[0][1]
            self.assertEqual(detail["started"], 7)
            self.assertEqual([seen["starts"] for _, _, seen in detail["first"]], [1]*6)
            self.assertLess(len(str(caught.exception)), 1300)
            with self.assertRaises(RuntimeError) as caught:
                verify(None, owner, issued, [], {})
            self.assertIsNone(caught.exception.args[0][1]["first"][0][2])

    @unittest.skipUnless(Path("/proc/self/smaps_rollup").is_file(), "Linux PSS required")
    def test_disposable_real_ledger(self):
        run = subprocess.run([sys.executable, "-B", Path(__file__).with_name("soak.py"),
                              "--jobs", "2", "--rounds", "1"], capture_output=True,
                             timeout=90, text=True)
        self.assertEqual(run.returncode, 0, run.stderr[-1500:])
        data = json.loads(run.stdout)["measurements"]["current"]
        self.assertEqual((data["jobs"], data["starts"], data["charges"]), (18, 18, 18))
        self.assertEqual(len(data["project_wait_ms"]), 3)
        self.assertEqual(len(data["blocks"][0]["lane_mean_wait_ms"]), 9)
        self.assertEqual(data["pre_revoked_held"], 3)
        self.assertEqual(data["rust_ms_per_job"], 0)
        self.assertEqual(data["rust_pss_kib"]["max"], 0)
        self.assertGreater(data["python_pss_kib"]["max"], 0)
        # Observation only, not a pass condition.
        print(f"soak DB wait per dispatch: n={data['jobs']} p99={data['wait_ms']['p99']} "
              f"max={data['wait_ms']['max']} ms", file=sys.stderr, flush=True)
