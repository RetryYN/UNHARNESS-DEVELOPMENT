"""AT-10/32/33. After the old command entered, a disabled grant alone cannot prove non-use."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import shutil
import socket
import sys
from tempfile import TemporaryDirectory
import unittest

import failover
from late_transfer import Fence, Supervisor, call, permit, refund, request, rt, send_decision, starts, tr


class DisabledGrant(unittest.TestCase):
    def test_exact_receipt_and_durable_single_return(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = tr.tickets()
            end = rt.now_ms() + 60000
            owner = Supervisor(root / "controller.db")
            fence = Fence(root / "independent.db")
            fence.install(a, end)
            self.assertEqual(owner.reserve(a, end), "reserved")
            owner.launch(a, "A", lambda *_: lambda: None)
            proof = dict(disabled=a.encode(), expires=end)

            def reclaim(receipt=proof, peer="A"):
                return failover.reclaim_disabled(owner, a, peer, receipt, fence)

            self.assertFalse(reclaim())
            self.assertTrue(owner.revoke(a))
            self.assertFalse(reclaim())  # Revocation without a stopped independent authority.
            self.assertTrue(fence.stop(a, end))
            self.assertFalse(refund(owner, a, "A", proof))
            self.assertFalse(refund(owner, a, "A", proof, before_release=fence.release))
            self.assertFalse(failover.reclaim_disabled(owner, a, "A", proof, None))
            self.assertFalse(reclaim(peer="B"))
            for bad in (None, "unknown", {}, dict(proof, extra=True), dict(proof, expires=float(end)),
                        dict(proof, expires=end + 1), dict(fenced=a.encode(), expires=end),
                        dict(proof, disabled=replace(a, assignment="other").encode())):
                self.assertFalse(reclaim(bad))
            saved = root / "withdrawn.db"
            shutil.copyfile(owner.path, saved)
            with ThreadPoolExecutor(4) as pool:
                self.assertEqual(sum(pool.map(lambda _: reclaim(), range(4))), 1)
            self.assertFalse(fence.issue(a, end))
            self.assertFalse(fence.take(a, end))
            self.assertEqual(owner.reserve(b, end, a), "reserved")
            shutil.copyfile(saved, owner.path)
            self.assertFalse(reclaim())
            self.assertEqual(owner.reserve(b, end, a), "unconfirmed")


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring") and hasattr(socket, "send_fds"),
                     "Linux and CPython 3.12+")
class RestoredHandoff(unittest.TestCase):
    def trial(self, case):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "A").mkdir()
            a, b = tr.tickets()
            end = rt.now_ms() + 60000
            owner = Supervisor(root / "controller.db")
            fence = Fence(root / "independent.db")
            fence.install(a, end)
            self.assertEqual(owner.reserve(a, end), "reserved")
            self.assertEqual(call(root, a, end, "install"), "installed")
            files = (owner.path, root / "A" / tr.LOCAL, root / "A" / "witness.db")

            def restore_and_withdraw():
                # Each database was idle when saved. The permission log is outside the restore set.
                for path in files:
                    shutil.copyfile(path.with_suffix(".saved"), path)
                if case == "missing":
                    fence.path.rename(root / "offline.db")
                self.assertEqual(fence.stop(a, end), case != "missing")
                self.assertTrue(owner.revoke(a, send_history_intact=False))

            with request(root, a, end, "launch", "guarded") as (client, packet, receive):
                def send(t, expiry):
                    client.sendall(packet)
                    return receive

                entered = owner.launch(a, "A", send)
                self.assertEqual(entered, dict(entered=a.encode(), expires=end))
                for path in files:
                    shutil.copyfile(path, path.with_suffix(".saved"))
                if case in ("issued", "started"):
                    self.assertTrue(permit(owner, a, "A", entered))
                    self.assertTrue(fence.issue(a, end))
                    if case == "issued":
                        send_decision(client, a, end, restore_and_withdraw)
                        self.assertEqual(receive(), "held")
                    else:
                        send_decision(client, a, end)
                        self.assertEqual(receive(), "started")
                        self.assertEqual(call(root, a, end, "disable"), "unknown")
                        client.sendall(b"stop\n")
                        exits = receive()
                        self.assertEqual(exits["parent"], 0)
                        self.assertLess(exits["child"], 0)
                else:
                    client.shutdown(socket.SHUT_WR)
                    self.assertIsNone(receive())
            if case != "issued":
                restore_and_withdraw()
            self.assertEqual(owner.history(a), {"reserve": 1, "send": 1, "revoke": 1})
            self.assertEqual(owner.reserve(b, end, a), "unconfirmed")
            self.assertEqual(call(root, a, end, "cancel"), "unknown")
            if case == "never-issued":
                witness = root / "A" / "witness.db"
                backup = root / "detached.db"
                witness.rename(backup)
                self.assertEqual(call(root, a, end, "disable"), "unknown")
                self.assertFalse(witness.exists())
                backup.rename(witness)
            receipt = call(root, a, end, "disable")
            self.assertEqual(receipt, dict(disabled=a.encode(), expires=end))
            self.assertFalse(refund(owner, a, "A", receipt))
            returned = failover.reclaim_disabled(owner, a, "A", receipt, fence)
            self.assertFalse(failover.reclaim_disabled(owner, a, "A", receipt, fence))
            self.assertEqual(fence.path.exists(), case != "missing")
            self.assertEqual(call(root, a, end, "launch", "guarded"), "fenced")
            return starts(root, a), returned, owner.reserve(b, end, a)

    def test_same_restored_records_hide_different_outcomes(self):
        self.assertEqual(self.trial("never-issued"), (0, True, "reserved"))
        self.assertEqual(self.trial("started"), (1, False, "unconfirmed"))

    def test_half_delivered_permission_cannot_restart_or_return_the_slot(self):
        self.assertEqual(self.trial("issued"), (0, False, "unconfirmed"))

    def test_no_recreation_of_missing_authority(self):
        self.assertEqual(self.trial("missing"), (0, False, "unconfirmed"))
