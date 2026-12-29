"""AT-10, 32, 33. Trusted local peers, positive revocation proof and missing proof."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import unittest

from failover import Supervisor, permit, refund, rt, run, tr


class Unused(unittest.TestCase):
    def test_exact_proof_and_single_return(self):
        with TemporaryDirectory() as tmp:
            a, b = tr.tickets()
            db = Path(tmp) / "control.db"
            owner = Supervisor(db)
            end = rt.now_ms() + 60000
            proof = dict(fenced=a.encode(), expires=end)
            self.assertEqual(owner.reserve(a, end), "reserved")
            owner.launch(a, "A", lambda *_: lambda: None)
            self.assertFalse(refund(owner, a, "A", proof))
            owner.revoke(a)
            self.assertFalse(refund(owner, a, "B", proof))
            for bad in (None, {}, dict(proof, expires=end+1), dict(proof, extra=True),
                        dict(proof, fenced=replace(a, assignment="other").encode())):
                self.assertFalse(refund(owner, a, "A", bad))
            self.assertEqual(owner.reserve(b, end, a), "unconfirmed")
            with ThreadPoolExecutor(4) as workers:
                winners = list(workers.map(lambda _: refund(owner, a, "A", proof), range(4)))
            self.assertEqual(sum(winners), 1)
            self.assertEqual(Supervisor(db).reserve(b, end, a), "reserved")
            for role in ("child", "parent"):
                self.assertEqual(owner.report(a, "A", role, 0), "conflict")
            self.assertEqual(owner.history(b), {"reserve": 1})
            self.assertNotIn("settle", owner.history(a))

    def test_acceptance_persists_before_delivery(self):
        with TemporaryDirectory() as tmp:
            a, _ = tr.tickets()
            owner = Supervisor(Path(tmp)/"control.db")
            end = rt.now_ms()+60000
            receipt = dict(entered=a.encode(), expires=end)
            owner.reserve(a, end)
            self.assertFalse(permit(owner, a, "A", receipt))
            owner.launch(a, "A", lambda *_: lambda: None)
            self.assertFalse(permit(owner, a, "B", receipt))
            self.assertFalse(permit(owner, a, "A", dict(receipt, expires=end+1)))
            self.assertTrue(permit(owner, a, "A", receipt))
            self.assertFalse(permit(owner, a, "A", receipt))
            owner.revoke(a)
            restarted = Supervisor(owner.path)
            self.assertFalse(refund(restarted, a, "A", dict(fenced=a.encode(), expires=end)))

    def test_prior_exit_prevents_refund(self):
        with TemporaryDirectory() as tmp:
            a, _ = tr.tickets()
            owner = Supervisor(Path(tmp)/"control.db")
            end = rt.now_ms()+60000
            owner.reserve(a, end)
            owner.launch(a, "A", lambda *_: lambda: None)
            owner.revoke(a)
            self.assertEqual(owner.report(a, "A", "parent", 0), "pending")
            self.assertFalse(refund(owner, a, "A", dict(fenced=a.encode(), expires=end)))


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring") and hasattr(socket, "send_fds"),
                     "Linux and CPython 3.12+")
class Failover(unittest.TestCase):
    def test_untouched_work_has_one_refund_after_proof(self):
        for case in ("partial", "stalled", "unknown-clock"):
            with self.subTest(case=case), TemporaryDirectory() as tmp:
                result = run(Path(tmp), case)
                self.assertEqual(result["starts"], [0, 1])
                self.assertEqual(result["returned"], 1)
                self.assertEqual(result["settled"], [0, 1])
                self.assertEqual(result["late"], "fenced")
                self.assertEqual(result["recovery"], 1)

    def test_simultaneous_rollback_is_an_unsafe_negative_control(self):
        with TemporaryDirectory() as tmp:
            result = run(Path(tmp), "negative-control")
            self.assertTrue(result["unsafe_return"])
            self.assertEqual(result["starts"], [1, 1])

    def test_unknown_is_not_unused(self):
        for case, count in (("missing", 0), ("handoff", 0), ("permit-lost", 0),
                            ("killed", 1), ("rollback", 1), ("joint-rollback", 1)):
            with self.subTest(case=case), TemporaryDirectory() as tmp:
                result = run(Path(tmp), case)
                self.assertEqual(result["starts"], [count, 0])
                self.assertEqual(result["returned"], 0)
                self.assertEqual(result["settled"], [0, 0])
                self.assertEqual(result["recovery"], 1)
