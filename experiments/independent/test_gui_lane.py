"""Offline checks of the shared GUI lane. Real processes, temporary folders, no model or GitHub."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import gui_lane as lane

URL = "https://github.com/example/project/issues/8"


class Lane(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def until(self, check):
        for _ in range(200):
            if check():
                return
            time.sleep(.02)
        self.fail("condition not reached")

    def test_notice_wakes_the_waiter_and_stays_until_done(self):
        folder = lane.box("ag", self.root)
        with ThreadPoolExecutor(1) as pool:
            # Test the presence hint while the reader is guaranteed to be alive.
            release = threading.Event()
            result = pool.submit(lane.wait, "ag", 10, self.root, .02, lambda: release.wait(5))
            try:
                self.until(lambda: lane.waiters(folder))
                key, live = lane.send("codex", "ag", URL, self.root)
                self.assertTrue(live)
            finally:
                release.set()
            self.assertEqual(result.result(5), ("check", [(key, "codex", URL)]))
        # The conversation stopped before finishing. The notice must come back.
        self.assertEqual(lane.wait("ag", 1, self.root)[1], [(key, "codex", URL)])
        lane.done("ag", [key], self.root)
        lane.done("ag", [key], self.root)
        self.assertEqual(lane.wait("ag", 0, self.root), ("timeout", []))
        self.assertFalse(lane.waiters(folder))

    def test_notices_sent_while_nobody_waits_are_kept(self):
        first, live = lane.send("claude", "ag", URL, self.root)
        self.assertFalse(live)
        other, _ = lane.send("codex", "ag", URL, self.root)
        self.assertEqual({n[0] for n in lane.wait("ag", 1, self.root)[1]}, {first, other})
        lane.done("ag", [first], self.root)
        self.assertEqual([n[0] for n in lane.wait("ag", 1, self.root)[1]], [other])

    def test_second_call_during_processing_survives_done(self):
        first, _ = lane.send("claude", "ag", URL, self.root)
        self.assertEqual(len(lane.wait("ag", 1, self.root)[1]), 1)
        second, _ = lane.send("claude", "ag", URL, self.root)
        lane.done("ag", [first], self.root)
        self.assertEqual(lane.wait("ag", 1, self.root), ("check", [(second, "claude", URL)]))

    def test_replaced_wait_stays_silent_after_the_new_one_has_ended(self):
        folder = lane.box("ag", self.root)
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(lane.wait, "ag", 10, self.root, 1)
            self.until(lambda: lane.waiters(folder))
            time.sleep(.2)  # The old wait now sleeps through the whole life of the new one.
            lane.send("codex", "ag", URL, self.root)
            self.assertEqual(lane.wait("ag", 1, self.root)[0], "check")
            self.assertEqual(old.result(5), ("replaced", []))
        self.assertFalse(list(folder.glob("*.wait")))

    def test_takeover_between_reading_and_reporting_yields_one_report(self):
        # Counterexample by Codex: the old wait pauses right after reading the notice.
        lane.send("codex", "ag", URL, self.root)
        read, paused, resume = lane.waiters, threading.Event(), threading.Event()

        def pause_first(folder):
            names = read(folder)
            if threading.current_thread().name.startswith("old") and not paused.is_set():
                paused.set()
                resume.wait(5)
                return read(folder)
            return names
        with (patch.object(lane, "waiters", pause_first),
              ThreadPoolExecutor(1, thread_name_prefix="old") as pool):
            old = pool.submit(lane.wait, "ag", 5, self.root)
            self.assertTrue(paused.wait(5))
            new = lane.wait("ag", 5, self.root)
            resume.set()
            self.assertEqual((new[0], old.result(5)), ("check", ("replaced", [])))

    def hook(self, event, entry="claude-vscode", seconds=5):
        errors = io.StringIO()
        with patch.dict(os.environ, {"CLAUDE_CODE_ENTRYPOINT": entry}):
            code = lane.claude_hook(io.StringIO(json.dumps(event)), errors, self.root, seconds, .02)
        return code, errors.getvalue()

    def test_claude_hook_wakes_once_and_ignores_other_sessions(self):
        key, _ = lane.send("ag", "claude", URL, self.root)
        talk = self.root / "talk.jsonl"
        stop = {"hook_event_name": "Stop", "transcript_path": str(talk)}
        self.assertEqual(self.hook(stop, entry="cli"), (0, ""))
        self.assertEqual(self.hook(stop | {"agent_id": "worker"}), (0, ""))
        self.assertEqual(self.hook({"hook_event_name": "PreToolUse"}), (0, ""))
        code, text = self.hook(stop)
        self.assertEqual(code, 2)
        self.assertIn(f"UH-CHECK {key} from=ag {URL}", text)
        row = {"type": "user", "origin": {"kind": "task-notification"}, "message": text}
        talk.write_text(json.dumps(row) + "\n", "utf-8")
        # Another conversation of the same lane ends a turn. It neither repeats nor drops it.
        other = {"hook_event_name": "Stop", "transcript_path": str(self.root / "other.jsonl")}
        self.assertEqual(self.hook(other, seconds=0), (0, ""))
        folder = lane.box("claude", self.root)
        self.assertTrue((folder / "done" / (key + ".json")).exists())
        self.assertFalse(list((folder / "shown").iterdir()))

    def test_notice_missing_from_the_conversation_returns_exactly_once(self):
        # Counterexample by Codex: the GUI closed between the handover and the model.
        talk = self.root / "talk.jsonl"
        talk.write_text("another turn", "utf-8")
        stop = {"hook_event_name": "Stop", "transcript_path": str(talk)}
        key, _ = lane.send("codex", "claude", URL, self.root)
        self.assertEqual(self.hook(stop)[0], 2)
        self.assertEqual(self.hook(stop, seconds=0), (0, ""))  # Still on its way.
        folder = lane.box("claude", self.root)
        os.utime(folder / "shown" / (key + ".json"), (1, 1))
        code, text = self.hook(stop)
        self.assertEqual((code, key in text), (2, True))
        os.utime(folder / "shown" / (key + ".json"), (1, 1))
        self.assertEqual(self.hook(stop, seconds=0), (0, ""))
        self.assertTrue((folder / "unseen" / (key + ".json")).exists())

    def test_closed_gui_leaves_the_notice_for_the_next_one(self):
        key, _ = lane.send("ag", "claude", URL, self.root)
        self.assertEqual(lane.wait("claude", 5, self.root, alive=lambda: False), ("closed", []))
        self.assertEqual(lane.wait("claude", 5, self.root)[1], [(key, "ag", URL)])
        self.assertTrue(lane.parent_alive()())

    def stop_ag(self, seconds=5, **change):
        talk = self.root / "ag.jsonl"
        talk.touch()
        event = {"hookEventName": "Stop", "conversationId": "talk-1", "fullyIdle": True,
                 "terminationReason": "NO_TOOL_CALL", "transcriptPath": str(talk)} | change
        output = io.StringIO()
        lane.ag_hook(io.StringIO(json.dumps(event)), output, self.root, seconds, .02)
        return json.loads(output.getvalue())

    def test_ag_hook_continues_the_turn_with_the_notice(self):
        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(self.stop_ag)
            self.until(lambda: lane.waiters(lane.box("ag", self.root)))
            key, _ = lane.send("claude", "ag", URL, self.root)
            answer = held.result(5)
        self.assertEqual(answer["decision"], "continue")
        self.assertIn(f"UH-CHECK {key} from=claude {URL}", answer["reason"])
        row = {"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": answer["reason"]}
        (self.root / "ag.jsonl").write_text(json.dumps(row) + "\n", "utf-8")
        self.assertEqual(self.stop_ag(0), {})
        self.assertTrue((lane.box("ag", self.root) / "done" / (key + ".json")).exists())

    def test_ag_hook_can_finish_before_the_sender_checks_presence(self):
        folder = lane.box("ag", self.root)
        (folder / "conversation").write_text("talk-1", "utf8")
        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(self.stop_ag)
            self.until(lambda: lane.waiters(folder))
            sender, waiting = threading.get_ident(), lane.waiters

            def after_delivery(path):
                if threading.get_ident() == sender:
                    held.result(5)
                return waiting(path)

            with patch.object(lane, "waiters", after_delivery):
                key, live = lane.send("claude", "ag", URL, self.root)
            self.assertFalse(live)
            self.assertEqual(held.result()["reason"].count(f"UH-CHECK {key} from=claude {URL}"), 1)
        self.assertTrue((folder / "shown" / (key + ".json")).exists())
        with patch.object(lane, "_hosts_conversation") as contact:
            state = lane.dispatch("ag", key, live, False, self.root)
            contact.assert_not_called()
        self.assertIn("another path", state)
        self.assertFalse(lane.unread(folder))

    def test_ag_hook_never_holds_a_cancelled_turn_or_a_waiting_user(self):
        lane.send("claude", "ag", URL, self.root)
        for change in ({"terminationReason": "USER_CANCELED"}, {"fullyIdle": False},
                       {"error": "x"}, {"rootConversationId": "other"}):
            self.assertEqual(self.stop_ag(**change), {})
        lane.done("ag", [n[0] for n in lane.unread(lane.box("ag", self.root))], self.root)
        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(self.stop_ag, 30)
            self.until(lambda: lane.waiters(lane.box("ag", self.root)))
            with (self.root / "ag.jsonl").open("a", encoding="utf-8") as talk:
                talk.write('{"type":"USER_INPUT"}\n')
            self.assertEqual(held.result(5), {})

    def test_codex_hook_blocks_the_stop_with_the_notice(self):
        talk = self.root / "codex.jsonl"
        event = {"hook_event_name": "Stop", "transcript_path": str(talk)}

        def stop(seconds):
            output = io.StringIO()
            lane.codex_hook(io.StringIO(json.dumps(event)), output, self.root, seconds, .02)
            return json.loads(output.getvalue())
        self.assertEqual(stop(0), {})
        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(stop, 5)
            self.until(lambda: lane.waiters(lane.box("codex", self.root)))
            key, _ = lane.send("claude", "codex", URL, self.root)
            answer = held.result(5)
        self.assertEqual(answer["decision"], "block")
        self.assertIn(f"UH-CHECK {key} from=claude {URL}", answer["reason"])
        row = {"type": "response_item", "payload": {"role": "user", "content": answer["reason"]}}
        talk.write_text(json.dumps(row) + "\n", "utf-8")
        self.assertEqual(stop(0), {})
        self.assertTrue((lane.box("codex", self.root) / "done" / (key + ".json")).exists())

    def test_running_turn_gets_the_notice_at_the_next_step(self):
        for name, path in (("ag", ("injectSteps", 0, "systemMessage", "systemMessage")),
                           ("codex", ("hookSpecificOutput", "additionalContext")),
                           ("claude", ("hookSpecificOutput", "additionalContext"))):
            sender = "codex" if name != "codex" else "claude"
            output = io.StringIO()
            lane.peek_hook(name, output, self.root)
            self.assertEqual(output.getvalue(), "{}\n")
            key, _ = lane.send(sender, name, URL, self.root)
            output = io.StringIO()
            lane.peek_hook(name, output, self.root)
            value = json.loads(output.getvalue())
            for part in path:
                value = value[part]
            self.assertIn(f"UH-CHECK {key} from={sender} {URL}", value)
            self.assertEqual(lane.unread(lane.box(name, self.root)), [])

    def codex_peer(self):
        folder = lane.box("codex", self.root)
        (folder / "thread").write_text("a"*36, "utf-8")
        tool = self.root / ".vscode/extensions/openai.chatgpt-test/bin/win/codex.exe"
        tool.parent.mkdir(parents=True)
        tool.touch()
        fake = patch.object(lane.Path, "home", return_value=self.root)
        fake.start()
        self.addCleanup(fake.stop)
        return folder

    def test_overlap_delivers_each_notice_once_instead_of_a_then_a_b(self):
        folder = self.codex_peer()
        a, _ = lane.send("claude", "codex", URL, self.root)
        calls, keys = [], [a]

        def queue(args, **kw):
            calls.append([s.split()[1] for s in args[-1].splitlines() if s.startswith("UH-CHECK ")])
            if len(calls) == 1:
                keys.append(lane.send("ag", "codex", URL, self.root)[0])
                self.assertTrue(lane.codex_queue(self.root, queue))
            return subprocess.CompletedProcess(args, 0)

        self.assertTrue(lane.codex_queue(self.root, queue))
        self.assertEqual(calls, [[k] for k in keys])
        self.assertEqual(lane.unread(folder), [])
        self.assertFalse(list((folder / "done").glob("*.json")))

    def test_inflight_queue_cannot_be_delivered_again_by_a_tool_hook(self):
        self.codex_peer()
        lane.send("ag", "codex", URL, self.root)

        def queue(args, **kw):
            output = io.StringIO()
            lane.peek_hook("codex", output, self.root)
            self.assertEqual(json.loads(output.getvalue()), {})
            return subprocess.CompletedProcess(args, 0)

        self.assertTrue(lane.codex_queue(self.root, queue))

    def test_ambiguous_delivery_is_not_retried_by_the_next_sender(self):
        folder = self.codex_peer()
        a, _ = lane.send("ag", "codex", URL, self.root)
        uncertain = subprocess.TimeoutExpired("codex", 60)
        with self.assertRaisesRegex(ValueError, "unknown"):
            lane.codex_queue(self.root, lambda *_a, **_kw: (_ for _ in ()).throw(uncertain))
        b, _ = lane.send("claude", "codex", URL, self.root)

        def queue(args, **kw):
            self.assertNotIn(a, args[-1])
            self.assertIn(b, args[-1])
            return subprocess.CompletedProcess(args, 0)
        self.assertTrue(lane.codex_queue(self.root, queue))
        self.assertTrue((folder / "sending" / (a+".json")).exists())

    def test_timed_out_ag_push_does_not_move_to_a_second_hub(self):
        folder = lane.box("ag", self.root)
        (folder / "conversation").write_text("talk-1", "utf-8")
        key, _ = lane.send("claude", "ag", URL, self.root)
        hubs = [self.root / str(i) for i in (1, 2)]
        for i, path in enumerate(hubs):
            path.write_text(json.dumps(dict(subclientType="hub", httpPort=i+1, csrfToken="fixture")), "utf-8")
        calls = []
        def slow(args, **kw):
            if args[2] == "get-conversation-metadata":
                return self.metadata(args)
            calls.append(True)
            raise subprocess.TimeoutExpired("agy", 20)
        with self.assertRaisesRegex(ValueError, "unknown"):
            lane.ag_push(self.root, slow, hubs)
        self.assertEqual(calls, [True])
        self.assertTrue((folder / "sending" / (key+".json")).exists())

    def test_stale_snapshot_cannot_be_offered_by_two_hooks(self):
        folder = lane.box("claude", self.root)
        key, _ = lane.send("ag", "claude", URL, self.root)
        original = lane.unread
        ready = threading.Barrier(2)
        def same_snapshot(path):
            rows = original(path)
            ready.wait(5)
            return rows
        def emit(_):
            output = io.StringIO()
            lane.peek_hook("claude", output, self.root)
            return output.getvalue()
        with patch.object(lane, "unread", same_snapshot), ThreadPoolExecutor(2) as pool:
            messages = list(pool.map(emit, range(2)))
        self.assertEqual(sum(key in m for m in messages), 1)
        self.assertFalse(original(folder))

    def peek(self, name, event):
        output = io.StringIO()
        lane.peek_hook(name, output, self.root, event=event)
        return json.loads(output.getvalue())

    def test_cli_only_dispatches_its_own_notice_and_respects_a_live_waiter(self):
        folder = self.codex_peer()
        prior, _ = lane.send("ag", "codex", URL, self.root)
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run):
            self.assertEqual(lane.main(["send", "claude", "codex", URL]), 0)
            key = out.getvalue().split()[1]
            self.assertNotIn(prior, run.call_args.args[0][-1])
            self.assertIn(key, run.call_args.args[0][-1])
            self.assertTrue((folder / "sent" / (key+".json")).exists())
            self.assertIn("unconfirmed", out.getvalue())
            self.assertTrue(out.getvalue().startswith(f"UH-SENT {key} "))
            (folder / (lane.new_name()+".wait")).touch()
            self.assertEqual(lane.main(["send", "claude", "codex", URL]), 0)
            self.assertTrue(out.getvalue().splitlines()[-1].startswith("UH-PENDING "))
            self.assertEqual(run.call_count, 1)
        self.assertEqual(len(lane.unread(folder)), 2)

    def test_only_a_matching_main_session_can_offer_an_update_in_turn(self):
        folder = self.codex_peer()
        current, _ = lane.send("ag", "codex", URL, self.root, update=True)
        new, _ = lane.send("ag", "codex", URL, self.root, update=False)
        event = {"hook_event_name": "PostToolUse", "session_id": "a"*36}
        for bad in ({}, event | {"session_id": "b"*36}, event | {"agent_id": "child"},
                    event | {"hook_event_name": "Other"}):
            self.assertEqual(self.peek("codex", bad), {})
            self.assertFalse(lane.active(folder))
        answer = self.peek("codex", event)
        self.assertIn(current, str(answer))
        self.assertNotIn(new, str(answer))
        self.assertTrue(lane.active(folder))
        self.assertEqual(lane.unread(folder), [(new, "ag", URL)])
        (folder / "thread").write_text("b"*36, "utf-8")
        self.assertFalse(lane.active(folder))

    def test_ag_nested_or_other_conversation_cannot_steal_the_update(self):
        folder = lane.box("ag", self.root)
        (folder / "conversation").write_text("talk-1", "utf-8")
        key, _ = lane.send("claude", "ag", URL, self.root, update=True)
        event = {"hookEventName": "PreInvocation", "conversationId": "talk-1"}
        for bad in (event | {"rootConversationId": "other"}, event | {"conversationId": "other"}):
            self.assertEqual(self.peek("ag", bad), {})
        self.assertIn(key, str(self.peek("ag", event)))
        self.assertTrue(lane.active(folder))

    def test_active_tool_hook_gets_first_chance_only_on_updates(self):
        folder = self.codex_peer()
        event = {"hook_event_name": "PostToolUse", "thread_id": "a"*36}
        self.assertEqual(self.peek("codex", event), {})
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run,
              patch.object(time, "sleep", side_effect=lambda _:self.peek("codex",event)) as poll):
            self.assertEqual(lane.main(["send", "ag", "codex", URL, "--update"]), 0)
            self.assertEqual(poll.call_count, 1)
            self.assertIn("handoff", out.getvalue())
            self.assertEqual(run.call_count, 0)
            self.assertTrue((folder/"sent"/(out.getvalue().split()[1]+".json")).exists())
            self.assertEqual(lane.main(["send", "ag", "codex", URL]), 0)
            self.assertEqual(poll.call_count, 1)
            self.assertEqual(run.call_count, 1)

    def test_missed_or_stale_hook_falls_back_once_without_stealing_the_backlog(self):
        folder = self.codex_peer()
        self.peek("codex", {"hook_event_name": "PostToolUse", "thread_id": "a"*36})
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run,
              patch.object(lane, "UPDATE_GRACE", .01)):
            self.assertEqual(lane.main(["send", "ag", "codex", URL, "--update"]), 0)
            self.assertEqual(run.call_count, 1)
            os.utime(folder / "active", (1, 1))
            with patch.object(time, "sleep", side_effect=AssertionError("stale presence")):
                self.assertEqual(lane.main(["send", "ag", "codex", URL, "--update"]), 0)
            self.assertEqual(run.call_count, 2)
            self.assertIn("unconfirmed", out.getvalue())
        self.assertEqual(len(lane.unread(folder / "sent")), 2)

    def test_same_request_refused_or_unknown_never_proves_delivery(self):
        # Same ID and payload in independent inboxes, never a retry of a live request.
        key = lane.new_name()
        cases = (("refused", b"connect: connection refused", "UH-UNAVAILABLE", ""),
                 ("lost", b"connection reset after write", "UH-UNKNOWN", "sending"))
        self.codex_peer()
        for case, detail, status, location in cases:
            with self.subTest(case=case):
                root = self.root / case
                folder = lane.box("codex", root)
                (folder / "thread").write_text("a"*36, "utf-8")
                with (patch.object(lane, "ROOT", root), patch.object(lane, "new_name", return_value=key),
                      patch.object(sys, "stdout", io.StringIO()) as out,
                      patch.object(sys, "stderr", io.StringIO()) as err,
                      patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, stderr=detail)) as run):
                    code = lane.main(["send", "claude", "codex", URL, "--update"])
                    self.assertEqual(code, 1)
                    self.assertEqual(out.getvalue(), "")
                    self.assertTrue(err.getvalue().startswith(f"{status} {key} "), err.getvalue())
                    self.assertNotIn(detail.decode(), err.getvalue())
                    self.assertIn(f"UH-CHECK {key} from=claude {URL}", run.call_args.args[0][-1])
                    self.assertEqual(lane.unread(folder / location), [(key, "claude", URL)])
                    self.assertFalse(lane.unread(folder / ("sending" if not location else "")))
                    self.assertFalse(lane.verify("codex", root))
                    for state in ("sent", "shown", "done"):
                        self.assertFalse(lane.unread(folder / state))
                    if case == "lost":
                        self.assertFalse(lane.codex_queue(root))
                    self.assertEqual(run.call_count, 1)

    def test_no_binary_or_hub_keeps_the_unread_notice_without_success(self):
        self.codex_peer()
        (lane.box("ag", self.root) / "conversation").write_text("talk", "utf-8")
        for dest in ("codex", "ag"):
            with (self.subTest(dest=dest), patch.object(lane, "ROOT", self.root),
                  patch.object(lane, "_codex_binary", return_value=None),
                  patch.object(sys, "stdout", io.StringIO()) as out,
                  patch.object(sys, "stderr", io.StringIO()) as err,
                  patch("subprocess.run") as run):
                code = lane.main(["send", "claude", dest, URL])
                run.assert_not_called()
                (key, _, _), = lane.unread(self.root / dest)
                self.assertEqual(code, 1)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(f"UH-UNAVAILABLE {key} ", err.getvalue())

    def test_busy_claude_can_collect_a_pending_request_at_stop(self):
        folder = lane.box("claude", self.root)
        talk = self.root / "claude.jsonl"
        with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode"):
            self.assertEqual(self.peek("claude", {"hook_event_name": "PostToolUse",
                                                  "transcript_path": str(talk)}), {})
        self.assertTrue(lane.active(folder))
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch.object(sys, "stderr", io.StringIO()) as err, patch("subprocess.run") as run):
            self.assertEqual(lane.main(["send", "ag", "claude", URL]), 0)
            run.assert_not_called()
            (key, _, _), = lane.unread(folder)
            self.assertIn(f"UH-PENDING {key} ", out.getvalue())
            self.assertEqual(err.getvalue(), "")
        stop = {"hook_event_name": "Stop", "transcript_path": str(talk)}
        code, text = self.hook(stop, seconds=0)
        self.assertEqual(code, 2)
        self.assertEqual(text.count(f"UH-CHECK {key} from=ag {URL}"), 1)
        self.assertFalse(lane.unread(folder / "done"))
        self.assertTrue((folder / "shown" / (key+".json")).exists())

    def test_expired_claude_waiter_is_only_a_hint(self):
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch.object(lane, "waiters", side_effect=([lane.new_name()], [], []))):
            self.assertEqual(lane.main(["send", "ag", "claude", URL]), 0)
            (key, _, _), = lane.unread(self.root / "claude")
            self.assertIn(f"UH-PENDING {key} ", out.getvalue())

    def test_concurrent_inflight_claim_is_not_confirmed_handoff(self):
        folder = self.codex_peer()
        def claim(root, *, key):
            lane._take(folder, lane.unread(folder))
            return False
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stdout", io.StringIO()) as out,
              patch.object(sys, "stderr", io.StringIO()) as err,
              patch.object(lane, "codex_queue", side_effect=claim) as queue):
            self.assertEqual(lane.main(["send", "ag", "codex", URL]), 1)
            (key, _, _), = lane.unread(folder / "sending")
            self.assertIn(f"UH-UNKNOWN {key} ", err.getvalue())
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(queue.call_count, 1)

    def test_uncertain_cli_result_identifies_the_notice_without_the_command(self):
        folder = self.codex_peer()
        with (patch.object(lane, "ROOT", self.root), patch.object(sys, "stderr", io.StringIO()) as err,
              patch("subprocess.run", side_effect=subprocess.TimeoutExpired("do-not-log", 60))):
            self.assertNotEqual(lane.main(["send", "claude", "codex", URL]), 0)
        key = lane.unread(folder / "sending")[0][0]
        self.assertIn("UH-UNKNOWN " + key, err.getvalue())
        self.assertNotIn("do-not-log", err.getvalue())

    def test_verify_needs_the_original_target_sender_url_and_message(self):
        folder = self.codex_peer()
        key, _ = lane.send("claude", "codex", URL+"#issuecomment-41", self.root)
        self.assertTrue(lane.codex_queue(self.root, lambda *a, **kw: subprocess.CompletedProcess([], 0)))
        sessions = self.root / ".codex/sessions/2026/12/27"
        sessions.mkdir(parents=True)
        logged = sessions / ("rollout-one-" + "a"*36 + ".jsonl")
        line = f"UH-CHECK {key} from=claude {URL}#issuecomment-41"
        def entry(text, role="user"):
            return json.dumps({"type": "response_item", "payload": {"role": role, "content": text}})+"\n"
        logged.write_text(entry(line + "9") + entry(line.replace("claude", "ag")) +
                          entry(line, "assistant"), "utf-8")
        self.assertFalse(lane.verify("codex", self.root))
        logged.write_text(entry(line), "utf-8")
        wrong = sessions / ("rollout-two-"+"b"*36+".jsonl")
        wrong.write_text(entry(line), "utf-8")
        (folder / "thread").write_text("b"*36, "utf-8")
        self.assertFalse(lane.verify("codex", self.root))
        (folder / "thread").write_text("a"*36, "utf-8")
        self.assertEqual(lane.verify("codex", self.root), {key})
        self.assertTrue((folder/"done"/(key+".json")).exists())
        self.assertFalse(lane.verify("codex", self.root))

    def test_timeout_followed_by_a_real_receipt_never_calls_a_sender_again(self):
        folder = self.codex_peer()
        key, _ = lane.send("ag", "codex", URL, self.root)
        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired("tool", 60)
        with self.assertRaises(lane.DeliveryUnknown):
            lane.codex_queue(self.root, slow)
        self.assertFalse(lane.verify("codex", self.root))
        sessions = self.root / ".codex/sessions/2026/12/27"
        sessions.mkdir(parents=True)
        logged = sessions / ("rollout-x-" + "a"*36 + ".jsonl")
        line = f"UH-CHECK {key} from=ag {URL}"
        logged.write_text(json.dumps({"type":"response_item","payload":{"role":"user",
                                      "content":[{"type":"input_text","text":line}]}})+"\n","utf-8")
        with patch("subprocess.run", side_effect=AssertionError("must not send")):
            self.assertEqual(lane.verify("codex", self.root), {key})
            self.assertFalse(lane.codex_queue(self.root))
        self.assertFalse(lane.unread(folder / "sending"))

    def test_only_the_assigned_ag_can_read_a_pending_notice_after_rebinding(self):
        folder = lane.box("ag", self.root)
        pin = folder / "conversation"
        pin.write_text("first", "utf-8")
        key, _ = lane.send("claude", "ag", URL, self.root, update=True)
        pin.write_text("second", "utf-8")
        event = {"hookEventName": "PreInvocation", "conversationId": "second"}
        self.assertEqual(self.peek("ag", event), {})
        self.assertEqual(lane.wait("ag", 0, self.root), ("timeout", []))
        self.assertEqual(len(lane.unread(folder)), 1)
        pin.write_text("first", "utf-8")
        self.assertIn(key, str(self.peek("ag", event | {"conversationId": "first"})))
        transcript = self.root / ".gemini/antigravity/brain/first/.system_generated/logs/transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"type":"SYSTEM_MESSAGE","source":"SYSTEM",
                              "content":f"UH-CHECK {key} from=claude {URL}"})+"\n", "utf-8")
        with patch.object(lane.Path, "home", return_value=self.root):
            self.assertEqual(lane.verify("ag", self.root), {key})

    def test_exit_code_alone_is_not_a_confirmed_refusal(self):
        folder = self.codex_peer()
        for code, message in [(1, b""), (1, b"connection reset after write"), (-9, b""),
                              (0xC000013A, b"")]:
            key, _ = lane.send("ag", "codex", URL, self.root)
            def ended(command, **options):
                return subprocess.CompletedProcess(command, code, stderr=message)
            with self.assertRaises(lane.DeliveryUnknown):
                lane.codex_queue(self.root, ended, key=key)
            self.assertTrue((folder / "sending" / (key+".json")).exists())
        self.assertEqual(lane.unread(folder), [])

    def test_lost_push_reply_does_not_permit_a_second_hub(self):
        folder = lane.box("ag", self.root)
        (folder / "conversation").write_text("talk", "utf-8")
        key, _ = lane.send("claude", "ag", URL, self.root)
        hub = self.root / "hub"
        hub.write_text(json.dumps(dict(subclientType="hub", httpPort=1, csrfToken="fixture")), "utf-8")
        calls = []
        def lost(command, **options):
            if command[2] == "get-conversation-metadata":
                return self.metadata(command, "talk")
            calls.append(command)
            return subprocess.CompletedProcess(command, 1, stderr=b"reset by peer")
        with self.assertRaises(lane.DeliveryUnknown):
            lane.ag_push(self.root, lost, [hub, hub])
        self.assertEqual(len(calls), 1)
        self.assertTrue((folder / "sending" / (key+".json")).exists())

    def test_missing_executable_leaves_the_original_key_unread(self):
        folder = self.codex_peer()
        key, _ = lane.send("ag", "codex", URL, self.root)
        def failed(*args, **kwargs):
            raise FileNotFoundError("missing")
        self.assertFalse(lane.codex_queue(self.root, failed))
        self.assertEqual(lane.unread(folder), [(key, "ag", URL)])

    def test_claude_update_matches_only_the_vscode_parent_and_original_log(self):
        folder = lane.box("claude", self.root)
        key, _ = lane.send("ag", "claude", URL, self.root, update=True)
        transcript = self.root / ".claude/projects/here/main.jsonl"
        transcript.parent.mkdir(parents=True)
        event = {"hook_event_name": "PostToolUse", "transcript_path": str(transcript)}
        with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="cli"):
            self.assertEqual(self.peek("claude", event), {})
        with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode"):
            self.assertEqual(self.peek("claude", event | {"agent_id":"child"}), {})
            self.assertIn(key, str(self.peek("claude", event)))
        with patch.object(lane.Path, "home", return_value=self.root):
            self.assertFalse(lane.verify("claude", self.root))
            entry = {"type":"user", "origin":{"kind":"task-notification"},
                     "message":{"content":f"UH-CHECK {key} from=ag {URL}"}}
            transcript.write_text(json.dumps(entry)+"\n","utf-8")
            self.assertEqual(lane.verify("claude", self.root), {key})
            self.assertFalse(lane.unread(folder / "sent"))

    def test_broken_output_is_not_an_ack_or_an_invitation_to_resend(self):
        folder = lane.box("claude", self.root)
        key, _ = lane.send("ag", "claude", URL, self.root)
        class Disconnected(io.StringIO):
            def flush(self):
                raise BrokenPipeError("lost consumer")
        with self.assertRaises(BrokenPipeError):
            lane.peek_hook("claude", Disconnected(), self.root)
        self.assertTrue((folder/"sending"/(key+".json")).exists())
        out = io.StringIO()
        lane.peek_hook("claude", out, self.root)
        self.assertEqual(json.loads(out.getvalue()), {})

    def test_cli_peek_in_a_separate_process_consumes_only_bound_updates(self):
        temp = self.root / "work/gui-lane"
        script = self.root / "experiments/independent/gui_lane.py"
        script.parent.mkdir(parents=True)
        shutil.copy(lane.__file__, script)
        box = lane.box("codex", temp)
        (box / "thread").write_text("a"*36, "utf-8")
        ordinary, _ = lane.send("ag", "codex", URL, temp, update=False)
        urgent, _ = lane.send("ag", "codex", URL, temp, update=True)
        def invoke(data):
            p = subprocess.run([sys.executable, "-I", "-B", str(script), "hook", "codex", "--peek"],
                               input=data, text=True, capture_output=True, check=True, timeout=15)
            return json.loads(p.stdout)
        self.assertEqual(invoke("{"), {})
        self.assertFalse(lane.active(box))
        event = json.dumps(dict(hook_event_name="PostToolUse", session_id="a"*36))
        answer = invoke(event)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(urgent, answer)
        self.assertNotIn(ordinary, answer)
        self.assertTrue(lane.active(box))
        self.assertEqual(invoke(event), {})
        self.assertEqual(lane.unread(box), [(ordinary, "ag", URL)])

    def test_stop_stale_read_cannot_redisplay_a_notice_the_peek_hook_won(self):
        folder = lane.box("ag", self.root)
        key, _ = lane.send("codex", "ag", URL, self.root)
        snapshot = lane.unread(folder)
        out = io.StringIO()
        lane.peek_hook("ag", out, self.root)
        self.assertIn(key, out.getvalue())
        self.assertFalse(lane.shown("ag", snapshot, "log", self.root))
        self.assertFalse(lane.unread(folder / "shown"))

    def test_verified_input_while_queue_is_in_flight_is_not_moved_back_to_sent(self):
        folder = self.codex_peer()
        key, _ = lane.send("ag", "codex", URL, self.root)
        def queue(args, **kwargs):
            sessions = self.root / ".codex/sessions/2026/12/27"
            sessions.mkdir(parents=True)
            transcript = sessions / ("rollout-x-" + "a"*36 + ".jsonl")
            row = {"type":"response_item", "payload":{"role":"user", "content":args[-1]}}
            transcript.write_text(json.dumps(row)+"\n", "utf-8")
            self.assertEqual(lane.verify("codex", self.root), {key})
            return subprocess.CompletedProcess(args, 0)
        self.assertTrue(lane.codex_queue(self.root, queue))
        self.assertFalse(lane.unread(folder / "sent"))
        self.assertTrue((folder/"done"/(key+".json")).exists())

    def test_claude_queue_is_neither_input_nor_a_reason_to_wake_again(self):
        folder = lane.box("claude", self.root)
        log = self.root / ".claude/projects/here/transcript.jsonl"
        log.parent.mkdir(parents=True)
        for event in (lambda msg: dict(type="queue-operation", operation="enqueue", content=msg),
                      lambda msg: dict(type="attachment", attachment=dict(type="queued_command", prompt=msg))):
            key, _ = lane.send("ag", "claude", URL, self.root)
            lane.shown("claude", [(key,"ag",URL)], log, self.root)
            message = f"UH-CHECK {key} from=ag {URL}"
            log.write_text(json.dumps(event(message))+"\n", "utf-8")
            lane.settle("claude", self.root, grace=0)
            self.assertFalse((folder / "done" / (key+".json")).exists())
            self.assertFalse(lane.unread(folder))
            with patch.object(lane.Path, "home", return_value=self.root):
                self.assertFalse(lane.verify("claude", self.root))
                ack = dict(type="user", origin=dict(kind="task-notification"), message=message)
                with log.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(ack)+"\n")
                lane.settle("claude", self.root, grace=0)
                lane.verify("claude", self.root)
            self.assertTrue((folder / "done" / (key+".json")).exists())

    def metadata(self, cmd, talk="talk-1"):
        payload = {"response":{"conversationMetadata":{"metadata":{"rootConversationId":talk}}}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload).encode())

    def test_ag_finds_the_right_hub_before_the_only_message(self):
        box = lane.box("ag", self.root)
        (box/"conversation").write_text("talk-1", "utf-8")
        key, _ = lane.send("codex", "ag", URL, self.root)
        hubs = []
        for port in range(1, 6):
            path = self.root / ("hub"+str(port))
            path.write_text(json.dumps(dict(subclientType="hub", httpPort=port, csrfToken="fixture")), "utf-8")
            hubs.append(path)
        calls = []
        def run(cmd, **options):
            port = int(options["env"]["ANTIGRAVITY_LS_ADDRESS"].split(":")[-1])
            calls.append((cmd[2], port))
            if cmd[2] == "send-message":
                self.assertEqual(port, 5)
                self.assertIn(key, cmd[-1])
                return subprocess.CompletedProcess(cmd, 0)
            self.assertEqual(cmd[2:], ["get-conversation-metadata","talk-1"])
            if port == 1:
                return subprocess.CompletedProcess(cmd, 1, stderr=b"conversation not found")
            if port == 2:
                return self.metadata(cmd, "other")
            if port == 3:
                raise subprocess.TimeoutExpired("get", 1)
            if port == 4:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"malformed")
            return self.metadata(cmd)
        self.assertTrue(lane.ag_push(self.root, run, hubs))
        self.assertEqual(calls, [("get-conversation-metadata", n) for n in range(1,6)]+[("send-message",5)])

    def test_waiter_keeps_ownership_after_losing_a_notice_to_peek(self):
        for name in lane.LANES:
            with self.subTest(name=name):
                folder = lane.box(name, self.root)
                talk = self.root / (name+".jsonl")
                talk.write_text("", "utf-8")
                sender = "ag" if name != "ag" else "codex"
                first, _ = lane.send(sender, name, URL, self.root)
                take = lane._take
                keys = []
                def competing_take(path, rows):
                    if not keys and rows:
                        winners = take(path, rows)
                        lane._move(path, winners, "sent")
                        keys.append(lane.send(sender, name, URL, self.root)[0])
                    return take(path, rows)
                out = io.StringIO()
                event = dict(hook_event_name="Stop", transcript_path=str(talk),
                             hookEventName="Stop", terminationReason="NO_TOOL_CALL",
                             fullyIdle=True, transcriptPath=str(talk))
                hook = getattr(lane, name+"_hook")
                with (patch.object(lane, "_take", competing_take),
                      patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode")):
                    hook(io.StringIO(json.dumps(event)), out, self.root, 2, .01)
                self.assertNotIn(first, out.getvalue())
                self.assertIn(keys[0], out.getvalue())
                self.assertTrue((folder/"shown"/(keys[0]+".json")).exists())

    def test_claude_post_tool_context_is_input_but_success_output_is_not(self):
        folder = lane.box("claude", self.root)
        key, _ = lane.send("ag","claude",URL,self.root,update=True)
        log = self.root / ".claude/projects/test/claude.jsonl"
        log.parent.mkdir(parents=True)
        event = dict(hook_event_name="PostToolUse", transcript_path=str(log))
        with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode"):
            output = self.peek("claude", event)
        body = output["hookSpecificOutput"]["additionalContext"]
        with patch.object(lane.Path, "home", return_value=self.root):
            def store(kind, hook, text):
                entry = dict(type="attachment", attachment=dict(type=kind, hookEvent=hook, content=[text]))
                log.write_text(json.dumps(entry)+"\n", "utf-8")
            for kind, hook, msg in [("hook_success","PostToolUse",body),
                                    ("hook_additional_context","Other",body),
                                    ("hook_additional_context","PostToolUse",body.replace(URL, URL+"1"))]:
                store(kind, hook, msg)
                self.assertFalse(lane.verify("claude", self.root))
            store("hook_additional_context","PostToolUse",body)
            self.assertEqual(lane.verify("claude", self.root), {key})
            self.assertTrue((folder/"done"/(key+".json")).exists())

    def test_change_of_registration_after_claim_cancels_dispatch(self):
        folder = self.codex_peer()
        key, _ = lane.send("ag","codex",URL,self.root)
        original = lane._take
        def claim(path, rows):
            won = original(path,rows)
            (folder/"thread").write_text("b"*36, "utf-8")
            return won
        with (patch.object(lane,"_take",claim),
              patch("subprocess.run", side_effect=AssertionError("stale target"))):
            self.assertFalse(lane.codex_queue(self.root))
        self.assertEqual(lane.unread(folder),[(key,"ag",URL)])

    def test_transient_pin_read_failure_does_not_evict_the_owner(self):
        box = self.codex_peer()
        key, _ = lane.send("ag","codex",URL,self.root)
        with patch.object(lane, "_pin", side_effect=["a"*36, None, "a"*36, "a"*36]):
            self.assertEqual(lane.wait("codex",1,self.root,.01),("check",[(key,"ag",URL)]))

    def test_failed_annotation_does_not_lose_a_notice_before_output(self):
        folder = lane.box("claude",self.root)
        key, _ = lane.send("ag","claude",URL,self.root)
        with patch.object(lane,"_annotate",side_effect=PermissionError("blocked")):
            with self.assertRaises(PermissionError):
                lane.shown("claude", [(key,"ag",URL)], "log", self.root)
        self.assertEqual(lane.unread(folder),[(key,"ag",URL)])

    def test_missing_update_asks_only_the_same_active_conversation_to_recheck_once(self):
        folder = self.codex_peer()
        event = dict(hook_event_name="PostToolUse", session_id="a"*36)
        key, _ = lane.send("ag","codex",URL,self.root,update=True)
        first = self.peek("codex", event)
        self.assertIn("UH-CHECK "+key,str(first))
        self.assertEqual(self.peek("codex",event), {})
        os.utime(folder/"sent"/(key+".json"),(1,1))
        self.assertEqual(self.peek("codex",event|{"session_id":"b"*36}),{})
        with patch("subprocess.run", side_effect=AssertionError("no new delivery")):
            text = self.peek("codex",event)["hookSpecificOutput"]["additionalContext"]
            self.assertIn(f"UH-VERIFY {key} from=ag {URL}", text)
            self.assertNotIn("UH-CHECK",text)
            self.assertEqual(self.peek("codex",event),{})
        self.assertTrue((folder/"unseen"/(key+".json")).exists())
        self.assertFalse(lane.unread(folder))
        sessions = self.root / ".codex/sessions/2026/12/27"
        sessions.mkdir(parents=True)
        transcript = sessions / ("rollout-x-"+"a"*36+".jsonl")
        def write(value):
            row = {"type":"response_item","payload":{"role":"user","content":value}}
            transcript.write_text(json.dumps(row)+"\n","utf-8")
        write(text)
        self.assertFalse(lane.verify("codex", self.root))
        write(first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(lane.verify("codex",self.root), {key})

    def test_confirmed_ag_update_does_not_prompt_an_issue_recheck(self):
        folder = lane.box("ag",self.root)
        (folder/"conversation").write_text("main","utf-8")
        event = dict(hookEventName="PreInvocation", conversationId="main")
        key, _ = lane.send("codex","ag",URL,self.root,update=True)
        body = self.peek("ag",event)["injectSteps"][0]["systemMessage"]["systemMessage"]
        os.utime(folder/"sent"/(key+".json"), (1,1))
        log = self.root / ".gemini/antigravity/brain/main/.system_generated/logs/transcript.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps(dict(source="SYSTEM",type="SYSTEM_MESSAGE",content=body))+"\n","utf-8")
        with patch.object(lane.Path, "home", return_value=self.root):
            self.assertEqual(self.peek("ag",event), {})
            self.assertTrue((folder/"done"/(key+".json")).exists())

    def test_claude_does_not_recheck_another_sessions_missing_update(self):
        folder = lane.box("claude", self.root)
        key, _ = lane.send("ag","claude",URL,self.root,update=True)
        log = self.root / ".claude/projects/test/log.jsonl"
        event = dict(hook_event_name="PostToolUse",transcript_path=str(log))
        with (patch.object(lane.Path,"home",return_value=self.root),
              patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode")):
            self.assertIn(key,str(self.peek("claude", event)))
            os.utime(folder/"sent"/(key+".json"), (1,1))
            self.assertEqual(self.peek("claude", event|dict(transcript_path=str(log)+"2")), {})
            self.assertIn("UH-VERIFY "+key, str(self.peek("claude", event)))

    def test_waiter_vanishing_before_dispatch_cannot_strand_registered_codex(self):
        folder = self.codex_peer()
        hint = folder / (lane.new_name()+".wait")
        hint.touch()
        key, live = lane.send("ag","codex",URL,self.root)
        self.assertTrue(live)
        hint.unlink()
        with patch("subprocess.run",return_value=subprocess.CompletedProcess([], 0)) as call:
            state = lane.dispatch("codex",key,live,False,self.root)
            self.assertIn("queued",state)
            self.assertEqual(call.call_count,1)

    def test_ag_preinvocation_receipt_needs_its_own_completed_injection(self):
        folder = lane.box("ag", self.root)
        (folder/"conversation").write_text("main", "utf-8")
        event = dict(hookEventName="PreInvocation", conversationId="main")
        key, _ = lane.send("codex","ag",URL,self.root,update=True)
        payload = self.peek("ag",event)["injectSteps"][0]["systemMessage"]["systemMessage"]
        message = ("Notice\n\n<SYSTEM_MESSAGE>\n"
                   "The following system message was injected by a PreInvocation hook:\n"
                   +payload+"\n</SYSTEM_MESSAGE>")
        row = dict(source="SYSTEM_SDK",type="SYSTEM_MESSAGE",status="DONE",content=message)
        log = self.root / ".gemini/antigravity/brain/main/.system_generated/logs/transcript.jsonl"
        log.parent.mkdir(parents=True)
        with patch.object(lane.Path,"home",return_value=self.root):
            for bad in [dict(source="MODEL"), dict(type="GENERIC"), dict(status="FAILED"),
                        dict(content=payload), dict(content=message.replace("PreInvocation","Other")),
                        dict(content=message.replace(URL,URL+"1")), dict(content=message.replace("codex","claude")),
                        dict(content=message.replace("UH-CHECK","UH-VERIFY")),
                        dict(content=message.replace("UH-CHECK","quote UH-CHECK")),
                        dict(content=message.replace(payload,"")+"\n"+payload)]:
                log.write_text(json.dumps(row | bad | {"metadata":payload})+"\n","utf-8")
                self.assertFalse(lane.verify("ag",self.root),bad.keys())
            log.write_text(json.dumps(row)+"\n","utf-8")
            os.utime(folder/"sent"/(key+".json"), (1,1))
            self.assertEqual(self.peek("ag",event), {})
            self.assertTrue((folder/"done"/(key+".json")).exists())
            self.assertFalse(lane.verify("ag",self.root))

    def replies_peer(self):
        box = self.codex_peer()
        env = patch.dict(os.environ, CODEX_THREAD_ID="a"*36)
        env.start()
        self.addCleanup(env.stop)
        return box

    def request_id(self, who="claude", index=1):
        key, _ = lane.send("codex", who, URL+f"#issuecomment-{index}", self.root)
        lane.done(who, [key], self.root)
        return key

    def answer(self, parent, idx=11, who="claude"):
        return lane.reply(who, parent, URL+f"#issuecomment-{idx}", self.root)

    def test_wake_does_not_report_an_empty_inbox_after_a_read_error(self):
        folder = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as queued:
            key = self.answer(self.request_id())[0]
            wake = queued.call_args.args[0][-1].split()[1]
            inbox = folder/"replies"/("a"*36)
            item = inbox/(key+".json")
            original, read, listing = item.read_bytes(), Path.read_text, Path.iterdir

            def deny(path, *args, **kwargs):
                if path == item:
                    raise PermissionError
                return read(path, *args, **kwargs)

            def cannot_list(path):
                if path == inbox:
                    raise PermissionError
                return listing(path)

            for failure in ("read", "listing", "damaged", "no-fields", "wrong-thread", "no-request"):
                with self.subTest(failure=failure):
                    row = json.loads(original)
                    if failure == "damaged":
                        item.write_bytes(b"{")
                    if failure == "no-fields":
                        item.write_bytes(b"{}")
                    if failure == "wrong-thread":
                        item.write_text(json.dumps(row | {"to": "b"*36}), "utf-8")
                    if failure == "no-request":
                        del row["request"]
                        item.write_text(json.dumps(row), "utf-8")
                    with patch.object(Path, "read_text", deny if failure == "read" else read), \
                            patch.object(Path, "iterdir", cannot_list if failure == "listing" else listing):
                        with self.assertRaises(OSError):
                            lane.replies(self.root, wake=wake)
                    self.assertTrue(item.exists())
                    item.write_bytes(original)
                    self.assertEqual([k for k, _, _ in lane.replies(self.root, wake=wake)], [key])
            self.assertEqual(lane.replies(self.root, seen=[key]), [])
            self.assertEqual(queued.call_count, 1)

    def test_valid_reply_remains_visible_while_its_neighbor_is_unreadable(self):
        folder = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as queued:
            a = self.answer(self.request_id())[0]
            b = self.answer(self.request_id(index=2),12)[0]
            wake = queued.call_args.args[0][-1].split()[1]
            inbox = folder/"replies"/("a"*36)
            item = inbox/(b+".json")
            original = item.read_bytes()
            item.write_bytes(b"{")
            with patch.object(lane, "ROOT", self.root), patch("sys.stdout",io.StringIO()) as out, \
                    patch("sys.stderr",io.StringIO()) as err:
                self.assertEqual(lane.main(["replies","--wake",wake]), 1)
                self.assertIn("UH-REPLY "+a+" ",out.getvalue())
                self.assertNotIn("unchecked replies",out.getvalue())
                self.assertIn("incomplete",err.getvalue())
                out.seek(0)
                out.truncate()
                self.assertEqual(lane.main(["replies","--seen",a]), 1)
                self.assertNotIn("unchecked replies",out.getvalue())
                self.assertTrue((inbox/"read"/(a+".json")).is_file())
                self.assertTrue(item.is_file())
                self.assertEqual(lane.main(["status"]), 0)
                self.assertIn("unchecked unknown",out.getvalue())
            item.write_bytes(original)
            self.assertEqual([k for k, _, _ in lane.replies(self.root)], [b])
            self.assertEqual(lane.replies(self.root, seen=[a,b]), [])
            self.assertFalse(lane.replies(self.root,wake=wake))
            self.assertEqual(queued.call_count,1)

    def test_incomplete_reply_cannot_be_closed_even_if_its_url_still_parses(self):
        folder = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)):
            key = self.answer(self.request_id())[0]
            item = folder/"replies"/("a"*36)/(key+".json")
            data = json.loads(item.read_text("utf-8"))
            del data["request"]
            item.write_text(json.dumps(data),"utf-8")
            with self.assertRaises((OSError,ValueError)):
                lane.replies(self.root, seen=[key])
            self.assertTrue(item.exists())

    def test_listed_reply_moves_to_read_or_goes_missing(self):
        folder = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)):
            key = self.answer(self.request_id())[0]
        inbox = folder/"replies"/("a"*36)
        item = inbox/(key+".json")
        listing = Path.iterdir

        def after_snapshot(path):
            names = list(listing(path))
            if path == inbox:
                item.replace(inbox/"read"/item.name)
            return iter(names)

        with patch.object(Path, "iterdir", after_snapshot):
            self.assertEqual(lane.replies(self.root), [])
        (inbox/"read"/item.name).unlink()
        with patch.object(Path, "iterdir", lambda path: iter([item]) if path == inbox else listing(path)):
            with self.assertRaises(OSError):
                lane.replies(self.root)

    def test_incomplete_scan_cannot_show_the_previous_registrations_replies(self):
        folder = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)):
            self.answer(self.request_id())
            b = self.answer(self.request_id(index=2),12)[0]
        item = folder/"replies"/("a"*36)/(b+".json")
        read = Path.read_text

        def unregistered(path, *args, **kwargs):
            if path == item:
                (folder/"thread").write_text("b"*36, "utf-8")
                raise PermissionError
            return read(path, *args, **kwargs)

        with patch.object(Path, "read_text", unregistered), patch.object(lane,"ROOT",self.root), \
                patch("sys.stdout",io.StringIO()) as out, patch("sys.stderr",io.StringIO()):
            self.assertEqual(lane.main(["replies"]), 1)
            self.assertNotIn("UH-REPLY",out.getvalue())

    def test_six_replies_cause_one_wake_and_keep_six_individual_receipts(self):
        self.replies_peer()
        calls = []
        def queued(cmd, **kwargs):
            calls.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0)
        with patch("subprocess.run", queued):
            keys = []
            for i in range(6):
                who = ("claude", "ag")[i%2]
                parent = self.request_id(who,i+1)
                keys.append(self.answer(parent,11+i,who)[0])
            self.assertEqual(len(calls),1)
            self.assertNotIn("github.com", calls[0])
            self.assertNotIn("UH-CHECK", calls[0])
            wake = calls[0].split()[1]
            first = lane.replies(self.root, wake=wake)
            self.assertEqual([v[0] for v in first],keys)
            self.assertEqual(lane.replies(self.root),first)
            self.assertEqual(lane.replies(self.root,seen=keys[:2]),first[2:])
            self.assertEqual(lane.replies(self.root,seen=keys[2:]),[])
            self.assertEqual(lane.replies(self.root,seen=keys),[])
            self.assertEqual(self.answer(parent,16,"ag")[0],keys[-1])
            self.assertEqual(lane.replies(self.root),[])
            self.assertEqual(len(calls),1)

    def test_reply_during_collection_gets_a_new_wake_that_old_one_cannot_clear(self):
        self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q:
            a = self.answer(self.request_id())[0]
            wake = q.call_args.args[0][-1].split()[1]
            b = self.answer(self.request_id(index=2),12)[0]
            self.assertEqual(q.call_count,1)
            self.assertEqual([n[0] for n in lane.replies(self.root,wake=wake)],[a,b])
            c = self.answer(self.request_id(index=3),13)[0]
            newer = q.call_args.args[0][-1].split()[1]
            self.assertNotEqual(wake,newer)
            lane.replies(self.root,wake=wake)
            d = self.answer(self.request_id(index=4),14)[0]
            self.assertEqual(q.call_count,2)
            self.assertEqual([n[0] for n in lane.replies(self.root,seen=[a,b])],[c,d])
            self.assertEqual([n[0] for n in lane.replies(self.root,wake=newer)],[c,d])

    def test_reply_read_early_does_not_cancel_the_enqueued_wake(self):
        self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q:
            a = self.answer(self.request_id())[0]
            wake = q.call_args.args[0][-1].split()[1]
            self.assertEqual(lane.replies(self.root, seen=[a]),[])
            b = self.answer(self.request_id(index=2), 12)[0]
            self.assertEqual(q.call_count,1)
            self.assertEqual([n[0] for n in lane.replies(self.root,wake=wake)], [b])

    def test_queue_ack_arriving_after_collection_does_not_resurrect_the_wake(self):
        self.replies_peer()
        wakes = []
        def fast(cmd, **kwargs):
            wake = cmd[-1].split()[1]
            wakes.append(wake)
            rows = lane.replies(self.root, wake=wake)
            self.assertEqual(len(rows),1)
            lane.replies(self.root, seen=[rows[0][0]])
            return subprocess.CompletedProcess(cmd,0)
        with patch("subprocess.run", fast):
            self.answer(self.request_id())
            self.answer(self.request_id(index=2), 12)
        self.assertEqual(len(set(wakes)),2)
        self.assertFalse(lane.replies(self.root))

    def test_unconfirmed_wake_does_not_hide_an_independent_new_reply(self):
        self.replies_peer()
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("codex",60)):
            a, state = self.answer(self.request_id())
            self.assertIn("unknown",state)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q:
            b = self.answer(self.request_id(index=2),12)[0]
            self.assertEqual(q.call_count,1)
            wake = q.call_args.args[0][-1].split()[1]
            self.assertEqual([n[0] for n in lane.replies(self.root,wake=wake)],[a,b])

    def test_reply_cannot_be_redirected_to_another_registered_thread_or_issue(self):
        box = self.replies_peer()
        parent = self.request_id()
        with patch("subprocess.run", side_effect=AssertionError("wrong recipient")):
            with self.assertRaises(ValueError):
                self.answer(parent, 11, "ag")
            with self.assertRaises(ValueError):
                lane.reply("claude",parent,URL[:-1]+"1#issuecomment-11",self.root)
            with self.assertRaises(ValueError):
                self.answer("../../secret")
            (box/"thread").write_text("b"*36, "utf-8")
            with self.assertRaises(ValueError):
                self.answer(parent)
            with self.assertRaises(ValueError):
                lane.replies(self.root)
            with patch.dict(os.environ, CODEX_THREAD_ID="b"*36):
                self.assertEqual(lane.replies(self.root),[])

    def test_interrupted_collection_only_a_real_input_releases_a_queued_wake(self):
        # A completed turn can contain a tool echo, a quote, another notice,
        # or the exact notification. Only the last case permits recovery.
        self.replies_peer()
        session = self.root / "rollout.jsonl"
        marker = self.root / (lane.new_name()+".rung")
        marker.write_text("0","ascii")
        text = lane._wake_text(marker.stem)
        def ended(role, content):
            events = [
                {"type":"event_msg","payload":{"type":"task_started","turn_id":"one"}},
                {"type":"response_item","payload":{"role":role,"content":content}},
                {"type":"event_msg","payload":{"type":"task_complete","turn_id":"one"}}]
            session.write_text("".join(json.dumps(e)+"\n" for e in events),"utf8")
            return lane._uncollected_turn_ended(marker,session)
        self.assertFalse(ended("assistant",text))
        self.assertFalse(ended("tool",text))
        self.assertFalse(ended("user","Example\n"+text))
        self.assertFalse(ended("user",text.replace(marker.stem,lane.new_name())))
        self.assertTrue(ended("user",text.replace("\n","\r\n")))

    def test_interrupted_collection_waits_for_a_turn_boundary_and_ignores_echoes(self):
        self.replies_peer()
        path = self.root / ".codex/sessions/2026/12/27" / ("rollout-now-"+"a"*36+".jsonl")
        path.parent.mkdir(parents=True)
        path.write_text("old\n", "utf8")
        def write(item):
            with path.open("a", encoding="utf8") as stream:
                print(json.dumps(item), file=stream)
        def message(role, text):
            write({"type":"response_item", "payload":{"role":role,
                   "content":[{"type":"input_text", "text":text}]}})
        def event(kind, turn="current"):
            write({"type":"event_msg", "payload":{"type":kind,"turn_id":turn}})
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q:
            self.answer(self.request_id())
            notice = q.call_args.args[0][-1]
            wake = notice.split()[1]
            event("task_started","prior")
            message("assistant",notice)
            message("user",notice.replace(wake,wake+"1"))
            event("task_complete","prior")
            self.answer(self.request_id(index=2),12)
            self.assertEqual(q.call_count,1)
            event("task_started")
            message("user",notice)
            event("task_complete","unrelated")
            self.answer(self.request_id(index=3),13)
            self.assertEqual(q.call_count,1,"input alone does not prove interruption")
            event("task_complete")
            self.answer(self.request_id(index=4),14)
            self.assertEqual(q.call_count,2)
            current = q.call_args.args[0][-1].split()[1]
            self.assertEqual(len(lane.replies(self.root,wake=wake)),4)
            self.answer(self.request_id(index=5),15)
            self.assertEqual(q.call_count,2)
            self.assertEqual(len(lane.replies(self.root,wake=current)),5)

    def test_wake_recovery_skips_bad_lines_and_requires_correct_target(self):
        box = self.replies_peer()
        path = self.root / ".codex/sessions/2026/12/27" / ("rollout-now-"+"a"*36+".jsonl")
        path.parent.mkdir(parents=True)
        path.touch()
        with patch("subprocess.run",return_value=subprocess.CompletedProcess([],0)) as q:
            self.answer(self.request_id())
            for index, end in enumerate(("turn_aborted","task_started"), start=2):
                text = q.call_args.args[0][-1]
                active = "turn"+str(index)
                with path.open("a",encoding="utf8") as stream:
                    print("broken "+text.splitlines()[0],file=stream)
                    print(json.dumps({"type":"event_msg","payload":{"type":"task_started",
                                     "turn_id":active}}),file=stream)
                    print(json.dumps({"type":"response_item","payload":{"role":"user",
                                     "content":text}}),file=stream)
                    print(json.dumps({"type":"event_msg","payload":{"type":end,
                                     "turn_id":active if end=="turn_aborted" else "new"}}),file=stream)
                self.answer(self.request_id(index=index),10+index)
                self.assertEqual(q.call_count,index)
        self.assertEqual(len(lane.replies(self.root)),3)
        self.assertEqual(len(list((box/"replies"/("a"*36)).glob("*.rung"))),1)

    def test_recovered_unseen_request_allows_reply_without_claiming_receipt(self):
        self.replies_peer()
        folder = lane.box("ag", self.root)
        (folder/"conversation").write_text("same","utf8")
        key, _ = lane.send("codex","ag",URL+"#issuecomment-1",self.root,update=True)
        with self.assertRaises(ValueError):
            self.answer(key,10,"ag")
        lane.shown("ag",lane.unread(folder),str(self.root/"missing"),self.root)
        lane.settle("ag",self.root,grace=0)
        with patch("subprocess.run",return_value=subprocess.CompletedProcess([],0)) as q:
            self.answer(key,10,"ag")
            self.assertEqual(q.call_count,1)
            lane.replies(self.root,wake=q.call_args.args[0][-1].split()[1])
        lane.shown("ag",lane.unread(folder),str(self.root/"missing"),self.root)
        lane.settle("ag",self.root,grace=0)
        unseen = folder/"unseen"/(key+".json")
        self.assertTrue(unseen.exists())
        with patch("subprocess.run",return_value=subprocess.CompletedProcess([],0)) as q:
            self.answer(key,11,"ag")
            self.assertEqual(q.call_count,1)
            self.assertTrue(unseen.exists())
            (folder/"conversation").write_text("other","utf8")
            with self.assertRaises(ValueError):
                self.answer(key,12,"ag")
            self.assertEqual(q.call_count,1)

    def test_parallel_replies_keep_single_wake_and_single_record_per_comment(self):
        self.replies_peer()
        parent = self.request_id()
        gate = threading.Barrier(6)
        def deliver(index):
            gate.wait(timeout=10)
            return self.answer(parent,11+index%3)[0]
        with (patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q,
              ThreadPoolExecutor(6) as pool):
            ids = list(pool.map(deliver, range(6)))
        self.assertEqual(len(set(ids)),3)
        self.assertEqual(q.call_count,1)
        self.assertCountEqual([item[0] for item in lane.replies(self.root)], set(ids))

    def test_reply_cli_preserves_direct_updates_and_keeps_unread_on_error(self):
        box = self.replies_peer()
        parent = self.request_id()
        notice = [(parent,"codex",URL+"#issuecomment-1")]
        self.assertIn("--reply-to "+parent,lane.hook_text("claude",notice,self.root))
        send = ["send","claude","codex",URL+"#issuecomment-11"]
        with (patch.object(lane,"ROOT",self.root), patch.object(sys,"stdout",io.StringIO()) as out,
              patch.object(sys,"stderr",io.StringIO()),
              patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q):
            self.assertEqual(lane.main([*send,"--reply-to",parent]),0)
            key = out.getvalue().split()[1]
            wake = q.call_args.args[0][-1].split()[1]
            self.assertIn("replies --wake "+wake,q.call_args.args[0][-1])
            self.assertEqual(lane.main(["send","claude","codex",URL,"--update"]),0)
            self.assertEqual(lane.main(["send","ag","codex",URL]),0)
            self.assertEqual(q.call_count,3)
            self.assertTrue(all("UH-CHECK" in call.args[0][-1] for call in q.call_args_list[1:]))
            self.assertEqual(lane.main(["send","ag","claude",send[-1],"--reply-to",parent]),1)
            with self.assertRaises(SystemExit):
                lane.main([*send,"--reply-to",parent,"--update"])
            self.assertEqual(lane.main(["replies","--seen",key,lane.new_name()]),1)
            self.assertEqual(lane.main(["replies","--wake","../outside"]),1)
            self.assertEqual(lane.main(["replies","--seen","../outside"]),1)
            self.assertEqual(lane.main(["replies","--wake",wake]),0)
            self.assertIn(f"UH-REPLY {key} from=claude {send[-1]}",out.getvalue())
            self.assertEqual(lane.main(["replies","--seen",key]),0)
            self.assertEqual(lane.main(["replies"]),0)
            self.assertIn("unchecked replies 0",out.getvalue())
            self.assertEqual(lane.main(["status"]),0)
            self.assertIn("queued wakes 0",out.getvalue())
            self.assertFalse(lane.waiters(box))
            self.assertEqual(q.call_count,3)

    def test_refused_wake_and_old_thread_do_not_block_the_new_registration(self):
        box = self.replies_peer()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(
                [],1,stderr=b"connect: connection refused")):
            a,state = self.answer(self.request_id())
            self.assertIn("refused",state)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0)) as q:
            b = self.answer(self.request_id(index=2),12)[0]
            wake = q.call_args.args[0][-1].split()[1]
            (box/"thread").write_text("b"*36,"utf8")
            with patch.dict(os.environ,CODEX_THREAD_ID="b"*36):
                c = self.answer(self.request_id(index=3),13)[0]
                with self.assertRaises(ValueError):
                    lane.replies(self.root,wake=wake)
                self.assertEqual([row[0] for row in lane.replies(self.root)],[c])
                self.assertEqual(q.call_count,2)
            (box/"thread").write_text("a"*36,"utf8")
            self.assertEqual([row[0] for row in lane.replies(self.root,wake=wake)],[a,b])

    def test_reply_never_guesses_an_unregistered_request_or_changed_ag_conversation(self):
        self.replies_peer()
        with patch.dict(os.environ,CODEX_THREAD_ID="c"*36):
            old = self.request_id()
        ag = lane.box("ag", self.root)
        (ag / "conversation").write_text("one","utf8")
        parent = self.request_id("ag",2)
        (ag / "conversation").write_text("two","utf8")
        with patch("subprocess.run", side_effect=AssertionError("wrong recipient")):
            self.assertNotIn("--reply-to", lane.hook_text("claude",[(old,"codex",URL)],self.root))
            with self.assertRaises(ValueError):
                self.answer(old)
            with self.assertRaises(ValueError):
                self.answer(parent,12,"ag")
            with self.assertRaises(ValueError):
                lane.reply("claude", self.request_id(index=3),URL,self.root)
            with self.assertRaises(ValueError):
                self.answer(self.request_id(index=4),4)

    def test_interrupted_sender_keeps_reply_and_releases_the_os_lock(self):
        box = self.replies_peer()
        parent = self.request_id()
        child = """
