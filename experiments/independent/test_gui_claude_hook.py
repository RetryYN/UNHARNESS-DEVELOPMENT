"""Control-only hook events. No Claude process, configuration changes or provider credentials."""
import asyncio
import io
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from gui_claude_hook import ClaudeStop
from gui_delivery import Permit, digest, receipt
from gui_dispatch import acknowledge
from gui_relay import Peer, Session
from gui_wake import Branch, control_text, wait_notice
import test_gui_relay as fixture


class AsyncWake(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode"))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        workspace = Path(temp.name)
        transcript = workspace / "trial.jsonl"
        self.turn = dict(sessionId="original", isSidechain=False, entrypoint="claude-vscode",
                         type="assistant", uuid="prior")
        transcript.write_bytes(json.dumps(self.turn).encode() + b"\n")
        self.s = fixture.Relay()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.peer = self.s.ui["claude"]
        self.wake = ClaudeStop(workspace, transcript, digest("original"), 609, Branch.capture(transcript))
        self.event = dict(hook_event_name="Stop", session_id="original", cwd=str(workspace),
                          transcript_path=str(transcript), stop_hook_active=False)

    def permit(self, msg):
        kind = "notice" if msg["kind"] == "request" else msg["kind"]
        return Permit(msg["operation"], msg["generation"], "tree1", "claude", self.peer.peer.epoch,
                      "claude", "claude-model", self.wake.destination, kind, str(msg["seq"]),
                      digest(control_text(kind)), fixture.BRIEF.scope, "test", 599,
                      digest(self.s.host.scope), ("ACK",))

    def invoke(self, *, changes=None, approve=None, seconds=0, peer=None):
        stderr = io.StringIO()
        stream = io.StringIO(json.dumps(self.event | (changes or {})))
        code = self.wake.run(stream, stderr, peer or self.peer, approve or self.permit, seconds=seconds)
        return code, stderr.getvalue()

    def test_future_delivery_after_stop_and_duplicate_observer(self):
        entered, original = Event(), self.peer.listen
        def monitor():
            result = original()
            entered.set()
            return result
        self.peer.listen = monitor
        with ThreadPoolExecutor(2) as pool:
            future = pool.submit(self.invoke, seconds=4)
            self.assertTrue(entered.wait(2))
            self.s.offer(actor="claude")
            replay = pool.submit(self.invoke)
            outcomes = [future.result(), replay.result()]
        self.assertCountEqual([code for code, _ in outcomes], [2, 0])
        text, = [body for code, body in outcomes if code]
        self.assertIn(control_text("notice"), text)
        self.assertNotIn("issue-7", text)
        notice, = self.peer.listen()
        grant = self.permit(notice)
        self.assertIsNone(receipt(self.peer, grant)["answered"])
        self.assertEqual(self.s.host.status("one")["phase"], "offered")
        self.assertEqual(self.invoke(), (0, ""))
        # Reopening an existing delivery does not send it again.
        self.assertEqual(self.invoke(peer=Session(self.s.reopen(), self.peer.peer)), (0, ""))
        marker = "UH-" + re.search(r"[0-9a-f]{24}", text)[0]
        self.append_answer(marker)
        self.confirm(grant)
        self.assertEqual(self.s.host.status("one")["phase"], "acknowledged")
        self.assertNotIn("run", self.s.host.status("one"))

    def append_answer(self, marker, **changes):
        row = self.turn | dict(parentUuid="prior", uuid="answer", message=dict(
            model="claude-model", stop_reason="end_turn",
            content=[dict(type="text", text=marker + "\nACK READY")])) | changes
        with self.wake.transcript.open("ab") as f:
            f.write(json.dumps(row).encode() + b"\n")

    def confirm(self, grant):
        return asyncio.run(acknowledge(self.peer, self.wake, grant, control_text("notice"),
                                      lambda key, reply: key == digest(reply.text)))

    def test_only_a_completed_response_on_this_branch_can_ack(self):
        self.s.offer(actor="claude")
        grant = self.permit(self.peer.listen()[0])
        with self.assertRaisesRegex(ValueError, "no Stop delivery"):
            self.confirm(grant)
        self.assertIsNone(receipt(self.peer, grant))
        _, note = self.invoke()
        marker = "UH-" + re.search(r"[0-9a-f]{24}", note)[0]
        prior = self.wake.transcript.read_bytes()
        for change in (dict(parentUuid="fork"), dict(sessionId="another"), dict(isSidechain=True),
                       dict(entrypoint="cli"), dict(type="user"), dict(message={"stop_reason": None})):
            self.wake.transcript.write_bytes(prior)
            self.append_answer(marker, **change)
            with self.assertRaises(ValueError):
                self.confirm(grant)
            self.assertIsNone(receipt(self.peer, grant)["answered"])
        self.wake.transcript.write_bytes(prior)
        self.append_answer("UH-another")
        with self.assertRaises(ValueError):
            self.confirm(grant)
        self.assertEqual(self.s.host.status("one")["phase"], "offered")

    def test_wrong_branch_subagent_or_followup_cannot_wake(self):
        self.s.offer(actor="claude")
        with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="cli"):
            self.assertEqual(self.invoke(), (0, ""))
        for event in (dict(hook_event_name="SubagentStop"), dict(session_id="other"),
                      dict(cwd="other"), dict(stop_hook_active=True), dict(agent_id="worker"),
                      dict(transcript_path="other")):
            self.assertEqual(self.invoke(changes=event), (0, ""))
        for updates in (dict(destination=digest("other")), dict(generation=2), dict(actor="ag"),
                        dict(until=610), dict(family="gemini"), dict(required_lines=())):
            self.assertEqual(self.invoke(approve=lambda msg: replace(self.permit(msg), **updates)), (0, ""))
        self.assertEqual(self.invoke()[0], 2)

    def test_renewed_parent_routed_but_previous_assignment_stays_dead(self):
        self.wake = replace(self.wake, until=609)
        case = self.s
        case.source = self.peer
        case.host.record_stop("one", 1, **case.partial())
        first, = self.peer.listen()
        self.assertEqual(self.invoke()[0], 2)
        self.peer.ack(first["seq"])
        child = fixture.task_for("next", target="partial-v2")
        case.offer(child, "codex", replace(fixture.BRIEF, previous="one", remaining="untouched", deadline=20))
        case.now = 20
        self.assertEqual(self.invoke(), (0, ""))
        case.reopen().expire("next", 1, unused_proof="zero")
        self.assertEqual(self.invoke()[0], 2)
        self.assertEqual(self.invoke(), (0, ""))
        case.now = 600
        renewed = lambda msg: replace(self.permit(msg), until=609)
        code, reminder = self.invoke(approve=renewed)
        self.assertEqual(code, 2)
        self.assertIn(control_text("renewal-required"), reminder)
        self.assertEqual(case.host.holds()[0]["reason"], "renewal-required")
        self.assertEqual(case.host.status("next")["windows"][0]["actual"], 0)

    def test_revoked_connection_and_lease_timeout(self):
        self.s.offer(actor="claude")
        self.s.host.revoke(self.peer.peer)
        self.assertEqual(self.invoke(), (0, ""))
        self.peer = self.s.host.bind(Peer("claude", 2), fixture.candidate("claude", self.s.job).route,
                                     "claude", 610)
        self.assertEqual(self.invoke(), (0, ""))
        self.assertIsNone(self.s.host.status("one")["windows"][0]["actual"])

    def test_deadline_cannot_be_extended_with_an_idle_wait(self):
        tick = Mock(side_effect=[0, 0, 1.01])
        pause = Mock()
        self.assertEqual(list(wait_notice(self.peer, self.permit, until=609, seconds=1,
                                          monotonic=tick, pause=pause)), [])
        pause.assert_called_once_with(0.5)

    def test_foreground_resumed_during_watch_suppresses_wake(self):
        self.s.offer(actor="claude")
        def approve(msg):
            self.wake.transcript.write_bytes(b'{"type":"user"}\n')
            return self.permit(msg)
        self.assertEqual(self.invoke(approve=approve), (0, ""))
        self.assertIsNone(receipt(self.peer, self.permit(self.peer.listen()[0])))

    def test_invalid_earlier_authorization_does_not_hide_later_notice(self):
        self.s.offer(actor="claude")
        self.s.offer(fixture.task_for("other"), "claude", replace(fixture.BRIEF, remaining="other"))
        def authorize(msg):
            grant = self.permit(msg)
            if msg["operation"] == "one":
                return replace(grant, target="obsolete")
            return grant
        self.assertEqual(self.invoke(approve=authorize)[0], 2)
        first, second = self.peer.listen()
        self.assertIsNone(receipt(self.peer, self.permit(first)))
        self.assertIsNotNone(receipt(self.peer, self.permit(second)))
