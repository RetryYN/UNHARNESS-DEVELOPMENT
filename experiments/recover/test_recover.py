from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
import multiprocessing as mp

from recover import Assignment, Ledger, transaction


def publish_race(path, order, barrier, revision, gate):
    host = Ledger(path, clock=lambda: 10)
    barrier.wait(timeout=10)
    host.publish(order, gate, "B", 200, revision=revision)


class Recovery(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "trial.db"
        self.now = 10
        self.revision = 0
        self.host = self.reopen()
        self.a = Assignment("op", "rev1", "A", 1)
        self.b = replace(self.a, worker="B", generation=2)
        self.host.register(self.a, expires=100)
        self.publish()

    def reopen(self):
        return Ledger(self.path, clock=lambda: self.now)

    def publish(self, gate="ready", worker="B", until=200):
        self.revision += 1
        self.assertTrue(self.host.publish(self.a, gate, worker, until, revision=self.revision))

    def record(self, *facts, order=None):
        for fact in facts:
            self.assertTrue(self.host.record(order or self.a, fact), fact)

    def assignments(self):
        with transaction(self.path) as db:
            return [tuple(row) for row in db.execute(
                "SELECT operation,worker,generation FROM assignments ORDER BY operation,generation")]

    def test_delayed_ready_cannot_clear_a_decision(self):
        self.record("stopped", "revoked", "unused")
        self.publish("decision")
        host = self.reopen()
        self.assertFalse(host.publish(self.a, "ready", "B", 200, revision=1))
        self.assertFalse(host.publish(self.a, "ready", "B", 200, revision=2))
        self.assertFalse(host.publish(self.a, "decision", "C", 200, revision=2))
        self.assertFalse(host.publish(self.a, "decision", "B", 201, revision=2))
        self.assertTrue(host.publish(self.a, "decision", "B", 200, revision=2))
        self.assertEqual(host.check("op").state, "decision")
        self.publish()
        self.assertEqual(host.check("op").state, "reassigned")

    def test_competing_publishers_keep_latest_limit(self):
        self.record("stopped", "revoked", "unused")
        ctx = mp.get_context("spawn")
        barrier = ctx.Barrier(2)
        writers = [ctx.Process(target=publish_race, args=(self.path, self.a, barrier, rev, gate))
                   for rev, gate in [(2, "ready"), (3, "limited")]]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join(timeout=20)
            self.assertEqual(writer.exitcode, 0)
        self.assertEqual(self.host.check("op").state, "limited")
        self.assertTrue(self.host.publish(self.a, "ready", "B", 200, revision=4))
        self.assertEqual(self.host.check("op").assignment, self.b)

    def test_invalid_revisions_leave_the_offer_intact(self):
        for rev in (True, 0, -1, 2**63, "2", 2.0, None):
            with self.assertRaises(ValueError):
                self.host.publish(self.a, "limited", revision=rev)
        self.assertEqual(self.host.check("op").state, "unreceived")

    def test_progress_and_silence_are_not_stop_evidence(self):
        self.assertEqual(self.host.check("op").state, "unreceived")
        self.record("started")
        self.now = 99
        self.assertEqual(self.host.check("op").state, "running")
        self.now = 100
        self.assertEqual(self.host.check("op").state, "running")
        self.record("stopped")
        self.assertFalse(self.host.record(self.a, "unused"))
        self.assertEqual(self.host.check("op").reason, "already-started")
        self.assertEqual(self.assignments(), [("op", "A", 1)])

    def test_late_receipt_while_stop_is_unconfirmed_wins(self):
        self.record("started", "stop-requested")
        self.assertEqual(self.host.check("op").state, "stopping")
        self.record("received")
        self.assertFalse(self.host.record(self.a, "stopped"))
        self.assertEqual(self.host.check("op").state, "received")
        self.assertEqual(self.assignments(), [("op", "A", 1)])

    def test_stopped_requires_both_invalidation_and_positive_proof(self):
        self.record("stopped")
        self.assertEqual(self.host.check("op").reason, "still-valid")
        self.assertFalse(self.host.record(self.a, "unused"))
        self.record("revoked")
        self.assertEqual(self.host.check("op").reason, "execution-unknown")
        self.assertFalse(self.host.record(replace(self.a, target="rev2"), "unused"))
        self.record("unused")
        self.assertEqual(self.host.check("op").state, "reassigned")
        for fact in ("started", "received", "revoked", "stopped"):
            self.assertFalse(self.host.record(self.a, fact))
        self.assertFalse(self.host.publish(self.a, "decision", "C", 300, revision=5))
        for wrong in (replace(self.b, target="rev2"), replace(self.b, generation=1),
                      replace(self.b, worker="A")):
            self.assertFalse(self.host.record(wrong, "received"))
        self.assertEqual(self.host.check("op").state, "unreceived")
        self.record("received", order=self.b)
        self.assertEqual(self.host.check("op").assignment, self.b)

    def test_expiry_and_unused_do_not_confirm_stop(self):
        self.now = 100
        self.record("stop-requested", "unused")
        self.assertEqual(self.host.check("op").state, "stopping")
        self.assertFalse(self.host.record(self.a, "received"))
        self.record("stopped")
        self.assertEqual(self.host.check("op").assignment, self.b)

    def test_limit_recovery_rechecks_in_flight_work(self):
        self.record("started")
        self.publish("limited")
        self.now = 70
        self.assertEqual(self.host.check("op").state, "limited")
        self.record("received")
        self.publish()
        self.assertEqual(self.host.check("op").state, "received")
        self.assertEqual(self.assignments(), [("op", "A", 1)])

    def test_stale_ready_cannot_clear_any_hold(self):
        for gate in ("unavailable", "limited", "decision"):
            order = replace(self.a, operation=gate)
            self.host.register(order, expires=100)
            self.assertTrue(self.host.publish(order, "ready", "B", 200, revision=1))
            self.record("stopped", "revoked", "unused", order=order)
            self.assertTrue(self.host.publish(order, gate, revision=2))
            self.assertFalse(self.host.publish(order, "ready", "B", 200, revision=1))
            self.assertEqual(self.host.check(gate).state, gate)
            self.assertTrue(self.host.publish(order, "ready", "B", 200, revision=3))
            self.assertEqual(self.host.check(gate).state, "reassigned")
        self.assertEqual(self.host.check("missing").state, "unavailable")

    def test_unavailable_keeps_known_assignment(self):
        self.publish("unavailable")
        self.assertEqual(self.host.check("op").assignment, self.a)
        self.assertIsNone(self.host.check("missing").assignment)

    def test_confirmed_receipt_survives_observation_loss(self):
        for case in ("before", "during", "rollback"):
            with self.subTest(case=case):
                self.now = 10
                order = replace(self.a, operation=case)
                self.host.register(order, expires=100)
                if case == "during":
                    self.record("started", order=order)
                    self.assertTrue(self.host.publish(order, "unavailable", revision=1))
                self.record("received", order=order)
                if case == "before":
                    self.assertTrue(self.host.publish(order, "unavailable", revision=1))
                if case == "rollback":
                    self.now = 9
                    self.assertFalse(self.host.publish(order, "ready", "B", 200, revision=1))
                    self.now = 10
                result = self.reopen().check(case)
                self.assertEqual((result.state, result.assignment), ("received", order))
                self.assertIsNotNone(result.receipt)
                self.assertEqual(self.host.check(case), result)

    def test_stopped_after_start_reports_execution_even_before_expiry(self):
        self.record("started", "stopped")
        self.assertEqual(self.host.check("op").reason, "already-started")

    def test_late_result_requires_a_recorded_start(self):
        for case in ("stopped", "revoked", "rollback", "expired", "limited"):
            for started in (False, True):
                with self.subTest(case=case, started=started):
                    self.now += 2
                    order = replace(self.a, operation=f"{case}-{started}")
                    expires = self.now + 90
                    self.host.register(order, expires=expires)
                    if started:
                        self.record("started", order=order)
                    if case == "stopped":
                        self.record("stopped", order=order)
                    elif case == "revoked":
                        self.record("stop-requested", "revoked", order=order)
                    elif case == "rollback":
                        self.now -= 1
                    else:
                        if case == "limited":
                            self.assertTrue(self.host.publish(order, "limited", revision=1))
                        self.now = expires
                    self.assertFalse(self.host.record(replace(order, worker="C"), "received"))
                    self.assertEqual(self.host.record(order, "received"), started)
                    if started:
                        self.assertFalse(self.host.record(order, "received"))
                        self.assertFalse(self.host.record(order, "unused"))
                        self.assertEqual(self.reopen().check(order.operation).state, "received")

    def test_decision_only_holds_one_operation(self):
        self.record("stopped", "revoked", "unused")
        self.publish("decision")
        other = Assignment("other", "rev2", "C", 1)
        self.host.register(other, expires=100)
        self.assertTrue(self.host.publish(other, "ready", "D", 200, revision=1))
        self.record("stopped", "revoked", "unused", order=other)
        held, moved = [self.host.check(op) for op in ("op", "other")]
        self.assertEqual(held.state, "decision")
        self.assertEqual(moved.state, "reassigned")
        self.record("received", order=moved.assignment)
        self.assertEqual(self.host.check("other").state, "received")
        self.publish()
        self.assertEqual(self.host.check("op").state, "reassigned")

    def test_two_connections_reassign_once_even_if_successor_stops(self):
        self.record("stopped", "revoked", "unused")
        barrier = Barrier(2, timeout=5)

        def compete(host):
            barrier.wait()
            return host.check("op")

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(compete, [self.host, self.reopen()]))
        self.assertCountEqual([r.state for r in results], ["reassigned", "unreceived"])
        self.assertEqual([r.assignment for r in results], [self.b, self.b])
        self.assertTrue(self.host.publish(self.b, "ready", "C", 300, revision=1))
        self.record("stopped", "revoked", "unused", order=self.b)
        self.assertEqual(self.host.check("op").reason, "already-reassigned")
        self.assertEqual(self.assignments(), [("op", "A", 1), ("op", "B", 2)])

    def test_lost_responses_reopen_and_follow_original_operation(self):
        self.record("stopped", "revoked", "unused")
        self.host.check("op")  # Lose the committed reassignment response.
        host = self.reopen()
        pending = host.check("op")
        self.assertEqual((pending.state, pending.assignment), ("unreceived", self.b))
        host.record(pending.assignment, "received")  # Lose this response too.
        receipt = self.reopen().check("op")
        self.assertEqual((receipt.state, receipt.assignment), ("received", self.b))
        self.assertIsNotNone(receipt.receipt)
        self.assertFalse(host.record(self.b, "received"))
        self.assertEqual(host.check("op"), receipt)
        self.assertEqual(self.assignments(), [("op", "A", 1), ("op", "B", 2)])

    def test_withdrawal_stop_and_limit_recovery_in_any_order(self):
        for i, events in enumerate(permutations(("revoked", "stopped", "ready"))):
            with self.subTest(events=events):
                order = replace(self.a, operation=f"order-{i}")
                self.host.register(order, expires=100)
                self.assertTrue(self.host.publish(order, "limited", revision=1))
                for event in events:
                    if event == "ready":
                        self.assertTrue(self.host.publish(order, "ready", "B", 200, revision=2))
                        self.assertFalse(self.host.publish(order, "limited", revision=1))
                    else:
                        self.record(event, order=order)
                    self.assertEqual(self.host.check(order.operation).assignment, order)
                self.assertEqual(self.host.check(order.operation).reason, "execution-unknown")
                self.record("unused", order=order)
                moved = self.host.check(order.operation)
                self.assertEqual(moved.state, "reassigned")
                self.assertFalse(self.host.record(order, "stopped"))
                self.assertFalse(self.host.record(order, "revoked"))
                self.assertFalse(self.host.publish(order, "ready", "C", 300, revision=3))
                self.record("received", order=moved.assignment)
                self.assertEqual(self.host.check(order.operation).state, "received")

    def test_lost_handoff_and_receipt_during_clock_rollback(self):
        self.record("revoked", "stopped", "unused")
        self.now = 30
        self.host.check("op")  # Lost handoff response.
        self.now = 29
        host = self.reopen()
        pending = host.check("op")
        self.assertEqual((pending.state, pending.assignment), ("clock-rollback", self.b))
        self.assertFalse(host.record(self.b, "started"))
        self.now = 31
        host.record(self.b, "received")  # Lost receipt response.
        self.now = 28
        receipt = self.reopen().check("op")
        self.assertEqual((receipt.state, receipt.assignment), ("received", self.b))
        self.assertIsNotNone(receipt.receipt)
        self.now = 32
        self.assertEqual(host.check("op"), receipt)
        self.assertEqual(self.assignments(), [("op", "A", 1), ("op", "B", 2)])

    def test_lost_publish_reply_replay_at_expiry_then_rollback(self):
        self.record("revoked", "stopped", "unused")
        self.host.publish(self.a, "ready", "B", 50, revision=2)
        self.now = 50
        self.assertTrue(self.reopen().publish(self.a, "ready", "B", 50, revision=2))
        self.now = 49
        self.assertEqual(self.reopen().check("op").state, "clock-rollback")
        self.now = 50
        self.assertEqual(self.host.check("op").reason, "replacement")
        self.assertTrue(self.host.publish(self.a, "ready", "B", 80, revision=3))
        self.assertEqual(self.host.check("op").state, "reassigned")
        self.now = 80
        self.assertFalse(self.host.publish(self.a, "ready", "B", 50, revision=2))
        self.now = 79
        self.assertFalse(self.reopen().record(self.b, "received"))

    def test_clock_rollback_cannot_revive_or_extend_a_grant(self):
        self.now = 100
        self.assertEqual(self.host.check("op").reason, "stop-unconfirmed")
        self.now = 90
        host = self.reopen()
        self.assertFalse(host.record(self.a, "started"))
        self.assertEqual(host.check("op").state, "clock-rollback")
        self.now = 100
        self.record("stopped", "unused")
        self.assertEqual(host.check("op").state, "reassigned")
        self.now = 200
        host.check("op")
        self.now = 199
        self.assertFalse(host.record(self.b, "received"))

    def test_revocation_during_rollback_survives_clock_recovery(self):
        self.now = 9
        self.record("revoked", "stopped")
        self.assertFalse(self.host.record(self.a, "unused"))
        self.assertEqual(self.host.check("op").state, "clock-rollback")
        self.now = 10
        self.assertFalse(self.host.record(self.a, "received"))
        self.assertEqual(self.host.check("op").reason, "execution-unknown")
        self.record("unused")
        self.assertEqual(self.host.check("op").state, "reassigned")

    def test_new_grant_during_rollback_needs_fresh_observation(self):
        self.record("revoked", "stopped", "unused")
        self.now = 9
        self.revision += 1
        self.assertFalse(self.host.publish(self.a, "ready", "C", 200, revision=self.revision))
        self.now = 10
        self.assertFalse(self.host.publish(self.a, "ready", "C", 200, revision=2))
        self.assertFalse(self.host.publish(self.a, "ready", "B", 200, revision=1))
        self.assertEqual(self.host.check("op").state, "unavailable")
        self.publish("decision")
        self.now = 9
        self.revision += 1
        self.assertFalse(self.host.publish(self.a, "ready", "B", 200, revision=self.revision))
        self.now = 10
        self.assertEqual(self.host.check("op").state, "decision")
        self.publish()
        self.assertEqual(self.host.check("op").state, "reassigned")

    def test_recheck_replacement_identity_and_deadline(self):
        self.record("stopped", "revoked", "unused")
        self.publish(worker="A")
        self.assertEqual(self.host.check("op").reason, "replacement")
        self.publish(until=10)
        self.assertEqual(self.host.check("op").reason, "replacement")
        self.publish()
        self.assertEqual(self.host.check("op").state, "reassigned")


if __name__ == "__main__":
    unittest.main()