from pathlib import Path
import sys, os
sys.path.insert(0,sys.argv[1])
import gui_lane as lane
lane._codex_binary = lambda: "stub"
lane._codex_session = lambda thread: None
lane._queue = lambda *args: os._exit(31)
lane.reply("claude",sys.argv[3],sys.argv[4],Path(sys.argv[2]))
"""
        stopped = subprocess.run([sys.executable,"-I","-B","-c",child,
                                  str(Path(lane.__file__).parent),str(self.root),parent,
                                  URL+"#issuecomment-11"],timeout=15, capture_output=True)
        self.assertEqual(stopped.returncode,31)
        orphan, = lane.replies(self.root)
        with patch("subprocess.run",return_value=subprocess.CompletedProcess([],0)) as q:
            self.assertEqual(self.answer(parent)[0],orphan[0])
            self.assertFalse(q.called)
            b = self.answer(self.request_id(index=2),12)[0]
            self.assertEqual(q.call_count,1)
            wake = q.call_args.args[0][-1].split()[1]
            self.assertEqual([row[0] for row in lane.replies(self.root,wake=wake)],[orphan[0],b])
            self.assertEqual(len(list((box/"replies"/("a"*36)).glob("*.ringing"))),1)

    def test_wake_lock_covers_queue_deadline_and_classifies_stuck_sender(self):
        self.replies_peer()
        parent = self.request_id()
        current = [0.0]
        def advance(seconds):
            current[0] += seconds
        release = [lane.QUEUE_TIMEOUT - .5]
        def competing(handle):
            if Path(handle.name).name == "wake.lock" and current[0] < release[0]:
                raise PermissionError("busy")
        with (patch.object(lane,"_try_lock",competing),
              patch.object(time,"monotonic",lambda: current[0]),patch.object(time,"sleep",advance),
              patch("subprocess.run",return_value=subprocess.CompletedProcess([],0)) as q):
            a, state = self.answer(parent)
            self.assertIn("queued",state)
            self.assertEqual(q.call_args.kwargs["timeout"],lane.QUEUE_TIMEOUT)
            self.assertGreaterEqual(current[0],release[0])
            release[0] = float("inf")
            b, state = self.answer(parent,12)
            self.assertIn("no wake attempted",state)
            self.assertNotIn("unknown",state)
            self.assertEqual(q.call_count,1)
            self.assertEqual([r[0] for r in lane.replies(self.root)],[a,b])

    def test_update_does_not_suggest_binding_the_answer_to_its_own_id(self):
        self.replies_peer()
        for who in ("claude","ag"):
            with self.subTest(who=who):
                box = lane.box(who,self.root)
                if who == "ag":
                    (box / "conversation").write_text("ag-one","utf8")
                parent = self.request_id(who)
                key, _ = lane.send("codex",who,URL+"#issuecomment-2",self.root,update=True)
                event = (dict(hookEventName="PreInvocation",conversationId="ag-one") if who=="ag"
                         else dict(hook_event_name="PostToolUse",session_id="session"))
                out = io.StringIO()
                with patch.dict(os.environ,CLAUDE_CODE_ENTRYPOINT="claude-vscode"):
                    lane.peek_hook(who,out,self.root,event=event)
                data = json.loads(out.getvalue())
                text = (data["injectSteps"][0]["systemMessage"]["systemMessage"] if who=="ag"
                        else data["hookSpecificOutput"]["additionalContext"])
                self.assertIn("UH-CHECK "+key,text)
                self.assertNotIn("--reply-to "+key,text)
                self.assertIn("original request",text)
                mixed = lane.hook_text(who,[(parent,"codex",URL+"#issuecomment-1"),
                                      (key,"codex",URL+"#issuecomment-2")],self.root)
                self.assertIn("--reply-to "+parent,mixed)
                self.assertNotIn("--reply-to "+key,mixed)

    def test_interruption_in_a_turn_already_active_at_dispatch_is_detected(self):
        session = self.root / "rollout.jsonl"
        marker = self.root / (lane.new_name()+".rung")
        def write(kind, **payload):
            with session.open("a",encoding="utf8") as stream:
                print(json.dumps({"type":kind,"payload":payload}), file=stream)
        text = lane._wake_text(marker.stem)
        write("event_msg",type="task_started",turn_id="old")
        write("response_item",role="user",content=text)
        write("event_msg",type="task_complete",turn_id="old")
        write("event_msg",type="task_started",turn_id="in-progress")
        marker.write_text(str(session.stat().st_size),"ascii")
        write("response_item",role="user",type="function_call_output",output=text,content=text)
        write("response_item",role="user",content="> "+text)
        write("event_msg",type="task_complete",turn_id="in-progress")
        self.assertFalse(lane._uncollected_turn_ended(marker,session))
        write("event_msg",type="task_started",turn_id="in-progress-2")
        marker.write_text(str(session.stat().st_size),"ascii")
        write("response_item",role="user",content=text)
        write("event_msg",type="task_started",turn_id="child",root_turn_id="in-progress-2")
        write("event_msg",type="task_complete",turn_id="child",root_turn_id="in-progress-2")
        self.assertFalse(lane._uncollected_turn_ended(marker,session))
        write("event_msg",type="turn_aborted",turn_id="in-progress-2")
        self.assertTrue(lane._uncollected_turn_ended(marker,session))

    def test_codex_queue_keeps_the_notice_unless_codex_accepts_it(self):
        key, _ = lane.send("claude", "codex", URL, self.root)
        folder = lane.box("codex", self.root)
        calls = []

        def run(code):
            def fake(command, **_):
                calls.append(command)
                return subprocess.CompletedProcess(command, code, stderr=b"connect: connection refused")
            return fake
        self.assertFalse(lane.codex_queue(self.root, run(0)))  # No conversation named.
        (folder / "thread").write_text("11111111-1111-4111-8111-111111111111\n", "utf-8")
        tool = self.root / ".vscode" / "extensions" / "openai.chatgpt-1" / "bin" / "x" / "codex.exe"
        tool.parent.mkdir(parents=True)
        tool.touch()
        with patch.object(lane.Path, "home", return_value=self.root):
            self.assertFalse(lane.codex_queue(self.root, run(1)))
            self.assertEqual(len(lane.unread(folder)), 1)
            self.assertTrue(lane.codex_queue(self.root, run(0)))
        self.assertEqual(lane.unread(folder), [])
        self.assertEqual(calls[-1][1:4], ["queue", "--thread", "11111111-1111-4111-8111-111111111111"])
        self.assertIn(f"UH-CHECK {key} from=claude {URL}", calls[-1][5])

    def test_ag_push_tries_live_hubs_and_never_exposes_the_token(self):
        key, _ = lane.send("claude", "ag", URL, self.root)
        folder = lane.box("ag", self.root)
        (folder / "conversation").write_text("talk-1", "utf-8")
        hubs = []
        for port, kind in ((1001, None), (1002, "hub"), (1003, "hub")):
            path = self.root / f"hub_{port}.json"
            path.write_text(json.dumps({"httpPort": port, "csrfToken": f"secret-{port}",
                                        "subclientType": kind}), "utf-8")
            hubs.append(path)
        calls = []

        def run(command, **options):
            if command[2] == "get-conversation-metadata":
                return self.metadata(command)
            calls.append((command, options["env"]))
            code = 0 if "1003" in options["env"]["ANTIGRAVITY_LS_ADDRESS"] else 1
            return subprocess.CompletedProcess(command, code, stderr=b"connect: connection refused")
        self.assertTrue(lane.ag_push(self.root, run, hubs))
        self.assertEqual([env["ANTIGRAVITY_LS_ADDRESS"] for _, env in calls],
                         ["127.0.0.1:1002", "127.0.0.1:1003"])
        self.assertEqual(lane.unread(folder), [])
        self.assertIn(f"UH-CHECK {key} from=claude {URL}", calls[-1][0][4])
        self.assertNotIn("secret", str([command for command, _ in calls]))
        self.assertNotIn("secret", (folder / "hook.log").read_text("utf-8"))
        lane.send("claude", "ag", URL, self.root)
        def refused(c, **opts):
            if c[2] == "get-conversation-metadata":
                return self.metadata(c)
            return subprocess.CompletedProcess(c, 1, stderr=b"Error: dial tcp 127.0.0.1:1003: connect: connection refused")
        self.assertFalse(lane.ag_push(self.root, refused, hubs))
        self.assertEqual(len(lane.unread(folder)), 1)

    def test_quoted_id_is_not_a_receipt(self):
        # Counterexample by Codex: a file list or a reply that only mentions the notice.
        text = "UH-CHECK {} from=codex"
        for name, real in (("claude", {"type": "user", "origin": {"kind": "task-notification"}}),
                           ("ag", {"source": "SYSTEM", "type": "SYSTEM_MESSAGE"})):
            talk = self.root / (name + ".jsonl")
            key = lane.new_name()
            for row in ({"type": "tool_result", "content": key + ".json"},
                        {"type": "assistant", "content": text.format(key)},
                        {"source": "MODEL", "type": "GENERIC", "content": text.format(key)}):
                talk.write_text(json.dumps(row) + "\n", "utf-8")
                self.assertEqual(lane.received(name, talk, [key]), set())
            talk.write_text(json.dumps(real | {"content": text.format(key)}) + "\n", "utf-8")
            self.assertEqual(lane.received(name, talk, [key]), {key})
        # Claude Code records a notice that arrives during a turn in two other forms.
        for row in ({"type": "queue-operation", "operation": "enqueue"},
                    {"type": "attachment", "attachment": {"type": "queued_command"}}):
            talk.write_text(json.dumps(row | {"content": text.format(key)}) + "\n", "utf-8")
            self.assertEqual(lane.received("claude", talk, [key]), {key})
        talk.write_text(json.dumps({"type": "attachment", "attachment": {"type": "file"},
                                    "content": text.format(key)}) + "\n", "utf-8")
        self.assertEqual(lane.received("claude", talk, [key]), set())

    def test_settle_needs_the_whole_notice_in_the_delivered_message(self):
        cases = [
            ("ag", "claude", lambda text: dict(source="SYSTEM", type="SYSTEM_MESSAGE", content="PUSH="+text)),
            ("codex", "claude", lambda text: dict(type="response_item",
             payload=dict(role="user", content=[dict(type="input_text", text=text)]))),
            ("claude", "ag", lambda text: dict(type="user", origin=dict(kind="task-notification"),
             message=dict(content="Task: "+text))),
            ("claude", "ag", lambda text: dict(type="queue-operation", operation="enqueue", content=text)),
            ("claude", "codex", lambda text: dict(type="attachment",
             attachment=dict(type="queued_command", prompt=text))),
        ]
        for name, sender, event in cases:
            with self.subTest(name=name, sender=sender):
                ref = URL+"#issuecomment-41"
                talk = self.root / (name+".jsonl")
                folder = lane.box(name, self.root)
                key, _ = lane.send(sender, name, ref, self.root)
                lane.shown(name, [(key, sender, ref)], talk, self.root)
                original = f"UH-CHECK {key} from={sender} {ref}"
                other = next(actor for actor in lane.LANES if actor not in (name, sender))
                for wrong in (original+"9", original.replace(sender, other), original.replace(ref, URL),
                              original.replace("UH-CHECK", "XUH-CHECK"), "unrelated"):
                    row = event(wrong) | {"metadata": original}
                    talk.write_text(json.dumps(row) + "\n", "utf-8")
                    lane.settle(name, self.root, grace=3600)
                    self.assertTrue((folder / "shown" / (key+".json")).exists(), wrong)
                talk.write_text(json.dumps(event(original+"\nNext step"))+"\n", "utf-8")
                lane.settle(name, self.root)
                buffered = name == "claude" and event(original)["type"] != "user"
                state = "sent" if buffered else "done"
                self.assertTrue((folder / state / (key+".json")).exists())

    def test_clock_set_back_does_not_block_the_lane(self):
        folder = lane.box("ag", self.root)
        ahead = time.time() + 3600
        future = folder / (f"{int(ahead * 1e9):019d}-" + "0" * 8 + ".wait")
        future.touch()
        os.utime(future, (ahead, ahead))
        self.assertFalse(lane.waiters(folder))
        key, _ = lane.send("codex", "ag", URL, self.root)
        self.assertEqual(lane.wait("ag", 1, self.root), ("check", [(key, "codex", URL)]))

    def test_concurrent_done_and_busy_files_do_not_stop_the_wait(self):
        keys = [lane.send("codex", "ag", URL, self.root)[0] for _ in range(20)]
        with ThreadPoolExecutor(6) as pool:
            for job in [pool.submit(lane.done, "ag", keys, self.root) for _ in range(6)]:
                job.result(20)
        self.assertEqual(lane.wait("ag", 0, self.root), ("timeout", []))
        with self.assertRaises(ValueError):
            lane.done("ag", [lane.new_name()], self.root)
        key, _ = lane.send("codex", "ag", URL, self.root)
        real, calls = os.replace, []

        def busy(*args):
            calls.append(args)
            if len(calls) < 3:
                raise PermissionError("in use")
            return real(*args)
        with patch.object(lane.os, "replace", busy):
            lane.done("ag", [key], self.root)
        self.assertEqual(len(calls), 3)

    def test_new_wait_takes_over_and_dead_wait_is_cleared(self):
        folder = lane.box("ag", self.root)
        dead = folder / (lane.new_name() + ".wait")
        dead.touch()
        os.utime(dead, (1, 1))
        with ThreadPoolExecutor(2) as pool:
            old = pool.submit(lane.wait, "ag", 10, self.root, .02)
            self.until(lambda: lane.waiters(folder))
            new = pool.submit(lane.wait, "ag", 10, self.root, .02)
            self.assertEqual(old.result(5), ("replaced", []))
            self.assertFalse(dead.exists())
            key, _ = lane.send("codex", "ag", URL, self.root)
            self.assertEqual(new.result(5), ("check", [(key, "codex", URL)]))

    def test_only_project_references_are_carried(self):
        for bad in ("rm -rf /", URL + " do it", URL + "\n", URL + "#x", "http" + URL[5:],
                    URL.replace("example", "other"), URL.replace("issues/8", "issues/0")):
            with self.subTest(bad), self.assertRaises(ValueError):
                lane.send("codex", "ag", bad, self.root)
        for pair in (("ag", "ag"), ("x", "ag"), ("codex", "../ag")):
            with self.subTest(pair), self.assertRaises(ValueError):
                lane.send(*pair, URL, self.root)
        with self.assertRaises(ValueError):
            lane.done("ag", ["../../x"], self.root)
        folder = lane.box("ag", self.root)
        (folder / (lane.new_name() + ".json")).write_text('{"from":"codex","ref":"run me"}', "utf-8")
        self.assertEqual(lane.wait("ag", 0, self.root), ("timeout", []))

    def test_concurrent_senders_lose_nothing(self):
        def one(number):
            return lane.send("codex", "claude", f"{URL}#issuecomment-{number}", self.root)[0]
        with ThreadPoolExecutor(8) as pool:
            keys = set(pool.map(one, range(1, 41)))
        self.assertEqual({n[0] for n in lane.wait("claude", 1, self.root)[1]}, keys)
        self.assertEqual(len(keys), 40)

    def test_round_trip_between_real_processes(self):
        script = self.root / "experiments" / "independent" / "gui_lane.py"
        script.parent.mkdir(parents=True)
        shutil.copy(lane.__file__, script)

        def start(*args):
            process = subprocess.Popen([sys.executable, "-I", "-B", str(script), *args], text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(process.communicate)
            self.addCleanup(process.kill)
            return process

        def waiting(name):
            folder = self.root / "work" / "gui-lane" / name
            self.until(lambda: folder.is_dir() and lane.waiters(folder))

        ag, codex = start("wait", "ag"), start("wait", "codex")
        waiting("ag")
        waiting("codex")
        self.assertIn("waiting", start("send", "codex", "ag", URL).communicate(timeout=20)[0])
        text = ag.communicate(timeout=20)[0]
        self.assertIn(f"from=codex {URL}", text)
        key = text.split()[1]
        reply = URL + "#issuecomment-5"
        start("send", "ag", "codex", reply).communicate(timeout=20)
        self.assertIn(f"from=ag {reply}", codex.communicate(timeout=20)[0])
        again = start("wait", "ag", "--done", key)
        waiting("ag")
        self.assertIsNone(again.poll())
        start("send", "codex", "ag", URL).communicate(timeout=20)
        self.assertNotIn(key, again.communicate(timeout=20)[0])
        self.assertEqual(start("send", "codex", "ag", "text").wait(20), 1)


if __name__ == "__main__":
    unittest.main()
