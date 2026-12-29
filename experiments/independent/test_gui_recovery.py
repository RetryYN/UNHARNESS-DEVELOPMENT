"""Reopen an existing GUI monitor around a handoff. No provider or live signal."""
from dataclasses import replace
import unittest
from unittest.mock import Mock

from gui_notify import Signal, notify
from gui_relay import Session
import test_gui_relay as fixture


class HandoffMonitor(unittest.TestCase):
    def check_handoff(self, *, read, outcome):
        c = fixture.Relay()
        self.addCleanup(c.doCleanups)
        c.setUp()
        stopped = c.partial()
        c.host.record_stop("one", 1, **stopped)
        old, = c.source.listen()
        self.assertEqual(old["kind"], "handoff")
        if read:
            c.source.ack(old["seq"])

        deadline = 600 if outcome == "both" else 20
        task = fixture.task_for("next", target=stopped["checkpoint"])
        brief = replace(fixture.BRIEF, previous="one", remaining=stopped["remaining"], deadline=deadline)
        self.assertEqual(c.offer(task, "claude", brief)["state"], "reserved")
        send = Mock(return_value=True)
        signal = Signal(c.host.scope, "codex", 1, 609, send)
        checks = {}

        def reopen():
            return Session(c.reopen(), c.source.peer)

        def inspect(label):
            monitor = reopen()
            status = notify(monitor, signal, approved=True, reconnected=True)
            notices = monitor.listen()
            checks[label] = (status, [(m["operation"], m["kind"]) for m in notices])
            return notices

        silent = ("no-new-notices", [])
        expected = {"assigned": silent, "after-ack": silent}
        inspect("assigned")
        child = c.ui["claude"]
        request, = child.listen()
        if outcome == "received":
            run = c.complete("claude", task, "done")
            self.assertEqual(reopen().receive("next", 1, run, "proof-next"), "done")
            c.now = deadline
            with self.assertRaises(ValueError):
                c.reopen().expire("next", 1, unused_proof="unused")
            expected["settled"] = silent
            actual = 2
        else:
            child.ack(request["seq"])
            c.now = deadline
            # The deadline alone neither detaches the successor nor refunds its reservation.
            inspect("before-proof")
            expected["before-proof"] = silent
            self.assertEqual(c.reopen().status("one")["successor"], "next")
            self.assertIsNone(c.reopen().status("next")["windows"][0]["actual"])
            self.assertEqual([h["reason"] for h in c.reopen().holds()], ["expired-unsettled"])
            with self.assertRaises(ValueError):
                child.start("next", 1, task.target, brief.question)
            for _ in range(2):
                self.assertEqual(c.reopen().expire("next", 1, unused_proof="unused"), "expired")
            reason = "renewal-required" if outcome == "both" else "handoff"
            expected["settled"] = ("signalled", [("one", reason)])
            checks["reason"] = [h["reason"] for h in c.reopen().holds()]
            expected["reason"] = [reason]
            actual = 0

        notices = inspect("settled")
        if outcome != "received" and len(notices) == 1:
            fresh, = notices
            checks["new-sequence"] = fresh["seq"] > old["seq"]
            expected["new-sequence"] = True
            self.assertEqual(reopen().listen(), notices)
            self.assertEqual(notify(reopen(), signal, approved=True, reconnected=True), "no-new-notices")
            reopen().ack(fresh["seq"])
        if outcome != "received":
            c.reopen().expire("next", 1, unused_proof="unused")
        c.reopen().record_stop("one", 1, **stopped)
        self.assertEqual(c.offer(task, "claude", brief)["state"], "existing")
        alias = replace(task, operation="second-copy")
        duplicate = replace(brief, deadline=605, previous=None)
        self.assertEqual(c.offer(alias, "claude", duplicate)["reason"], "same-subject")
        self.assertEqual([c.reopen().status(op)["windows"][0]["actual"]
                          for op in ("one", "next")], [1, actual])
        with self.assertRaises(ValueError):
            c.ui["ag"].report("one", 1, stopped["run"], "done", "late")
        inspect("after-ack")
        checks["signals"] = send.call_count
        expected["signals"] = int(outcome != "received")
        try:
            reopen().ack(old["seq"])
        except ValueError:
            checks["old-ack"] = "rejected"
        else:
            checks["old-ack"] = "accepted"
        expected["old-ack"] = "rejected"
        self.assertEqual(checks, expected)

    def test_read_child_expires(self):
        self.check_handoff(read=True, outcome="child")

    def test_unread_child_expires(self):
        self.check_handoff(read=False, outcome="child")

    def test_read_both_expire(self):
        self.check_handoff(read=True, outcome="both")

    def test_unread_both_expire(self):
        self.check_handoff(read=False, outcome="both")

    def test_read_result_received(self):
        self.check_handoff(read=True, outcome="received")

    def test_unread_result_received(self):
        self.check_handoff(read=False, outcome="received")


if __name__ == "__main__":
    unittest.main()
