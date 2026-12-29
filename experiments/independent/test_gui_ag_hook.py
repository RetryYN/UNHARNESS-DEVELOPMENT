"""Simulated native AG events, isolated transcripts, the real delivery journal. No installation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from dataclasses import replace
import io
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gui_ag_hook import StopBoundary, run_hook
from gui_wake import Branch, control_text
from gui_delivery import Permit, digest, receipt
from gui_dispatch import Assignment, acknowledge, dispatch
from gui_notify import Signal, notify
from gui_relay import Peer, Session
import test_gui_relay as fixture
from test_placement import WEEK, option


class AgStop(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.case = fixture.Relay()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        case = self.case
        task = case.job
        # Use the actual bound model, not the name of the extension.
        opt = option(replace(WEEK, source="ag"), name="gemini-trial", provider="gemini", task=task)
        self.peer = case.host.bind(Peer("ag", 2), opt.route, "gemini", 609)
        case.host.schedule(case.source.peer, fixture.BRIEF, task, [opt])
        notice, = self.peer.listen()
        self.log = self.root / "transcript.jsonl"
        self.head = dict(step_index=36, type="PLANNER_RESPONSE", status="DONE",
                         source="MODEL", model="gemini-trial")
        self.append(self.head)
        self.event = dict(hookEventName="Stop", executionNum=0, terminationReason="NO_TOOL_CALL",
                          continuationActive=False, fullyIdle=True, conversationId="existing-pane",
                          cwd=str(self.root), workspacePaths=[str(self.root)],
                          transcriptPath=str(self.log), modelName="gemini-trial")
        self.boundary = StopBoundary(self.root, self.log, digest("existing-pane"), Branch.capture(self.log))
        self.permit = Permit("one", 1, "tree1", "ag", 2, "gemini", "gemini-trial",
                             self.boundary.destination, "notice", str(notice["seq"]),
                             digest(control_text("notice")), fixture.BRIEF.scope,
                             "test-stop", 499, digest(case.host.scope), ("ACK",))

    def append(self, row):
        with self.log.open("ab") as f:
            f.write(json.dumps(row).encode("utf8") + b"\n")

    def hook(self, *, permit=None, **changes):
        out = io.StringIO()
        run_hook(io.StringIO(json.dumps(self.event | changes)), out, self.boundary,
                 Session(self.case.reopen(), self.peer.peer), permit or self.permit)
        return json.loads(out.getvalue())

    def response(self, output):
        marker = "UH-" + re.search(r"[0-9a-f]{24}", output["reason"])[0]
        return dict(type="PLANNER_RESPONSE", step_index=38, source="MODEL", model="gemini-trial", status="DONE",
                    content=marker + "\nACK READY", input_tokens=51, output_tokens=9)

    def confirm(self):
        def save(key, reply):
            self.assertEqual(reply.usage, {"input_tokens": 51, "output_tokens": 9})
            return key == digest(reply.text)
        return asyncio.run(acknowledge(self.peer, self.boundary, self.permit, control_text("notice"), save))

    def test_ordinary_stop_emits_once_and_only_matching_response_acks(self):
        with ThreadPoolExecutor(3) as pool:
            outputs = list(pool.map(lambda _: self.hook(), range(3)))
        emitted, = [o for o in outputs if o]
        self.assertEqual(emitted["decision"], "continue")
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.case.host.status("one")["phase"], "offered")
        self.assertIsNone(receipt(self.peer, self.permit)["answered"])
        with self.assertRaises(ValueError):
            self.confirm()
        self.append(self.response(emitted))
        key = self.confirm()
        self.assertEqual(receipt(self.peer, self.permit)["response"], key)
        self.assertEqual(self.hook(), {})
        self.assertFalse(self.peer.listen())
        self.assertEqual(self.case.host.status("one")["phase"], "acknowledged")
        self.assertNotIn("run", self.case.host.status("one"))

    def test_cancellation_budget_error_continuation_and_other_sessions_are_untouched(self):
        for reason in ("USER_CANCELED", "ERROR", "MAX_TOKEN_BUDGET_EXCEEDED",
                       "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "TERMINAL_CUSTOM_HOOK"):
            self.assertFalse(self.hook(terminationReason=reason))
        for edit in (dict(continuationActive=True), dict(fullyIdle=False), dict(executionNum=1),
                     dict(hookEventName="PostInvocation"), dict(modelName="claude-other"),
                     dict(conversationId="other"), dict(rootConversationId="other"),
                     dict(cwd="elsewhere"), dict(transcriptPath="wrong"),
                     dict(workspacePaths=[str(self.root), "other"]), dict(error="stop")):
            self.assertFalse(self.hook(**edit))
        for change in (dict(epoch=3), dict(approved_text=digest("other")), dict(until=11),
                       dict(target="other"), dict(purpose="task"), dict(scope_key="elsewhere")):
            self.assertFalse(self.hook(permit=replace(self.permit, **change)))
        self.assertIsNone(receipt(self.peer, self.permit))
        self.assertTrue(self.peer.listen())

    def test_rolled_back_step_is_not_gui_delivery(self):
        row = self.response(self.hook())
        self.append(row | {"step_index": 4})
        with self.assertRaisesRegex(ValueError, "diverged"):
            self.confirm()
        self.assertFalse(self.hook())
        self.assertTrue(self.peer.listen())

    def test_stop_matches_the_completed_model_turn_before_issuing_a_notice(self):
        for change in (dict(type="USER_INPUT"), dict(source="USER_EXPLICIT"), dict(status="PENDING"),
                       dict(model="gemini-other"), dict(tool_calls=[{"name": "action"}])):
            self.log.write_bytes(b"")
            self.append(self.head | change)
            self.boundary = replace(self.boundary, branch=Branch.capture(self.log))
            self.assertFalse(self.hook())
            self.assertIsNone(receipt(self.peer, self.permit))
        self.assertTrue(self.peer.listen())

    def assert_pending(self):
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertIsNone(receipt(self.peer, self.permit)["answered"])
        self.assertTrue(self.peer.listen())
        self.assertEqual(self.case.host.status("one")["phase"], "offered")

    def test_text_with_a_tool_action_does_not_ack(self):
        self.append(self.response(self.hook()) | dict(tool_calls=[{"name": "example"}]))
        self.assert_pending()

    def test_matching_text_from_a_non_model_source_does_not_ack(self):
        self.append(self.response(self.hook()) | dict(source="USER_EXPLICIT"))
        self.assert_pending()

    def test_intervening_different_model_response_does_not_ack(self):
        row = self.response(self.hook())
        self.append(self.head | dict(step_index=37, model="gemini-other", content="another turn"))
        self.append(row)
        self.assert_pending()

    def test_system_notice_then_the_single_model_reply_acknowledges(self):
        output = self.hook()
        self.append(dict(step_index=37, type="SYSTEM_MESSAGE", source="SYSTEM",
                         status="DONE", content=output["reason"]))
        self.append(self.response(output))
        self.assertTrue(self.confirm())
        self.assertFalse(self.peer.listen())

    def test_ack_only_receiver_cannot_spend_the_work_start(self):
        self.append(self.response(self.hook()))
        self.confirm()
        plan = Assignment(self.permit, control_text("notice"), fixture.BRIEF.question,
                          "task", digest("task"), ("DONE",))
        with self.assertRaises(ValueError):
            asyncio.run(dispatch(self.peer, self.boundary, plan, save=lambda *_: True))
        state = self.case.host.status("one")
        self.assertEqual(state["phase"], "acknowledged")
        self.assertNotIn("run", state)

    def test_hub_and_stop_cannot_both_wake_the_same_request(self):
        attempts = []
        hub = Signal(self.case.host.scope, "ag", 2, 499, lambda batch: attempts.append(batch) or True)
        self.assertTrue(self.hook())
        self.assertEqual(notify(self.peer, hub, approved=True), "no-new-notices")
        self.assertFalse(attempts)
        self.assertTrue(self.peer.listen())

    def test_uncertain_hub_send_is_not_retried_by_stop(self):
        hub = Signal(self.case.host.scope, "ag", 2, 499, lambda _: False)
        self.assertEqual(notify(self.peer, hub, approved=True), "unknown")
        self.assertFalse(self.hook())
        self.assertIsNone(receipt(self.peer, self.permit))
        self.assertTrue(self.peer.listen())

    def test_replacement_at_the_checkpoint_is_not_an_append(self):
        row = self.response(self.hook())
        self.log.write_bytes(self.log.read_bytes().replace(b"36", b"32"))
        self.append(row)
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertIsNone(receipt(self.peer, self.permit)["answered"])

    def test_user_message_or_model_change_cannot_ack(self):
        row = self.response(self.hook())
        initial = self.log.read_bytes()
        for change in (dict(type="USER_INPUT"), dict(model="claude"), dict(status="PENDING"),
                       dict(content=row["content"] + "\nother")):
            self.log.write_bytes(initial)
            self.append(row | change)
            with self.assertRaises(ValueError):
                self.confirm()
        self.assertIsNone(receipt(self.peer, self.permit)["answered"])
        self.assertTrue(self.peer.listen())

    def test_expired_stop_does_not_hide_another_request(self):
        self.case.now = 499
        self.assertFalse(self.hook())
        self.assertIsNone(receipt(self.peer, self.permit))
        self.assertEqual(len(self.peer.listen()), 1)

    def test_hook_directory_is_independent_of_the_event_workspace(self):
        hooks = self.root / ".agents"
        hooks.mkdir()
        with chdir(hooks):
            self.assertEqual(Path.cwd().resolve(), hooks.resolve())
            # Check the event's workspace and model, never infer either from the process cwd.
            self.assertFalse(self.hook(cwd=str(hooks)))
            self.assertFalse(self.hook(modelName="gemini-another"))
            self.assertIsNone(receipt(self.peer, self.permit))
            result = self.hook()
            self.assertEqual(result.get("decision"), "continue")
            self.assertFalse(self.hook())
        self.assertIsNone(receipt(self.peer, self.permit)["answered"])
        self.assertEqual(self.case.host.status("one")["phase"], "offered")
