"""Isolated relay and synthetic AG shell. Never call an executable or a GUI."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gui_ag_inbox import IdleInbox
from gui_delivery import digest, receipt
from gui_dispatch import acknowledge
from gui_notify import Signal, ag_signal, notify
from gui_relay import Session
from gui_wake import control_text
import test_gui_ag_hook as fixture


class Inbox(unittest.TestCase):
    def setUp(self):
        self.ag = ag = fixture.AgStop()
        self.addCleanup(ag.doCleanups)
        ag.setUp()
        self.enterContext(patch.dict(os.environ, dict(ANTIGRAVITY_CONVERSATION_ID="existing-pane",
                                                      ANTIGRAVITY_LS_ADDRESS="localhost:1234",
                                                      ANTIGRAVITY_CSRF_TOKEN="fixture-only"), clear=True))
        self.run = Mock(return_value=SimpleNamespace(returncode=0))
        self.idle = Mock(return_value=True)
        self.sender = IdleInbox(ag.root / "not-an-executable", "existing-pane", ag.log,
                                ag.boundary.branch, self.idle, ag.case.host.clock, self.run)
        self.ok = Mock(return_value=True)

    def send(self, sender=None, peer=None):
        return asyncio.run(acknowledge(peer or self.ag.peer, sender or self.sender, self.ag.permit,
                                       control_text("notice"), self.ok))

    def respond(self, **edits):
        args = self.run.call_args.args[0]
        self.assertEqual(args[1:4], ["agentapi", "send-message", "existing-pane"])
        self.assertEqual(len(args), 5)
        note = args[-1]
        self.assertTrue(note.endswith(control_text("notice")))
        challenge, = re.findall("[0-9a-f]{24}", note)
        answer = "UH-" + challenge + "\nACK READY"
        self.assertNotIn(answer, note)
        self.ag.append(dict(type="SYSTEM_MESSAGE", source="SYSTEM", step_index=37,
                            status="DONE", content=note))
        self.ag.append(self.ag.head | dict(step_index=38, content=answer, input_tokens=4,
                                           output_tokens=5, cache_read_tokens=6) | edits)
        return digest(answer)

    def test_exit_zero_does_not_ack_or_allow_a_second_wake(self):
        with self.assertRaises(ValueError):
            self.send()
        self.run.assert_called_once()
        self.assertFalse(self.ag.hook())
        self.ok.assert_not_called()
        self.assertTrue(self.ag.peer.listen())
        other = Signal(self.ag.case.host.scope, "ag", 2, 499, Mock(return_value=True))
        self.assertEqual(notify(self.ag.peer, other, approved=True, reconnected=True), "no-new-notices")
        other.deliver.assert_not_called()
        expected = self.respond()
        os.environ.clear()
        restored = Session(self.ag.case.reopen(), self.ag.peer.peer)
        self.assertEqual(self.send(peer=restored), expected)
        self.ok.assert_called_once()
        self.assertEqual(self.ok.call_args.args[1].usage,
                         dict(input_tokens=4, output_tokens=5, cache_read_tokens=6))
        self.assertFalse(restored.listen())
        self.assertEqual(self.ag.case.host.status("one")["phase"], "acknowledged")
        self.assertNotIn("run", self.ag.case.host.status("one"))
        self.run.assert_called_once()

    def test_timeout_with_late_reply_is_observed_without_another_send(self):
        self.run.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.send()
        with self.assertRaises(ValueError):
            self.send()
        expected = self.respond()
        self.assertEqual(self.send(), expected)
        self.run.assert_called_once()

    def test_stop_wins_and_inbox_never_sends(self):
        self.assertTrue(self.ag.hook())
        with self.assertRaises(ValueError):
            self.send()
        self.run.assert_not_called()
        self.assertTrue(self.ag.peer.listen())

    def test_monitor_and_stop_race_for_one_delivery(self):
        def attempt(hook):
            if hook:
                return int(bool(self.ag.hook()))
            with self.assertRaises(ValueError):
                self.send()
            return 0

        with ThreadPoolExecutor(6) as pool:
            emitted = sum(pool.map(attempt, (False, True, False, True, False, True)))
        self.assertEqual(emitted + self.run.call_count, 1)
        self.assertTrue(self.ag.peer.listen())
        self.assertIsNone(receipt(self.ag.peer, self.ag.permit)["answered"])

    def test_unbound_or_busy_pane_is_not_reserved(self):
        for value in ("", "wrong"):
            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = value
            with self.assertRaises(ValueError):
                self.send()
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "existing-pane"
        self.idle.return_value = False
        with self.assertRaises(ValueError):
            self.send()
        self.assertIsNone(receipt(self.ag.peer, self.ag.permit))
        self.run.assert_not_called()
        self.assertTrue(self.ag.hook())

    def test_intervening_input_at_last_check_prevents_delivery(self):
        self.idle.side_effect = [True, False]
        with self.assertRaises(ValueError):
            self.send()
        self.run.assert_not_called()
        self.assertTrue(self.ag.peer.listen())
        self.assertFalse(self.ag.hook())

    def test_expiry_after_idle_check_prevents_delivery(self):
        def change(*_):
            if self.idle.call_count == 2:
                self.ag.case.now = self.ag.permit.until
            return True
        self.idle.side_effect = change
        with self.assertRaises(ValueError):
            self.send()
        self.run.assert_not_called()
        self.assertEqual(self.ag.case.host.status("one")["phase"], "offered")

    def test_bounded_observer_returns_a_delayed_ack_without_a_host_resend(self):
        async def arrive(_):
            self.respond()
        with patch("gui_ag_inbox.asyncio.sleep", side_effect=arrive) as pause:
            self.assertTrue(self.send(replace(self.sender, seconds=1)))
            pause.assert_awaited_once()
        self.run.assert_called_once()
        self.assertFalse(self.ag.peer.listen())

    def test_new_branch_or_wrong_model_after_send_does_not_ack(self):
        with self.assertRaises(ValueError):
            self.send()
        initial = self.ag.log.read_bytes()
        with patch("gui_ag_inbox.asyncio.sleep") as pause:
            for changes in (dict(step_index=4), dict(model="gemini-other"),
                            dict(source="USER_EXPLICIT"), dict(tool_calls=[{}])):
                self.ag.log.write_bytes(initial)
                self.respond(**changes)
                with self.assertRaises(ValueError):
                    self.send(replace(self.sender, seconds=1))
            pause.assert_not_awaited()
        self.run.assert_called_once()
        self.ok.assert_not_called()
        self.assertTrue(self.ag.peer.listen())

    def test_receipt_never_acknowledges_a_missing_system_message(self):
        with self.assertRaises(ValueError):
            self.send()
        note = self.run.call_args.args[0][-1]
        self.ag.append(self.ag.response({"reason": note}) | {"step_index": 37})
        with self.assertRaises(ValueError):
            self.send()
        self.ok.assert_not_called()
        self.assertTrue(self.ag.peer.listen())

    def test_only_fixed_control_text_can_use_the_hub(self):
        trial = self.sender
        for invalid in (("task", "a"*24), ("notice", "x"), ("notice", "a"*24 + "\n"), "prompt",
                        ("received", "a"*24, "more"), (None, "a"*24)):
            with self.assertRaises(ValueError):
                ag_signal(trial.executable, trial.conversation, run=self.run, notice=invalid)
        with self.assertRaises(ValueError):
            ag_signal(trial.executable, trial.conversation, run=self.run, notice=("notice", "b"*24),
                      acknowledgment="a"*24)
        self.run.assert_not_called()
