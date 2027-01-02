"""Replay a repository scan without network access or changes to the real host ledger."""
from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from design_views import ROOT, read
from instruction_watch import Watch, instant
import issue_intake as feed
from inbox import Inbox, Notice, next_check
from issue_feed import pickup
from test_instruction_watch import BOTH, Case

REPO = "example/project"
TIME = "2026-12-28T01:11:09Z"
HEAD, BASE, TREE = "a"*40, "b"*40, "c"*40
EXAMPLE = ROOT / "docs/design/examples/ordering.json"


def issue(n):
    return dict(number=n, state="open", title=str(n), body="", comments=0, user={"login": "owner"},
                created_at=TIME, updated_at=TIME, html_url=f"https://github.com/{REPO}/issues/{n}")


class Scan(unittest.TestCase):
    def setUp(self):
        self.rows = [issue(i) for i in range(1, 103)]
        self.calls = []

    def get(self, path, paginate):
        self.calls.append(path)
        if "/git/ref/" in path:
            return {"object": {"sha": BASE}}
        if not paginate:
            return [issue(102)]
        if "/pulls?" in path:
            return [[]]
        return [self.rows[:100], self.rows[100:]]

    def scan(self):
        return feed.collect(REPO, self.get)

    def test_gap_does_not_hide_other_changes(self):
        old = feed.intake(self.scan(), {})["checkpoint"]
        del self.rows[4]
        self.rows[5]["title"] = "changed"
        snapshot = self.scan()
        got = feed.intake(snapshot, old)
        self.assertEqual((got["gaps"], got["disappeared"], got["unknown_gaps"]), ([5], [5], [5]))
        self.assertEqual([x["number"] for x in got["detected"]], [7])
        self.assertEqual(len(got["watch_args"]), 202)
        proof = dict(url=f"https://github.com/{REPO}/issues/1#issuecomment-5", by="lead", at=TIME)
        for key in proof:
            for value in (None, "", "??" if key != "by" else " "):
                bad = dict(proof, **{key: value})
                self.assertEqual(feed.intake(snapshot, old, {"5": bad})["unknown_gaps"], [5])
        self.assertEqual(feed.intake(snapshot, old, {"5": proof})["unknown_gaps"], [])
        self.assertEqual(feed.intake(snapshot, got["checkpoint"])["unknown_gaps"], [5])

    def test_returning_issue_uses_last_valid_row_across_gaps(self):
        self.rows[4]["state"] = "closed"
        old = feed.intake(self.scan(), {})["checkpoint"]
        saved = self.rows.pop(4)
        for _ in range(2):
            gap = feed.intake(self.scan(), old)
            self.assertEqual(gap["unknown_gaps"], [5])
            old = json.loads(json.dumps(gap["checkpoint"]))
        self.rows.insert(4, saved)
        same = feed.intake(self.scan(), old)
        self.assertEqual((same["status"], same["detected"]), ("ok", []))

        saved.update(state="open", updated_at="2026-12-28T01:11:08Z")
        self.rows[6]["title"] = "changed"
        stale = feed.intake(self.scan(), old)
        self.assertEqual(stale["invalid_issues"], [5])
        self.assertEqual([(r["number"], r["event"]) for r in stale["detected"]], [(7, "updated")])
        saved["updated_at"] = "2026-12-28T01:11:10Z"
        for state, expected in (("open", "reopened"), ("closed", "updated")):
            saved.update(state=state, title="edited")
            valid = feed.intake(self.scan(), stale["checkpoint"])
            self.assertEqual([(r["number"], r["event"]) for r in valid["detected"]], [(5, expected)])
            self.assertEqual(feed.intake(self.scan(), valid["checkpoint"])["detected"], [])

    def test_previous_tail_disappeared(self):
        old = feed.intake(self.scan(), {})["checkpoint"]
        current = self.scan()
        del current["issues"]["102"]
        current["last"] = 101
        result = feed.intake(current, old)
        self.assertEqual(result["unknown_gaps"], [102])
        self.assertEqual(result["disappeared"], [102])

    def test_bad_issue_does_not_mask_another_issue_or_pr(self):
        original = self.scan()
        old = feed.intake(original, {})["checkpoint"]
        for field in original["issues"]["1"]:
            for value in (..., None, [], {}, False, "???"):
                with self.subTest(field=field, value=value):
                    snapshot = deepcopy(original)
                    snapshot["issues"]["2"]["digest"] = "e"*64
                    row = snapshot["issues"]["1"]
                    if value is ...:
                        del row[field]
                    else:
                        row[field] = value
                    result = feed.intake(snapshot, old)
                    self.assertEqual(result["invalid_issues"], [1])
                    self.assertEqual([x["number"] for x in result["detected"]], [2])
                    self.assertEqual(result["status"], feed.UNKNOWN)

    def test_partial_tail_and_missing_page_are_not_gaps(self):
        for broken in ([self.rows[:100]], [self.rows[:99], self.rows[100:]]):
            result = feed.collect(REPO, lambda path, paged: broken if paged and "/issues?" in path
                                  else self.get(path, paged), partial=True)
            self.assertNotIn("issues", result)
            self.assertNotIn("gaps", result)
            self.assertEqual(result["pulls"], [])

    def test_issue_page_failure_keeps_pull_inventory(self):
        def broken(path, paged):
            if "/issues?" in path:
                raise OSError()
            return self.get(path, paged)
        result = feed.collect(REPO, broken, partial=True)
        self.assertNotIn("issues", result)
        self.assertEqual(result["pulls"], [])

    def test_reopen_reverse_order_and_replay(self):
        self.rows[0]["state"] = "closed"
        old = feed.intake(self.scan(), {})["checkpoint"]
        self.assertEqual(len(self.calls), 8)
        del old["issues"]["82"]
        self.rows[0]["state"] = "open"
        self.rows[1]["body"] = "same second"
        self.rows.reverse()
        snap = self.scan()
        received = feed.intake(snap, old)
        self.assertEqual([(x["number"], x["event"]) for x in received["detected"]],
                         [(1, "reopened"), (2, "updated"), (82, "new")])
        self.assertEqual(feed.intake(snap, received["checkpoint"])["detected"], [])
        self.assertEqual(len(received["watch_args"]), 204)
        self.assertNotIn("same second", json.dumps(received))

    def test_unread_or_missing_page_never_advances(self):
        for broken in ([], [self.rows[:100]], [self.rows[:99], self.rows[100:]],
                       [self.rows[:100], [self.rows[99], self.rows[101]]]):
            with self.subTest(sizes=list(map(len, broken))), self.assertRaises(ValueError):
                feed.collect(REPO, lambda path, paged: broken if "direction=asc" in path and "/issues?" in path
                             else self.get(path, paged))
        old = feed.intake(self.scan(), {})["checkpoint"]
        self.rows[81]["body"] = "new"
        for error in (OSError(), ValueError()):
            with patch.object(feed, "capture", side_effect=[self.scan(), error]), self.assertRaises(type(error)):
                self.scan()
        self.assertEqual([i["number"] for i in feed.intake(self.scan(), old)["detected"]], [82])

    def test_moved_or_older_input(self):
        first = self.scan()
        self.rows[0]["updated_at"] = "2026-12-28T02:00:00Z"
        second = self.scan()
        with patch.object(feed, "capture", side_effect=[first, second]), self.assertRaises(ValueError):
            self.scan()
        stale = feed.intake(first, feed.intake(second, {})["checkpoint"])
        self.assertEqual(stale["invalid_issues"], [1])
        self.assertEqual(stale["status"], feed.UNKNOWN)
        self.rows[0].update(pull_request={}, html_url=f"https://github.com/{REPO}/pull/1")
        with self.assertRaisesRegex(ValueError, "PR lists differ"):
            self.scan()

    def test_uncertain_or_older_time_keeps_what_was_read(self):
        def at(value):
            snapshot = self.scan()
            snapshot["issues"]["1"]["updated"] = value
            return snapshot

        old = feed.intake(at("2026-12-28T02:00:00.123Z"), {})["checkpoint"]
        for value in ("2026-12-28T02:00:00.123999Z", "2026W52T02.123999Z", "2026-12-28T02:00:00.500+00:00:00.500",
                      "2026-12-28T01:59:59Z"):
            with self.subTest(value=value):
                held = feed.intake(at(value), old)
                self.assertEqual((held["invalid_issues"], held["status"]), ([1], feed.UNKNOWN))
                self.assertEqual(held["checkpoint"]["issues"]["1"], old["issues"]["1"])
                self.assertEqual(feed.intake(at(value), held["checkpoint"])["invalid_issues"], [1])

    def test_saved_finer_time_is_passed_only_by_a_later_millisecond(self):
        first = self.scan()
        old = deepcopy(feed.intake(first, {})["checkpoint"])
        old["issues"]["1"]["updated"] = "2026-12-28T01:11:09.123456Z"
        for value, invalid in (("2026-12-28T01:11:09.123Z", [1]), ("2026-12-28T01:11:09.124Z", []),
                               ("2026-12-28T01:11:10Z", [])):
            with self.subTest(value=value):
                first["issues"]["1"]["updated"] = value
                self.assertEqual(feed.intake(first, old)["invalid_issues"], invalid)

    def test_unreadable_saved_time_holds_that_issue_only(self):
        first = self.scan()
        base = deepcopy(feed.intake(first, {})["checkpoint"])
        first["issues"]["2"]["digest"] = "e"*64
        for saved in ("2026-12-28T01:11:09-00:00:00.500", "2026-12-28T01:11:09+00:00:00.500",
                      "2026-12-28T09:11:09+08:99", "2026-12-28T09:11:09+08:60", "2026-12-28T01:11.5Z"):
            for value in ("2026-12-28T01:11:09.001Z", "2026-12-29T00:00:00Z"):
                with self.subTest(saved=saved, value=value):
                    old = deepcopy(base)
                    old["issues"]["1"]["updated"] = saved
                    first["issues"]["1"]["updated"] = value
                    result = feed.intake(first, old)
                    self.assertEqual(result["invalid_issues"], [1])
                    self.assertEqual([x["number"] for x in result["detected"]], [2])
                    self.assertEqual(result["checkpoint"]["issues"]["1"], old["issues"]["1"])

    def test_saved_time_with_trailing_zeros_or_offset_compares_by_millisecond(self):
        first = self.scan()
        old = deepcopy(feed.intake(first, {})["checkpoint"])
        for saved in ("2026-12-28T01:11:09.123000000Z", "2026-12-28T10:11:09.123+09:00",
                      "2026-12-28T10:11:09.123000001+09:00"):
            later = saved.endswith("001+09:00")
            old["issues"]["1"]["updated"] = saved
            for value, invalid in (("2026-12-28T01:11:09.122Z", [1]), ("2026-12-28T01:11:09.123Z", [1] if later else []),
                                   ("2026-12-28T01:11:09.124Z", [])):
                with self.subTest(saved=saved, value=value):
                    first["issues"]["1"]["updated"] = value
                    self.assertEqual(feed.intake(first, old)["invalid_issues"], invalid)

    def test_refused_row_or_unreadable_time_never_drops_what_was_read(self):
        old = feed.intake(self.scan(), {})["checkpoint"]
        for field, value in (("updated_at", "invalid"), ("body", 1)):
            with self.subTest(field=field):
                self.rows[0] = dict(issue(1), **{field: value})
                held = feed.intake(self.scan(), old)
                self.assertEqual((held["invalid_issues"], held["disappeared"]), ([1], []))
                self.assertEqual(held["checkpoint"]["issues"]["1"], old["issues"]["1"])
                self.rows[0] = dict(issue(1), updated_at="2026-12-27T01:11:09Z")
                self.assertEqual(feed.intake(self.scan(), held["checkpoint"])["invalid_issues"], [1])
        self.rows[0] = issue(1)
        old["issues"]["1"]["updated"] = "invalid"
        held = feed.intake(self.scan(), old)
        self.assertEqual(held["checkpoint"]["issues"]["1"], old["issues"]["1"])
        self.assertEqual(feed.intake(self.scan(), held["checkpoint"])["invalid_issues"], [1])

    def test_issue_82_and_missed_comment_reach_watch_before_confirmation(self):
        c = Case()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.settle()
        ref = c.comment(8135197871, "adopt", TIME)
        self.rows[0]["comments"] = 1
        result = feed.intake(self.scan(), {})
        sources = result["watch_args"][1::2]
        new = f"https://github.com/{REPO}/issues/82"
        self.assertIn(new, sources)
        self.assertEqual(c.log("received"), [])
        for row in self.rows:
            c.issues.setdefault(row["html_url"], (row, []))
        c.now = instant("2026-12-28T13:55:00+09:00")
        watch = Watch(c.folder/"watch.db", sources, ["owner"], mode="trial", clock=lambda: c.now)
        pending = c.turn(lambda item: None, watch)
        self.assertTrue({new, ref} <= pending["waiting"].keys())
        self.assertFalse(pending["received"])
        self.assertNotIn("fix-61", pending["plan"]["assigned"].values())
        c.orders[ref] = BOTH
        self.assertEqual(c.turn(c.confirm, watch)["received"], [ref])
        self.assertEqual(c.turn(c.confirm, watch)["received"], [])
        row, = watch.report()["instructions"]
        self.assertEqual(row["issue_to_receipt_ms"], 13_431_000)
        self.assertIsNone(row["tasks"]["fix-61"]["started"])
        self.assertEqual(c.log("started"), [])
        self.assertEqual(row["tasks"]["fix-61"]["started_display"], "不明")
        for delta in (20, 10, 10):
            watch.started(f"op-{delta}", "fix-61", "worker", c.now + delta)
        task = watch.report()["instructions"][0]["tasks"]["fix-61"]
        self.assertEqual((task["started_display"], task["receipt_to_start_ms"]), (str(c.now + 10), 10))


