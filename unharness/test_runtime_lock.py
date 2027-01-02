"""Bounded SQLite waits on disposable ledgers. No real grants or clients."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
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


class Contended:
    """Virtual clock and lock for one write entry. Models the check times of SQLite's default busy handler."""
    DELAYS = 1, 2, 5, 10, 15, 20, 25, 25, 25, 50, 50, 100

    def __init__(self, target, free, code=sqlite3.SQLITE_BUSY):
        self.target, self.free, self.code = target, free, code
        self.now = self.entries = 0
        self.start, self.tries = None, []
        self.clock = Mock(wraps=time)
        self.clock.monotonic.side_effect = lambda: self.now / 1000
        self.clock.sleep.side_effect = self.sleep

    def sleep(self, seconds):
        self.now += seconds * 1000

    def wait(self, timeout):
        self.tries.append(timeout)
        if self.start is None:
            self.start = self.now
        until, step = self.now + timeout, 0
        while not self.free(self.now - self.start):
            if self.now >= until:
                raise busy(self.code)
            self.now = min(until, self.now + self.DELAYS[min(step, len(self.DELAYS) - 1)])
            step += 1

    def connect(self, *args, **kwargs):
        case = self

        class Entry(sqlite3.Connection):
            number = None

            def execute(self, sql, *params):
                if sql == "BEGIN IMMEDIATE":
                    if self.number is None:
                        case.entries += 1
                        self.number = case.entries
                    if self.number == case.target:
                        case.wait(super().execute("PRAGMA busy_timeout").fetchone()[0])
                return super().execute(sql, *params)

        return self.open(*args, factory=Entry, **kwargs)

    open = staticmethod(sqlite3.connect)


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

    def probe(self, *args, before=None, release=None, **kwargs):
        db = self.open(*args, factory=Probe, **kwargs)
        db.attempts, db.before, db.release = self.attempts, before, release
        return db

    def ledger_case(self):
        case = fixture.RunCase()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_default_still_uses_one_native_wait(self):
        for key, budget in ((None, 3), (self.key, 1)):
            self.attempts.clear()
            with closing(self.probe(self.path, timeout=budget, before=Mock(side_effect=busy()))) as db:
                with self.assertRaises(sqlite3.OperationalError):
                    rt.lock_step(db, key, exited=lambda: True)
                self.assertEqual(self.attempts, [budget * 1000])

    def contended(self, case, model, receiver=None, *, code=0):
        with (patch.object(rt, "time", model.clock), patch.object(rt.sqlite3, "connect", model.connect),
              patch.dict(rt.COMMANDS, test=("-c", f"raise SystemExit({code})")),
              patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
            return (receiver or case.rec).dispatch("op"), spawn.call_count

    @staticmethod
    def between_native_checks(ms):
        # Free for 60 ms of every 100, but never at 328, 428, ..., 2928 or 3000 ms.
        return ms >= 300 and ms % 100 >= 40

    def test_receiver_entries_take_a_lock_released_between_native_checks(self):
        case = self.ledger_case()
        model = Contended(1, self.between_native_checks)
        with (patch.object(rt.sqlite3, "connect", model.connect), self.assertRaises(sqlite3.OperationalError)):
            with rt.transaction(case.path):
                self.fail("the native wait must miss every release")
        self.assertEqual((model.tries, model.now), ([3000], 3000))
        for entry in (1, 2, 3):  # Before the claim, before the launch, after the exit.
            with self.subTest(entry=entry):
                case = self.ledger_case()
                model = Contended(entry, self.between_native_checks)
                result, starts = self.contended(case, model)
                self.assertEqual((result["state"], starts), ("finished", 1))
                self.assertEqual(case.launches(), [("op", "finished", 0)])
                self.assertEqual(set(model.tries), {5})
                self.assertAlmostEqual(model.now, 340, delta=5)

    def test_receiver_lock_held_past_the_budget_keeps_each_outcome(self):
        for entry, recorded, replayed, starts in (
                (1, [], "finished", 0),
                (2, [("op", "claimed", None)], "unused", 0),
                (3, [("op", "running", None)], "finished", 1)):
            with self.subTest(entry=entry):
                case = self.ledger_case()
                model = Contended(entry, lambda ms: False)
                self.assertEqual(self.contended(case, model), ({"state": "reconcile"}, starts))
                self.assertAlmostEqual(model.now, 3000, delta=1)
                self.assertEqual(case.launches(), recorded)
                open_lock = Contended(None, None)
                result, again = self.contended(case, open_lock)
                self.assertEqual((result["state"], starts + again), (replayed, int(replayed == "finished")))
                for receiver in (case.rec, rt.Receiver(case.path, *case.ids)):
                    self.assertEqual(self.contended(case, open_lock, receiver), (result, 0))

    def test_new_receiver_can_resend_a_request_blocked_before_its_claim(self):
        case = self.ledger_case()
        self.assertEqual(self.contended(case, Contended(1, lambda ms: False)), ({"state": "reconcile"}, 0))
        with (patch.dict(rt.COMMANDS, test=("-c", "pass")), ThreadPoolExecutor(4) as pool,
              patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
            peers = [rt.Receiver(case.path, *case.ids) for _ in range(3)]
            results = list(pool.map(lambda rec: rec.dispatch("op"), [case.rec, *peers]))
            self.assertIn("finished", [result["state"] for result in results])
            spawn.assert_called_once()
        self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_receiver_never_retries_after_entering_a_transaction(self):
        for entry, starts in ((1, 0), (2, 0), (3, 1)):
            with self.subTest(entry=entry):
                case = self.ledger_case()
                model = Contended(None, None)
                check = rt.check_pair

                def body(db):
                    if db.in_transaction and model.entries == entry:
                        raise busy()
                    return check(db)

                bodies = Mock(side_effect=body)
                with patch.object(rt, "check_pair", bodies):
                    self.assertEqual(self.contended(case, model), ({"state": "reconcile"}, starts))
                self.assertEqual((model.entries, bodies.call_count), (entry, entry))

    def test_supervisor_write_other_than_a_stop_misses_those_releases(self):
        case = self.ledger_case()
        model = Contended(1, self.between_native_checks)
        with (patch.object(rt, "time", model.clock), patch.object(rt.sqlite3, "connect", model.connect),
              self.assertRaises(sqlite3.OperationalError)):
            case.ctrl.limit(case.t, 1)
        self.assertEqual((model.tries, model.now), ([3000], 3000))

    def test_watch_writes_take_a_lock_released_between_native_checks(self):
        import supervised

        receiver = rt.os.getpid()
        child = Mock(pid=receiver + 1, returncode=0,
                     args=[sys.executable, "-E", "-s", "-B", *rt.COMMANDS["test"]])
        parent = Mock(pid=receiver)
        parent.wait.return_value = supervised._RECOVER_EXITED
        for name, phase in (("permit", "permitted"), ("exited", "exited"),
                            ("recover", "exited"), ("_resolve", "exited")):
            with self.subTest(write=name):
                case = self.ledger_case()
                watch = supervised.Watch(case.path, "owner", receiver)
                with rt.transaction(case.path) as db:
                    db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'claimed',NULL,NULL,NULL)",
                               (*supervised.key(case.t), case.t.pool, case.t.reservation))
                    watch.claim(db, case.t)
                if name != "permit":
                    watch.permit(case.t)
                    with rt.transaction(case.path) as db:
                        started = rt.now_ms()
                        db.execute("UPDATE launches SET state='running',started=?", (started,))
                        watch.started(db, case.t, child, started)
                if name in ("recover", "_resolve"):
                    watch.exited(case.t, child, 0, "finished")
                write = partial(getattr(watch, name), *{
                    "permit": (case.t,), "exited": (case.t, child, 0, "finished"),
                    "recover": (parent, {}), "_resolve": (parent, case.t, {})}[name])
                model = Contended(1, self.between_native_checks)
                # Windows has no SIGKILL, which the recovery writes compare exit codes against.
                with (patch.object(supervised, "signal", Mock(SIGKILL=9)),
                      patch.object(rt, "time", model.clock),
                      patch.object(rt.sqlite3, "connect", model.connect)):
                    write()
                self.assertEqual(set(model.tries), {5})
                self.assertAlmostEqual(model.now, 340, delta=5)
                with rt.transaction(case.path) as db:
                    self.assertEqual(db.execute("SELECT phase FROM watch_record").fetchone()[0], phase)
                if name in ("recover", "_resolve"):
                    self.assertEqual(case.launches(), [("op", "finished", 0)])

    def test_stop_uses_a_gap_that_opens_after_its_first_short_wait(self):
        case = self.ledger_case()
        with closing(self.open(case.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(rt.sqlite3, "connect", partial(self.probe, release=writer.rollback)):
                self.assertEqual(case.ctrl.revoke(case.t), 1)
        self.assertEqual(self.attempts, [5, 5])
        self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": "authority"})

    def test_stop_gives_up_within_the_original_budget_and_changes_nothing(self):
        case, now = self.ledger_case(), 0

        def stall(sql):
            nonlocal now
            self.assertLessEqual(len(self.attempts), 601)
            now += self.attempts[-1]
            raise busy()

        with (patch.object(rt, "time") as clock,
              patch.object(rt.sqlite3, "connect", partial(self.probe, before=stall))):
            clock.monotonic.side_effect = lambda: now / 1000
            with self.assertRaises(sqlite3.OperationalError):
                case.ctrl.revoke(case.t)
        self.assertEqual(max(self.attempts), 5)
        self.assertAlmostEqual(now, 3000, delta=1)
        with closing(self.open(case.path)) as db:
            self.assertEqual(db.execute("SELECT enabled FROM live").fetchall(), [(1,)])

    def test_other_writes_keep_one_native_wait(self):
        case = self.ledger_case()
        self.block_start_entry(case)
        with patch.object(rt.sqlite3, "connect", partial(self.probe, before=Mock(side_effect=busy()))):
            # The owner returns the unspent unit before anything else.
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            self.assertEqual(self.attempts, [3000])
            for write in (partial(case.ctrl.grant, case.t, enabled=False, expires=0),
                          partial(case.ctrl.limit, case.t, 1), partial(case.ctrl.register, case.t),
                          partial(case.ctrl.set_history, case.t, readable=False),
                          partial(case.ctrl.publish, case.t, case.plan, case.snap)):
                self.attempts.clear()
                with self.subTest(write=write.func.__name__), self.assertRaises(sqlite3.OperationalError):
                    write()
                self.assertEqual(self.attempts, [3000])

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

        for stage in ("body", "commit"):
            self.attempts.clear()
            self.owner.execute("BEGIN")
            self.owner.execute("SELECT * FROM live").fetchall()
            with (self.subTest(stage=stage), patch.object(rt.sqlite3, "connect", connect),
                  patch.object(rt, "lock_step", partial(rt.lock_step, short=True))):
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
        case = self.ledger_case()
        with (closing(self.open(case.path, isolation_level=None)) as writer,
              patch.object(rt.sqlite3, "connect", partial(self.probe, release=writer.commit)),
              patch.object(rt, "lock_step", partial(rt.lock_step, short=True)),
              patch.object(rt.subprocess, "Popen") as spawn):
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE live SET expires=0")
            self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": "expired"})
            spawn.assert_not_called()
            self.assertEqual(self.attempts, [5, 5])
            self.assertFalse(case.launches())

    def test_revocation_and_elapsed_expiry_while_waiting_for_dispatch_entries(self):
        for entry, change, expected in (
                (1, "revoke", "authority"),
                (1, "elapsed", "expired"),
                (2, "revoke", "authority"),
                (2, "elapsed", "expired")):
            with self.subTest(entry=entry, change=change):
                case = self.ledger_case()
                case.ctrl.limit(case.t, 1)
                start_ms = 1_000_000
                expires_ms = start_ms + 50
                clock = [start_ms]
                case.ctrl.grant(case.t, enabled=True, expires=expires_ms)
                writer = self.open(case.path, isolation_level=None)
                self.addCleanup(writer.close)
                state = {"entries": 0, "blocked": 0, "armed": False}
                if entry == 1:
                    writer.execute("BEGIN IMMEDIATE")
                    if change == "revoke":
                        writer.execute("UPDATE live SET enabled=0")
                    state["armed"] = True

                open_db = self.open

                class ContendEntry(sqlite3.Connection):
                    def __exit__(self, *exc):
                        result = super().__exit__(*exc)
                        if entry == 2 and state["entries"] == 1 and not state["armed"]:
                            writer.execute("BEGIN IMMEDIATE")
                            if change == "revoke":
                                writer.execute("UPDATE live SET enabled=0")
                            state["armed"] = True
                        return result

                    def execute(self, sql, *params):
                        if sql == "BEGIN IMMEDIATE":
                            state["entries"] += 1
                            if state["entries"] == entry and state["armed"]:
                                try:
                                    return super().execute(sql, *params)
                                except sqlite3.OperationalError as error:
                                    if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                                        state["blocked"] += 1
                                        if change == "elapsed":
                                            clock[0] = expires_ms
                                        writer.commit()
                                        state["armed"] = False
                                    raise
                        return super().execute(sql, *params)

                with (patch.object(rt, "now_ms", side_effect=lambda: clock[0]),
                      patch.object(rt.sqlite3, "connect", partial(open_db, factory=ContendEntry)),
                      patch.object(rt, "lock_step", partial(rt.lock_step, short=True)),
                      patch.object(rt.subprocess, "Popen") as spawn):
                    self.assertEqual(case.rec.dispatch("op"), {"state": "held", "reason": expected})
                    spawn.assert_not_called()
                self.assertEqual((state["blocked"], state["entries"]), (1, entry + 1))
                self.assertFalse(case.launches())
                with rt.transaction(case.path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM pending_starts").fetchone()[0], 0)
                # The unspent budget unit remains available for a new authorized grant.
                fresh = replace(case.t, operation="next", reservation="lease-2", assignment="worker-2")
                case.ctrl.register(fresh)
                case.ctrl.grant(fresh, enabled=True, expires=clock[0] + 60_000)
                with (patch.object(rt, "now_ms", side_effect=lambda: clock[0]),
                      patch.dict(rt.COMMANDS, test=("-c", "pass")),
                      patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
                    self.assertEqual(case.rec.dispatch("next")["state"], "finished")
                    spawn.assert_called_once()
                self.assertEqual(case.launches(), [("next", "finished", 0)])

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

    def test_busy_monitor_settles_only_after_confirmed_stop(self):
        for block_settlement in (False, True):
            case = self.ledger_case()
            children = []
            wait = case.rec._wait
            with self.subTest(block_settlement=block_settlement), closing(
                    self.open(case.path, isolation_level=None)) as holder:
                def block_read(child, ticket):
                    # Start blocking after the launch has committed.
                    children.append(child)
                    holder.execute("BEGIN EXCLUSIVE")
                    result = wait(child, ticket)
                    if not block_settlement:
                        holder.rollback()
                    return result

                with (patch.dict(rt.COMMANDS, test=("-c", "import time; time.sleep(15)")),
                      patch.object(case.rec, "_wait", side_effect=block_read),
                      patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
                    result = case.rec.dispatch("op")
                    self.assertIs(type(children[0].returncode), int)
                    if block_settlement:
                        self.assertEqual(result, {"state": "reconcile"})
                        holder.rollback()
                        self.assertEqual(case.rec.status("op")["state"], "running")
                        case.ctrl.revoke(case.t)
                        result = case.rec.dispatch("op")
                    self.assertEqual(result["state"], "stopped")
                    self.assertEqual(result["code"], children[0].returncode)
                    self.assertEqual(case.rec.dispatch("op"), result)
                    self.assertEqual(case.launches(), [("op", "stopped", result["code"])])
                    spawn.assert_called_once()

    def test_busy_monitor_requires_matching_watch_records(self):
        from supervised import Watch

        for conflict in (False, True):
            case = self.ledger_case()
            watch = Watch(case.path, "owner", rt.os.getpid())
            receiver = rt.Receiver(case.path, *case.ids, witness=watch)
            wait = receiver._wait
            children = []

            def block_read(child, ticket):
                children.append(child)
                with closing(self.open(case.path, isolation_level=None)) as db:
                    db.execute("BEGIN EXCLUSIVE")
                    result = wait(child, ticket)
                    db.rollback()
                if conflict:
                    with rt.transaction(case.path) as db:
                        db.execute("UPDATE observer.watch_record SET child=child+1")
                return result

            with (self.subTest(conflict=conflict),
                  patch.dict(rt.COMMANDS, test=("-c", "import time; time.sleep(15)")),
                  patch.object(receiver, "_wait", side_effect=block_read),
                  patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as spawn):
                result = receiver.dispatch("op")
                child, = children
                self.assertIs(type(child.returncode), int)
                if conflict:
                    self.assertEqual(result, {"state": "reconcile"})
                    self.assertEqual(receiver.dispatch("op")["state"], "running")
                    self.assertEqual(case.launches(), [("op", "running", None)])
                    with rt.transaction(case.path) as db:
                        with self.assertRaises(ValueError):
                            watch.record(db, case.t)
                else:
                    self.assertEqual(result["state"], "stopped")
                    self.assertEqual(receiver.dispatch("op"), result)
                    with rt.transaction(case.path) as db:
                        proof = watch.record(db, case.t, "exited")
                        self.assertEqual((proof["child"], proof["outcome"], proof["code"]),
                                         (child.pid, "stopped", child.returncode))
                        self.assertEqual(result["code"], proof["code"])
                spawn.assert_called_once()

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
                if expected in ("budget", "outside"):
                    self.assertEqual(receiver._wait(child, Mock()), (-9, "stopped"))
                elif expected in ("finished", "timeout"):
                    self.assertEqual(receiver._wait(child, Mock()), (0 if expected == "finished" else -9, expected))
                else:
                    error = rt.subprocess.SubprocessError if expected == "unknown" else sqlite3.OperationalError
                    with self.assertRaises(error):
                        receiver._wait(child, Mock())
                self.assertEqual(waits, [0.1] if expected in ("budget", "outside") else [0.1, 60 - failed])
                self.assertEqual(child.kill.call_count, int(expected in ("timeout", "budget", "outside")))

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
        model = Contended(2, lambda ms: False, error)
        self.assertEqual(self.contended(case, model), ({"state": "reconcile"}, 0))
        self.assertEqual(model.entries, 2)
        self.assertEqual(case.rec.status("op")["state"], "claimed")
        self.assertEqual(case.launches(), [("op", "claimed", None)])

    def test_owner_proves_unused_on_replay_without_relaunch_or_id_reuse(self):
        case = self.ledger_case()
        case.ctrl.limit(case.t, 1)
        self.block_start_entry(case)
        other = rt.Receiver(case.path, *case.ids)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(other.dispatch("op")["state"], "claimed")
            self.assertEqual(self.contended(case, Contended(1, lambda ms: False)), ({"state": "reconcile"}, 0))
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
        model = Contended(3, lambda ms: False, error)
        wait = case.rec._wait

        def observe(child, ticket):
            result = wait(child, ticket)
            self.assertEqual(result, (code, "finished"))
            self.assertEqual(model.entries, 2)
            ended.append(child.returncode)
            return result

        with patch.object(case.rec, "_wait", side_effect=observe):
            self.assertEqual(self.contended(case, model, code=code), ({"state": "reconcile"}, 1))
        self.assertEqual((ended, model.entries), ([code], 3))
        self.assertEqual(case.rec.status("op")["state"], "running")
        self.assertEqual(case.launches(), [("op", "running", None)])

    def test_owner_retries_only_final_entry_after_busy_with_observed_exit(self):
        case = self.ledger_case()
        self.block_final_entry(case, code=7)
        with patch.object(rt.subprocess, "Popen") as spawn:
            other = rt.Receiver(case.path, *case.ids)
            self.assertEqual(other.dispatch("op")["state"], "running")
            self.assertEqual(self.contended(case, Contended(1, lambda ms: False)), ({"state": "reconcile"}, 0))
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

    def test_dispatch_commit_failure_after_launch_keeps_claimed_without_relaunch(self):
        case = self.ledger_case()
        open_ = self.open
        real_popen = rt.subprocess.Popen
        reader = open_(case.path, isolation_level=None)
        self.addCleanup(reader.close)

        def connect(path, **kwargs):
            return open_(path, **{**kwargs, "timeout": 0.025})

        def popen_then_hold_reader(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM live").fetchall()
            return child

        with (patch.dict(rt.COMMANDS, test=("-c", "pass")),
              patch.object(rt.sqlite3, "connect", connect),
              patch.object(rt.subprocess, "Popen", side_effect=popen_then_hold_reader) as spawn):
            self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            reader.rollback()
            self.assertEqual(case.launches(), [("op", "claimed", None)])
            self.assertEqual(case.rec._deferred, {})
            with rt.transaction(case.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pending_starts").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(pool) FROM launches").fetchone()[0], 1)
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            self.assertEqual(rt.Receiver(case.path, *case.ids).dispatch("op")["state"], "claimed")
            spawn.assert_called_once()

    def test_record_unused_commit_busy_is_not_deferred(self):
        case = self.ledger_case()
        self.block_start_entry(case)
        open_ = self.open
        reader = open_(case.path, isolation_level=None)
        self.addCleanup(reader.close)
        counts = {"begins": 0, "launches": 0, "live": 0}

        class HoldOnCommit(sqlite3.Connection):
            def execute(self, sql, *params):
                result = super().execute(sql, *params)
                if sql == "BEGIN IMMEDIATE":
                    counts["begins"] += 1
                if sql.startswith("UPDATE launches SET state='unused'"):
                    counts["launches"] += 1
                if sql.startswith("UPDATE live SET enabled=0"):
                    counts["live"] += 1
                    reader.execute("BEGIN")
                    reader.execute("SELECT * FROM launches").fetchall()
                return result

        def connect(path, **kwargs):
            return open_(path, **{**kwargs, "timeout": 0.025, "factory": HoldOnCommit})

        with patch.object(rt.subprocess, "Popen") as spawn:
            with patch.object(rt.sqlite3, "connect", connect):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            reader.rollback()
            self.assertEqual(counts, {"begins": 1, "launches": 1, "live": 1})
            self.assertEqual(case.rec._deferred, {})
            self.assertEqual(case.launches(), [("op", "claimed", None)])
            with rt.transaction(case.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pending_starts").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT pool FROM launches").fetchone()[0], case.t.pool)
                self.assertEqual(db.execute("SELECT enabled FROM live").fetchone()[0], 1)
            self.assertEqual(case.rec.dispatch("op")["state"], "claimed")
            spawn.assert_not_called()

    def test_record_exit_witness_busy_is_not_deferred(self):
        from supervised import Watch

        case = self.ledger_case()
        watch = Watch(case.path, "owner", rt.os.getpid())
        receiver = rt.Receiver(case.path, *case.ids, witness=watch)
        with (patch.object(rt.sqlite3, "connect", partial(self.probe, before=Mock(side_effect=busy()))),
              self.assertRaises(sqlite3.OperationalError)):
            receiver._record_exit(case.t, 1, 0, "finished")
        self.assertEqual(receiver._deferred, {})

    def test_record_exit_commit_busy_rolls_back_and_is_not_deferred(self):
        case = self.ledger_case()
        self.block_final_entry(case, code=7)
        open_ = self.open
        reader = open_(case.path, isolation_level=None)
        self.addCleanup(reader.close)
        counts = {"begins": 0, "updates": 0}

        class HoldOnCommit(sqlite3.Connection):
            def execute(self, sql, *params):
                result = super().execute(sql, *params)
                if sql == "BEGIN IMMEDIATE":
                    counts["begins"] += 1
                if sql.startswith("UPDATE launches SET state=?,finished=?,code=?"):
                    counts["updates"] += 1
                    reader.execute("BEGIN")
                    reader.execute("SELECT * FROM launches").fetchall()
                return result

        def connect(path, **kwargs):
            return open_(path, **{**kwargs, "timeout": 0.025, "factory": HoldOnCommit})

        with patch.object(rt.subprocess, "Popen") as spawn:
            with patch.object(rt.sqlite3, "connect", connect):
                self.assertEqual(case.rec.dispatch("op"), {"state": "reconcile"})
            reader.rollback()
            self.assertEqual(counts, {"begins": 1, "updates": 1})
            self.assertEqual(case.rec._deferred, {})
            self.assertEqual(case.launches(), [("op", "running", None)])
            self.assertEqual(case.rec.dispatch("op")["state"], "running")
            spawn.assert_not_called()

    def test_watch_permit_commit_busy_rolls_back_waiting_phase(self):
        import supervised

        case = self.ledger_case()
        watch = supervised.Watch(case.path, "owner", rt.os.getpid())
        with rt.transaction(case.path) as db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'claimed',NULL,NULL,NULL)",
                       (*supervised.key(case.t), case.t.pool, case.t.reservation))
            watch.claim(db, case.t)

        open_ = self.open
        reader = open_(case.path, isolation_level=None)
        self.addCleanup(reader.close)
        real_write = watch.write

        def write_then_hold(db, t, update, *values):
            real_write(db, t, update, *values)
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM watch_record").fetchall()

        def connect(path, **kwargs):
            return open_(path, **{**kwargs, "timeout": 0.025})

        with (patch.object(watch, "write", side_effect=write_then_hold),
              patch.object(rt.sqlite3, "connect", connect)):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                watch.permit(case.t)
        self.assertEqual(raised.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        reader.rollback()
        with rt.transaction(case.path) as db:
            self.assertEqual(db.execute("SELECT phase FROM watch_record").fetchone()[0], "waiting")
        watch.permit(case.t)
        with rt.transaction(case.path) as db:
            self.assertEqual(db.execute("SELECT phase FROM watch_record").fetchone()[0], "permitted")
        with self.assertRaises(ValueError):
            watch.permit(case.t)
