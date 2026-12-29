"""No model calls. Real reservations, scoped endpoints, transcript fragments and interrupted sends."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from gui_ag import _Rpc, _list
from gui_claude import _SingleSend, _subscription, _target, peer_reply
from gui_codex import identify
from gui_delivery import Permit, Reply, digest, exchange, receipt
from gui_dispatch import Assignment, acknowledge, dispatch
from gui_relay import Session
import test_gui_relay as fixture


class FakeConversation:
    destination = digest("conversation")

    def __init__(self):
        self.sends = 0
        self.reply = None
        self.stop = False

    async def checkpoint(self, permit):
        await asyncio.sleep(0)
        return 18

    async def deliver(self, permit, note, marker, cursor, revalidate):
        revalidate()
        self.sends += 1
        self.reply = Reply(self.destination, permit.model, permit.family, marker + "\nconfirmed", completed=True)
        if self.stop:
            raise TimeoutError
        return self.reply

    async def observe(self, permit, note, marker, cursor):
        if cursor != 18 or marker not in self.reply.text:
            raise ValueError("checkpoint changed")
        return self.reply


class Worker(FakeConversation):
    def __init__(self):
        super().__init__()
        self.result = "DONE work"
        self.answers = {}

    async def deliver(self, permit, note, marker, cursor, revalidate):
        revalidate()
        self.sends += 1
        body = self.result if permit.purpose == "task" else "ACK ready"
        self.answers[marker] = Reply(self.destination, permit.model, permit.family,
                                     marker + "\n" + body, completed=True)
        if permit.purpose == "task" and self.stop:
            raise TimeoutError
        return self.answers[marker]

    async def observe(self, permit, note, marker, cursor):
        return self.answers[marker]


class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.case = fixture.Relay()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.offer()
        self.ui = self.case.ui["ag"]
        self.endpoint = FakeConversation()
        self.text = "A private but already authorized note."
        self.seq = self.ui.listen()[0]["seq"]
        self.permit = Permit("one", 1, "tree1", "ag", 1, "gemini", "ag-model",
                             self.endpoint.destination, "notice", str(self.seq), digest(self.text),
                             fixture.BRIEF.scope, "review", 400, digest(self.ui.host.scope))

    def send(self, permit=None, ui=None, **kw):
        return exchange(ui or self.ui, permit or self.permit, self.text, self.endpoint, **kw)

    def assignment(self):
        notice = replace(self.permit, required_lines=("ACK",))
        return Assignment(notice, self.text, "q1", "bounded task", digest("bounded task"), ("DONE",))

    async def test_resume_notice_is_per_opportunity_and_never_a_work_grant(self):
        case, endpoint = self.case, Worker()
        case.host.record_stop("one", 1, **case.partial())
        async def notify(kind):
            msg, = case.source.listen()
            self.assertEqual(msg["kind"], kind)
            permit = replace(self.permit, actor="codex", family="gpt", model="codex-model",
                             purpose=kind, anchor=str(msg["seq"]), until=609, required_lines=("ACK",))
            await acknowledge(case.source, endpoint, permit, self.text, lambda *_: True)
            self.assertTrue(receipt(case.source, permit)["answered"])
            self.assertFalse(case.source.listen())
            return permit
        first = await notify("handoff")
        child = fixture.task_for("next", target="partial-v2")
        brief = replace(fixture.BRIEF, deadline=20, previous="one", remaining="untouched")
        case.offer(child, "claude", brief)
        case.now = 20
        case.reopen().expire("next", 1, unused_proof="no-execution")
        with self.assertRaises(ValueError):
            await acknowledge(case.source, endpoint, first, self.text, lambda *_: True)
        again = await notify("handoff")
        self.assertNotEqual(again.anchor, first.anchor)
        case.now = 600
        await notify("renewal-required")
        self.assertEqual(endpoint.sends, 3)
        self.assertEqual(case.host.holds()[0]["reason"], "renewal-required")
        self.assertEqual(case.host.status("next")["windows"][0]["actual"], 0)

    async def test_dispatch_is_bounded_and_host_only_confirms_after_submission(self):
        worker, plan, artifacts = Worker(), self.assignment(), {}
        def save(key, answer):
            artifacts[key] = answer
            return digest(answer.text) == key
        for _ in range(2):
            self.assertEqual(await dispatch(self.ui, worker, plan, save=save), "submitted")
        self.assertEqual(worker.sends, 2)
        status = self.case.host.status("one")
        self.assertEqual(status["report"], "done")
        self.assertIn(status["submission"], artifacts)
        self.assertIsNone(status["windows"][0]["actual"])
        self.case.host.confirm("one", 1, run=status["run"], target=status["target"], decision="done",
                               observed=("ag", "gemini"), evidence=status["submission"],
                               actuals={replace(fixture.WEEK, source="ag"): 1})
        self.case.source.receive("one", 1, status["run"], status["submission"])
        closing = replace(plan.notice, purpose="received", anchor=str(self.ui.listen()[0]["seq"]))
        await acknowledge(self.ui, worker, closing, self.text, save)
        self.assertEqual(worker.sends, 3)
        self.assertEqual(self.ui.listen(), [])

    async def test_dispatch_reentry_after_lost_reply_never_sends_again(self):
        plan, worker = self.assignment(), Worker()
        worker.stop = True
        with self.assertRaises(TimeoutError):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        reopened = Session(self.case.reopen(), self.ui.peer)
        self.assertEqual(await dispatch(reopened, worker, plan, save=lambda *_: True), "submitted")
        self.assertEqual(worker.sends, 2)

    async def test_observe_after_send_deadline_requires_a_still_live_read_grant(self):
        original = self.assignment()
        plan = replace(original, notice=replace(original.notice, observe_until=605))
        worker = Worker()
        worker.stop = True
        with self.assertRaises(TimeoutError):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.case.now = 600
        with self.assertRaises(ValueError):
            await dispatch(self.ui, worker, original, save=lambda *_: True)
        with self.assertRaises(ValueError):
            amended = replace(plan, notice=replace(plan.notice, observe_until=609))
            await dispatch(self.ui, worker, amended, save=lambda *_: True)
        self.assertEqual(await dispatch(self.ui, worker, plan, save=lambda *_: True), "submitted")
        self.assertEqual(worker.sends, 2)

    async def test_observe_does_not_extend_start_or_reopen_expired_read_permission(self):
        original = self.assignment()
        plan = replace(original, notice=replace(original.notice, observe_until=500))
        worker = Worker()
        await acknowledge(self.ui, worker, plan.notice, plan.invitation, lambda *_: True)
        self.case.now = 400
        with self.assertRaises(ValueError):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.assertNotIn("run", self.case.host.status("one"))
        self.assertEqual(worker.sends, 1)

    async def test_expired_observer_does_not_recover_or_resend(self):
        original = self.assignment()
        plan = replace(original, notice=replace(original.notice, observe_until=500))
        worker = Worker()
        worker.stop = True
        with self.assertRaises(TimeoutError):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.case.now = 500
        with self.assertRaisesRegex(ValueError, "expired permission"):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.assertEqual(worker.sends, 2)
        self.assertEqual(self.case.host.status("one")["phase"], "started")

    async def test_bare_marker_or_quoted_ack_cannot_wake_or_authorize_work(self):
        async def no_ack(permit, note, marker, cursor, revalidate):
            return Reply(permit.destination, permit.model, permit.family, marker, completed=True)
        plan, worker = self.assignment(), Worker()
        worker.deliver = no_ack
        with self.assertRaisesRegex(ValueError, "unverified reply"):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        async def wrong_line(permit, note, marker, cursor):
            return Reply(permit.destination, permit.model, permit.family,
                         marker + "\nnot accepted\nACK quoted", completed=True)
        worker.observe = wrong_line
        with self.assertRaisesRegex(ValueError, "missing ACK"):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.assertEqual(self.case.host.status("one")["phase"], "offered")

    async def test_no_task_from_a_notice_with_missing_ack_requirement(self):
        original = self.assignment()
        plan = replace(original, notice=self.permit)
        worker = Worker()
        await self.send()
        self.ui.ack(self.seq)
        with self.assertRaises(ValueError):
            await dispatch(self.ui, worker, plan, save=lambda *_: True)
        self.assertNotIn("run", self.case.host.status("one"))
        self.assertEqual(worker.sends, 0)

    async def test_unpersisted_notice_cannot_start_and_recovery_reuses_the_reply(self):
        plan, worker = self.assignment(), Worker()
        with self.assertRaisesRegex(ValueError, "artifact"):
            await dispatch(self.ui, worker, plan, save=lambda *_: False)
        self.assertEqual(self.case.host.status("one")["phase"], "offered")
        self.assertEqual(await dispatch(self.ui, worker, plan, save=lambda *_: True), "submitted")
        self.assertEqual(worker.sends, 2)

    async def test_foreign_ack_or_changed_question_cannot_start(self):
        plan, worker = self.assignment(), Worker()
        self.ui.ack(self.seq)
        for invalid in (plan, replace(plan, request="altered"), replace(plan, question="changed")):
            with self.assertRaises(ValueError):
                await dispatch(self.ui, worker, invalid, save=lambda *_: True)
        self.assertNotIn("run", self.case.host.status("one"))
        self.assertEqual(worker.sends, 0)

    async def test_partial_work_needs_host_termination_evidence(self):
        plan, worker = replace(self.assignment(), partial=True), Worker()
        for _ in range(2):
            self.assertEqual(await dispatch(self.ui, worker, plan, save=lambda *_: True), "started")
        self.assertEqual(worker.sends, 2)
        self.assertEqual([msg["kind"] for msg in self.case.source.listen()], ["progress"])
        self.assertIsNone(self.case.host.status("one")["windows"][0]["actual"])

    async def _crash_before_report(self, partial, *, before_save=False):
        plan, worker = replace(self.assignment(), partial=partial), Worker()
        def save(key, answer):
            if before_save and "DONE work" in answer.text:
                raise ConnectionError("lost before saving the task")
            return True
        with patch.object(self.ui, "report", side_effect=ConnectionError) as attempted:
            with self.assertRaises(ConnectionError):
                await dispatch(self.ui, worker, plan, save=save)
            self.assertEqual(attempted.call_count, int(not before_save))
        restored = Session(self.case.reopen(), self.ui.peer)
        before = worker.sends
        with patch.object(restored, "report", wraps=restored.report) as report:
            with self.assertRaisesRegex(ValueError, "changed delivery"):
                await dispatch(restored, worker, replace(plan, partial=not partial), save=lambda *_: True)
            report.assert_not_called()
        await dispatch(restored, worker, plan, save=lambda *_: True)
        self.assertEqual(worker.sends, before)
        self.assertEqual([n["kind"] for n in self.case.source.listen()],
                         ["progress" if partial else "result"])

    async def test_resume_cannot_promote_partial_to_done(self):
        await self._crash_before_report(True)

    async def test_resume_cannot_demote_done_to_partial(self):
        await self._crash_before_report(False)

    async def test_partial_reply_committed_before_artifact_is_immutable(self):
        await self._crash_before_report(True, before_save=True)

    async def test_done_reply_committed_before_artifact_is_immutable(self):
        await self._crash_before_report(False, before_save=True)

    async def test_crash_after_start_without_send_requires_host_reconciliation(self):
        plan, worker = self.assignment(), Worker()
        await acknowledge(self.ui, worker, plan.notice, plan.invitation, lambda *_: True)
        run = self.ui.start("one", 1, "tree1", "q1")["run"]
        restored = Session(self.case.reopen(), self.ui.peer)
        with self.assertRaisesRegex(ValueError, "reconcile"):
            await dispatch(restored, worker, plan, save=lambda *_: True)
        self.assertEqual(worker.sends, 1)  # the ACK invitation only
        self.assertIsNone(self.case.host.status("one")["windows"][0]["actual"])
        self.case.host.record_stop("one", 1, target="tree1", run=run, observed=("ag", "gemini"),
                                   reason="stopped", evidence="no-outbound-task", checkpoint="tree1",
                                   remaining="verified-not-started", contributors=(),
                                   actuals={replace(fixture.WEEK, source="ag"): 0},
                                   terminated=True, children_terminated=True, edits_saved=True)
        self.assertEqual(self.case.host.status("one")["windows"][0]["actual"], 0)
        self.assertEqual(self.case.host.holds()[0]["reason"], "handoff")

    async def test_absent_task_shape_rejected_before_wake(self):
        worker = Worker()
        with self.assertRaises(ValueError):
            await dispatch(self.ui, worker, replace(self.assignment(), required_lines=()), save=lambda *_: True)
        self.assertEqual(worker.sends, 0)

    async def test_independent_review_result_is_not_auto_approved(self):
        for index, decision in enumerate(("VERDICT FAIL", "VERDICT PASS\nVERDICT FAIL",
                                          "VERDICT PASS\nVERDICT FAIL: fix required",
                                          "VERDICT PASS\nVERDICT FAILです",
                                          "VERDICT PASS\nVERDICT FAILに変更",
                                          "VERDICT PASS\nVERDICT：FAIL：理由",
                                          "VERDICT PASS\nverdict fail: withdrawn",
                                          "VERDICT PASS\n**VERDICT FAIL**",
                                          "VERDICT PASS\nＶＥＲＤＩＣＴ　ＦＡＩＬ")):
            worker = Worker()
            worker.result = decision
            task = fixture.task_for(f"review-{index}", "review", f"diff-{index}")
            self.case.offer(task, contributors=(("codex", "gpt"),))
            seq, = [n["seq"] for n in self.ui.listen() if n["operation"] == task.operation]
            initial = self.assignment()
            notice = replace(initial.notice, operation=task.operation, target=task.target, anchor=str(seq))
            plan = replace(initial, notice=notice, required_lines=("VERDICT",))
            if index:
                with patch.object(self.ui, "report", wraps=self.ui.report) as report:
                    for _ in range(2):
                        with self.assertRaisesRegex(ValueError, "ambiguous"):
                            await dispatch(self.ui, worker, plan, save=lambda *_: True)
                    report.assert_not_called()
                self.assertEqual(worker.sends, 2)
                self.assertEqual(self.case.host.status(task.operation)["phase"], "started")
            else:
                self.assertEqual(await dispatch(self.ui, worker, plan, save=lambda *_: True), "submitted")
                status = self.case.host.status(task.operation)
                self.assertEqual(status["report"], "fail")
                self.assertNotIn("decision", status)

    async def test_review_cannot_pass_via_quoted_text_or_misread_rationale_as_a_verdict(self):
        for index, body in enumerate(("VERDICT: FAIL\nQuoted below\nVERDICT PASS",
                                      "VERDICT FAIL\nVERDICT is the protocol keyword")):
            worker = Worker()
            worker.result = body
            task = fixture.task_for(f"blind-{index}", "review", f"sha-{index}")
            self.case.offer(task, contributors=(("codex", "gpt"),))
            seq, = [n["seq"] for n in self.ui.listen() if n["operation"] == task.operation]
            original = self.assignment()
            notice = replace(original.notice, operation=task.operation, target=task.target, anchor=str(seq))
            plan = replace(original, notice=notice, required_lines=("VERDICT",))
            if index == 0:
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    await dispatch(self.ui, worker, plan, save=lambda *_: True)
                self.assertNotIn("submission", self.case.host.status(task.operation))
            else:
                self.assertEqual(await dispatch(self.ui, worker, plan, save=lambda *_: True), "submitted")
                self.assertEqual(self.case.host.status(task.operation)["report"], "fail")

    async def test_parallel_send_starts_nothing_and_is_not_an_ack(self):
        responses = await asyncio.gather(*(self.send() for _ in range(6)), return_exceptions=True)
        self.assertEqual([isinstance(r, Reply) for r in responses].count(True), 1)
        self.assertEqual(self.endpoint.sends, 1)
        self.assertEqual(self.case.host.status("one")["phase"], "offered")
        self.assertEqual(receipt(self.ui, self.permit)["response"], digest(self.endpoint.reply.text))
        self.assertNotIn(self.text.encode(), self.case.path.read_bytes())
        self.assertNotIn(self.endpoint.reply.text.encode(), self.case.path.read_bytes())
        self.ui.ack(self.seq)
        run = self.ui.start("one", 1, "tree1", "q1")["run"]
        task = replace(self.permit, purpose="task", anchor=run)
        await self.send(task)
        with self.assertRaises(ValueError):
            await self.send(task)
        self.assertEqual(self.case.host.status("one")["phase"], "started")
        self.assertEqual(self.endpoint.sends, 2)

    async def test_timeout_then_reopen_observes_the_same_answer_only(self):
        self.endpoint.stop = True
        with self.assertRaises(TimeoutError):
            await self.send()
        ui = Session(self.case.reopen(), self.ui.peer)
        self.assertIsNone(receipt(ui, self.permit)["answered"])
        with self.assertRaises(ValueError):
            await self.send(ui=ui)
        self.assertEqual(await self.send(ui=ui, observe_only=True), self.endpoint.reply)
        self.endpoint.reply = replace(self.endpoint.reply, text=self.endpoint.reply.text + "changed")
        with self.assertRaises(ValueError):
            await self.send(ui=ui, observe_only=True)
        self.assertEqual(self.endpoint.sends, 1)

    async def test_changed_scope_target_route_note_or_epoch_never_sends(self):
        for k, v in (("target", "tree2"), ("authority", "other"), ("actor", "claude"),
                     ("epoch", 2), ("model", "other"), ("family", "claude"), ("until", 11),
                     ("approved_text", digest("substitution")), ("destination", digest("other")),
                     ("anchor", "22"), ("generation", True), ("purpose", "task"), ("scope_key", "wrong")):
            with self.subTest(field=k), self.assertRaises(ValueError):
                await self.send(replace(self.permit, **{k: v}))
        with self.assertRaises(ValueError):
            await self.send(observe_only=True)
        self.assertEqual(self.endpoint.sends, 0)

    async def test_different_answer_or_model_not_accepted_and_attempt_kept(self):
        self.endpoint.stop = True
        with self.assertRaises(TimeoutError):
            await self.send()
        original = self.endpoint.reply
        for field, value in (("model", "alias"), ("family", "same-provider"),
                             ("destination", digest("other")), ("text", "echo " + original.text)):
            self.endpoint.reply = replace(original, **{field: value})
            with self.assertRaises(ValueError):
                await self.send(observe_only=True)
        self.assertIsNone(receipt(self.ui, self.permit)["answered"])
        self.assertEqual(self.endpoint.sends, 1)

    async def test_revoked_during_send_is_not_a_receipt(self):
        async def revoke(permit, note, marker, cursor, revalidate):
            self.case.host.revoke(self.ui.peer)
            return Reply(permit.destination, permit.model, permit.family, marker + "\nOK")
        self.endpoint.deliver = revoke
        with self.assertRaisesRegex(ValueError, "inactive"):
            await self.send()
        self.assertIsNone(receipt(self.ui, self.permit)["answered"])

    async def test_blocked_while_connecting_never_reaches_provider(self):
        async def blocked(*args):
            self.case.host.ledger.observe(replace(fixture.WEEK, source="ag"),
                                          fixture.Reading(11, 650, 0, blocked=True))
            args[-1]()
            self.fail("sent after the window was revoked")
        self.endpoint.deliver = blocked
        with self.assertRaisesRegex(ValueError, "blocked allocation"):
            await self.send()

    async def test_new_epoch_observes_previous_run_only_after_host_reconnect(self):
        run = self.case.take("ag", self.case.job)
        permit = replace(self.permit, purpose="task", anchor=run)
        self.endpoint.stop = True
        with self.assertRaises(TimeoutError):
            await self.send(permit)
        new = self.case.host.bind(fixture.Peer("ag", 2), fixture.candidate("ag", self.case.job).route,
                                  "gemini", 600)
        with self.assertRaises(ValueError):
            await self.send(permit, new, observe_only=True)
        self.case.host.reconnect(new.peer, "one", 1, run, evidence="same-execution")
        with self.assertRaises(ValueError):
            await self.send(permit, new)
        self.assertEqual(await self.send(permit, new, observe_only=True), self.endpoint.reply)
        self.assertEqual(self.endpoint.sends, 1)

    async def test_partial_history_needs_an_end_event_and_complete_content(self):
        permit = replace(self.permit, required_lines=("confirmed",))
        self.endpoint.stop = True
        with self.assertRaises(TimeoutError):
            await self.send(permit)
        answer = self.endpoint.reply
        for bad in (replace(answer, completed=False),
                    replace(answer, text=answer.text.replace("confirmed", "unconfirmed"))):
            self.endpoint.reply = bad
            with self.assertRaises(ValueError):
                await self.send(permit, observe_only=True)
            self.assertIsNone(receipt(self.ui, permit)["answered"])
        self.endpoint.reply = answer
        await self.send(permit, observe_only=True)
        self.endpoint.reply = replace(answer, completed=False)
        await self.send(permit, observe_only=True)
        self.assertEqual(receipt(self.ui, permit)["response"], digest(answer.text))
        self.assertEqual(self.endpoint.sends, 1)

    async def test_closing_note_requires_the_accepted_result_and_bound_recipient(self):
        self.case.complete("ag", self.case.job, "done")
        notice, = self.ui.listen()
        permit = replace(self.permit, purpose="received", anchor=str(notice["seq"]))
        await self.send(permit)
        self.assertEqual(self.ui.ack(notice["seq"]), "received")
        with self.assertRaises(ValueError):
            await self.send(permit)
        self.assertEqual(self.endpoint.sends, 1)

    async def test_prior_worker_only_gets_a_host_approved_note_after_successor_receipt(self):
        self.case.host.record_stop("one", 1, **self.case.partial())
        task = fixture.task_for("next", target="partial-v2")
        self.case.offer(task, "claude", replace(fixture.BRIEF, previous="one", remaining="untouched"))
        permit = replace(self.permit, purpose="handoff-result", anchor="proof-next")
        with self.assertRaises(ValueError):
            await self.send(permit)
        self.case.complete("claude", task, "done")
        with self.assertRaises(ValueError):
            await self.send(replace(permit, anchor="other"))
        await self.send(permit)
        self.assertEqual(self.endpoint.sends, 1)


class BoundTransports(unittest.IsolatedAsyncioTestCase):
    def test_codex_is_the_active_workspace_thread_only(self):
        root = Path.cwd()
        thread = dict(id="here", sessionId="here", modelProvider="openai",
                      model="gpt-test", cwd=str(root), source="vscode")
        env = dict(CODEX_THREAD_ID="here", CODEX_SESSION_ID="here",
                   CODEX_INTERNAL_ORIGINATOR_OVERRIDE="codex_vscode")
        self.assertEqual(identify(thread, root, env).destination, digest("here"))
        for change in (dict(source="cli"), dict(modelProvider="other"), dict(id="another"),
                       dict(cwd=str(root.parent)), dict(model="unknown"), dict(sessionId="different")):
            with self.assertRaises(ValueError):
                identify(thread | change, root, env)

    def test_transcript_requires_local_peer_matching_body_and_descendant(self):
        def item(kind, uid, parent=None, **fields):
            return dict(type=kind, uuid=uid, parentUuid=parent, sessionId="s", isSidechain=False, **fields)
        def read(*rows):
            data = b"".join(json.dumps(row).encode()+b"\n" for row in rows)
            return peer_reply(data, digest("s"), "exact", "UH-test")
        user = item("user", "a", entrypoint="claude-vscode", turnOrigin="peer",
                    origin=dict(kind="peer", verifiedLocal=True, body="exact"))
        link = item("attachment", "b", "a")
        answer = item("assistant", "c", "b", message=dict(model="claude-x", stop_reason="end_turn",
                      content=[dict(type="text", text="UH-test\nOK")]))
        self.assertEqual(read(user, link, answer).text, "UH-test\nOK")
        for reason in (None, "max_tokens", "tool_use"):
            self.assertIsNone(read(user, link, answer | dict(message=answer["message"] | dict(stop_reason=reason))))
        self.assertIsNone(read(user, answer))
        for altered in (dict(isSidechain=True), dict(sessionId="other"), dict(parentUuid="unrelated")):
            self.assertIsNone(read(user, link, answer | altered))
        for altered in (dict(verifiedLocal=False), dict(body="changed")):
            self.assertIsNone(read(user | dict(origin=user["origin"] | altered), link, answer))

    async def test_only_one_exact_courier_call_may_continue_under_existing_permissions(self):
        guard = _SingleSend("peer", "text")
        self.assertNotIn("text", guard.fields["message"])
        good = {"tool_name": "SendMessage", "tool_input": guard.fields}
        for event in (good | {"tool_name": "other"}, good | {"tool_input": guard.fields | {"to": "wrong"}}):
            rejected = _SingleSend("peer", "text")
            self.assertIn("deny", str(await rejected.check(event, None, None)))
            self.assertIn("deny", str(await rejected.check(good, None, None)))
        check = (await guard.check(good, None, None))["hookSpecificOutput"]
        self.assertEqual(check["updatedInput"], dict(to="peer", message="text", summary="UNHARNESS"))
        self.assertNotIn("permissionDecision", check)
        self.assertIn("deny", str(await guard.check(good, None, None)))

    async def test_sdk_aliases_must_match_and_are_never_forwarded(self):
        check_target = AsyncMock()
        guard = _SingleSend("peer", "signed text", check_target)
        fields = dict(guard.fields, summary="generated", type="message", recipient="peer",
                      recipient_kind="session", content=guard.fields["message"])
        for diff in (dict(recipient="other"), dict(content="other"), dict(type="broadcast"),
                     dict(to="*"), dict(extra=True)):
            self.assertFalse(guard.matches(fields | diff))
        approved = await guard.check(dict(tool_name="SendMessage", tool_input=fields), None, None)
        self.assertEqual(approved["hookSpecificOutput"]["updatedInput"],
                         dict(to="peer", summary="UNHARNESS", message="signed text"))
        check_target.assert_awaited_once()

    async def test_destination_becomes_ambiguous_after_courier_starts(self):
        check = AsyncMock(side_effect=ValueError("ambiguous"))
        guard = _SingleSend("peer", "body", check)
        good = dict(tool_name="SendMessage", tool_input=guard.fields)
        denied = await guard.check(good, None, None)
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("updatedInput", denied["hookSpecificOutput"])
        self.assertTrue(guard.refused)

    def test_ambiguous_address_and_external_billing_blocked(self):
        root = Path.cwd()
        row = dict(cwd=str(root), kind="interactive", name="Alpha", sessionId="s")
        self.assertIs(_target([row], root, digest("s")), row)
        for other in (row, row | dict(name="alpha", sessionId="b", cwd=str(root.parent))):
            with self.assertRaises(ValueError):
                _target([row, other], root, digest("s"))
        auth = dict(authMethod="claude.ai", loggedIn=True, subscriptionType="plan")
        _subscription(auth, {})
        with self.assertRaises(ValueError):
            _subscription(auth, {"ANTHROPIC_API_KEY": "present"})

    async def test_acp_pages_cannot_repeat_and_only_exact_workspace_is_selected(self):
        root = Path.cwd()
        caps = {k: {} for k in ("list", "load", "resume")}
        intro = dict(protocolVersion=1, agentCapabilities=dict(sessionCapabilities=caps))
        page = dict(sessions=[dict(sessionId="other", cwd=str(root.parent))], nextCursor="c")
        same = dict(sessionId="exact", cwd=str(root))
        rpc = SimpleNamespace(call=AsyncMock(side_effect=[(x, "") for x in
                              (intro, page, dict(sessions=[same]), intro, page, page)]))
        self.assertEqual(await _list(rpc, root), [same])
        with self.assertRaises(ValueError):
            await _list(rpc, root)

    async def test_acp_excludes_unrelated_and_non_message_events(self):
        def event(sid, kind):
            return dict(method="session/update", params=dict(sessionId=sid,
                        update=dict(sessionUpdate=kind, content=dict(type="text", text="OK"))))
        rows = [event("other", "agent_message_chunk"), event("s", "agent_thought_chunk"),
                event("s", "agent_message_chunk"), dict(id=1, result={})]
        child = SimpleNamespace(stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()),
                                stdout=SimpleNamespace(readline=AsyncMock(
                                    side_effect=[json.dumps(x).encode() for x in rows])))
        _, output = await _Rpc(child).call("session/prompt", sessionId="s")
        self.assertEqual(output, "OK")

    async def test_acp_reconnect_isolates_whole_turn_between_other_jobs(self):
        def chunk(role, text):
            return dict(method="session/update", params=dict(sessionId="s",
                        update=dict(sessionUpdate=role + "_message_chunk",
                                    content=dict(type="text", text=text))))
        rows = [chunk("user", "old"), chunk("agent", "prior answer"),
                chunk("user", "re"), chunk("user", "quest"),
                chunk("agent", "UH-"), chunk("agent", "job\nA1"),
                chunk("user", "other"), chunk("agent", "UH-next\nA2"),
                dict(id=1, result={})]
        child = SimpleNamespace(stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()),
                                stdout=SimpleNamespace(readline=AsyncMock(
                                    side_effect=[json.dumps(x).encode() for x in rows])))
        _, output = await _Rpc(child).call("session/load", expected_note="request", sessionId="s")
        self.assertEqual(output, "UH-job\nA1")
        self.assertNotIn("expected_note", json.loads(child.stdin.write.call_args.args[0])["params"])