class Recovery(unittest.TestCase):
    """One run of the documented loop through main(): only a zero exit replaces the previous output."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.policy, self.saved = Path(folder.name)/"policy.json", Path(folder.name)/"previous.json"
        self.policy.write_text(json.dumps(dict(repo=REPO, rules=[])), encoding="utf-8")
        self.rows = {n: issue(n) for n in range(1, 102)}
        self.known = {}  # Built from detected differences only, never from a checkpoint.

    def change(self, n, second, **values):
        self.rows.setdefault(n, issue(n)).update(values, updated_at=f"2026-12-28T02:00:{second:02}Z")

    def patrol(self, fail=None, cut=(), served=None, no_pulls=False, state=None, report=None, during=None,
               answer=None):
        """fail and cut name the capture whose Issue pages break off with an error or end early.

        answer(path) may raise, or replace one response with bytes."""
        rows, turns = served or self.rows, []

        def gh(argv, **options):
            path = argv[-1]
            if during and not turns:
                during()
            replaced = answer and answer(path)
            if replaced:
                return SimpleNamespace(stdout=replaced)
            if "/git/ref/" in path:
                data = {"object": {"sha": BASE}}
            elif "/pulls?" in path:
                if no_pulls:
                    raise subprocess.CalledProcessError(1, argv)
                data = [[]]
            elif "--paginate" not in argv:
                data = [rows[max(rows)]]
            else:
                turns.append(path)
                ordered = [rows[n] for n in sorted(rows)]
                if fail == len(turns) - 1:
                    raise subprocess.CalledProcessError(1, argv, output=json.dumps([ordered[:100]]))
                data = [ordered[:100]] if len(turns) - 1 in cut else [ordered[:100], ordered[100:]]
            return SimpleNamespace(stdout=json.dumps(data).encode())

        previous = ["--state", str(state)] if state else ["--previous", str(self.saved)] if self.saved.exists() else []
        previous += ["--report", str(report)] if report else []
        output, code = StringIO(), 0
        with patch.object(subprocess, "run", gh), redirect_stdout(output), \
                patch.object(sys, "argv", ["issue_intake.py", str(self.policy), *previous]):
            try:
                feed.main()
            except SystemExit as stop:
                code = stop.code
        self.output = output.getvalue()
        result = json.loads(self.output)
        if code == 0 and not state:
            self.saved.write_text(output.getvalue(), encoding="utf-8")
            for row in result["detected"]:
                self.known[str(row["number"])] = {k: row[k] for k in ("url", "state", "updated", "digest")}
        return code, result

    ISSUES, PULLS = "/issues?state=all&sort=created&direction=asc", "/pulls?"

    def reasons(self, answer):
        """The reasons of a failed scan, for the Issues and for the pulls. Nothing else may have moved."""
        code, result = self.patrol(answer=answer)
        self.assertEqual(code, 1)
        for private in ("SECRET", "Traceback"):
            self.assertNotIn(private, self.output)
        if "issues" not in result["snapshot"]:
            self.assertEqual(result["status"], feed.UNKNOWN)
            self.assertFalse({"checkpoint", "detected", "watch_args", "receipt"} & result.keys())
        return result.get("reason"), result["integration"].get("reason")

    def test_reason_names_the_cause_and_the_next_step(self):
        def failed(stderr, code=1):
            return subprocess.CalledProcessError(code, ["gh", "SECRET"], output=b"SECRET",
                                                 stderr=stderr + b" D:\\SECRET")
        full, last = [self.rows[n] for n in range(1, 101)], self.rows[101]
        both, issues = (self.ISSUES, self.PULLS), (self.ISSUES,)
        causes = [
            (failed(b"gh: Bad credentials (HTTP 401)"), "認証", "gh auth status"),
            (failed(b"To get started with GitHub CLI, please run:  gh auth login", 4), "認証", "gh auth status"),
            (failed(b"gh: API rate limit exceeded for user ID 1. (HTTP 403)"), "回数制限", "時間をおいて"),
            (failed(b"gh: Too Many Requests (HTTP 429)"), "回数制限", "時間をおいて"),
            (failed(b"gh: Not Found (HTTP 404)"), "読めない", "権限"),
            (failed(b"gh: Resource not accessible by integration (HTTP 403)"), "読めない", "権限"),
            (failed(b"error connecting to api.github.com"), "通信", "照会し直す"),
            (failed(b'Get "https://api.github.com/x": net/http: TLS handshake timeout'), "通信", "照会し直す"),
            (failed(b"gh: Server Error (HTTP 502)"), "通信", "照会し直す"),
            (subprocess.TimeoutExpired(["gh", "SECRET"], 120, stderr=b"SECRET"), "期限", "照会し直す"),
            (FileNotFoundError(2, "SECRET", "D:\\SECRET\\gh.exe"), "起動できない", "導入"),
            (b"<html>SECRET</html>", "予定外の応答", "gh api"),
            (b'{"message": "SECRET"}', "予定外の応答", "gh api"),
            (json.dumps([full[:99], [last]]).encode(), "途中のページ", "照会し直す"),
            # No guess where the cause cannot be told.
            (failed(b"something new"), "原因不明（CalledProcessError）", ""),
            (RecursionError("SECRET"), "原因不明（RecursionError）", ""),
        ]
        issue_only = [  # Such a pull is held as one row, not as a failed scan.
            (b'[[{"title": "SECRET"}]]', "予定外の応答", "gh api"),
            (json.dumps([full, [full[0], last]]).encode(), "重複", "照会し直す"),
        ]
        for fault, cause, step, places in [(*c, both) for c in causes] + [(*c, issues) for c in issue_only]:
            for part, place in enumerate(places):
                with self.subTest(fault=str(fault)[:60], place=place):
                    def answer(path):
                        if place in path:
                            if isinstance(fault, Exception):
                                raise fault
                            return fault
                    found = self.reasons(answer)
                    self.assertIn(cause, found[part])
                    self.assertIn(step, found[part])
                    self.assertIsNone(found[1 - part])  # The other list was read.

    def test_reason_of_a_missing_tail_page(self):
        for cut in ((0,), (1,), (0, 1)):
            with self.subTest(cut=cut):
                code, result = self.patrol(cut=cut)
                self.assertEqual(code, 1)
                self.assertIn("末尾", result["reason"])
                self.assertIn("照会し直す", result["reason"])

    def test_reason_of_a_change_during_the_scan(self):
        def pull(second, draft=False):
            stamp = f"2026-12-28T03:00:{second:02}Z"
            self.rows[102] = dict(issue(102), pull_request={}, updated_at=stamp,
                                  html_url=f"https://github.com/{REPO}/pull/102")
            return json.dumps([[dict(number=102, state="open", html_url=self.rows[102]["html_url"], draft=draft,
                                     updated_at=stamp, base={"ref": "main"},
                                     head={"sha": HEAD, "ref": "topic", "repo": {"full_name": REPO}})]]).encode()

        def scan(change):
            """The second capture starts with the second reading of the Issue list."""
            turns, served = [], [pull(1)]

            def answer(path):
                if self.ISSUES in path:
                    turns.append(path)
                    if len(turns) == 2:
                        served[0] = change() or served[0]
                return served[0] if self.PULLS in path else None
            return self.reasons(answer)
        changed = "照会中に一覧か本線が変わった。照会し直す"
        self.assertEqual(scan(lambda: self.change(1, 9, body="edited")), (changed, None))
        self.assertEqual(scan(lambda: pull(2)), (changed, changed))
        self.assertEqual(scan(lambda: pull(1, draft=True)), (None, changed))

    def test_normal_scan_gives_no_reason(self):
        code, result = self.patrol()
        self.assertEqual((code, result["status"]), (0, "ok"))
        self.assertEqual(list(result), ["snapshot", "status", "gaps", "disappeared", "invalid_issues", "unknown_gaps",
                                        "detected", "watch_args", "checkpoint", "integration", "timing", "gh_calls",
                                        "api_pages"])
        self.assertEqual(list(result["snapshot"]), ["repo", "issues", "last", "gaps", "invalid_issues", "closed_pulls",
                                                    "base", "pulls", "invalid_pulls", "missing_pulls"])
        self.assertNotIn('"reason"', self.output)
        self.assertEqual((result["gh_calls"], result["api_pages"]), (8, 10))

    def test_output_saved_under_cp932_can_be_read_back(self):
        env = dict(os.environ, PYTHONIOENCODING="cp932", PYTHONUTF8="0")

        def replay(*extra):
            return subprocess.run([sys.executable, "-B", str(ROOT/"tools/issue_intake.py"), str(EXAMPLE),
                                   "--snapshot", str(EXAMPLE), *extra], capture_output=True, cwd=ROOT, env=env)
        first = replay()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.saved.write_bytes(first.stdout)
        self.assertIn("進行役", self.saved.read_text(encoding="utf-8"))
        again = replay("--previous", str(self.saved))
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertEqual(json.loads(again.stdout)["detected"], [])

    def events(self, **faults):
        code, result = self.patrol(**faults)
        self.assertEqual(code, 0)
        return [(row["number"], row["event"]) for row in result["detected"]]

    def full(self):
        rows = [self.rows[n] for n in sorted(self.rows)]
        snapshot = feed.collect(REPO, lambda path, paged: {"object": {"sha": BASE}} if "/git/ref/" in path
                                else [[]] if "/pulls?" in path else [rows[-1]] if not paged
                                else [rows[:100], rows[100:]])
        return feed.intake(snapshot, {})["checkpoint"]["issues"]

    def test_requests_survive_lost_resent_reversed_and_interrupted_delivery(self):
        self.assertEqual(self.events(), [(n, "new") for n in range(1, 102)])
        self.assertEqual(self.known, self.full())
        self.change(2, 1, state="closed")
        self.assertEqual(self.events(), [(2, "updated")])

        # No notice reaches the host for a reopening, an edit on page two or an unregistered request.
        self.change(2, 2, state="open")
        self.change(101, 3, body="edited")
        self.change(102, 4)
        saved = self.saved.read_bytes()
        for faults in (dict(fail=0), dict(fail=1), dict(cut=(0,)), dict(cut=(1,)), dict(cut=(0, 1))):
            with self.subTest(**faults):
                code, result = self.patrol(**faults)
                self.assertEqual((code, result["status"]), (1, feed.UNKNOWN))
                self.assertFalse({"checkpoint", "detected", "watch_args"} & result.keys())
                self.assertEqual(self.saved.read_bytes(), saved)
        self.assertEqual(self.events(), [(2, "reopened"), (101, "updated"), (102, "new")])
        self.assertEqual(self.known, self.full())

        # A repeated notice only repeats the patrol. An older response cannot move the position back.
        self.assertEqual(self.events(), [])
        older = {**self.rows, 101: issue(101)}
        saved = self.saved.read_bytes()
        code, result = self.patrol(served=older)
        self.assertEqual((code, result["invalid_issues"], result["detected"]), (1, [101], []))
        self.assertEqual(self.saved.read_bytes(), saved)
        self.assertEqual(self.events(), [])

        # The notice feed refuses reverse order until it is rebuilt; the host's deadline stays.
        ask, answer = Notice("ask", 10, "owner", ("worker",)), Notice("answer", 20, "worker", answers=("ask",))
        inbox = Inbox("request 2")
        inbox.push("request 2", 0, ask)
        self.assertEqual(inbox.push("request 2", 0, ask), ())
        inbox = Inbox("request 2")
        for cursor, event in ((1, answer), (0, ask)):
            with self.assertRaises(ValueError):
                inbox.push("request 2", cursor, event)
        with self.assertRaises(ValueError):
            inbox.snapshot()
        self.assertEqual(next_check(60), 60)
        inbox = Inbox("request 2")
        inbox.push("request 2", 0, ask)
        self.assertEqual(inbox.waiting(30), {("ask", "worker"): 20})
        self.assertEqual(inbox.push("request 2", 1, answer), (("ask", "worker"),))
        self.assertEqual(inbox.push("request 2", 1, answer), ())
        self.assertEqual(inbox.waiting(30), {})

        # Comments stay unread until the host records them, however they are delivered.
        url = self.rows[2]["html_url"]
        first, second = (dict(id=n, html_url=f"{url}#issuecomment-{n}", user={"login": "owner"},
                              created_at=f"2026-12-28T02:01:0{n}Z", body=f"request {n}") for n in (1, 2))
        seen = pickup(url, self.rows[2], [first])["unread"]
        missed = pickup(url, self.rows[2], [first, second], seen=seen)["unread"]
        self.assertEqual(list(missed), [second["html_url"]])
        self.assertEqual(pickup(url, self.rows[2], [second, first, second], seen=seen)["unread"], missed)
        with self.assertRaises(ValueError):  # Two versions of one comment across pages.
            pickup(url, self.rows[2], [first, second, dict(second, body="edited")], seen=seen)
        self.assertEqual(pickup(url, self.rows[2], [first, second], seen=seen)["unread"], missed)
        edited = pickup(url, self.rows[2], [dict(first, body="edited"), second], seen={**seen, **missed})
        self.assertEqual(list(edited["unread"]), [first["html_url"]])


    def refused(self, previous):
        """Offer an output as the position: nothing may be detected from it or saved."""
        self.saved.write_text(previous, encoding="utf-8")
        code, result = self.patrol()
        self.assertEqual((code, result["status"], result.get("reason")),
                         (1, feed.UNKNOWN, "previous output did not succeed"))
        self.assertFalse({"checkpoint", "detected", "watch_args"} & result.keys())
        self.assertEqual(self.saved.read_text(encoding="utf-8"), previous)

    def test_failed_intake_output_is_not_a_position(self):
        self.events()
        success = self.saved.read_text(encoding="utf-8")
        self.change(1, 9, body="edited")
        code, result = self.patrol(served={**self.rows, 2: dict(issue(2), updated_at="2026-12-28T01:11:08Z")})
        self.assertEqual((code, result["invalid_issues"], [r["number"] for r in result["detected"]]), (1, [2], [1]))
        failed = self.output
        self.refused(failed)
        self.refused(self.output)  # The refusal itself is not a position either.
        self.saved.write_text(success, encoding="utf-8")
        self.assertEqual(self.events(), [(1, "updated")])

    def test_failed_pull_reconciliation_output_is_not_a_position(self):
        self.events()
        success = self.saved.read_text(encoding="utf-8")
        self.change(1, 9, body="edited")
        code, result = self.patrol(no_pulls=True)
        self.assertEqual((code, result["status"], [r["number"] for r in result["detected"]]), (1, "ok", [1]))
        self.refused(self.output)
        for field in ("missing_pulls", "invalid_rows"):
            with self.subTest(field=field):
                output = json.loads(success)
                output["integration"][field] = [3]
                self.refused(json.dumps(output))
        self.saved.write_text(success, encoding="utf-8")
        self.assertEqual(self.events(), [(1, "updated")])

    def accept(self, state, mark):
        output, code = StringIO(), 0
        argv = ["issue_intake.py", str(self.policy), "--state", str(state), "--accept", mark]
        with patch.object(subprocess, "run", side_effect=AssertionError("network")), redirect_stdout(output), \
                patch.object(sys, "argv", argv):
            try:
                feed.main()
            except SystemExit as stop:
                code = stop.code
        return code, json.loads(output.getvalue())

    def offered(self, state, **faults):
        code, result = self.patrol(state=state, **faults)
        self.assertEqual(code, 0)
        return result["receipt"], [(row["number"], row["event"]) for row in result["detected"]]

    def test_saved_position_offers_a_lost_output_again_until_it_is_accepted(self):
        state = self.saved.with_name("position.sqlite3")
        everything = [(n, "new") for n in range(1, 102)]
        first, rows = self.offered(state)
        self.assertEqual(rows, everything)
        self.assertEqual(self.offered(state), (first, everything))  # Lost before use, so nothing is skipped.
        self.change(2, 1, body="edited")
        newer, rows = self.offered(state)
        self.assertEqual(rows, [(1, "new"), (2, "new"), *everything[2:]])
        code, result = self.accept(state, first)  # It never showed the edit of #2.
        self.assertEqual((code, result["status"], result["reason"]), (1, feed.UNKNOWN, "not the newest offered output"))
        self.assertEqual(self.offered(state), (newer, everything))
        for _ in range(2):  # The reply to the first acceptance may be lost.
            self.assertEqual(self.accept(state, newer), (0, dict(status="ok", accepted=newer)))
        self.assertEqual(self.offered(state), (newer, []))
        self.change(2, 2, state="closed")
        last, rows = self.offered(state)
        self.assertEqual(rows, [(2, "updated")])
        self.assertEqual(self.accept(state, newer)[0], 0)  # A repeat neither moves nor drops the newer offer.
        self.assertEqual(self.accept(state, last)[0], 0)
        self.assertEqual(self.offered(state), (last, []))

    def test_saved_position_matches_handing_over_outputs(self):
        state = self.saved.with_name("position.sqlite3")
        for step in (None, (2, 1, dict(state="closed")), (2, 2, dict(state="open")), (102, 3, {}), None):
            if step:
                self.change(step[0], step[1], **step[2])
            _, by_hand = self.patrol()
            _, kept = self.patrol(state=state)
            self.accept(state, kept.pop("receipt"))
            self.assertEqual({k: v for k, v in kept.items() if k != "timing"},
                             {k: v for k, v in by_hand.items() if k != "timing"})

    def test_saved_position_survives_failures(self):
        state = self.saved.with_name("position.sqlite3")
        mark, _ = self.offered(state)
        self.change(1, 9, body="edited")
        stale = {**self.rows, 2: dict(issue(2), updated_at="2026-12-28T01:11:08Z")}
        for faults in (dict(fail=0), dict(cut=(1,)), dict(no_pulls=True)):
            with self.subTest(**faults):
                code, result = self.patrol(state=state, **faults)
                self.assertEqual((code, "receipt" in result), (1, False))
        self.assertEqual(self.accept(state, mark)[0], 0)  # A failure keeps the earlier offer.
        code, result = self.patrol(state=state, served=stale)
        self.assertEqual((code, "receipt" in result), (1, False))
        self.assertEqual(self.offered(state)[1], [(1, "updated")])

    def test_acceptance_during_a_scan_is_not_undone(self):
        state = self.saved.with_name("position.sqlite3")
        mark, _ = self.offered(state)
        code, result = self.patrol(state=state, during=lambda: self.accept_once(state, mark))
        self.assertEqual((code, result["status"], "receipt" in result), (0, "ok", True))
        self.assertEqual(self.offered(state), (mark, []))
        self.change(1, 9, body="edited")
        code, result = self.patrol(state=state)
        taken = result["receipt"]
        with patch.object(feed.Position, "load", lambda p: (None, dict(timing={}))):
            code, result = self.patrol(state=state)  # It read the position before the first acceptance.
        self.assertEqual((code, result["status"], result["reason"]),
                         (1, feed.UNKNOWN, "position changed during the scan"))
        self.assertNotIn("receipt", result)
        self.assertEqual(self.accept(state, taken)[0], 0)

    def accept_once(self, state, mark):
        position = feed.Position(state, REPO)
        if position.load()[0] is None:
            position.accept(mark)

    def test_damaged_or_foreign_position_is_refused_and_kept(self):
        state = self.saved.with_name("position.sqlite3")
        mark, _ = self.offered(state)
        good = state.read_bytes()
        with closing(sqlite3.connect(state)) as db, db:
            db.execute("update position set data=replace(data,'\"last\": 101','\"last\": 1')")
        edited = state.read_bytes()
        self.assertNotEqual(edited, good)
        for content in (b"not a database, and long enough to be read as one" * 30, edited):
            state.write_bytes(content)
            code, result = self.patrol(state=state)
            self.assertEqual((code, result["status"]), (1, feed.UNKNOWN))
            self.assertFalse({"detected", "checkpoint", "receipt"} & result.keys())
            self.assertEqual(self.accept(state, mark)[0], 1)
            self.assertEqual(state.read_bytes(), content)
        state.write_bytes(good)
        self.policy.write_text(json.dumps(dict(repo="example/other", rules=[])), encoding="utf-8")
        self.assertEqual(self.accept(state, mark)[0], 1)
        missing = state.with_name("missing.sqlite3")
        self.assertEqual((self.accept(missing, mark)[0], missing.exists()), (1, False))

    def test_timing_is_kept_without_acceptance_and_survives_a_broken_measurement(self):
        position = feed.Position(self.saved.with_name("position.sqlite3"), REPO)
        point = dict(repo=REPO, issues={}, last=0, gaps=[])
        mark = position.offer(None, point, dict(observed_ms=5), False)
        self.assertEqual(position.load(), (None, dict(timing=dict(observed_ms=5))))
        position.accept(mark)
        self.assertEqual(position.load(), (mark, dict(checkpoint=point, timing=dict(observed_ms=5))))
        state = self.saved.with_name("live.sqlite3")
        with patch.object(feed, "timing", lambda *args: dict(repo=REPO, observed_ms=7)):
            self.offered(state)
        with patch.object(feed, "timing", return_value=dict(status=feed.UNKNOWN)) as measure:
            self.offered(state)
        self.assertEqual(measure.call_args.args[3], dict(repo=REPO, observed_ms=7))
        self.assertEqual(feed.Position(state, REPO).load()[1]["timing"], dict(repo=REPO, observed_ms=7))

    def test_position_moves_alone_when_nothing_is_detected(self):
        state = self.saved.with_name("position.sqlite3")
        first, _ = self.offered(state)
        self.accept(state, first)
        self.rows[102] = dict(issue(102), state="closed", pull_request={}, html_url=f"https://github.com/{REPO}/pull/102")
        mark, rows = self.offered(state)
        self.assertNotEqual(mark, first)
        self.assertEqual((rows, feed.Position(state, REPO).load()[0]), ([], mark))

    def test_position_moving_alone_withdraws_an_unused_offer(self):
        state = self.saved.with_name("position.sqlite3")
        first, _ = self.offered(state)
        self.accept(state, first)
        before = deepcopy(self.rows)
        self.change(1, 9, body="edited")
        stale, rows = self.offered(state)
        self.assertEqual(rows, [(1, "updated")])
        code, result = self.patrol(state=state, served=before)  # The edit was taken back.
        self.assertEqual((code, result["receipt"], result["detected"]), (0, first, []))
        self.assertEqual(self.accept(state, stale)[0], 1)
        self.assertEqual(feed.Position(state, REPO).load()[0], first)

    def test_failed_first_run_and_empty_receipt_create_nothing(self):
        state = self.saved.with_name("position.sqlite3")
        for faults in (dict(fail=0), dict(no_pulls=True)):
            code, _ = self.patrol(state=state, **faults)
            self.assertEqual((code, state.exists()), (1, False))
        code, result = self.accept(state, "")  # accept() fails on any network call.
        self.assertEqual((code, result["reason"], state.exists()), (1, "no saved position", False))
        self.offered(state)
        self.assertEqual(self.accept(state, "")[0], 1)

    def test_a_file_of_another_kind_is_never_changed(self):
        state = self.saved.with_name("position.sqlite3")
        data = json.dumps(dict(checkpoint=dict(repo=REPO, issues={}, last=0, gaps=[]), timing={}))
        mark = feed.receipt(json.loads(data)["checkpoint"])
        table = "create table position(slot text, receipt text, data text)"
        for script, rows in ((["create table other(x)"], []), ([table, "create table other(x)"], []),
                             ([table], [("unexpected", mark, data)]),
                             ([table], [("offered", mark, data), ("offered", mark, data)])):
            state.unlink(missing_ok=True)
            with closing(sqlite3.connect(state)) as db, db:
                for line in script:
                    db.execute(line)
                db.executemany("insert into position values(?,?,?)", rows) if rows else None
            content = state.read_bytes()
            with self.subTest(script=script, rows=len(rows)):
                code, result = self.patrol(state=state)
                self.assertEqual((code, "detected" in result, "receipt" in result), (1, False, False))
                self.assertEqual(self.accept(state, mark)[0], 1)
                self.assertEqual(state.read_bytes(), content)
        state.write_bytes(b"")  # An empty file, as made by a temporary file helper, is a new position.
        self.assertEqual(len(self.offered(state)[1]), 101)

    def test_a_marked_file_without_tables_is_never_changed(self):
        state = self.saved.with_name("position.sqlite3")
        for script, blank in (("pragma application_id=7", False), ("pragma user_version=3", False),
                              ("create view other as select 1", False), ("vacuum", True)):
            state.unlink(missing_ok=True)
            with closing(sqlite3.connect(state, isolation_level=None)) as db:
                db.execute(script)
            content = state.read_bytes()
            self.assertTrue(content)
            with self.subTest(script):
                self.assertEqual(self.accept(state, "")[0], 1)
                self.assertEqual(state.read_bytes(), content)
                code, result = self.patrol(state=state)
                self.assertEqual((code, "receipt" in result, state.read_bytes() != content),
                                 (0, True, True) if blank else (1, False, False))

    def test_failed_scan_leaves_an_empty_file_empty(self):
        state = self.saved.with_name("position.sqlite3")
        state.write_bytes(b"")
        for faults in (dict(fail=0), dict(cut=(1,)), dict(no_pulls=True)):
            with self.subTest(**faults):
                self.assertEqual(self.patrol(state=state, **faults)[0], 1)
                self.assertEqual(state.read_bytes(), b"")
        self.assertEqual(self.accept(state, "")[0], 1)
        self.assertEqual(state.read_bytes(), b"")
        self.assertEqual(len(self.offered(state)[1]), 101)

    def overlap(self, state, older, accept=False):
        """Run a whole scan of the current rows inside one that reads `older`, in a fixed order."""
        inner = []

        def during():
            if not inner:
                inner.append(None)  # Entered once, before the outer scan reads anything.
                inner[0] = self.offered(state)
                if accept:
                    self.assertEqual(self.accept(state, inner[0][0])[0], 0)
        code, result = self.patrol(state=state, served=older, during=during)
        return code, result, inner[0]

    def test_an_older_scan_never_replaces_a_newer_unused_output(self):
        for case in ("no file", "unused", "accepted"):  # The accepted one detects nothing and would move alone.
            state = self.saved.with_name(case.replace(" ", "") + ".sqlite3")
            with self.subTest(case):
                mark = self.offered(state)[0] if case != "no file" else None
                if case == "accepted":
                    self.accept(state, mark)
                older = deepcopy(self.rows)
                self.change(1, self.rows[1]["comments"] + 9, body="edited", comments=self.rows[1]["comments"] + 1)
                code, result, (newer, rows) = self.overlap(state, older)
                self.assertEqual((code, result["status"], result["reason"], "receipt" in result),
                                 (1, feed.UNKNOWN, "another output was saved during the scan; scan again", False))
                self.assertIn(1, [n for n, _ in rows])
                self.assertEqual(self.offered(state), (newer, rows))  # Scanning again returns every difference.
                self.assertEqual(self.accept(state, newer)[0], 0)
                self.assertEqual(self.offered(state), (newer, []))

    def test_overlapping_scans_that_lose_nothing_still_succeed(self):
        state = self.saved.with_name("position.sqlite3")
        code, result, (mark, rows) = self.overlap(state, self.rows)  # Both saw the same.
        self.assertEqual((code, result["receipt"], len(rows)), (0, mark, 101))
        newest = deepcopy(self.rows)
        newest[1].update(body="edited", updated_at="2026-12-28T02:00:09Z")
        code, result, (again, _) = self.overlap(state, newest)  # The inner scan only repeated the known output.
        self.assertEqual((code, again, result["receipt"] != mark), (0, mark, True))
        self.rows = newest
        later = deepcopy(newest)
        later[2].update(body="edited", updated_at="2026-12-28T02:00:10Z")
        code, result, _ = self.overlap(state, later, accept=True)  # The inner output was already used.
        self.assertEqual((code, [row["number"] for row in result["detected"]]), (0, [2]))

    def test_no_receipt_never_moves_or_drops_the_position(self):
        for accepted in (False, True):
            position = feed.Position(self.saved.with_name(f"{accepted}.sqlite3"), REPO)
            position.offer(None, dict(repo=REPO, issues={}, last=0, gaps=[]), {}, accepted)
            content = position.path.read_bytes()
            with self.subTest(accepted=accepted), self.assertRaisesRegex(ValueError, "not the newest offered output"):
                position.accept(None)
            self.assertEqual(position.path.read_bytes(), content)

    def test_receipt_ignores_key_order_only(self):
        row = dict(url="u", state="open", updated=TIME, digest="d")
        point = dict(repo=REPO, issues={"1": row, "2": row}, last=2, gaps=[])

        def turned(value):
            return {k: turned(value[k]) for k in reversed(value)} if isinstance(value, dict) else value
        self.assertNotEqual(json.dumps(turned(point)), json.dumps(point))
        self.assertEqual(feed.receipt(turned(point)), feed.receipt(point))
        # Fixed, so that files saved by an earlier version stay readable.
        self.assertEqual(feed.receipt(point), "c43803278ebb012ec7a9cc64b3ae8e3052e41d9f6438ad5e7d701d4f3aa9d542")
        self.assertNotEqual(feed.receipt(dict(point, last=3)), feed.receipt(point))
        position = feed.Position(self.saved.with_name("position.sqlite3"), REPO)
        mark = position.offer(None, point, {}, False)
        position.offer(None, turned(point), {}, False)
        position.accept(mark)
        self.assertEqual(position.load()[0], mark)

    def test_interrupted_change_leaves_the_position(self):
        position = feed.Position(self.saved.with_name("position.sqlite3"), REPO)
        mark = position.offer(None, dict(repo=REPO, issues={}, last=0, gaps=[]), {}, True)

        def broken(db, rows):
            db.execute("delete from position")
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            position._change(broken)
        self.assertEqual(position.load()[0], mark)

    def test_a_change_locks_out_other_writers_before_it_reads(self):
        position = feed.Position(self.saved.with_name("position.sqlite3"), REPO)
        position.offer(None, dict(repo=REPO, issues={}, last=0, gaps=[]), {}, False)

        def step(db, rows):
            with closing(sqlite3.connect(position.path, timeout=0, isolation_level=None)) as other, \
                    self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                other.execute("begin immediate")
        position._change(step)

    def test_position_arguments_exclude_replay_and_hand_over(self):
        for extra in (["--state", "s", "--previous", "p"], ["--state", "s", "--snapshot", "p"], ["--accept", "r"],
                      ["--state", "s", "--accept", "r", "--report", "p"]):
            with self.subTest(extra), patch.object(sys, "argv", ["issue_intake.py", str(self.policy), *extra]), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stop:
                feed.main()
            self.assertEqual(stop.exception.code, 2)


class Integration(unittest.TestCase):
    def setUp(self):
        self.snapshot = dict(repo=REPO, base=BASE, pulls=[dict(number=1, head=HEAD, branch="topic", updated=TIME,
                            owner=REPO, target=feed.MAIN, draft=False)])
        self.rule = dict(number=1, head=HEAD, kind="candidate")
        self.policy = dict(repo=REPO, rules=[self.rule])
        self.record = dict(pr=1, state="OPEN", head=HEAD, base=BASE, tree=TREE, draft=False, ready=True,
                           checks=[dict(state="passed", ci=dict(state="passed"))],
                           review=dict(state="pass", writers_complete=True, unresolved=[],
                                       records=[dict(state="valid", head=HEAD, result="pass")]))
        self.report = dict(taken_at=TIME, base=BASE, pulls=[self.record])

    def result(self, included=False):
        return feed.order(self.snapshot, self.policy, self.report, lambda head, base: included)

    def observe(self, prior=None, now=10, report=9):
        self.report["taken_at"] = f"2026-12-28T01:11:{report:02}Z" if report else None
        rows = self.result()
        clock = instant(TIME) + (now - 9) * 1000 if now else None
        data = feed.timing(REPO, rows, self.report, prior or {}, clock)
        return data, rows["pulls"][0]["ready_since_ms"]

    def test_first_ready_and_repeated_reports(self):
        first, at = self.observe()
        self.assertEqual(at, instant(TIME) + 1000)
        for report in (9, 10):
            again, since = self.observe(first, 11, report)
            self.assertEqual((since, again["history"]), (at, first["history"]))

    def test_new_version_keeps_history(self):
        first, at = self.observe()
        for field in ("head", "base", "tree"):
            sha = "d" * 40
            with self.subTest(field=field):
                self.setUp()
                self.record[field] = sha
                if field == "base":
                    self.snapshot["base"] = self.report["base"] = sha
                if field == "head":
                    self.snapshot["pulls"][0]["head"] = self.rule["head"] = sha
                    self.record["review"]["records"][0]["head"] = sha
                next_, since = self.observe(first, 12, 11)
                self.assertEqual((since, [r["at"] for r in next_["history"]]), (at + 2000, [at, at + 2000]))

    def test_no_clock_replay_future_and_reverse(self):
        first, _ = self.observe(now=12, report=11)
        for now, report in ((13, None), (None, 11), (11, 11), (13, 14), (13, 10)):
            with self.subTest(now=now, report=report):
                held, since = self.observe(first, now, report)
                self.assertEqual((since, held["current"], held["history"]), ("不明", {}, first["history"]))

    def test_gap_does_not_restore_old_time(self):
        first, at = self.observe()
        for change in (dict(ready=False), dict(review={}), dict(checks=[]),
                       dict(checks=[dict(state="passed", ci=dict(state="not_triggered"))])):
            with self.subTest(change=change), patch.dict(self.record, change):
                gap, since = self.observe(first, 11, 10)
                self.assertEqual(since, "不明")
            self.assertEqual(self.observe(gap, 12, 10)[1], "不明")
            self.assertEqual(self.observe(gap, 12, 11)[1], at + 2000)

    def test_bad_timing_does_not_restart_measurement(self):
        good, _ = self.observe()
        entry = good["history"][0]
        bad = [{"status": feed.UNKNOWN}, None, [], dict(good, repo="other"), dict(good, status=None),
               {k: v for k, v in good.items() if k != "repo"}]
        for key in ("history", "current", "observed_ms", "report_ms"):
            bad.extend(dict(good, **{key: value}) for value in ("broken", True, -1, None))
        bad.extend([dict(good, history={}), dict(good, current=[]), dict(good, history=[None]),
                    dict(good, history=[dict(entry, at=True)], current={}),
                    dict(good, current={"1": dict(entry, at=True)}),
                    dict(good, current={"2": entry}), dict(good, history=[]),
                    dict(good, history=[dict(entry, version={})], current={})])
        for previous in bad:
            with self.subTest(previous=previous):
                rows = self.result()
                result = feed.timing(REPO, rows, self.report, previous, instant(TIME) + 2000)
                self.assertEqual(result, {"status": feed.UNKNOWN})
                self.assertEqual(rows["pulls"][0]["ready_since_ms"], "不明")

    def test_mixed_failure_and_recovery(self):
        previous, at = self.observe()
        rows = self.result()
        rows["pulls"].append(dict(rows["pulls"][0], number=2))
        del rows["pulls"][1]["tree"]
        failed = feed.timing(REPO, rows, self.report, previous, at + 1)
        self.assertEqual([r["ready_since_ms"] for r in rows["pulls"]], ["不明", "不明"])
        self.assertEqual(failed, previous)
        self.assertEqual(self.observe(failed, 12, 11)[1], at)

    def test_incomplete_list_does_not_consume_report(self):
        rows = self.result()
        rows["invalid_rows"] = [1]
        failed = feed.timing(REPO, rows, self.report, {}, instant(TIME))
        self.assertEqual(failed["report_ms"], 0)
        self.assertEqual(self.observe(failed)[1], instant(TIME) + 1000)

    def test_fetch_failure_preserves_history(self):
        first, at = self.observe()
        failed = feed.timing(REPO, {"status": feed.UNKNOWN}, {}, first, at + 1)
        self.assertEqual((failed["current"], failed["history"]), ({}, first["history"]))
        for key in ("invalid_rows", "missing_pulls"):
            rows = self.result()
            rows[key] = [1]
            self.assertFalse(feed.timing(REPO, rows, self.report, first, at + 1)["current"])

    def test_current_positive_and_negative_controls(self):
        self.assertEqual(self.result()["ready"], 1)
        for value in (None, True):
            self.assertEqual(self.result(value)["ready"], 0)
        for key, value in [("head", TREE), ("base", TREE), ("draft", True), ("tree", None), ("ready", False),
                           ("checks", []), ("review", {}), ("checks", [dict(state="failed", ci=dict(state="failed"))])]:
            with self.subTest(key=key), patch.dict(self.record, {key: value}):
                self.assertEqual(self.result()["ready"], 0)
        for result in ("reject", "withdrawn"):
            self.rule["evidence"] = dict(base=BASE, result=result)
            self.assertEqual(self.result()["ready"], 0)
        del self.rule["evidence"]
        self.policy["holds"] = {"1": "waiting"}
        self.assertEqual(self.result()["ready"], 0)

    def test_only_the_changed_head_loses_its_record(self):
        self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=2, head=TREE))
        self.report["pulls"].append(dict(self.record, pr=2))
        result = self.result()
        self.assertEqual((result["outdated"], result["ready"]), ([2], 1))
        self.assertEqual(result["pulls"][1]["review"], feed.UNKNOWN)
        self.assertEqual(result["pulls"][1]["review_head"], HEAD)

    def test_stale_report_and_stale_verdict_are_not_current(self):
        with patch.dict(self.report, taken_at="2026-12-28T01:11:08Z"):
            self.assertEqual(self.result()["ready"], 0)
        self.record["review"]["records"][0]["head"] = TREE
        self.assertEqual(self.result()["ready"], 0)

    def test_missing_and_extra_are_visible(self):
        self.record["pr"] = 9
        result = self.result()
        self.assertEqual((result["missing"], result["extra"], result["ready"]), ([1], [9], 0))
        self.assertEqual(result["pulls"][0]["review"], feed.UNKNOWN)

    def test_stack_and_older_rule(self):
        self.snapshot["pulls"][0]["target"] = "old"
        self.assertEqual(self.result()["pulls"][0]["route"], "outside")
        self.rule["before"] = {"9": TREE}
        self.assertEqual(self.result()["pulls"][0]["route"], "outside")
        self.assertEqual(self.result(True)["pulls"][0]["route"], "retarget")
        self.rule["head"] = TREE
        self.assertEqual(self.result()["pulls"][0]["kind"], feed.UNKNOWN)

    def test_parent_is_local_to_one_child(self):
        child = dict(self.snapshot["pulls"][0], target="parent")
        parent = dict(child, number=2, branch="parent", head=TREE, target=feed.MAIN)
        self.snapshot["pulls"] = [child, parent]
        result = self.result()
        self.assertEqual(result["pulls"][0]["before"], {"2": TREE})
        self.assertEqual(result["pulls"][1]["before"], {})
        self.assertEqual(result["ready"], 0)

    def test_old_snapshot_does_not_make_a_gap_known(self):
        old = dict(repo=REPO, issues={"5": issue(5)})
        snapshot = dict(repo=REPO, issues={})
        result = feed.intake(snapshot, old)
        self.assertEqual(feed.intake(snapshot, result["checkpoint"])["unknown_gaps"], [5])

    def aggregate(self, dest, sources, proof=True):
        self.snapshot["pulls"][0]["number"] = self.rule["number"] = self.record["pr"] = dest
        self.record["depends"] = []
        for n in sources:
            sha = f"{n:040x}"
            self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=n, head=sha, branch=str(n)))
            self.policy["rules"].append(dict(number=n, kind="source", into=dest, head=sha))
            self.record["depends"].append(dict(pr=n, state="current", included=sha))

        def check():
            result = feed.order(self.snapshot, self.policy, self.report, lambda h, b: proof if b == HEAD else False)
            return next(r for r in result["pulls"] if r["number"] == dest)
        return check

    def test_source_does_not_wait_for_itself(self):
        row = self.aggregate(67, [63])()
        self.assertEqual((row["ready"], row["before"]), (True, {}))

    def test_batch_and_explicit_order(self):
        check = self.aggregate(76, [24, 47, 53, 54, 56, 71])
        self.assertTrue(check()["ready"])
        self.rule["before"] = {"24": f"{24:040x}"}
        row = check()
        self.assertFalse(row["ready"])
        self.assertIn("矛盾", str(row["next"]))

    def test_other_batch_still_precedes_this_one(self):
        check = self.aggregate(78, [31, 57, 76])
        self.policy["rules"][-1] = dict(number=76, kind="candidate", head=f"{76:040x}")
        self.rule["before"] = {"76": f"{76:040x}"}
        row = check()
        self.assertEqual((row["ready"], row["before"]), (False, self.rule["before"]))

    def test_source_requires_current_unique_evidence(self):
        check = self.aggregate(67, [63])
        rule = self.policy["rules"][-1]
        for change in (dict(head=BASE), dict(into=76), dict(into=67.0), dict(kind=None)):
            with self.subTest(change=change), patch.dict(rule, change):
                self.assertFalse(check()["ready"])
        self.policy["rules"].pop()
        self.assertFalse(check()["ready"])
        self.policy["rules"].extend([rule, rule])
        self.assertFalse(check()["ready"])
        for proof in (False, None):
            self.setUp()
            self.assertFalse(self.aggregate(67, [63], proof)()["ready"])

    def test_held_source_holds_receiver(self):
        check = self.aggregate(67, [63])
        self.policy["holds"] = {"63": "確認待ち"}
        row = check()
        self.assertFalse(row["ready"])
        self.assertIn("保留中の元PR #63", str(row["next"]))

    def test_invalid_source_never_releases_receiver(self):
        for bad in ("evidence", "before", "self", "mismatch", "report"):
            with self.subTest(bad=bad):
                self.setUp()
                check = self.aggregate(67, [63])
                rule = self.policy["rules"][-1]
                if bad == "evidence":
                    rule["evidence"] = dict(base=BASE, result="ok")
                elif bad == "before":
                    rule["before"] = "bad"
                elif bad == "self":
                    rule["before"] = {"63": rule["head"]}
                elif bad == "mismatch":
                    self.snapshot["pulls"][-1]["mismatch"] = True
                else:
                    self.report["pulls"].extend([dict(pr=63)] * 2)
                row = check()
                self.assertFalse(row["ready"])
                self.assertTrue(any(x["who"] == "進行役" and "#63" in x["resume"] for x in row["next"]))

    def test_chain_and_cycle_are_not_sources(self):
        self.aggregate(90, [63, 67])
        rules = self.policy["rules"]
        rules[1]["into"] = 67
        for dest in (90, 63):
            rules[2]["into"] = dest
            rows = feed.order(self.snapshot, self.policy, self.report, lambda h,b: b != BASE)["pulls"]
            self.assertEqual(rows[0]["kind"], feed.UNKNOWN)
            self.assertEqual(rows[1]["kind"], "source" if dest == 90 else feed.UNKNOWN)
            self.assertFalse(rows[2]["ready"])

    def test_source_verdict_is_visible_but_not_inherited(self):
        check = self.aggregate(67, [63])
        for decision in ("reject", "withdrawn"):
            self.policy["rules"][-1]["evidence"] = dict(base=BASE, result=decision)
            row = check()
            self.assertTrue(row["ready"])
            self.assertEqual(row["sources"], [{"number": 63, "review": decision}])

    def test_explicit_contradiction_without_report(self):
        check = self.aggregate(67, [63])
        self.rule["before"] = {"63": f"{63:040x}"}
        for report in ({}, dict(self.report, taken_at="2025-01-01T00:00:00Z")):
            self.report = report
            self.assertIn("矛盾", str(check()["next"]))

    def test_child_waits_for_retarget_not_own_source(self):
        check = self.aggregate(67, [63])
        self.snapshot["pulls"][0]["target"] = "63"
        row = check()
        self.assertEqual((row["ready"], row["before"]), (False, {}))
        self.assertNotIn("矛盾", str(row["next"]))

    def test_non_boolean_inclusion_does_not_count(self):
        self.assertFalse(self.aggregate(67, [63], 1)()["ready"])

    def test_dependency_record_fields(self):
        self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=2, head=TREE))
        self.record["depends"] = [dict(pr=2, state="current", included=TREE)]

        def ready():
            return feed.order(self.snapshot, self.policy, self.report, lambda h, b: h == TREE)["ready"]

        self.assertEqual(ready(), 1)
        for field in ("pr", "state", "included"):
            for value in (None, "???", [], {}):
                with patch.dict(self.record["depends"][0], {field: value}):
                    self.assertEqual(ready(), 0)

    def test_duplicate_or_unidentified_rows(self):
        self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=2))
        self.policy["rules"].extend([dict(self.rule, number=2)]*2)
        self.report["pulls"].extend([dict(self.record, pr=2), None])
        result = self.result()
        self.assertEqual(result["ready"], 1)
        self.assertEqual(result["pulls"][1]["kind"], feed.UNKNOWN)
        self.assertEqual(result["invalid_rows"], [dict(field="pr", position=2)])

    def test_negative_and_unrecognized_results(self):
        for result in ("rejected", "typo", None, False, [], {}):
            self.rule["evidence"] = dict(base=BASE, result=result)
            self.assertEqual(self.result()["ready"], 0)
        self.rule["evidence"]["result"] = "rejected"
        self.assertEqual(self.result()["pulls"][0]["review"], "reject")

    def test_mutate_each_required_field(self):
        # A second, independent positive control must stay ready throughout.
        def fields(obj, prefix=()):
            if isinstance(obj, dict):
                for name, value in obj.items():
                    yield prefix + (name,)
                    yield from fields(value, prefix + (name,))
            elif isinstance(obj, list):
                for i, value in enumerate(obj):
                    yield from fields(value, prefix + (i,))

        def exercise(group, path, replacement):
            snapshot, policy, report = deepcopy((self.snapshot, self.policy, self.report))
            lists = [snapshot["pulls"], policy["rules"], report["pulls"]]
            for li, key in zip(lists, ["number", "number", "pr"]):
                li.append(dict(deepcopy(li[0]), **{key: 2}))
            obj = lists[group][0]
            for key in path[:-1]:
                obj = obj[key]
            if replacement is ...:
                del obj[path[-1]]
            else:
                obj[path[-1]] = replacement
            result = feed.order(snapshot, policy, report, lambda *_: False)
            self.assertEqual([p["number"] for p in result["pulls"] if p["ready"]], [2])

        for group, item in enumerate([self.snapshot["pulls"][0], self.rule, self.record]):
            for path in fields(item):
                for value in (..., None, {}, [], False if path[-1] != "draft" else 0, "???"):
                    if path[-1] == "unresolved" and value == []:
                        continue  # This is the valid control.
                    with self.subTest(group=group, path=path, value=value):
                        exercise(group, path, value)

    def test_optional_rules_and_dependencies(self):
        for field, values in (("before", [[], None, {"1": HEAD}, {"9": None}]),
                              ("evidence", [None, [], {}, {"base": BASE, "result": "?"}])):
            for value in values:
                with patch.dict(self.rule, {field: value}):
                    self.assertEqual(self.result()["ready"], 0)
        for value in [None, {}, [{"pr": 1}], [{"pr": 7}], [{}]]:
            with patch.dict(self.record, depends=value):
                self.assertEqual(self.result()["ready"], 0)

    def test_abbreviated_head(self):
        self.record["review"]["records"][0]["head"] = HEAD[:7]
        for matches in ([HEAD], [], [HEAD, HEAD[:7]+TREE[7:]], [TREE]):
            with patch.object(feed.subprocess, "run", return_value=feed.subprocess.CompletedProcess(
                    [], 0, stdout="".join(x+"\n" for x in matches).encode())):
                first = self.result()["pulls"][0]
                self.assertEqual(first["ready"], matches == [HEAD])
                if not first["ready"]:
                    self.assertIn("SHA", str(first["next"]))

    def test_invalid_rule_only_affects_one_pull(self):
        self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=2))
        bad = dict(number=2, head=HEAD)
        self.policy["rules"].append(bad)
        for invalid in [dict(kind="source", into=2), dict(kind="source", into=99),
                        dict(kind="proposal"), dict(kind="proposal", resume=" ")]:
            bad.clear()
            bad.update(number=2, head=HEAD, **invalid)
            result = self.result()
            self.assertEqual(result["ready"], 1)
            self.assertEqual(result["pulls"][1]["kind"], feed.UNKNOWN)
            self.assertIsNone(result["pulls"][1]["into"])

    def test_cycle_and_child_of_cycle(self):
        pr = self.snapshot["pulls"][0]
        pr["target"] = "other"
        self.snapshot["pulls"] += [dict(pr, number=2, branch="other", target="topic"),
                                   dict(pr, number=3, branch="third")]
        self.assertEqual([x["route"] for x in self.result()["pulls"]], ["cycle","cycle","blocked-by-cycle"])

    def test_proposal_text_is_readable(self):
        rules = feed.index(read(EXAMPLE)["rules"])
        for n in (60, 69):
            self.assertRegex(rules[n]["resume"], "[一-龯]")
            self.assertNotRegex(rules[n]["resume"], "[?\ufffd]")

    def test_synthetic_ordering(self):
        data = read(EXAMPLE)
        snapshot = data["snapshot"]
        heads = {pr["number"]: pr["head"] for pr in snapshot["pulls"]}
        sources = {63: 67, 24: 76, 47: 76, 53: 76, 54: 76, 56: 76, 71: 76, 31: 78, 57: 78}
        pairs = {(heads[a], heads[b]) for a, b in sources.items()}
        result = feed.order(snapshot, data, {}, lambda a, b: (a, b) in pairs)
        rows = feed.index(result["pulls"])
        self.assertEqual(len(rows), 20)
        self.assertTrue(all(pr["draft"] for pr in rows.values()))
        self.assertEqual(result["counts"], {"source": 9, "proposal": 2, "candidate": 9})
        self.assertEqual(result["ready"], 0)
        self.assertEqual({n: row["into"] for n, row in rows.items() if row["kind"] == "source"}, sources)
        self.assertEqual({n for n, row in rows.items() if row["kind"] == "proposal"}, {60, 69})
        for parent, child in ((76, 78), (74, 79), (77, 83)):
            self.assertEqual(rows[child]["before"], {str(parent): heads[parent]})
        self.assertEqual(rows[83]["review"], "reject")
        self.assertEqual(rows[83]["review_head"], heads[83])
        self.assertCountEqual(rows[83]["ci"], ["design=SUCCESS", "regression=SUCCESS"])
        self.assertEqual(feed.order(snapshot, data, {}, lambda a, b: None)["counts"][feed.UNKNOWN], 9)

    def test_wait_reasons_distinguish_unreviewed_rejected_and_unconfirmed_checks(self):
        # (1) Unreviewed only: CI passed and tree valid, review missing.
        self.record.update(ready=False, review=dict(state="missing", records=[], writers_complete=True, unresolved=[]))
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual(row["next"], [dict(who="独立査読者", resume="現行版の独立査読を完了")])
        self.assertNotIn("検査担当", str(row["next"]))
        self.assertNotIn("指摘", str(row["next"]))

        # (2) Rejected or unresolved findings only: CI passed and tree valid.
        for review, evidence in (
            (dict(state="reject", records=[], writers_complete=True, unresolved=[]), None),
            (dict(state="pass", writers_complete=True, unresolved=[dict(id="f1")],
                  records=[dict(state="valid", head=HEAD, result="pass")]), None),
            (dict(state="pass", writers_complete=True, unresolved=[],
                  records=[dict(state="valid", head=HEAD, result="pass")]), dict(base=BASE, result="reject")),
        ):
            with self.subTest(review=review, evidence=evidence):
                self.setUp()
                self.record.update(ready=False, review=review)
                if evidence is not None:
                    self.rule["evidence"] = evidence
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格")])
                self.assertNotIn("検査担当", str(row["next"]))

        # (3) Unconfirmed checks only: review passed, checks failed/empty or tree missing.
        for patch_fields in (
            dict(checks=[dict(state="failed", ci=dict(state="failed"))]),
            dict(checks=[]),
            dict(tree=None),
        ):
            with self.subTest(patch_fields=patch_fields):
                self.setUp()
                self.record.update(ready=False, **patch_fields)
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認")])

    def test_non_ready_report_still_holds_without_blaming_checks(self):
        for flag in (False, None, "yes"):
            with self.subTest(ready_flag=flag):
                self.setUp()
                self.record["ready"] = flag
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="進行役", resume="照合記録が合流可でない理由を確認")])

    def test_report_next_deduplicates_matching_wait_and_preserves_do(self):
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            next=[
                dict(who="独立査読者", resume="現行版の独立査読を完了"),
                dict(who="検査担当", do="Linux で検査を再実行", resume="検査に成功"),
                dict(who="検査担当", do="Linux\nで検査を再実行", resume="検査に成功\n"),
                dict(who="検査担当", do="Windows で検査を再実行", resume="検査に成功"),
            ],
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual(row["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
            dict(who="検査担当", do="Linux で検査を再実行", resume="検査に成功"),
            dict(who="検査担当", do="Windows で検査を再実行", resume="検査に成功"),
        ])

    def test_valid_reject_with_failed_ci_shows_rejection_and_check_failure(self):
        typed = [
            dict(who="codex", do="未解決の指摘 1件を修正または反証", resume="指摘した側が現行版を再判定", kind="reject"),
            dict(who="codex", do="失敗した試験を修正", resume="現行版で全IDが成功", kind="checks"),
            dict(who="anthropic・gemini", do="現行版を独立に判定", resume="対象SHA付きの合格と未解決0件", kind="review"),
        ]
        for label, report_next, expected in (
            ("typed", typed, typed),
            ("empty", [], [
                dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
                dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"),
            ]),
        ):
            with self.subTest(case=label):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(
                        state="pass",
                        writers_complete=True,
                        unresolved=[dict(severity="High", text="bug")],
                        records=[dict(state="valid", result="reject", head=HEAD)],
                    ),
                    checks=[dict(state="failed", ci=dict(state="failed"))],
                    next=report_next,
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["review"], "reject")
                self.assertEqual(row["next"], expected)

        # Alias result="rejected" and bad SHA on valid reject record.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="pass", writers_complete=True, unresolved=[],
                        records=[dict(state="valid", result="rejected", head=HEAD)]),
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual(row["review"], "reject")
        self.assertIn(dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"), row["next"])

        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="pass", writers_complete=True, unresolved=[],
                        records=[dict(state="valid", result="reject", head="bad-sha")]),
        )
        held = self.result()["pulls"][0]
        self.assertFalse(held["ready"])
        self.assertIn("SHA", str(held["next"]))

    def test_kind_only_suppression_keeps_unrelated_waits_and_legacy_records(self):
        # Matching kind="review" suppresses only generic reviewer wait.
        specific_review = dict(who="anthropic・gemini", do="現行版を独立に判定",
                               resume="対象SHA付きの合格と未解決0件", kind="review")
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            next=[specific_review],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [specific_review])

        # Without kind (legacy record), generic reviewer wait is NOT dropped.
        self.setUp()
        legacy_review = dict(who="anthropic・gemini", do="現行版を独立に判定",
                             resume="対象SHA付きの合格と未解決0件")
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            next=[legacy_review],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
            legacy_review,
        ])

        # Conflict or another check note does NOT hide failing checks (Medium 1).
        for other in (
            dict(who="統合担当", do="基準との競合を解消 app/core.py", resume="競合なしの新しい版", kind="conflict"),
            dict(who="検査担当", do="design の結果を台帳に転記", resume="転記完了", kind="record"),
            dict(who="検査担当", do="design の結果を台帳に転記", resume="転記完了"),
        ):
            with self.subTest(other=other):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                    checks=[dict(name="design", state="passed", ci=dict(state="passed")),
                            dict(name="regression", state="failed", ci=dict(state="failed"))],
                    next=[other, specific_review],
                )
                row = self.result()["pulls"][0]
                self.assertIn(dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"), row["next"])
                self.assertIn(other, row["next"])
                self.assertIn(specific_review, row["next"])

        # Unreadable verdict note (kind="record") does NOT hide rejection wait (Low 2).
        self.setUp()
        record_note = dict(who="進行役", do="読めない判定の記録 1件を発行元で確認", resume="記録を修正", kind="record")
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[], writers_complete=True, unresolved=[dict(text="bug")]),
            next=[record_note, specific_review],
        )
        row = self.result()["pulls"][0]
        self.assertIn(dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"), row["next"])
        self.assertIn(record_note, row["next"])

        # Filename mentioning "Draftを解除" in a conflict wait does NOT hide Draft wait (Low 2).
        self.setUp()
        self.snapshot["pulls"][0]["draft"] = True
        conflict_note = dict(who="統合担当", do="基準との競合を解消 app/Draftを解除する手順.md",
                             resume="競合なしの新しい版", kind="conflict")
        self.record.update(draft=True, ready=False, next=[conflict_note])
        row = self.result()["pulls"][0]
        self.assertIn(dict(who="作成側", resume="Draftを解除し再照合"), row["next"])
        self.assertIn(conflict_note, row["next"])

        # Matching kind="draft" suppresses generic Draft wait only.
        self.setUp()
        self.snapshot["pulls"][0]["draft"] = True
        draft_note = dict(who="作成側", do="下書きを確認", resume="Draftを解除し再照合", kind="draft")
        self.record.update(draft=True, ready=False, next=[draft_note])
        self.assertEqual(self.result()["pulls"][0]["next"], [draft_note])

        # Non-False ready (None) ignores record["next"].
        self.setUp()
        self.record.update(ready=None, review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                           next=[specific_review])
        self.assertEqual(self.result()["pulls"][0]["next"], [dict(who="独立査読者", resume="現行版の独立査読を完了")])

        # Standalone kind="checks" suppresses generic check wait only.
        self.setUp()
        typed_checks = dict(who="codex", do="失敗した試験を修正", resume="現行版で全IDが成功", kind="checks")
        self.record.update(ready=False, checks=[dict(state="failed", ci=dict(state="failed"))], next=[typed_checks])
        self.assertEqual(self.result()["pulls"][0]["next"], [typed_checks])

        # Standalone kind="reject" suppresses generic rejection wait only.
        self.setUp()
        typed_reject = dict(who="codex", do="未解決の指摘 1件を修正または反証", resume="再判定", kind="reject")
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[], writers_complete=True, unresolved=[dict(text="bug")]),
            next=[typed_reject],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [typed_reject])

    def test_distinct_actions_and_partial_and_invalid_required_checks(self):
        # One row counts as one check (name wins over suite).
        for partial in (
            dict(checks=[dict(name="design", state="passed", ci=dict(state="passed"))]),
            dict(checks=[dict(suite="design", state="passed", ci=dict(state="passed"))]),
            dict(checks=[dict(name="design", suite="regression", state="passed", ci=dict(state="passed"))]),
            dict(checks=[dict(state="passed", ci=dict(state="passed"))], checks_complete=False),
            dict(checks=[dict(state="passed", ci=dict(state="passed"))], missing_checks=["regression"]),
            dict(checks=[dict(name="test_a.py", state="passed", ci=dict(state="passed"))],
                 required_checks=["test_a.py", "test_b.py"]),
        ):
            with self.subTest(partial=partial):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                    **partial,
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertIn(dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"), row["next"])
                self.assertIn(dict(who="独立査読者", resume="現行版の独立査読を完了"), row["next"])

        # Explicit required_checks=["design"] permits a design-only passing report.
        self.setUp()
        self.record.update(
            ready=True,
            checks=[dict(name="design", state="passed", ci=dict(state="passed"))],
            required_checks=["design"],
            checks_complete=True,
        )
        self.assertTrue(self.result()["pulls"][0]["ready"])

        # Malformed required_checks adds a shape-check wait without dropping other waits.
        for bad_req in ([{"name": "test_b.py"}], [], "design"):
            with self.subTest(bad_req=bad_req):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                    checks=[dict(name="test_a.py", state="failed", ci=dict(state="failed"))],
                    required_checks=bad_req,
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertIn(dict(who="独立査読者", resume="現行版の独立査読を完了"), row["next"])
                self.assertIn(dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"), row["next"])
                self.assertIn(dict(who="進行役", resume="検査の記録の形を確認"), row["next"])

    def test_check_state_ci_state_partial_failure_and_tree_format(self):
        for ci_state in ("passed", "not_in_workflow", "not_triggered", "wrong_environment"):
            with self.subTest(allowed_ci_state=ci_state):
                self.setUp()
                self.record.update(checks=[dict(state="passed", ci=dict(state=ci_state))])
                row = self.result()["pulls"][0]
                self.assertTrue(row["ready"])
                self.assertNotIn("検査担当", str(row["next"]))

        for label, updates in (
            ("row_failed_ci_passed", dict(checks=[dict(state="failed", ci=dict(state="passed"))])),
            ("row_passed_ci_failed", dict(checks=[dict(state="passed", ci=dict(state="failed"))])),
            ("one_of_two_failed", dict(checks=[
                dict(name="design", state="passed", ci=dict(state="passed")),
                dict(name="regression", state="failed", ci=dict(state="failed")),
            ])),
            ("tree_39", dict(tree="c" * 39)),
            ("tree_41", dict(tree="c" * 41)),
            ("tree_upper", dict(tree="C" * 40)),
        ):
            with self.subTest(case=label):
                self.setUp()
                self.record.update(ready=False, **updates)
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認")])

    def test_boundaries_for_dedup_unreadable_records_and_required_checks(self):
        # (a) do == resume (including whitespace/newline differences) deduplicates to one wait.
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            next=[
                dict(who="独立査読者", do="現行版の独立査読を完了", resume="現行版の独立査読を完了"),
                dict(who="進行役", do="a\nb", resume="a b"),
                dict(who="進行役", do="  a b  ", resume="a\nb"),
            ],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
            dict(who="進行役", do="a\nb", resume="a b"),
        ])

        # (b) Non-string kind does not crash or suppress generic waits.
        for bad_kind in (["review"], 123, None):
            with self.subTest(bad_kind=bad_kind):
                self.setUp()
                item = dict(who="claude", do="独立に判定", resume="対象SHA付きの合格", kind=bad_kind)
                self.record.update(
                    ready=False,
                    review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                    next=[item],
                )
                self.assertEqual(self.result()["pulls"][0]["next"], [
                    dict(who="独立査読者", resume="現行版の独立査読を完了"),
                    item,
                ])

        # (c) Falsy ready values other than False do not import report["next"].
        for flag in (0, ""):
            with self.subTest(ready_flag=flag):
                self.setUp()
                item = dict(who="claude", do="独立に判定", resume="対象SHA付きの合格", kind="review")
                self.record.update(
                    ready=flag,
                    review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
                    next=[item],
                )
                self.assertEqual(self.result()["pulls"][0]["next"], [
                    dict(who="独立査読者", resume="現行版の独立査読を完了"),
                ])

        # (d) Unreadable verdict record handling vs real rejections/findings.
        unreadable = dict(state="unreadable")
        # d1: pr_check shape (unreadable_record + review next) emits no writer rejection wait.
        self.setUp()
        rec_wait = dict(who="進行役", do="読めない判定の記録 1件を発行元で確認", resume="記録を修正", kind="unreadable_record")
        rev_wait = dict(who="claude", do="現行版を独立に判定", resume="合格", kind="review")
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable], writers_complete=True,
                        unresolved=[dict(severity="High", text="判定の記録を読めない")]),
            next=[rec_wait, rev_wait],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [rec_wait, rev_wait])

        # d2: Legacy shape (no kind) adds reviewer wait + facilitator record wait, not writer wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable], writers_complete=True,
                        unresolved=[dict(severity="High", text="判定の記録を読めない")]),
            next=[],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
            dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
        ])

        # d2b: Order check (kind="record") must NOT suppress unreadable verdict check (Low 2).
        self.setUp()
        order_wait = dict(who="進行役", do="食い違う記録の順番を発行元で確認", resume="at", kind="record")
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable], writers_complete=True,
                        unresolved=[dict(severity="High", text="判定の記録を読めない")]),
            next=[order_wait, rev_wait],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
            order_wait,
            rev_wait,
        ])

        # d2c: Unreadable record with empty unresolved list and rejected state stays a rejection wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable], writers_complete=True, unresolved=[]),
            next=[],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
            dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
        ])

        # d3: Missing review with 0 unreadable and 0 unresolved is not treated as unreadable_only.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
        ])

        # d4: Unreadable + real finding -> writer rejection wait + facilitator record wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable], writers_complete=True,
                        unresolved=[dict(severity="High", text="unreadable"), dict(severity="High", text="bug")]),
            next=[],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
            dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
        ])

        # d5: Unreadable + valid reject record -> writer rejection wait + facilitator record wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[unreadable, dict(state="valid", result="reject", head=HEAD)],
                        writers_complete=True, unresolved=[dict(severity="High", text="unreadable")]),
            next=[],
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
            dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
        ])

        # d6: Unreadable + matching-base evidence reject -> writer wait; stale-base evidence -> non-finding only.
        for ev_base, expects_writer in ((BASE, True), ("e" * 40, False)):
            with self.subTest(ev_base=ev_base):
                self.setUp()
                self.rule["evidence"] = dict(base=ev_base, result="reject")
                self.record.update(
                    ready=False,
                    review=dict(state="rejected", records=[unreadable], writers_complete=True,
                                unresolved=[dict(severity="High", text="unreadable")]),
                    next=[],
                )
                waits = self.result()["pulls"][0]["next"]
                if expects_writer:
                    self.assertEqual(waits, [
                        dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
                        dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
                    ])
                else:
                    self.assertEqual(waits, [
                        dict(who="独立査読者", resume="現行版の独立査読を完了"),
                        dict(who="進行役", resume="読めない判定の記録を発行元で確認"),
                    ])

        # d7: Non-list unresolved with 0 unreadable records still holds cleanly without crashing.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved="bad"),
        )
        self.assertEqual(self.result()["pulls"][0]["next"], [
            dict(who="独立査読者", resume="現行版の独立査読を完了"),
        ])

        # (e) check_name priority (name before suite), blank fallback, and whitespace stripping.
        for check, req in (
            (dict(name="design", suite="other", state="passed", ci=dict(state="passed")), ["design"]),
            (dict(name="  ", suite="design", state="passed", ci=dict(state="passed")), ["design"]),
            (dict(name=" design ", state="passed", ci=dict(state="passed")), [" design "]),
        ):
            with self.subTest(check=check, req=req):
                self.setUp()
                self.record.update(checks=[check], required_checks=req)
                self.assertTrue(self.result()["pulls"][0]["ready"])

        # (f) required_checks boundaries (non-current base, whitespace/None, malformed + default design/regression).
        self.setUp()
        self.record.update(base="e" * 40, required_checks="design")
        self.assertNotIn("検査の記録の形を確認", str(self.result()["pulls"][0]["next"]))

        for bad_req in (["design", "   "], None, "design"):
            with self.subTest(bad_req=bad_req):
                self.setUp()
                self.record.update(checks=[dict(name="other", state="passed", ci=dict(state="passed"))],
                                   required_checks=bad_req)
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="進行役", resume="検査の記録の形を確認")])

        # Malformed required_checks keeps the default design/regression completeness check.
        self.setUp()
        self.record.update(checks=[dict(name="design", state="passed", ci=dict(state="passed"))],
                           required_checks="design")
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual(row["next"], [
            dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"),
            dict(who="進行役", resume="検査の記録の形を確認"),
        ])

        # Empty missing_checks and checks_complete=True stay ready.
        self.setUp()
        self.record.update(checks=[dict(name="other", state="passed", ci=dict(state="passed"))],
                           checks_complete=True, missing_checks=[])
        self.assertTrue(self.result()["pulls"][0]["ready"])

    def test_unavailable_github_reviews_and_partial_checks_with_same_kind(self):
        gh_missing = dict(severity="High", text=feed.GITHUB_REVIEWS_UNAVAILABLE)
        gh_wait = dict(who="進行役", do="GitHubのレビューを再取得", resume="一覧と未解決会話数", kind="github_reviews")
        rev_wait = dict(who="claude", do="現行版を独立に判定", resume="合格", kind="review")
        unr_wait = dict(who="進行役", do="読めない判定の記録 1件を発行元で確認", resume="記録を修正", kind="unreadable_record")

        # (a) No external verdict, (b) valid external pass, (c) unreadable external record -> no writer wait.
        for label, records, next_rows, expect_who in (
            ("no_verdict_typed", [], [gh_wait, rev_wait], ["進行役", "claude"]),
            ("no_verdict_untyped", [], [], ["独立査読者", "進行役"]),
            ("valid_pass_typed", [dict(state="valid", result="pass", head=HEAD)], [gh_wait, rev_wait], ["進行役", "claude"]),
            ("unreadable_typed", [dict(state="unreadable")], [unr_wait, gh_wait, rev_wait], ["進行役", "進行役", "claude"]),
        ):
            with self.subTest(case=label):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state="rejected", records=records, writers_complete=True,
                                unresolved=([dict(severity="High", text="unreadable")] if records and records[0]["state"] == "unreadable" else []) + [gh_missing]),
                    next=next_rows,
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual([w["who"] for w in row["next"]], expect_who)
                self.assertNotIn("作成側", str(row["next"]))
                self.assertNotIn("未解決の指摘", str(row["next"]))

        # (a2) Passing external record + unavailable GitHub reviews (untyped): only moderator re-fetch wait.
        for state in ("unavailable", "rejected"):
            with self.subTest(case=f"valid_pass_untyped_{state}"):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state=state, records=[dict(state="valid", result="pass", head=HEAD)],
                                writers_complete=True, unresolved=[gh_missing]),
                    next=[],
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual(row["next"], [dict(who="進行役", resume="GitHubのレビューを再取得")])

        # L1: withdrawn evidence or missing/expired/stale/withdrawn/writers_unknown state keeps reviewer wait.
        for state in ("missing", "expired", "stale", "withdrawn", "writers_unknown"):
            with self.subTest(case=f"l1_state_{state}"):
                self.setUp()
                self.record.update(
                    ready=False,
                    review=dict(state=state, records=[dict(state="valid", result="pass", head=HEAD)],
                                writers_complete=True, unresolved=[gh_missing]),
                    next=[],
                )
                row = self.result()["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual([w["who"] for w in row["next"]], ["独立査読者", "進行役"])

        self.setUp()
        self.policy["rules"][0]["evidence"] = dict(base=BASE, result="withdrawn", source="wd/1")
        self.record.update(
            ready=False,
            review=dict(state="unavailable", records=[dict(state="valid", result="pass", head=HEAD)],
                        writers_complete=True, unresolved=[gh_missing]),
            next=[],
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual([w["who"] for w in row["next"]], ["独立査読者", "進行役"])

        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="unavailable", records=[dict(state="valid", result="pass", head=HEAD)],
                        writers_complete=False, unresolved=[gh_missing]),
            next=[],
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual([w["who"] for w in row["next"]], ["独立査読者", "進行役"])

        # M1 / L1: explicit error report never stamps a new ready_since_ms, preserves valid prior timing,
        # and emits only the moderator re-fetch wait (no redundant reviewer or check waits).
        self.setUp()
        err_report = dict(status="error", repository=REPO, reason="cannot read main workflow tree", pulls=[])
        ordered_err = feed.order(self.snapshot, self.policy, err_report, contains=lambda a, b: False)
        self.assertFalse(ordered_err["pulls"][0]["ready"])
        self.assertEqual(ordered_err["pulls"][0]["review"], "未確認")
        self.assertEqual(ordered_err["pulls"][0]["ci"], "未確認")
        self.assertEqual(ordered_err["pulls"][0]["next"], [
            dict(who="進行役", resume="共通の照合報告を再取得（cannot read main workflow tree）"),
        ])
        self.assertEqual(feed.timing(REPO, ordered_err, err_report, {}, 2000), {})
        prior_t = dict(repo=REPO, observed_ms=1000, report_ms=1000,
                       history=[dict(version=dict(pr=1, base=BASE, head=HEAD, tree=TREE), at=1000)],
                       current={"1": dict(version=dict(pr=1, base=BASE, head=HEAD, tree=TREE), at=1000)})
        kept_t = feed.timing(REPO, ordered_err, err_report, prior_t, 2000)
        self.assertEqual(kept_t, prior_t)
        self.assertEqual(ordered_err["timing_status"], "未確認")
        self.assertEqual(ordered_err["pulls"][0]["ready_since_ms"], "不明")

        # L1: blank reason drops parenthetical; policy evidence reject/withdrawn remain visible.
        self.setUp()
        err_blank = dict(status="error", repository=REPO, reason="", pulls=[])
        self.assertEqual(
            feed.order(self.snapshot, self.policy, err_blank, contains=lambda a, b: False)["pulls"][0]["next"],
            [dict(who="進行役", resume="共通の照合報告を再取得")],
        )
        for ev_result, want_who in (("reject", ["作成側", "進行役"]), ("withdrawn", ["独立査読者", "進行役"])):
            with self.subTest(err_evidence=ev_result):
                self.setUp()
                self.policy["rules"][0]["evidence"] = dict(base=BASE, result=ev_result, source="ev/1")
                row = feed.order(self.snapshot, self.policy, err_report, contains=lambda a, b: False)["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual([w["who"] for w in row["next"]], want_who)

        # L4: hostile error report containing taken_at, base, and a ready PR row is still rejected as not current.
        self.setUp()
        hostile_err = dict(status="error", repository=REPO, reason="boom",
                           taken_at=TIME, base=BASE, pulls=[dict(self.record)])
        row_h = feed.order(self.snapshot, self.policy, hostile_err, contains=lambda a, b: False)["pulls"][0]
        self.assertFalse(row_h["checked"])
        self.assertFalse(row_h["ready"])
        self.assertEqual(row_h["review"], "未確認")
        self.assertEqual(row_h["ci"], "未確認")
        self.assertEqual(row_h["next"], [dict(who="進行役", resume="共通の照合報告を再取得（boom）")])

        # L4: review.state="pass" with gh_missing flips decision to UNKNOWN and suppresses reviewer wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="pass", records=[dict(state="valid", result="pass", head=HEAD)],
                        writers_complete=True, unresolved=[gh_missing]),
            next=[],
        )
        row_u = self.result()["pulls"][0]
        self.assertFalse(row_u["ready"])
        self.assertEqual(row_u["review"], "未確認")
        self.assertEqual(row_u["next"], [dict(who="進行役", resume="GitHubのレビューを再取得")])

        # (d) Real finding + unavailable GitHub reviews -> both writer wait and GitHub re-fetch wait remain.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="rejected", records=[], writers_complete=True,
                        unresolved=[gh_missing, dict(severity="High", text="bug")]),
            next=[],
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertEqual(row["next"], [
            dict(who="作成側", resume="差戻し・未解決の指摘を解消し現行版で再査読に合格"),
            dict(who="進行役", resume="GitHubのレビューを再取得"),
        ])

        # (e) Partial required checks keep generic check wait even when next contains kind="checks".
        self.setUp()
        fix_design = dict(who="codex", do="失敗した design を修正", resume="成功", kind="checks")
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            checks=[dict(name="design", state="failed", ci=dict(state="failed"))],
            required_checks=["design", "regression"],
            next=[fix_design, rev_wait],
        )
        row = self.result()["pulls"][0]
        self.assertFalse(row["ready"])
        self.assertIn(dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"), row["next"])
        self.assertIn(fix_design, row["next"])
        self.assertIn(rev_wait, row["next"])

        # Control: full required checks with one failed row and kind="checks" suppresses generic check wait.
        self.setUp()
        self.record.update(
            ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            checks=[dict(name="design", state="passed", ci=dict(state="passed")),
                    dict(name="regression", state="failed", ci=dict(state="failed"))],
            required_checks=["design", "regression"],
            next=[dict(who="codex", do="失敗した試験を修正", resume="成功", kind="checks"), rev_wait],
        )
        row = self.result()["pulls"][0]
        self.assertNotIn("検査担当", str(row["next"]))

    def test_end_to_end_pr_check_to_intake_and_current_state(self):
        import sys
        import current_state
        indep = Path(__file__).resolve().parents[1] / "experiments" / "independent"
        sys.path.insert(0, str(indep))
        try:
            import pr_check
            import test_pr_check
        finally:
            sys.path.remove(str(indep))

        def run_pipe(setup_fn):
            fx = test_pr_check.Synthetic()
            fx.setUp()
            try:
                base, head, snap_extra, draft = setup_fn(fx)
                report = pr_check.inspect(fx.repo, fx.snapshot(**snap_extra))
                snap = dict(
                    repo=REPO, base=base,
                    pulls=[dict(number=1, head=head, draft=draft, branch="feat/x", target="main",
                                owner=REPO, updated=TIME)],
                )
                pol = dict(repo=REPO, rules=[dict(number=1, kind="candidate", head=head)])
                rep = dict(taken_at=TIME, base=base, pulls=report["pulls"])
                ordered = feed.order(snap, pol, rep, contains=lambda a, b: False)
                row = ordered["pulls"][0]
                page = current_state.render(dict(status="ok", integration=ordered, timing=dict(report_ms=1798862460000)))
                return report["pulls"][0], row, page
            finally:
                fx.doCleanups()

        # 1. Review only (checks passed, no verdict yet).
        pc1, row1, page1 = run_pipe(lambda fx: (fx.base, fx.one, dict(verdicts=[]), False))
        self.assertFalse(row1["ready"])
        self.assertEqual([w["kind"] for w in row1["next"]], ["review"])
        self.assertNotIn("独立査読者", page1)
        self.assertNotIn("検査担当", page1)

        # 2. Reject + failed CI.
        pc2, row2, page2 = run_pipe(lambda fx: (
            fx.base, fx.one,
            dict(runs=[fx.run_row(exit=1, events=[[i, "fail" if n == 0 else "pass"]
                                                  for n, i in enumerate(test_pr_check.IDS)])],
                 verdicts=[fx.verdict(result="reject", findings=[dict(severity="High", text="bug")])]),
            False,
        ))
        self.assertFalse(row2["ready"])
        self.assertEqual([w["kind"] for w in row2["next"]], ["reject", "checks", "review"])
        self.assertIn("失敗した試験を修正", page2)
        self.assertNotIn("差戻し・未解決の指摘を解消", page2)
        self.assertNotIn("独立査読者", page2)

        # 3. Unavailable GitHub reviews (no verdict, valid pass, unreadable record).
        for label, verdicts_fn, expect_kinds in (
            ("none", lambda fx: [], ["github_reviews", "review"]),
            ("pass", lambda fx: [fx.verdict()], ["github_reviews", "review"]),
            ("unreadable", lambda fx: [None], ["unreadable_record", "github_reviews", "review"]),
        ):
            with self.subTest(github_missing=label):
                _, row3, page3 = run_pipe(lambda fx, vf=verdicts_fn: (
                    fx.base, fx.one,
                    dict(pulls=[fx.pull(reviews=None)], verdicts=vf(fx)),
                    False,
                ))
                self.assertFalse(row3["ready"])
                self.assertEqual([w["kind"] for w in row3["next"]], expect_kinds)
                self.assertIn("GitHubのレビューを再取得", page3)
                self.assertNotIn("未解決の指摘", page3)
                self.assertNotIn("作成側", page3)

        # 4. Real Git conflict + failed CI.
        def setup_conflict(fx):
            new_base = fx.branch(fx.base, {"app/core.py": "def value():\n    return 99\n"})
            return new_base, fx.one, dict(
                base=new_base,
                runs=[fx.run_row(exit=1, events=[[i, "fail" if n == 0 else "pass"]
                                                 for n, i in enumerate(test_pr_check.IDS)])],
                verdicts=[],
            ), False

        _, row4, page4 = run_pipe(setup_conflict)
        self.assertFalse(row4["ready"])
        self.assertIn("conflict", [w.get("kind") for w in row4["next"]])
        self.assertIn("checks", [w.get("kind") for w in row4["next"]])
        self.assertIn("review", [w.get("kind") for w in row4["next"]])
        table_line = next(line for line in page4.splitlines() if line.startswith("| #1 |"))
        self.assertEqual(len(table_line.split(" | ")), 5)

    def test_workflow_drift_propagation_and_malformed_handling(self):
        # 1. Base drift forces ready=False even when report claims ready=True.
        self.setUp()
        self.report["workflow_drift"] = [dict(scope="base", path=".github/workflows/design.yml", reason="blob mismatch")]
        ordered = self.result()
        self.assertIn("workflow_drift", ordered)
        self.assertFalse(ordered["pulls"][0]["ready"])
        self.assertIn("ワークフロー定義が照合済みの版と不一致", str(ordered["pulls"][0]["next"]))

        # 2. Head drift for PR #2 leaves PR #1 ready and suppresses generic check wait when typed.
        self.setUp()
        head2 = "d" * 40
        self.snapshot["pulls"].append(dict(self.snapshot["pulls"][0], number=2, head=head2))
        self.policy["rules"].append(dict(number=2, head=head2, kind="candidate"))
        drift_wait = dict(who="進行役", do="ワークフロー定義が照合済みの版と不一致", resume="照合版を更新", kind="workflow_drift")
        self.report["pulls"].append(dict(
            self.record, pr=2, head=head2, ready=False,
            review=dict(state="pass", writers_complete=True, unresolved=[],
                        records=[dict(state="valid", head=head2, result="pass")]),
            checks=[dict(name="design", state="missing", ci=dict(state="unavailable")),
                    dict(name="regression", state="missing", ci=dict(state="unavailable"))],
            required_checks=["design", "regression"],
            next=[drift_wait],
        ))
        self.report["workflow_drift"] = [dict(scope="head", pr=2, path=".github/ci.py", reason="blob mismatch")]
        ordered = self.result()
        self.assertTrue(ordered["pulls"][0]["ready"])
        self.assertFalse(ordered["pulls"][1]["ready"])
        self.assertEqual(ordered["pulls"][1]["next"], [drift_wait])

        # 3. Malformed workflow_drift (null, empty str, wrong types, bad items) fails closed across all PRs.
        for bad in (None, "", 123, True, "oops", ["bad"], [dict(scope="base")],
                    [dict(path=None, reason="x")],
                    [dict(scope="head", pr=True, path="a", reason="b")],
                    [dict(scope="head", path=".github/ci.py", reason="x")]):
            with self.subTest(bad=bad):
                self.setUp()
                self.report["workflow_drift"] = bad
                ordered = self.result()
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertEqual(ordered["workflow_drift"][0]["path"], ".github/workflows")

        # 3b. Wrong-kind payload (e.g. issue_intake checkpoint JSON) passed as --report fails closed.
        self.setUp()
        self.report = dict(status="ok", detected=[], watch_args=[], integration=dict(pulls=[]))
        ordered = self.result()
        self.assertFalse(ordered["pulls"][0]["ready"])
        self.assertEqual(ordered["pulls"][0]["checked"], False)

        # 4. Empty workflow_drift is omitted from order() output for backward compatibility.
        self.setUp()
        self.report["workflow_drift"] = []
        self.assertNotIn("workflow_drift", self.result())

        # 5. Stale report (report.base != snapshot.base) ignores report workflow_drift (L8).
        self.setUp()
        self.report["base"] = "f" * 40
        self.report["workflow_drift"] = [dict(scope="base", path=".github/workflows/design.yml", reason="blob mismatch")]
        self.assertNotIn("workflow_drift", self.result())

        # 6. kind="workflow_drift" without matching pr_drift does NOT suppress generic check wait (L8).
        self.setUp()
        drift_only_note = dict(who="進行役", do="ワークフロー定義が照合済みの版と不一致", resume="照合版を更新", kind="workflow_drift")
        self.record.update(
            ready=False,
            checks=[dict(name="design", state="failed", ci=dict(state="failed"))],
            required_checks=["design"],
            next=[drift_only_note],
        )
        row = self.result()["pulls"][0]
        self.assertIn(dict(who="検査担当", resume="現行の基準・対象・予定ツリーで独立検査の判定を確認"), row["next"])


if __name__ == "__main__":
    unittest.main()
