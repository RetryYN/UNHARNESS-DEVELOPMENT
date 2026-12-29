"""Bounded SQLite waits on disposable ledgers. No real grants or clients."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import errno
from functools import partial
from itertools import product
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock, patch

import runtime as rt
import test_runtime as fixture


def busy(code=sqlite3.SQLITE_BUSY):
    error = sqlite3.OperationalError("injected contention")
    error.sqlite_errorcode = code
    return error


class Probe(sqlite3.Connection):
    def execute(self, sql, *params):
        if sql == "BEGIN IMMEDIATE" or sql.startswith("SELECT binding,enabled,expires"):
            self.attempts.append(super().execute("PRAGMA busy_timeout").fetchone()[0])
            if self.before:
                self.before(sql)
        try:
            return super().execute(sql, *params)
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_BUSY and self.release:
                self.release()
            raise


class RuntimeLocks(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.owner = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.owner.close)
        self.owner.executescript(rt.SCHEMA)
        self.key = ("ns", "run", "test")
        self.owner.execute("INSERT INTO live VALUES(?,?,?,'ticket',1,999)", self.key)
        self.open = sqlite3.connect
        self.attempts = []

    def probe(self, *args, before=None, release=None, budget=None, **kwargs):
        if budget is not None:
            kwargs["timeout"] = budget  # An injected BUSY that never clears need not take 3 s.
        db = self.open(*args, factory=Probe, **kwargs)
        db.attempts, db.before, db.release = self.attempts, before, release
        return db

    def ledger_case(self):
        case = fixture.RunCase()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_explicit_original_still_uses_one_native_wait(self):
        for key, budget in ((None, 3), (self.key, 1)):
            self.attempts.clear()
            with closing(self.probe(self.path, timeout=budget, before=Mock(side_effect=busy()))) as db:
                with self.assertRaises(sqlite3.OperationalError):
                    rt.lock_step(db, key, exited=lambda: True, short=False)
                self.assertEqual(self.attempts, [budget * 1000])

    def test_real_locks_release_before_begin_and_live_read(self):
        for key in (None, self.key):
            with self.subTest(key=key), closing(self.probe(self.path, timeout=1, release=self.owner.commit)) as db:
                self.attempts.clear()
                self.owner.execute("UPDATE live SET enabled=1")
                self.owner.execute("BEGIN EXCLUSIVE")
                self.owner.execute("UPDATE live SET enabled=0")
                result = rt.lock_step(db, key, short=True)
                self.assertEqual(self.attempts, [5, 5])
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 1000)
                if key is None:
                    self.assertTrue(db.in_transaction)
                    db.rollback()
                else:
                    self.assertEqual(result, ("ticket", 0, 999))

    def test_first_deadline_limits_all_attempts_and_original_timeout_returns(self):
        for key, timeout, deadline in ((None, 3, None), (self.key, 1, None), (self.key, 1, 0.02)):
            with self.subTest(key=key, deadline=deadline), patch.object(rt, "time") as clock:
                self.attempts.clear()
                now = 0
                clock.monotonic.side_effect = lambda: now / 1000

                def stall(sql):
                    nonlocal now
                    self.assertLessEqual(len(self.attempts), 601)
                    now += self.attempts[-1]
                    raise busy()

                with closing(self.probe(self.path, timeout=timeout, before=stall)) as db:
                    with self.assertRaises(sqlite3.OperationalError):
                        rt.lock_step(db, key, deadline=deadline, short=True)
                    self.assertLessEqual(max(self.attempts), 5)
                    self.assertAlmostEqual(now, 1000 * (deadline or timeout), delta=1)
                    self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], timeout * 1000)

    def test_non_busy_or_open_transaction_never_retried(self):
        for code in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_BUSY):
            fail = Mock(side_effect=busy(code))
            with self.subTest(code=code), closing(self.probe(self.path, before=fail)) as db:
                if code == sqlite3.SQLITE_BUSY:
                    db.execute("BEGIN")
                with self.assertRaises(sqlite3.OperationalError):
                    rt.lock_step(db, short=True)
                fail.assert_called_once()

    def test_known_transient_extended_busy_before_entry_or_read(self):
        self.assertEqual(self.owner.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        for code in (sqlite3.SQLITE_BUSY_RECOVERY, sqlite3.SQLITE_BUSY_TIMEOUT):
            for key in (None, self.key):
                retry = Mock(side_effect=[busy(code), None])
                with self.subTest(code=code, key=key), closing(self.probe(self.path, before=retry)) as db:
                    rt.lock_step(db, key, short=True)
                    self.assertEqual(retry.call_count, 2)
                    self.assertEqual(db.in_transaction, key is None)

    def test_real_wal_snapshot_conflict_does_not_retry_the_transaction(self):
        self.assertEqual(self.owner.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        with closing(self.open(self.path, isolation_level=None)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM live").fetchall()
            self.owner.execute("UPDATE live SET enabled=0")
            with self.assertRaises(sqlite3.OperationalError) as blocked:
                reader.execute("UPDATE live SET enabled=1")
            self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY_SNAPSHOT)
            fail = Mock(side_effect=blocked.exception)
            with closing(self.probe(self.path, before=fail)) as db:
                with self.assertRaises(sqlite3.OperationalError):
                    rt.lock_step(db, short=True)
                fail.assert_called_once()
        self.assertEqual(self.owner.execute("SELECT enabled FROM live").fetchone(), (0,))

    def test_body_and_commit_fail_once_even_with_busy_result(self):
        def connect(path, **kwargs):
            return self.probe(path, **{**kwargs, "timeout": 0.025})

        for stage, short in product(("body", "commit"), (True, None)):
            self.attempts.clear()
            self.owner.execute("BEGIN")
            self.owner.execute("SELECT * FROM live").fetchall()
            with (self.subTest(stage=stage, short=short), patch.object(rt.sqlite3, "connect", connect),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=short))):
                body = Mock()
                with self.assertRaises(sqlite3.OperationalError) as raised:
                    with rt.transaction(self.path) as db:
                        body()
                        db.execute("UPDATE live SET enabled=0")
                        if stage == "body":
                            raise busy()
                self.assertEqual(raised.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertEqual(self.attempts, [5])
                body.assert_called_once()
                self.owner.rollback()
                self.assertEqual(self.owner.execute("SELECT enabled FROM live").fetchone(), (1,))

    def test_expiry_while_waiting_for_begin_never_launches(self):
        for short in (True, None):
            case = self.ledger_case()
            self.attempts.clear()
            with (self.subTest(short=short), closing(self.open(case.path, isolation_level=None)) as writer,
                  patch.object(rt.sqlite3, "connect", partial(self.probe, release=writer.commit)),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=short)),
                  patch.object(rt.subprocess, "Popen") as spawn):
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE live SET expires=0")
                self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": "expired"})
                spawn.assert_not_called()
                self.assertEqual(self.attempts, [5, 5])
                self.assertFalse(case.launches())

    def test_unconfirmed_exit_cannot_settle_or_relaunch_during_busy_read(self):
        for alive, code, second in ((True, 0, busy(sqlite3.SQLITE_IOERR)), (False, None, None)):
            case = self.ledger_case()
            waiter, child = Mock(), Mock()
            waiter.is_alive.return_value = True
            child.poll.return_value = None
            reads = Mock(side_effect=[busy(), second])

            def uncertain(sql):
                if sql.startswith("SELECT"):
                    child.returncode = code
                    waiter.is_alive.return_value = alive
                    reads()

            with (self.subTest(alive=alive), patch.object(rt.sqlite3, "connect", partial(self.probe, before=uncertain)),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=True)),
                  patch.object(rt, "Thread", return_value=waiter),
                  patch.object(rt.subprocess, "Popen", return_value=child) as spawn):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
                self.assertEqual(reads.call_count, 2)
                self.assertEqual(case.rec.dispatch("op")["state"], "running")
                self.assertEqual(case.launches(), [("op", "running", None)])
                spawn.assert_called_once()
                child.kill.assert_called_once()

    def test_busy_at_child_deadline_stops_and_settles_once(self):
        for short, wait in ((False, 60), (True, 60), (True, 59.998)):
            case = self.ledger_case()
            clock, waiter, child = Mock(wraps=time), Mock(), Mock()
            clock.monotonic.return_value = 0
            waiter.is_alive.return_value = True
            child.returncode = None
            child.poll.side_effect = lambda: child.returncode

            def join(timeout=None):
                if timeout is not None:
                    clock.monotonic.return_value = wait
                else:
                    waiter.is_alive.return_value = False
                    child.returncode = -9

            def hold(sql):
                if sql.startswith("SELECT"):
                    clock.monotonic.return_value = 60
                    raise busy()

            waiter.join.side_effect = join
            with (self.subTest(short=short, wait=wait), patch.object(rt, "time", clock),
                  patch.object(rt.sqlite3, "connect", partial(self.probe, before=hold)),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=short)),
                  patch.object(rt, "Thread", return_value=waiter),
                  patch.object(rt.subprocess, "Popen", return_value=child) as spawn):
                result = case.rec.dispatch("op")
                self.assertEqual(result["state"], "timeout")
                self.assertEqual(case.rec.dispatch("op"), result)
                self.assertEqual(case.launches(), [("op", "timeout", -9)])
                spawn.assert_called_once()
                child.kill.assert_called_once()

    def test_busy_in_final_milliseconds_observes_exit_and_both_deadlines(self):
        for start, failed, expected in (
                (59.9941, 59.9941, "timeout"), (59.9995, 59.9995, "timeout"),
                (59.9995, 59.9995, "finished"), (59.9995, 59.9995, "unknown"),
                (59.9995, 59.9995, "early"), (58.9995, 59.9995, "budget"), (59.99, 59.99, "outside")):
            waiter, child, clock = Mock(), Mock(), Mock()
            clock.monotonic.return_value = 0
            clock.sleep.side_effect = AssertionError("unexpected polling outside final slice")
            waiter.is_alive.return_value = True
            child.returncode = None
            waits = []

            def join(seconds=None):
                if seconds is None:
                    child.returncode = -9
                elif not waits:
                    clock.monotonic.return_value = start
                    waits.append(seconds)
                else:
                    waits.append(seconds)
                    if expected in ("finished", "unknown"):
                        waiter.is_alive.return_value = False
                        child.returncode = 0 if expected == "finished" else None
                    elif expected == "timeout":
                        clock.monotonic.return_value += seconds

            def hold(sql):
                clock.monotonic.return_value = failed
                raise busy()

            waiter.join.side_effect = join
            receiver = rt.Receiver(self.path, "a", "b", "c", "d")
            with (self.subTest(start=start, result=expected), patch.object(rt, "time", clock),
                  patch.object(rt.sqlite3, "connect", partial(self.probe, before=hold)),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=expected != "outside")),
                  patch.object(rt, "Thread", return_value=waiter)):
                if expected in ("finished", "timeout"):
                    self.assertEqual(receiver._wait(child, Mock()), (0 if expected == "finished" else -9, expected))
                else:
                    error = rt.subprocess.SubprocessError if expected == "unknown" else sqlite3.OperationalError
                    with self.assertRaises(error):
                        receiver._wait(child, Mock())
                self.assertEqual(waits, [0.1] if expected in ("budget", "outside") else [0.1, 60 - failed])
                self.assertEqual(child.kill.call_count, int(expected == "timeout"))

    def test_exited_child_during_busy_read_still_needs_final_authority_check(self):
        case = self.ledger_case()
        waiter, child = Mock(), Mock()
        waiter.is_alive.return_value = True
        child.returncode = None

        def finish(sql):
            if sql.startswith("SELECT"):
                with closing(self.open(case.path, isolation_level=None)) as writer:
                    writer.execute("UPDATE live SET enabled=0")
                child.returncode = 0
                waiter.is_alive.return_value = False
                raise busy()

        with (patch.object(rt.sqlite3, "connect", partial(self.probe, before=finish)),
              patch.object(rt, "lock_step", partial(rt.lock_step, short=True)),
              patch.object(rt, "Thread", return_value=waiter),
              patch.object(rt.subprocess, "Popen", return_value=child) as spawn):
            result = case.rec.dispatch("op")
            self.assertEqual(result["state"], "historical")
            self.assertEqual(case.rec.dispatch("op"), result)
            spawn.assert_called_once()
            self.assertEqual(case.launches(), [("op", "historical", 0)])

    def test_native_busy_read_after_observed_exit_can_still_settle(self):
        case = self.ledger_case()
        waiter, child = Mock(), Mock()
        waiter.is_alive.return_value = True
        child.returncode = None

        def finish(sql):
            if sql.startswith("SELECT"):
                child.returncode = 0
                waiter.is_alive.return_value = False
                raise busy()

        with (patch.object(rt.sqlite3, "connect", partial(self.probe, before=finish)),
              patch.object(rt, "Thread", return_value=waiter),
              patch.object(rt.subprocess, "Popen", return_value=child) as spawn):
            result = case.rec.dispatch("op")
            self.assertEqual(result["state"], "finished")
            self.assertEqual(case.rec.dispatch("op"), result)
            spawn.assert_called_once()
            self.assertEqual(case.launches(), [("op", "finished", 0)])

    def block_start_entry(self, case, error=sqlite3.SQLITE_BUSY):
        entries = []

        def connect(*args, **kwargs):
            tries = []

            def block(sql):
                # The claim enters. The next transaction finds the ledger busy until its budget ends.
                if sql == "BEGIN IMMEDIATE":
                    if not tries:
                        entries.append(tries)
                    tries.append(sql)
                    if len(entries) == 2 and tries is entries[1]:
                        raise busy(error)

            return self.probe(*args, before=block, budget=.05, **kwargs)

        with (patch.object(rt.sqlite3, "connect", connect),
              patch.object(rt.subprocess, "Popen") as spawn):
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            self.assertEqual(len(entries), 2)
            self.assertEqual(case.rec.status("op")["state"], "claimed")
            self.assertEqual(case.launches(), [("op", "claimed", None)])
            spawn.assert_not_called()

    def test_owner_proves_unused_on_replay_without_relaunch_or_id_reuse(self):
        case = self.ledger_case()
        case.ctrl.limit(case.t, 1)
        self.block_start_entry(case)
        other = rt.Receiver(case.path, *case.ids)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(other.dispatch("op")["state"], "claimed")
            with patch.object(rt.sqlite3, "connect", partial(self.probe, before=Mock(side_effect=busy()), budget=.05)):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            self.assertEqual(case.rec.status("op")["state"], "claimed")
            unused = case.rec.dispatch("op")
            self.assertEqual(unused, dict(state="unused", started=None, finished=None, code=None))
            self.assertEqual(other.status("op"), unused)
            case.allow(case.t)
            self.assertEqual(case.rec.dispatch("op"), unused)
            case.allow(replace(case.t, operation="reused"))
            self.assertEqual(other.dispatch("reused"), dict(state="held", reason="reservation"))
            spawn.assert_not_called()
        fresh = replace(case.t, operation="next", reservation="lease-2", assignment="worker-2")
        case.allow(fresh)
        with patch.dict(rt.COMMANDS, test=("-c", "pass")):
            self.assertEqual(other.dispatch("next")["state"], "finished")
        self.assertEqual(case.launches(), [("next", "finished", 0), ("op", "unused", None)])

    def test_release_respects_visibility_and_new_grant_on_same_step(self):
        case = self.ledger_case()
        self.block_start_entry(case, sqlite3.SQLITE_BUSY_TIMEOUT)
        case.ctrl.set_history(case.t, readable=False)
        replacement = replace(case.t, assignment="next", operation="new", reservation="lease-2")
        case.allow(replacement)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(case.rec.dispatch("op"), {"state": "not_found"})
            self.assertEqual(case.rec.status("op"), {"state": "not_found"})
            case.ctrl.set_history(case.t, readable=True)
            self.assertEqual(case.rec.dispatch("op")["state"], "unused")
            with rt.transaction(case.path) as db:
                self.assertIsNone(rt.reason(db, replacement))
            spawn.assert_not_called()

    def test_parallel_owner_replays_settle_only_one_claim(self):
        case = self.ledger_case()
        self.block_start_entry(case, sqlite3.SQLITE_BUSY_RECOVERY)
        with (patch.object(rt.subprocess, "Popen") as spawn, ThreadPoolExecutor(5) as pool):
            states = [r["state"] for r in pool.map(case.rec.dispatch, ["op"] * 9)]
            self.assertIn("unused", states)
            self.assertLessEqual(set(states), {"claimed", "unused"})
            self.assertEqual(case.launches(), [("op", "unused", None)])
            with rt.transaction(case.path) as db:
                self.assertEqual(db.execute("SELECT enabled FROM live").fetchone()[0], 0)
                self.assertIsNone(db.execute("SELECT pool FROM launches").fetchone()[0])
            spawn.assert_not_called()

    def test_ambiguous_or_foreign_claim_is_never_refunded(self):
        for source in ("io", "snapshot", "supervisor", "body", "spawn", "pid"):
            with self.subTest(source=source):
                case = self.ledger_case()
                if source in ("body", "spawn"):
                    def check(*args, **kwargs):
                        if source == "body" and kwargs.get("owned"):
                            raise busy()
                    with (patch.object(rt, "reason", side_effect=check),
                          patch.object(rt.subprocess, "Popen", side_effect=busy()) as launch):
                        self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
                        self.assertEqual(launch.call_count, int(source == "spawn"))
                else:
                    if source == "supervisor":
                        case.rec.witness = Mock()
                    self.block_start_entry(case, {"io": sqlite3.SQLITE_IOERR,
                                                  "snapshot": sqlite3.SQLITE_BUSY_SNAPSHOT}.get(
                                                      source, sqlite3.SQLITE_BUSY))
                with (patch.object(rt.os, "getpid", return_value=-1 if source == "pid" else rt.os.getpid()),
                      patch.object(rt.subprocess, "Popen") as launch):
                    self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
                    launch.assert_not_called()

    def test_changed_claim_is_not_released(self):
        for change in ("UPDATE launches SET reservation='new'", "UPDATE launches SET pool='new'",
                       "UPDATE launches SET state='running'", "UPDATE launches SET started=1",
                       "UPDATE launches SET finished=1", "UPDATE launches SET code=0",
                       "UPDATE tasks SET ticket='{}'", "DELETE FROM tasks",
                       "DELETE FROM pending_starts", "UPDATE pending_starts SET stamp=randomblob(16)"):
            with self.subTest(sql=change):
                case = self.ledger_case()
                self.block_start_entry(case)
                with rt.transaction(case.path) as db:
                    db.execute(change)
                with patch.object(rt.subprocess, "Popen") as spawn:
                    before = case.launches()
                    self.assertNotEqual(case.rec.dispatch("op")["state"], "unused")
                    self.assertEqual(case.launches(), before)
                    spawn.assert_not_called()

    def test_opening_a_legacy_ledger_cannot_create_non_start_evidence(self):
        case = self.ledger_case()
        with rt.transaction(case.path) as db:
            db.execute("DROP TABLE pending_starts")
        self.block_start_entry(case)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            rt.Control(case.path)
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            with rt.transaction(case.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pending_starts").fetchone()[0], 0)
            spawn.assert_not_called()

    def test_uncertain_claim_commit_has_no_retryable_proof(self):
        case = self.ledger_case()

        class LostReply(sqlite3.Connection):
            def __exit__(self, *exc):
                super().__exit__(*exc)
                raise busy()

        with patch.object(rt.subprocess, "Popen") as spawn:
            with patch.object(rt.sqlite3, "connect", partial(self.open, factory=LostReply)):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            spawn.assert_not_called()

    def test_ambiguous_launch_after_claim_cannot_be_released_even_with_a_stamp(self):
        case = self.ledger_case()

        class AfterStart(sqlite3.Connection):
            def execute(self, sql, *params):
                if sql.startswith("UPDATE launches SET state='running'"):
                    raise busy()
                return super().execute(sql, *params)

        with (patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn,
              patch.dict(rt.COMMANDS, test=("-c", "pass"))):
            with patch.object(rt.sqlite3, "connect", partial(self.open, factory=AfterStart)):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            self.assertEqual(rt.Receiver(case.path, *case.ids).dispatch("op")["state"], "claimed")
            with rt.transaction(case.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pending_starts").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(pool) FROM launches").fetchone()[0], 1)
            spawn.assert_called_once()

    def test_project_receipt_reports_no_verdict_or_usage_for_unused(self):
        import mcp_project
        import project_manifest
        target = project_manifest.CHECK + ":" + "7" * 64
        with patch.object(rt, "baseline", return_value=target):
            case = self.ledger_case()
        case.rec = mcp_project.ProjectReceiver(case.path, *case.ids, directory=self.path.parent)
        self.block_start_entry(case)
        with patch.object(rt.subprocess, "Popen") as spawn:
            receipt = case.rec.dispatch("op")
            self.assertEqual(receipt["state"], "unused")
            self.assertEqual(receipt["usage"]["quantity"], 0)
            self.assertEqual(receipt["verdict"], "unverified")
            self.assertIsNone(receipt["code"])
            self.assertEqual(case.rec.status("op"), receipt)
            self.assertEqual(case.rec.dispatch("op"), receipt)
            with rt.transaction(case.path) as db:
                db.execute("UPDATE launches SET code=0")
            self.assertEqual(case.rec.status("op"), {"state": "reconcile"})
            spawn.assert_not_called()

    def block_final_entry(self, case, *, code=0, error=sqlite3.SQLITE_BUSY):
        # Real SQLite, real child, deterministic failure at final transaction entry.
        ended = []
        wait = case.rec._wait

        def observe(child, ticket):
            result = wait(child, ticket)
            self.assertEqual(result, (code, "finished"))
            ended.append(child.returncode)
            return result

        def block(sql):
            if ended and sql == "BEGIN IMMEDIATE":
                raise busy(error)

        with (patch.object(rt.sqlite3, "connect", partial(self.probe, before=block, budget=.05)),
              patch.object(case.rec, "_wait", side_effect=observe),
              patch.dict(rt.COMMANDS, test=("-c", f"raise SystemExit({code})"))):
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
        self.assertEqual(ended, [code])
        self.assertEqual(case.rec.status("op")["state"], "running")
        self.assertEqual(case.launches(), [("op", "running", None)])

    def test_owner_retries_only_final_entry_after_busy_with_observed_exit(self):
        case = self.ledger_case()
        self.block_final_entry(case, code=7)
        with patch.object(rt.subprocess, "Popen") as spawn:
            other = rt.Receiver(case.path, *case.ids)
            self.assertEqual(other.dispatch("op")["state"], "running")
            with patch.object(rt.sqlite3, "connect", partial(self.probe, before=Mock(side_effect=busy()), budget=.05)):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            result = case.rec.dispatch("op")
            self.assertEqual((result["state"], result["code"]), ("finished", 7))
            self.assertEqual(other.status("op"), result)
            self.assertEqual(case.rec.dispatch("op"), result)
            self.assertEqual(case.launches(), [("op", "finished", 7)])
            spawn.assert_not_called()

    def test_visibility_and_live_grant_rechecked_when_finishing_after_busy(self):
        case = self.ledger_case()
        self.block_final_entry(case)
        case.ctrl.revoke(case.t)
        case.ctrl.set_history(case.t, readable=False)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(case.rec.dispatch("op"), {"state": "not_found"})
            self.assertEqual(case.rec.status("op"), {"state": "not_found"})
            case.ctrl.set_history(case.t, readable=True)
            self.assertEqual(case.rec.dispatch("op")["state"], "historical")
            self.assertEqual(case.launches(), [("op", "historical", 0)])
            spawn.assert_not_called()

    def test_replay_cannot_finish_unrelated_or_unverified_launch(self):
        for change in ("started=started+1", "reservation='replaced'", "pool='other'",
                       "state='claimed'", "code=11", "finished=222"):
            with self.subTest(change=change):
                case = self.ledger_case()
                self.block_final_entry(case)
                with rt.transaction(case.path) as db:
                    db.execute("UPDATE launches SET " + change)
                with patch.object(rt.subprocess, "Popen") as spawn:
                    before = case.rec.status("op")
                    self.assertNotEqual(case.rec.dispatch("op")["state"], "finished")
                    self.assertEqual(case.rec.status("op"), before)
                    spawn.assert_not_called()

    def test_io_error_during_final_entry_is_not_a_retryable_lock(self):
        case = self.ledger_case()
        self.block_final_entry(case, error=sqlite3.SQLITE_IOERR)
        self.assertEqual(case.rec.dispatch("op")["state"], "running")

    def test_project_adapter_does_not_hide_a_recoverable_exit(self):
        import mcp_project
        import project_manifest
        directory = self.path.parent
        (directory / "manifest.json").write_bytes(b"{}")
        target = project_manifest.CHECK + ":" + "7" * 64
        with patch.object(rt, "baseline", return_value=target):
            case = self.ledger_case()
        case.rec = mcp_project.ProjectReceiver(case.path, *case.ids, directory=directory)
        with (patch.object(project_manifest, "target", return_value=target),
              patch.object(case.rec, "_command", return_value=("-c", "pass"))):
            self.block_final_entry(case)
            with patch.object(rt.subprocess, "Popen") as spawn:
                self.assertEqual(case.rec.dispatch("op")["state"], "finished")
                self.assertEqual(case.rec.status("op")["usage"]["quantity"], 1)
                spawn.assert_not_called()

    def test_concurrent_owner_replays_do_not_overwrite_the_exit(self):
        case = self.ledger_case()
        self.block_final_entry(case)
        with (patch.object(rt.subprocess, "Popen") as spawn,
              ThreadPoolExecutor(4) as pool):
            results = list(pool.map(case.rec.dispatch, ["op"] * 4))
            final = case.rec.status("op")
            self.assertEqual(final["state"], "finished")
            self.assertIn(final, results)
            self.assertTrue(all(r == final or r["state"] == "running" for r in results))
            spawn.assert_not_called()


class EntryOrder(unittest.TestCase):
    """The default way into a write transaction: one receipt tries at a time, a stop never queues."""
    setUp = RuntimeLocks.setUp
    probe = RuntimeLocks.probe
    ledger_case = RuntimeLocks.ledger_case

    def test_later_receipt_cannot_overtake_the_one_already_trying(self):
        order, settled = [], Event()
        clock = Mock(wraps=time)
        with ThreadPoolExecutor(1) as pool, patch.object(rt, "time", clock):
            def pause(seconds):
                # The later caller has found the entry occupied.
                if get_ident() != first:
                    settled.set()
                time.sleep(seconds)

            def later():
                try:
                    with rt.transaction(self.path):
                        order.append("later")
                finally:
                    settled.set()

            def arrive(sql):
                if not calls:
                    calls.append(pool.submit(later))
                    self.assertTrue(settled.wait(10))

            first, calls = get_ident(), []
            clock.sleep.side_effect = pause
            with closing(self.probe(self.path, timeout=3, before=arrive, isolation_level=None)) as db:
                with db:
                    rt.lock_step(db)
                    order.append("first")
            calls[0].result(timeout=10)
        self.assertEqual(order, ["first", "later"])

    def test_stop_uses_a_gap_that_opens_after_its_first_short_wait(self):
        case = self.ledger_case()
        with closing(self.open(case.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(rt.sqlite3, "connect", partial(self.probe, release=writer.rollback)):
                self.assertEqual(case.ctrl.revoke(case.t), 1)
        self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": "authority"})

    def occupy(self, path):
        """Stand in for another process that is already the one trying."""
        with closing(self.open(path)) as db:
            fd = rt._take_gate(db, time.monotonic() + 3)
        self.assertIsNotNone(fd)
        return fd

    def test_entry_is_free_again_before_the_transaction_body(self):
        with rt.transaction(self.path) as db:
            rt._leave_gate(self.occupy(self.path))
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)

    def test_stop_enters_while_a_receipt_is_already_trying(self):
        case = self.ledger_case()
        stopped = []

        def stop(sql):
            if not stopped:
                stopped.append(True)
                stopped.append(case.ctrl.revoke(case.t))

        # revoke opens its own connection, so only the receipt's one carries the hook.
        real = rt.sqlite3.connect
        hooked = iter([partial(self.probe, before=stop)])
        with (patch.object(rt.sqlite3, "connect", lambda *a, **k: next(hooked, real)(*a, **k)),
              patch.object(rt.subprocess, "Popen") as spawn):
            self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": "authority"})
            spawn.assert_not_called()
        self.assertEqual(stopped, [True, 1])
        self.assertFalse(case.launches())

    def test_stop_is_recorded_while_the_entry_stays_occupied(self):
        case = self.ledger_case()
        fd = self.occupy(case.path)
        try:
            with patch.object(rt, "_take_gate", side_effect=AssertionError("a stop lined up")):
                self.assertEqual(case.ctrl.revoke(case.t), 1)
        finally:
            rt._leave_gate(fd)
        self.assertEqual(case.rec.dispatch("op")["reason"], "authority")

    def test_receipt_still_enters_when_stops_keep_winning(self):
        case = self.ledger_case()
        other = replace(case.t, operation="other", reservation="lease-2", step="integrate")
        case.allow(other)
        wins = []
        with closing(self.open(case.path, isolation_level=None)) as holder:
            def win(sql):
                # A stop takes the ledger ahead of twenty consecutive tries of the same receipt.
                if sql == "BEGIN IMMEDIATE" and len(wins) < 20:
                    self.assertEqual(case.ctrl.revoke(other), 1)
                    wins.append(sql)
                    holder.execute("BEGIN IMMEDIATE")

            real = rt.sqlite3.connect
            hooked = iter([partial(self.probe, before=win, release=holder.rollback)])
            with (patch.object(rt.sqlite3, "connect", lambda *a, **k: next(hooked, real)(*a, **k)),
                  patch.dict(rt.COMMANDS, test=("-c", "pass"))):
                self.assertEqual(case.rec.dispatch("op")["state"], "finished")
        self.assertEqual(len(wins), 20)
        self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_receipt_enters_beside_a_stop_that_is_still_waiting(self):
        case = self.ledger_case()
        other = replace(case.t, operation="other", reservation="lease-2", step="integrate")
        case.allow(other)
        waiting, both = set(), Event()

        def blocked():
            waiting.add(get_ident())
            if len(waiting) == 2:
                both.set()

        with (closing(self.open(case.path, isolation_level=None)) as writer, ThreadPoolExecutor(2) as pool,
              patch.object(rt.sqlite3, "connect", partial(self.probe, release=blocked)),
              patch.dict(rt.COMMANDS, test=("-c", "pass"))):
            writer.execute("BEGIN IMMEDIATE")
            stop = pool.submit(case.ctrl.revoke, other)
            receipt = pool.submit(case.rec.dispatch, "op")
            self.assertTrue(both.wait(10))
            writer.rollback()
            self.assertEqual(stop.result(timeout=10), 1)
            self.assertEqual(receipt.result(timeout=30)["state"], "finished")
        self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_unusable_gate_falls_back_to_one_original_wait(self):
        gate = Path(str(self.path) + "-gate")
        for source in ("open", "lock"):
            self.attempts.clear()
            if source == "open":
                gate.mkdir()
            fail = (Mock(side_effect=OSError(errno.ENOLCK, "no locks")) if source == "lock"
                    else Mock(side_effect=AssertionError("opened")))
            with (self.subTest(source=source), patch.object(rt, "_try_gate", fail),
                  closing(self.probe(self.path, timeout=3, before=Mock(side_effect=busy()))) as db):
                with self.assertRaises(sqlite3.OperationalError):
                    rt.lock_step(db)
                self.assertEqual(len(self.attempts), 1)
                self.assertGreater(self.attempts[0], 2500)
                self.assertLessEqual(self.attempts[0], 3000)
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)
                self.assertEqual(fail.call_count, int(source == "lock"))
            if source == "open":
                gate.rmdir()

    def test_unusable_gate_still_waits_for_a_real_writer(self):
        case = self.ledger_case()
        Path(str(case.path) + "-gate").unlink()
        Path(str(case.path) + "-gate").mkdir()
        with (closing(self.open(case.path, isolation_level=None, check_same_thread=False)) as writer,
              ThreadPoolExecutor(1) as pool, patch.dict(rt.COMMANDS, test=("-c", "pass"))):
            writer.execute("BEGIN IMMEDIATE")
            entered = Event()
            with patch.object(rt.sqlite3, "connect", partial(self.probe, before=lambda sql: entered.set())):
                receipt = pool.submit(case.rec.dispatch, "op")
                self.assertTrue(entered.wait(10))
                writer.rollback()
                self.assertEqual(receipt.result(timeout=30)["state"], "finished")
        self.assertEqual(case.ctrl.revoke(case.t), 1)

    def test_memory_ledger_has_no_gate(self):
        with closing(self.open(":memory:", isolation_level=None)) as db:
            self.assertIsNone(rt._take_gate(db, time.monotonic()))
            rt.lock_step(db)
            self.assertTrue(db.in_transaction)

    def test_waiting_in_line_and_for_the_ledger_share_one_budget(self):
        for line in (0, 2, 3):
            with self.subTest(line=line), patch.object(rt, "time") as clock:
                self.attempts.clear()
                now = 0

                def pause(seconds):
                    nonlocal now
                    now += max(seconds, .001)

                def line_up(fd):
                    if now < line:
                        raise OSError(errno.EACCES, "occupied")

                def stall(sql):
                    nonlocal now
                    self.assertLessEqual(len(self.attempts), 601)
                    now += self.attempts[-1] / 1000
                    raise busy()

                clock.monotonic.side_effect = lambda: now
                clock.sleep.side_effect = pause
                with (patch.object(rt, "_try_gate", line_up),
                      closing(self.probe(self.path, timeout=3, before=stall)) as db):
                    with self.assertRaises(sqlite3.OperationalError):
                        rt.lock_step(db)
                    self.assertAlmostEqual(now, 3, delta=.01)
                    self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)

    def test_occupied_line_never_blocks_a_free_ledger_past_the_budget(self):
        fd = self.occupy(self.path)
        try:
            with closing(self.probe(self.path, timeout=.05, isolation_level=None)) as db:
                rt.lock_step(db)
                self.assertTrue(db.in_transaction)
                self.assertEqual(self.attempts, [0])
        finally:
            rt._leave_gate(fd)

    def test_forced_exit_of_the_one_trying_or_writing_releases_everything(self):
        for step in ("line", "transaction"):
            case = self.ledger_case()
            code = "\n".join((
                "import sys, time, sqlite3", "import runtime as rt",
                "db = sqlite3.connect(sys.argv[1], isolation_level=None)",
                "rt._take_gate(db, time.monotonic() + 3)",
                "sys.argv[2] == 'line' or db.execute('BEGIN IMMEDIATE')",
                "sys.argv[2] == 'line' or db.execute('UPDATE live SET enabled=0')",
                "print('held', flush=True)", "time.sleep(60)"))
            with (self.subTest(step=step), patch.dict(rt.COMMANDS, test=("-c", "pass")),
                  subprocess.Popen([sys.executable, "-B", "-c", code, str(case.path), step],
                                   cwd=Path(rt.__file__).parent, stdout=subprocess.PIPE, text=True) as owner):
                try:
                    self.assertEqual(owner.stdout.readline().strip(), "held")
                    with closing(self.open(case.path)) as db:
                        self.assertIsNone(rt._take_gate(db, time.monotonic()))
                finally:
                    owner.kill()
                owner.wait(10)
                # The interrupted write is rolled back. The original grant still applies once.
                self.assertEqual(case.rec.dispatch("op")["state"], "finished")
                self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_same_operation_beside_the_original_wait_starts_and_charges_once(self):
        case = self.ledger_case()
        step = rt.lock_step
        turn = iter(range(10**6))

        def mixed(db, key=None, **kwargs):
            # Hosts still running the previous version do not know about the line.
            return step(db, key, **kwargs, **({"short": False} if next(turn) % 2 else {}))

        with (patch.object(rt, "lock_step", mixed), patch.dict(rt.COMMANDS, test=("-c", "pass")),
              patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn,
              ThreadPoolExecutor(6) as pool):
            peers = [rt.Receiver(case.path, *case.ids) for _ in range(12)]
            states = {r["state"] for r in pool.map(lambda peer: peer.dispatch("op"), peers)}
        self.assertIn("finished", states)
        self.assertLessEqual(states, {"claimed", "running", "finished"})
        spawn.assert_called_once()
        self.assertEqual(case.launches(), [("op", "finished", 0)])
        with rt.transaction(case.path) as db:
            self.assertEqual(db.execute("SELECT count(pool) FROM launches").fetchone()[0], 1)

    def block_entry(self, position, error=sqlite3.SQLITE_BUSY):
        """Keep one transaction of the next call out until its whole budget ends."""
        entries = []

        def connect(*args, **kwargs):
            tries = []

            def block(sql):
                if sql == "BEGIN IMMEDIATE":
                    if not tries:
                        entries.append(tries)
                    tries.append(sql)
                    if len(entries) == position and tries is entries[-1]:
                        raise busy(error)

            return self.probe(*args, before=block, budget=.05, **kwargs)

        return patch.object(rt.sqlite3, "connect", connect)

    def test_busy_before_the_claim_is_named_and_the_same_operation_can_be_sent_again(self):
        for error in rt._TRANSIENT_BUSY:
            case = self.ledger_case()
            with (self.subTest(error=error), patch.dict(rt.COMMANDS, test=("-c", "pass")),
                  patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
                with self.block_entry(1, error):
                    self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile", "reason": "entry_busy"})
                spawn.assert_not_called()
                self.assertFalse(case.launches())
                self.assertFalse(case.rec._deferred)
                self.assertEqual(case.rec.dispatch("op")["state"], "finished")
                self.assertEqual(case.rec.dispatch("op")["state"], "finished")
                spawn.assert_called_once()
                self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_busy_entry_does_not_claim_that_another_call_never_started(self):
        case = self.ledger_case()
        with patch.dict(rt.COMMANDS, test=("-c", "pass")):
            self.assertEqual(rt.Receiver(case.path, *case.ids).dispatch("op")["state"], "finished")
        with patch.object(rt.subprocess, "Popen") as spawn:
            with self.block_entry(1):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile", "reason": "entry_busy"})
            self.assertEqual(case.rec.dispatch("op")["state"], "finished")
            spawn.assert_not_called()

    def test_other_failures_have_no_entry_reason(self):
        for error in (sqlite3.SQLITE_IOERR, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT):
            case = self.ledger_case()
            with self.subTest(error=error), self.block_entry(1, error):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})

        class LostReply(sqlite3.Connection):
            def __exit__(self, *exc):
                super().__exit__(*exc)
                raise busy()

        case = self.ledger_case()
        with (self.subTest(stage="claim commit"), patch.object(rt.subprocess, "Popen") as spawn,
              patch.object(rt.sqlite3, "connect", partial(self.open, factory=LostReply))):
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            spawn.assert_not_called()
        case = self.ledger_case()
        with (self.subTest(stage="claim body"), patch.object(rt.subprocess, "Popen") as spawn,
              patch.object(rt, "reason", side_effect=busy())):
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            spawn.assert_not_called()
        # Later entries follow a durable claim, or a child that already ran.
        for position, starts in ((2, 0), (3, 1)):
            case = self.ledger_case()
            with (self.subTest(position=position), patch.dict(rt.COMMANDS, test=("-c", "pass")),
                  patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
                with self.block_entry(position):
                    self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
                with self.block_entry(1):
                    self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
                self.assertEqual(spawn.call_count, starts)

    def test_entry_reason_reaches_the_project_receiver_unchanged(self):
        import mcp_project
        import project_manifest
        directory = self.path.parent
        (directory / "manifest.json").write_bytes(b"{}")
        target = project_manifest.CHECK + ":" + "7" * 64
        with patch.object(rt, "baseline", return_value=target):
            case = self.ledger_case()
        client = mcp_project.ProjectReceiver(case.path, *case.ids, directory=directory)
        with patch.object(project_manifest, "target", return_value=target), self.block_entry(1):
            self.assertEqual(client.dispatch("op"), {"state": "reconcile", "reason": "entry_busy"})
        self.assertFalse(case.launches())

    def test_gate_that_is_another_file_is_never_opened(self):
        gate = Path(str(self.path) + "-gate")
        other = self.path.with_name("other.db")
        with closing(self.open(other)) as db:
            db.executescript(rt.SCHEMA)
        real = os.open

        def guard(path, *args, **kwargs):
            self.assertNotEqual(str(path), str(gate))
            return real(path, *args, **kwargs)

        def link():
            os.link(self.path, gate)

        def another_ledger():
            other.rename(gate)

        def symlink():
            try:
                gate.symlink_to(self.path)
            except OSError:
                self.skipTest("symlinks unavailable")

        def linked_empty_file():
            gate.touch()
            os.link(gate, self.path.with_name("spare"))

        for make in (link, another_ledger, symlink, linked_empty_file):
            with self.subTest(make=make.__name__):
                make()
                try:
                    with patch.object(rt.os, "open", guard), rt.transaction(self.path) as db:
                        self.assertTrue(db.in_transaction)
                finally:
                    gate.unlink()

    def test_gate_linked_to_the_ledger_keeps_sqlite_exclusion(self):
        case = self.ledger_case()
        gate = Path(str(case.path) + "-gate")
        gate.unlink(missing_ok=True)
        os.link(case.path, gate)
        code = "\n".join((
            "import sqlite3, sys", "db = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)",
            "try: db.execute('BEGIN IMMEDIATE')",
            "except sqlite3.OperationalError as error: print(error.sqlite_errorname)",
            "else: print('entered')"))

        def intrude():
            return subprocess.run([sys.executable, "-B", "-c", code, str(case.path)],
                                  capture_output=True, text=True, timeout=30).stdout.strip()

        with closing(self.open(case.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(intrude(), "SQLITE_BUSY")
            with closing(self.open(case.path, timeout=.05, isolation_level=None)) as db:
                with self.assertRaises(sqlite3.OperationalError) as raised:
                    rt.lock_step(db)
            # On POSIX, closing any descriptor of the ledger drops all of this process's locks on it.
            self.assertEqual(intrude(), "SQLITE_BUSY")
            self.assertEqual(raised.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            writer.rollback()
        with patch.dict(rt.COMMANDS, test=("-c", "pass")):
            self.assertEqual(case.rec.dispatch("op")["state"], "finished")
        self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_failure_to_leave_the_gate_restores_the_wait(self):
        leave = rt._leave_gate

        def fail(fd):
            leave(fd)
            raise OSError(errno.EIO, "close failed")

        with (patch.object(rt, "_leave_gate", fail),
              closing(self.open(self.path, timeout=3, isolation_level=None)) as db):
            with self.assertRaises(OSError):
                rt.lock_step(db)
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)
        case = self.ledger_case()
        with patch.object(rt, "_leave_gate", fail), patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            spawn.assert_not_called()
        self.assertFalse(case.launches())

    def pair(self, path):
        """Add the second ledger that a supervising host keeps beside the first."""
        for file in (path, str(path) + ".watch"):
            with closing(self.open(file)) as db, db:
                db.execute("CREATE TABLE watch_pair(id TEXT PRIMARY KEY)")
                db.execute("INSERT INTO watch_pair VALUES('same')")

    def test_paired_ledger_is_checked_within_the_same_budget(self):
        self.pair(self.path)
        waits, now = [], 0

        class Observer(sqlite3.Connection):
            def execute(self, sql, *params):
                nonlocal now
                if sql == "BEGIN IMMEDIATE":
                    now += 2  # Another writer held the first ledger for two seconds.
                elif "observer" in sql:
                    waits.append(super().execute("PRAGMA busy_timeout").fetchone()[0])
                    now += .4
                return super().execute(sql, *params)

        with (patch.object(rt.sqlite3, "connect", partial(self.open, factory=Observer)),
              patch.object(rt, "time") as clock):
            clock.monotonic.side_effect = lambda: now
            with rt.transaction(self.path) as db:
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)
        self.assertEqual(len(waits), 3)
        for left, limit in zip(waits, (1000, 600, 200)):
            self.assertAlmostEqual(left, limit, delta=1)

    def test_busy_paired_ledger_is_also_before_the_claim(self):
        case = self.ledger_case()
        self.pair(case.path)
        with (closing(self.open(str(case.path) + ".watch", isolation_level=None)) as observer,
              patch.object(rt.sqlite3, "connect", partial(self.probe, budget=.05)),
              patch.object(rt.subprocess, "Popen") as spawn):
            observer.execute("BEGIN EXCLUSIVE")
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile", "reason": "entry_busy"})
            spawn.assert_not_called()
            self.assertFalse(case.rec._deferred)
            observer.rollback()
        self.assertFalse(case.launches())

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_forked_child_keeping_the_gate_does_not_stop_entry(self):
        case = self.ledger_case()
        code = "\n".join((
            "import os, sys, time, sqlite3", "import runtime as rt",
            "db = sqlite3.connect(sys.argv[1], isolation_level=None)",
            "assert rt._take_gate(db, time.monotonic() + 3) is not None",
            "child = os.fork()",
            "child and print(child, flush=True)", "time.sleep(60)"))
        with subprocess.Popen([sys.executable, "-B", "-c", code, str(case.path)],
                              cwd=Path(rt.__file__).parent, stdout=subprocess.PIPE, text=True) as owner:
            child = None
            try:
                child = int(owner.stdout.readline())
                owner.kill()
                owner.wait(10)
                with closing(self.open(case.path)) as db:
                    self.assertIsNone(rt._take_gate(db, time.monotonic()))
                with (patch.dict(rt.COMMANDS, test=("-c", "pass")),
                      patch.object(rt.sqlite3, "connect", partial(self.probe, budget=.05))):
                    self.assertEqual(case.rec.dispatch("op")["state"], "finished")
                    self.assertEqual(case.ctrl.revoke(case.t), 1)
                self.assertEqual(case.launches(), [("op", "finished", 0)])
            finally:
                owner.kill()
                if child:
                    os.kill(child, signal.SIGKILL)
        rt._leave_gate(self.occupy(case.path))
