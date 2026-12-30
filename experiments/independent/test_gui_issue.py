"""Offline one-shot watcher, issue recovery and stale notices. No GUI or GitHub writes."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import gui_issue_watch as watch
from gui_issue_feed import pickup
from gui_notify import file_signal


class OneWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.enterContext(patch.object(watch, "HERE", root/"experiments"/"independent"))
        self.key = "ab"*12
        self.folder = root/"work"/("ag-issue-"+self.key)
        self.folder.mkdir(parents=True)
        self.batch = "ef"*16

    def test_signal_contains_no_payload_and_rearm_requires_a_new_watch(self):
        self.assertFalse(watch.send_marker(self.key, self.batch))
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(watch.watch, self.folder, 5)
            for _ in range(100):
                if (self.folder/"waiting").exists():
                    break
                time.sleep(.01)
            self.assertTrue(watch.send_marker(self.key, self.batch))
            self.assertEqual(result.result(timeout=6), "UH-CHECK "+self.batch)
        self.assertEqual((self.folder/(self.batch+".notice")).read_bytes(), b"check-inbox\n")
        self.assertFalse(watch.send_marker(self.key, "a"*32))
        with self.assertRaises(FileExistsError):
            watch.watch(self.folder, 1)

    def test_early_coalesced_markers_only_wake_once(self):
        send = file_signal(self.folder)
        send(self.batch)
        send("f"*32)
        self.assertEqual(watch.watch(self.folder, 1), "UH-CHECK "+self.batch)
        self.assertTrue((self.folder/"closed").exists())

    def test_timeout_never_returns_a_false_receipt(self):
        (self.folder/(self.batch+".notice")).write_bytes(b"run something")
        self.assertEqual(watch.watch(self.folder, 1), "UH-TIMEOUT")

    def test_scope_and_time_bound(self):
        for bad in ("../elsewhere", "A"*24, self.key+"/", None):
            with self.assertRaises(ValueError):
                watch.folder_for(bad)
        for bad in (0, -5, 181, True):
            with self.assertRaises(ValueError):
                watch.watch(self.folder, bad)
        self.assertFalse((self.folder/"waiting").exists())


class IssueRecovery(unittest.TestCase):
    def setUp(self):
        self.url = "https://github.com/owner/repo/issues/8"
        self.issue = dict(url=self.url, user=dict(login="author"), body="request",
                          created_at="2026-12-26T00:00:00Z")
        self.claim = self.comment(1, "claim: ag-001")
        self.done = self.comment(2, "actual result\ndone: ag-001")

    def comment(self, code, body):
        return self.issue | dict(url=self.url+f"#issuecomment-{code}", body=body, id=code)

    def scan(self, *comments, seen=None):
        return pickup(self.url, self.issue, list(comments), seen=seen)

    def test_non_text_body_does_not_match_an_empty_read_checkpoint(self):
        empty = self.issue | dict(body="")
        comment = self.comment(1, "")
        seen = pickup(self.url, empty, [comment])["unread"]
        before = seen.copy()
        for body in (False, 0, [], {}, True, 1, ["text"], {"text": "claim: a"}):
            for key in ("issue", "comment"):
                with self.subTest(key=key, body=body), self.assertRaises(ValueError):
                    issue = empty | dict(body=body) if key == "issue" else empty
                    entry = comment | dict(body=body) if key == "comment" else comment
                    pickup(self.url, issue, [entry], seen=seen)
                self.assertEqual(seen, before)

    def test_absent_and_null_bodies_keep_the_empty_text_version(self):
        empty = self.issue | dict(body="")
        comment = self.comment(1, "")
        seen = pickup(self.url, empty, [comment])["unread"]
        for key in ("issue", "comment"):
            for absent in (False, True):
                with self.subTest(key=key, absent=absent):
                    issue, entry = empty.copy(), comment.copy()
                    row = issue if key == "issue" else entry
                    if absent:
                        del row["body"]
                    else:
                        row["body"] = None
                    self.assertEqual(pickup(self.url, issue, [entry], seen=seen),
                                     dict(unread={}, claims={}))

    def test_missed_while_stopped_appears_on_reopen_even_without_a_marker(self):
        before = self.scan(self.claim)
        self.assertEqual(before["claims"]["ag-001"]["state"], "claimed")
        after = self.scan(self.done, self.claim, self.done, seen=before["unread"])
        self.assertEqual(list(after["unread"]), [self.done["url"]])
        self.assertEqual(after["claims"]["ag-001"]["state"], "reported")
        seen = before["unread"] | after["unread"]
        self.assertFalse(self.scan(self.claim, self.done, seen=seen)["unread"])
        amended = self.done | dict(body="updated\ndone: ag-001")
        self.assertEqual(list(self.scan(self.claim, amended, seen=seen)["unread"]), [self.done["url"]])

    def test_ag_leading_bom_preserves_claim_and_report_without_marking_read(self):
        # The simulated editor replies start with two U+FEFF code points.
        for prefix in ("\ufeff", "\ufeff\ufeff"):
            with self.subTest(count=len(prefix)):
                claim = self.comment(1, prefix+"claim: ag-001")
                report = self.comment(2, prefix+"done: ag-001")
                start = self.scan(claim)
                self.assertIn("ag-001", start["claims"])
                self.assertEqual(start["claims"]["ag-001"]["state"], "claimed")
                after = self.scan(claim, report, seen=start["unread"])
                self.assertEqual(after["claims"]["ag-001"]["state"], "reported")
                self.assertEqual(list(after["unread"]), [report["url"]])
                seen = start["unread"] | after["unread"]
                self.assertFalse(self.scan(claim, report, seen=seen)["unread"])
                # The version still covers the exact original, including its prefix.
                self.assertEqual(list(self.scan(self.claim, report, seen=seen)["unread"]),
                                 [claim["url"]])

    def test_ag_prefix_does_not_convert_quotes_or_other_authors_into_reports(self):
        for body in ("\ufeff\ufeff> claim: ag-001", "claim: a\ufeffg-001",
                     "answer\n\ufeffdone: ag-001", "\ufefffrom: antigravity\nPASS"):
            self.assertFalse(self.scan(self.comment(4, body))["claims"])
        report = self.comment(2, "\ufeffdone: ag-001") | dict(user=dict(login="other"))
        state = self.scan(self.claim, report)["claims"]["ag-001"]
        self.assertEqual(state["state"], "reconcile")

    def test_sender_header_is_not_authority_or_an_absent_claim(self):
        for header in ("from: antigravity", "\ufeff\ufefffrom: codex"):
            start = self.comment(1, header+"\nclaim: ag-001")
            for entries in ((start,), (start, self.done)):
                state = self.scan(*entries)["claims"].get("ag-001", {})
                self.assertEqual(state.get("state"), "reconcile")
            self.assertFalse(self.scan(self.comment(1, header+"\n> claim: ag-001"))["claims"])

    def test_windows_json_input_preserves_the_comment_version(self):
        claim = self.comment(1, "\ufeff\ufeffclaim: ag-001\n着手")
        payload = dict(url=self.url, issue=self.issue, comments=[claim])
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8-sig")
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("gui_issue_feed.py"))],
                                input=data, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.scan(claim))

    def test_wrong_author_order_and_duplicate_claim_never_complete(self):
        for feed in ((self.done,), (self.claim, self.done | dict(user=dict(login="other"))),
                     (self.claim, self.done, self.comment(3, self.claim["body"])),
                     (self.comment(1, self.done["body"]), self.comment(2, self.claim["body"]))):
            self.assertEqual(self.scan(*feed)["claims"]["ag-001"]["state"], "reconcile")
        self.assertFalse(self.scan(self.comment(7, "> claim: agent\n> done: agent"))["claims"])

    def test_wrong_issue_or_contradictory_pages_do_not_replace_the_receipt(self):
        with self.assertRaises(ValueError):
            self.scan(self.done | dict(url=self.url+"0#issuecomment-2"))
        with self.assertRaises(ValueError):
            self.scan(self.done, self.done | dict(body="different"))
