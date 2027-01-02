"""One PR from waiting CI to receipt, and the refusals. Synthetic responses from the existing fixtures."""
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pr_flow as flow
import test_progress_sync as progress
from test_development import receipts
from test_merge_evidence import BASE, HEAD, MERGE, REPO, TREE


class Flow(unittest.TestCase):
    def setUp(self):
        self.host = progress.Progress()
        self.host.setUp()
        self.addCleanup(self.host.doCleanups)
        self.host.renumber_pr()  # Issue #1 already uses number 1.
        self.api = self.host.api
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def verdict(self, **changes):
        return dict(repository=REPO, pr=11, id="review-1", kind="external", source="example/original/1",
                    at="2025-01-01T00:00:01Z", verified=True, independent=True, mission="red-team",
                    result="pass", family="gemini", base=BASE, head=HEAD, tree=TREE, writers=["gpt"],
                    writers_complete=True, component="component/1", composition="composition/1",
                    expires="2100-01-01T00:00:00Z", findings=[]) | changes

    def step(self, read=None, directory=None):
        return flow.next_step(REPO, 11, BASE, HEAD, directory or self.directory, read or self.host.read)

    def journal(self):
        path = self.directory / "11.jsonl"
        return path.read_bytes() if path.exists() else b""

    def ci(self, status, conclusion):
        for row in (self.api["actions/runs/1"], self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"]
                    ["check_runs"][0], self.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]):
            row.update(status=status, conclusion=conclusion)

    def merge(self):
        self.host.merge()
        self.api["git/ref/heads/main"] = {"object": {"sha": MERGE}}

    def test_from_waiting_ci_to_receipt_and_the_next_task(self):
        self.ci("in_progress", None)
        self.assertEqual(self.step()["action"], "wait_ci")
        self.ci("completed", "success")
        self.assertEqual(self.step()["action"], "independent_review")
        flow.record(self.directory, self.verdict())
        flow.record(self.directory, self.verdict())  # A resend adds nothing.
        self.assertEqual(self.journal().count(b"\n"), 2)
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))
        self.merge()
        self.host.runs[0].update(status="queued", conclusion=None)
        self.assertEqual(self.step()["action"], "wait_main_ci")
        self.host.runs[0].update(status="completed", conclusion="failure")
        self.host.jobs[0]["conclusion"] = "failure"
        self.assertEqual(self.step()["action"], "investigate_main_ci")
        self.host.runs[0]["conclusion"] = self.host.jobs[0]["conclusion"] = "success"
        done = self.step()
        self.assertEqual((done["action"], done["merge"]), ("receive", MERGE))
        given = dict(ref="example/receipt/1", recipient="owner", verified=True)
        self.host.links["A"] = flow.receipt(done, self.host.link, given, self.host.host["orders"]["A"]["run"])
        report = self.host.refresh()
        self.assertEqual(report["states"], {"A": "received"})
        self.assertEqual(report["roadmap"]["assigned"], {"ag": "B"})

    def test_existing_gate_refuses_what_the_entry_records(self):
        finding = dict(severity="Medium", title="synthetic")
        for changes, action, why in (
                (dict(writers=["ag"]), "independent_review", "no current"),
                (dict(writers=["gemini"]), "independent_review", "no current"),
                (dict(family="gpt"), "independent_review", "no current"),
                (dict(family="unheard"), "independent_review", "no current"),
                (dict(writers=["unheard"]), "hold", "incomplete writer"),
                (dict(tree="e"*40), "independent_review", "no current"),
                (dict(head="e"*40), "hold", "incomplete writer"),
                (dict(base="e"*40), "independent_review", "no current"),
                (dict(expires="2025-01-02T00:00:00Z"), "independent_review", "no current"),
                (dict(findings=[finding]), "hold", "unresolved"),
                (dict(result="reject"), "hold", "unresolved")):
            with self.subTest(changes=changes), TemporaryDirectory() as tmp:
                flow.record(Path(tmp), self.verdict(**changes))
                held = self.step(directory=Path(tmp))
                self.assertEqual(held["action"], action)
                self.assertIn(why, held["reason"])

    def test_findings_and_severity_are_copied_unchanged(self):
        findings = [dict(severity="Low", title="a"), dict(severity="Critical", title="b", state="open")]
        flow.record(self.directory, self.verdict(findings=findings))
        self.assertEqual(json.loads(self.journal().splitlines()[1])["findings"], findings)

    def test_an_objection_is_recorded_whatever_else_is_missing(self):
        serious = dict(findings=[dict(severity="High", title="synthetic")])
        short = {k: v for k, v in self.verdict().items() if k in flow.OBJECTION}
        objections = [short | dict(result="reject")]
        for base in (dict(result="reject"), serious):
            objections += [self.verdict(**base, **changes) for changes in (
                {}, dict(verified=False), dict(writers_complete=False), dict(writers=["gpt", "gemini"]),
                dict(writers=[]), dict(component=" ", composition=None, expires="", mission=""))]
        for number, objection in enumerate(objections):
            for passed_first in (True, False):
                with self.subTest(number=number, passed_first=passed_first), TemporaryDirectory() as tmp:
                    if passed_first:
                        flow.record(Path(tmp), self.verdict())
                        self.assertEqual(self.step(directory=Path(tmp))["action"], "merge_evidence")
                    flow.record(Path(tmp), objection | dict(id="objection", family="claude"))
                    self.assertEqual(self.step(directory=Path(tmp))["action"], "hold")
                    row = json.loads((Path(tmp) / "11.jsonl").read_bytes().splitlines()[-1])
                    self.assertEqual({k: row[k] for k in objection if k not in ("id", "family")},
                                     {k: v for k, v in objection.items() if k not in ("id", "family")})

    def test_an_unconfirmed_objection_does_not_block_a_later_pass_of_the_same_family(self):
        for changes in (dict(verified=False), dict(writers_complete=False)):
            with self.subTest(changes=changes), TemporaryDirectory() as tmp:
                flow.record(Path(tmp), self.verdict(result="reject", **changes))
                self.assertEqual(self.step(directory=Path(tmp))["action"], "hold")
                flow.record(Path(tmp), self.verdict(id="review-2", at="2025-01-01T00:00:02Z"))
                self.assertEqual(self.step(directory=Path(tmp))["action"], "merge_evidence")

    def test_incomplete_or_conflicting_verdicts_leave_the_journal_alone(self):
        bad = [{k: v for k, v in self.verdict().items() if k != key} for key in flow.VERDICT]
        bad += [self.verdict(**changes) for changes in (
            dict(issues=[]), dict(kind="check"), dict(result="withdrawn"), dict(writers=[]), dict(writers="gpt"),
            dict(component=" "), dict(composition=None), dict(expires="2100-01-01T00:00:00"),
            dict(mission=""), dict(repository=""), dict(findings={}), dict(findings=[{}]),
            dict(findings=[dict(severity=" ")]), dict(at="2100-01-01T00:00:00Z"), dict(tree=None),
            dict(source=""), dict(independent="yes"), dict(verified=False), dict(writers_complete=False),
            dict(findings=["text"]), dict(verified=False, findings=[dict(severity=" low ", title="a")]),
            dict(verified=False, findings=[dict(severity="High", title="a", state="resolved")]))]
        bad += [{k: v for k, v in self.verdict(result="reject").items() if k != key} for key in flow.OBJECTION]
        bad.append(self.verdict(result="reject", note="extra"))
        for verdict in bad:
            with self.subTest(verdict=verdict), self.assertRaises((ValueError, KeyError, TypeError)):
                flow.record(self.directory, verdict)
        self.assertEqual(list(self.directory.iterdir()), [])  # An empty journal would turn next into a hold.
        for why, verdict in (("unknown fields: tree", {k: v for k, v in self.verdict().items() if k != "tree"}),
                             ("review_records.py", self.verdict(result="resolved"))):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                flow.record(self.directory, verdict)
        flow.record(self.directory, self.verdict())
        before = self.journal()
        for why, changes in (("conflicting id", dict(result="reject")),
                             ("unsettle", dict(id="2", writers=["gpt", "claude"])),
                             ("confirm the original", dict(id="2", writers_complete=False)),
                             ("confirm the original", dict(id="2", verified=False))):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, why):
                flow.record(self.directory, self.verdict(**changes))
            self.assertEqual(self.journal(), before)
        self.assertEqual(self.step()["action"], "merge_evidence")

    def test_the_check_and_both_lines_share_one_lock(self):
        with patch.object(flow.records, "journal", wraps=flow.records.journal) as opened:
            flow.record(self.directory, self.verdict())
        self.assertEqual((opened.call_count, self.journal().count(b"\n")), (1, 2))

    def test_failures_name_the_exact_attempt_for_investigation(self):
        self.ci("completed", "failure")
        self.assertEqual(self.step()["incidents"], [dict(repository=REPO, number=11, base=BASE, head=HEAD,
                                                         workflow="design", job=1)])
        self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"].update(
            total_count=1, check_runs=self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"]
            ["check_runs"][1:])
        self.api["actions/runs/1"]["conclusion"] = "startup_failure"
        self.api["actions/runs/1/attempts/1/jobs?per_page=100"].update(total_count=0, jobs=[])
        self.assertEqual(self.step()["incidents"], [dict(repository=REPO, number=11, base=BASE, head=HEAD,
                                                         workflow="design", run=1, attempt=1)])

    def test_unconfirmed_versions_hold_with_a_reason(self):
        for changes, why in ((dict(draft=True), "draft"), (dict(head=dict(sha=TREE)), "differs"),
                             (dict(base=dict(self.host.pr["base"], sha=TREE)), "differs"),
                             (dict(state="closed", merged=False), "without merge")):
            self.api["git/ref/heads/main"] = {"object": {"sha": BASE}}
            with self.subTest(why=why), patch.dict(self.host.pr, changes):
                held = self.step()
                self.assertEqual(held["action"], "hold")
                self.assertIn(why, held["reason"])
        self.merge()
        with patch.dict(self.host.pr["base"], ref="topic"):
            self.assertIn("differs", self.step()["reason"])
        self.host.pr.update(state="open", merged=False)
        # The head can move and return between reads, so the compared version must be the requested one.
        for version in (dict(base=BASE, head=TREE), dict(base=TREE, head=HEAD)):
            with patch.object(flow.gate, "verify", return_value=version):
                self.assertIn("differs", self.step()["reason"])
        del self.api["actions/runs/1"]
        self.assertEqual(self.step()["reason"], "cannot confirm required CI")

    def test_a_change_during_observation_holds(self):
        flow.record(self.directory, self.verdict())

        def moving(trigger, **changes):
            def read(path):
                if path.endswith(trigger):
                    self.host.pr.update(changes)
                return self.host.read(path)
            return read

        with patch.dict(self.host.pr):
            # The last observation before the final reread is the review comparison.
            held = self.step(moving(f"compare/{BASE}...{HEAD}", head=dict(sha=TREE)))
            self.assertEqual(held["action"], "hold")
        for changes in (dict(state="closed"), dict(draft=True), dict(merged=True), dict(merge_commit_sha=TREE)):
            def verified(*_):
                self.host.pr.update(changes)  # After the last read of the review comparison.
                return dict(base=BASE, head=HEAD)
            with self.subTest(changes=changes), patch.dict(self.host.pr), \
                    patch.object(flow.gate, "verify", side_effect=verified):
                self.assertEqual(self.step()["reason"], "PR changed during observation")
        self.merge()
        held = self.step(moving(self.host.main_query, merge_commit_sha=TREE))
        self.assertEqual((held["action"], held["reason"]), ("hold", "PR changed during observation"))

    def test_main_advancing_during_final_pr_or_journal_holds(self):
        v = self.verdict()
        flow.record(self.directory, v)
        new_main = BASE[:-1] + "e"
        main_url = f"repos/{REPO}/git/ref/heads/main"
        pr_url = f"repos/{REPO}/pulls/11"

        # (1) Happy path: 23 calls total, no external read after verify's final main read,
        # and order is final PR read -> final main read -> local journal check.
        urls, events = [], []
        orig_vjm = flow.records.verify_journal_markdown

        def track(url):
            urls.append(url)
            events.append(url)
            return self.host.read(url)

        def wrap_vjm(*args, **kwargs):
            events.append("verify_journal_markdown")
            return orig_vjm(*args, **kwargs)

        with patch.object(flow.gate.records, "verify_journal_markdown", side_effect=wrap_vjm):
            ready = self.step(track)
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))
        self.assertEqual(len(urls), 23)
        self.assertEqual(urls[-2:], [pr_url, main_url])
        self.assertEqual(events[-4:], [pr_url, main_url, "verify_journal_markdown", "verify_journal_markdown"])

        # (2) Medium 1: main advancing during verify's final PR read holds.
        with self.subTest(point="final_pr"), patch.dict(self.api):
            runs_list_count = 0
            armed = False
            fired = False

            def read(url):
                nonlocal runs_list_count, armed, fired
                if "actions/runs?event=pull_request" in url:
                    runs_list_count += 1
                    if runs_list_count == 4:
                        armed = True
                if armed and url.endswith("pulls/11"):
                    self.api["git/ref/heads/main"] = {"object": {"sha": new_main}}
                    armed = False
                    fired = True
                return self.host.read(url)

            held = self.step(read)
            self.assertTrue(fired)
            self.assertEqual((held["action"], held["reason"]), ("hold", "main moved during verification"))

        # (3) PR changing before verify starts is caught by verify's final PR read with no extra read.
        new_merge = "f" * 40
        with self.subTest(point="pr_changed_without_extra_read"), patch.dict(self.host.pr), patch.dict(self.api):
            self.api[f"commits/{new_merge}"] = self.api[f"commits/{MERGE}"]
            moved_calls = []
            changed = False

            def read_changed(url):
                nonlocal changed
                moved_calls.append(url)
                if not changed and "actions/runs?event=pull_request" in url:
                    changed = True
                elif changed and len(moved_calls) == 11 and url.endswith("pulls/11"):
                    self.host.pr["merge_commit_sha"] = new_merge
                return self.host.read(url)

            held = self.step(read_changed)
            self.assertEqual((held["action"], held["reason"]), ("hold", "PR changed during observation"))
            self.assertEqual(moved_calls[-2:], [pr_url, main_url])

        # (4) Medium 2: review withdrawn during verify's final main read holds as independent_review.
        saved = json.loads(self.journal().splitlines()[1])
        with self.subTest(point="withdraw_on_final_main"), patch.dict(self.api):
            main_reads = 0

            def withdraw(url):
                nonlocal main_reads
                if url.endswith("git/ref/heads/main"):
                    main_reads += 1
                    if main_reads == 2:
                        flow.records.append(
                            self.directory, 11,
                            saved | dict(id="wd-flow", result="withdrawn", withdraws="review-1",
                                         at="2025-01-01T00:00:02Z"),
                        )
                return self.host.read(url)

            held = self.step(withdraw)
            self.assertEqual(main_reads, 2)
            self.assertEqual((held["action"], held["reason"]),
                             ("independent_review", "no current independent integration review"))

    def test_receipt_needs_the_passed_main_ci_and_the_confirmed_receiver(self):
        self.merge()
        done, link = self.step(), self.host.link
        given = dict(ref="example/receipt/1", recipient="owner", verified=True)
        for step, row, value in (
                (dict(done, action="wait_main_ci"), link, given),
                (done, dict(link, head=BASE), given), (done, dict(link, number=2), given),
                (done, dict(link, repo="other/owner"), given),
                (done, link, dict(given, recipient="other")), (done, link, dict(given, verified=False)),
                (done, link, dict(given, ref=" ")), (done, link, dict(ref="x", recipient="owner")),
                (done, link, dict(given, revoked=True)), (done, link, dict(given, note="extra"))):
            with self.subTest(step=step["action"], value=value), self.assertRaises(ValueError):
                flow.receipt(step, row, value, "original")
        archived = flow.receipt(done, link, given, "original")
        self.assertEqual((archived["request"], archived["base"], archived["decision"]["request"]),
                         ("original", BASE, "original"))

    def command(self, argv, value, raw=None):
        out = StringIO()
        with patch("sys.argv", ["pr_flow.py", *map(str, argv)]), patch("sys.stdout", out), \
                patch("sys.stderr", out), patch.object(flow, "pages", self.host.reader()), \
                patch("sys.stdin", SimpleNamespace(buffer=BytesIO(raw or json.dumps(value).encode()))):
            return flow.main(), out.getvalue()

    def receive(self, *, previous=None):
        paths = [self.directory / f"{name}.json" for name in ("host", "links", "previous")]
        for path, value in zip(paths, (self.host.host, self.host.links, previous)):
            path.write_text(json.dumps(value), encoding="utf-8")
        extra = [] if previous is None else ["--previous", paths[2]]
        return self.command(["receive", *paths[:2], "A", *extra],
                            dict(ref="example/receipt/1", recipient="owner", verified=True))

    def test_commands_refuse_ambiguous_input_and_hide_raw_errors(self):
        self.merge()
        self.assertEqual(self.receive()[0], 0)
        paths = [self.directory / f"{name}.json" for name in ("host", "links")]
        given = b'{"ref": "a", "ref": "b", "recipient": "owner", "verified": true}'
        double = json.dumps(self.verdict()).encode().replace(b'"id":', b'"id": "first", "id":')
        for argv, raw in ((["receive", *paths, "A"], given), (["record", self.directory], double)):
            code, out = self.command(argv, None, raw)
            self.assertEqual(code, 1)
            self.assertIn("duplicate", out)
        self.assertEqual(self.journal(), b"")
        good = dict(ref="a", recipient="owner", verified=True)
        for argv, raw in ((["receive", *paths, "secret-task"], None), (["receive", *paths, "A"], b"secret-text"),
                          (["receive", self.directory / "secret-file", paths[1], "A"], None)):
            code, out = self.command(argv, good, raw)
            self.assertEqual((code, out), (1, "hold: missing or unreadable evidence\n"))

    def test_commands_keep_the_journal_outside_the_checkout(self):
        inside = flow.ROOT / "journal"
        for argv in (["record", inside], ["next", REPO, 11, BASE, HEAD, inside]):
            code, out = self.command(argv, self.verdict())
            self.assertEqual(code, 1)
            self.assertIn("separate review directory", out)
        self.assertFalse(inside.exists())
        self.assertEqual(self.command(["record", self.directory], self.verdict())[0], 0)
        with patch.object(flow, "next_step", return_value=dict(action="wait_ci")) as asked:
            code, out = self.command(["next", REPO, 11, BASE, HEAD, self.directory], None)
        self.assertEqual((code, json.loads(out)), (0, dict(action="wait_ci")))
        asked.assert_called_once_with(REPO, 11, BASE, HEAD, self.directory)

    def test_receive_adds_the_receipt_and_recomputes_the_remaining_work(self):
        self.merge()
        for archived in ({}, dict(request=self.host.host["orders"]["A"]["run"], base=BASE)):
            with self.subTest(archived=archived), patch.dict(self.host.link, archived):
                code, out = self.receive(previous=dict(repo=REPO, pending=[11]))
                self.assertEqual(code, 0, out)
                result = json.loads(out)
                self.assertEqual(result["links"]["A"]["decision"]["commit"], MERGE)
                self.assertEqual(result["refresh"]["states"], {"A": "received"})
                self.assertEqual(result["refresh"]["remaining"], ["B", "C"])
        self.assertEqual(self.receive(previous=dict(repo="other/owner", pending=[]))[0], 1)
        paths = [self.directory / f"{name}.json" for name in ("host", "links", "previous")]
        paths[2].write_text("null", encoding="utf-8")  # Not the same as an omitted option.
        code, out = self.command(["receive", *paths[:2], "A", "--previous", paths[2]],
                                 dict(ref="example/receipt/1", recipient="owner", verified=True))
        self.assertEqual(code, 1)
        self.assertIn("previous checkpoint", out)

    def test_the_receipt_survives_later_policy_and_source_revisions(self):
        self.merge()
        self.host.links = json.loads(self.receive()[1])["links"]
        self.host.host["board"]["observed"]["issue-1"]["version"] = "v2"
        for policy in ({}, dict(return_value="revised")):
            with patch.object(flow.sync.dev, "binding", **policy) if policy else patch.dict({}):
                report = self.host.refresh()
                self.assertEqual((report["states"], report["remaining"], report["roadmap"]["assigned"]),
                                 ({"A": "received"}, ["B", "C"], {"ag": "B"}))
                self.assertIsNotNone(report["preview"])

    def test_receive_refuses_a_task_with_an_open_return_or_hold(self):
        self.merge()
        snap = self.host.host["live"]["A"]["snapshot"]
        snap.update(attempts=[], as_of=30)
        receipts(self.host.host, "scope", "spec", "red", "build", "test", "observe", "judge")
        returned = patch.dict(snap["attempts"][-1], cause="実装差")
        for name, objection in (("return", returned), ("hold", patch.dict(snap, holds={"judge": "照合中"}))):
            with self.subTest(name), objection:
                code, out = self.receive()
                self.assertEqual(code, 1, out)
                self.assertIn("task state is reopened, not received", out)
        code, out = self.receive()
        self.assertEqual(code, 0, out)

    def test_receive_never_hides_a_changed_run_or_an_earlier_decision(self):
        self.merge()
        archived = dict(request=self.host.host["orders"]["A"]["run"], base=BASE)
        link = dict(self.host.link, **archived)

        def held(why, links=None):
            with patch.dict(self.host.links, links or {"A": link}):
                code, out = self.receive()
            self.assertEqual(code, 1, out)
            self.assertIn(why, out)

        with patch.dict(self.host.host["live"]["A"], invalid_reason="withdrawn"):
            held("state is refresh")
        held("state is refresh", {"A": dict(link, run="other")})
        held("state is refresh", {"A": dict(link, base=TREE)})
        held("state is unavailable", {"A": link, "B": link})  # One PR cannot settle two tasks.
        held("no PR is bound", {"A": None})
        for kind in ("rejected", "received"):
            self.host.decide(kind)
            decision = dict(self.host.link.pop("decision"), request=link["request"])
            held(f"state is {kind}", {"A": dict(link, decision=decision)})
        with patch.object(flow.sync, "refresh", side_effect=[
                {"states": {"A": "receive"}}, {"states": {"A": "refresh"}}]):
            held("not received")

    def test_reads_use_the_existing_reader_and_every_page(self):
        with patch.object(flow.gate, "github", return_value=1) as single:
            self.assertEqual(flow.pages("x", False), 1)
        single.assert_called_once_with("x")
        with patch.object(flow.subprocess, "check_output", return_value=b"[[1], [2]]") as call:
            self.assertEqual(flow.pages("x", True), [[1], [2]])
        call.assert_called_once_with(["gh", "api", "--hostname", "github.com", "--paginate", "--slurp", "x"],
                                     stderr=flow.subprocess.PIPE, timeout=120)
        with patch.object(flow.subprocess, "check_output", return_value=b'[{"a": 1, "a": 2}]'), \
                self.assertRaisesRegex(ValueError, "duplicate"):
            flow.pages("x", True)

    def _write_md(self, name="gemini-review.md", content=None, verdict="PASS", family="Antigravity"):
        import hashlib
        if content is None:
            content = (
                f"# PR #11 {verdict}\n"
                f"Reviewer: {family}\n"
                f"base: {BASE}\n"
                f"head: {HEAD}\n"
                f"tree: {TREE}\n\n"
                "## Component\nComponent ok.\n\n"
                "## Composition\nComposition ok.\n"
            )
        raw = content.encode("utf-8")
        (self.directory / name).write_bytes(raw)
        return name, hashlib.sha256(raw).hexdigest()

    def test_markdown_record_to_next_step_and_merge_evidence(self):
        self.ci("completed", "success")
        name, sha = self._write_md()
        v = self.verdict(source=name, source_sha256=sha,
                         component=f"{name}#Component", composition=f"{name}#Composition")
        flow.record(self.directory, v)
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_markdown_pass_unhashed_or_missing_refused_before_write(self):
        name, _ = self._write_md()
        unhashed = self.verdict(source=name, component=f"{name}#Component", composition=f"{name}#Composition")
        with self.assertRaises(ValueError) as ctx:
            flow.record(self.directory, unhashed)
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "unhashed review markdown")
        self.assertEqual(list(self.directory.glob("*.jsonl")), [])

        missing = self.verdict(source="missing.md", source_sha256="0" * 64,
                               component="missing.md#Component", composition="missing.md#Composition")
        with self.assertRaises(ValueError) as ctx:
            flow.record(self.directory, missing)
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "missing review markdown")
        self.assertEqual(list(self.directory.glob("*.jsonl")), [])

    def test_withdrawing_unhashed_pass_and_recording_hashed_pass_recovers(self):
        self.ci("completed", "success")
        name, sha = self._write_md()
        writers = dict(pr=11, id="w1", kind="writers", head=HEAD, families=["codex"],
                       complete=True, verified=True, at="2025-01-01T00:00:00Z", source="writers/1")
        unhashed = dict(self.verdict(id="old-pass", family="antigravity", source=name,
                                     component=f"{name}#Component", composition=f"{name}#Composition"),
                        revoked=False)
        (self.directory / "11.jsonl").write_bytes(flow.records.encode(writers) + flow.records.encode(unhashed))
        held = self.step()
        self.assertEqual(held["action"], "hold")
        self.assertIn("unhashed review markdown", held["reason"])
        withdrawal = dict(unhashed, id="withdraw-old", result="withdrawn", withdraws="old-pass",
                          at="2025-01-01T00:00:02Z")
        flow.records.append(self.directory, 11, withdrawal)
        hashed = self.verdict(id="new-pass", source=name, source_sha256=sha,
                              component=f"{name}#Component", composition=f"{name}#Composition",
                              at="2025-01-01T00:00:03Z")
        flow.record(self.directory, hashed)
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_markdown_reject_without_format_is_recorded(self):
        self.ci("completed", "success")
        name, _ = self._write_md(name="reject.md", content="Unformatted rejection note.\n")
        rej = self.verdict(result="reject", writers_complete=False,
                           source=name, component=f"{name}#Missing", composition=f"{name}#Missing")
        flow.record(self.directory, rej)
        held = self.step()
        self.assertEqual(held["action"], "hold")
        self.assertIn("incomplete writer", held["reason"])

    def test_case_a_reject_without_head_and_writers_complete_then_pass(self):
        self.ci("completed", "success")
        rej_name, _ = self._write_md(name="rej-no-head.md", content="Rejection without head sha.\n")
        rej = self.verdict(
            id="rej-a", result="reject", writers_complete=True,
            source=rej_name, component=f"{rej_name}#Missing", composition=f"{rej_name}#Missing",
            at="2025-01-01T00:00:01Z",
        )
        flow.record(self.directory, rej)
        ev = flow.records.evidence(self.directory, 11, BASE, HEAD, TREE)
        by_id = {v["id"]: v for v in ev["verdicts"]}
        self.assertIn("rej-a", by_id)
        self.assertEqual(by_id["rej-a"]["result"], "reject")
        self.assertTrue(by_id["rej-a"]["verified"])

        # Follow up with a valid hashed pass from the same family -> verify passes.
        pass_name, pass_sha = self._write_md(name="pass-after-a.md")
        ok = self.verdict(
            id="pass-a", source=pass_name, source_sha256=pass_sha,
            component=f"{pass_name}#Component", composition=f"{pass_name}#Composition",
            at="2025-01-01T00:00:02Z",
        )
        flow.record(self.directory, ok)
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_case_b_and_c_medium_finding_without_sections_then_new_version_pass(self):
        self.ci("completed", "success")
        prev_head = "9" * 40
        obj_name, _ = self._write_md(
            name="obj-no-sections.md",
            content=f"Review for {prev_head} with medium finding, no sections.\n",
        )
        # Case (b): pass with unresolved Medium finding and no sections on previous head.
        obj = self.verdict(
            id="obj-b", head=prev_head, result="pass", writers_complete=False,
            findings=[{"severity": "medium", "summary": "needs fix"}],
            source=obj_name, component=f"{obj_name}#NoSection", composition=f"{obj_name}#NoSection",
            at="2025-01-01T00:00:01Z",
        )
        flow.record(self.directory, obj)
        ev_b = flow.records.evidence(self.directory, 11, BASE, prev_head, TREE)
        by_id_b = {v["id"]: v for v in ev_b["verdicts"]}
        self.assertIn("obj-b", by_id_b)
        self.assertEqual(by_id_b["obj-b"]["findings"][0]["severity"], "medium")

        # Case (c): recording and verifying a valid hashed pass on current HEAD succeeds.
        pass_name, pass_sha = self._write_md(name="pass-c.md")
        ok = self.verdict(
            id="pass-c", source=pass_name, source_sha256=pass_sha,
            component=f"{pass_name}#Component", composition=f"{pass_name}#Composition",
            at="2025-01-01T00:00:02Z",
        )
        flow.record(self.directory, ok)
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_case_d_withdrawn_unformatted_legacy_pass_then_hashed_pass(self):
        self.ci("completed", "success")
        old_name, _ = self._write_md(name="legacy-bad-format.md", content="Freeform old review.\n")
        writers = dict(pr=11, id="w-d", kind="writers", head=HEAD, families=["codex"],
                       complete=True, verified=True, at="2025-01-01T00:00:00Z", source="writers/d")
        legacy = dict(
            self.verdict(
                id="legacy-pass-d", family="antigravity", source=old_name,
                component=f"{old_name}#Missing", composition=f"{old_name}#Missing",
                at="2025-01-01T00:00:01Z",
            ),
            revoked=False,
        )
        (self.directory / "11.jsonl").write_bytes(
            flow.records.encode(writers) + flow.records.encode(legacy)
        )
        withdrawal = dict(
            legacy, id="wd-d", result="withdrawn", withdraws="legacy-pass-d",
            at="2025-01-01T00:00:02Z",
        )
        flow.records.append(self.directory, 11, withdrawal)

        new_name, new_sha = self._write_md(name="new-pass-d.md")
        ok = self.verdict(
            id="new-pass-d", source=new_name, source_sha256=new_sha,
            component=f"{new_name}#Component", composition=f"{new_name}#Composition",
            at="2025-01-01T00:00:03Z",
        )
        flow.record(self.directory, ok)
        ev = flow.records.evidence(self.directory, 11, BASE, HEAD, TREE)
        by_id = {v["id"]: v for v in ev["verdicts"]}
        self.assertFalse(by_id["legacy-pass-d"]["verified"])
        self.assertTrue(by_id["new-pass-d"]["verified"])
        ready = self.step()
        self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_journal_changed_during_verify_holds(self):
        for kind in ("record", "markdown"):
            for point in ("after_evidence", "during_check_review"):
                with self.subTest(kind=kind, point=point), TemporaryDirectory() as tmp:
                    self.directory = Path(tmp)
                    if kind == "markdown":
                        md_name, md_sha = self._write_md(name="pass-r4.md")
                        v = self.verdict(
                            source=md_name, source_sha256=md_sha,
                            component=f"{md_name}#Component", composition=f"{md_name}#Composition",
                        )
                    else:
                        v = self.verdict()
                    flow.record(self.directory, v)
                    saved = json.loads(self.journal().splitlines()[1])
                    withdrawal = saved | dict(
                        id=f"wd-flow-{kind}-{point}", result="withdrawn", withdraws="review-1",
                        at="2025-01-01T00:00:02Z",
                    )

                    def append_in_thread():
                        t = threading.Thread(target=flow.records.append, args=(self.directory, 11, withdrawal))
                        t.start()
                        t.join()

                    orig_ev = flow.gate.records.evidence
                    orig_vjm = flow.gate.records.verify_journal_markdown
                    vjm_calls = 0

                    def wrap_ev(*args, **kwargs):
                        data = orig_ev(*args, **kwargs)
                        if point == "after_evidence":
                            append_in_thread()
                        return data

                    def wrap_vjm(*args, **kwargs):
                        nonlocal vjm_calls
                        vjm_calls += 1
                        if vjm_calls == 2 and point == "during_check_review":
                            append_in_thread()
                        return orig_vjm(*args, **kwargs)

                    with patch.object(flow.gate.records, "evidence", side_effect=wrap_ev), \
                            patch.object(flow.gate.records, "verify_journal_markdown", side_effect=wrap_vjm):
                        held = self.step()
                    self.assertEqual(vjm_calls, 2)
                    self.assertEqual((held["action"], held["reason"]),
                                     ("hold", "review journal changed during verification"))

    def test_started_at_pass_timezones_markdown_and_resend(self):
        self.ci("completed", "success")
        md_name, md_sha = self._write_md(name="pass-started.md")
        cases = (
            ("equal_z", "2025-01-01T00:00:01Z", "2025-01-01T00:00:01Z", 0.0, False),
            ("cross_tz_equal", "2025-01-01T09:00:01+09:00", "2025-01-01T00:00:01Z", 0.0, False),
            ("cross_tz_elapsed", "2025-01-01T08:50:00+09:00", "2025-01-01T00:00:01Z", 601.0, False),
            ("minus_zero_tz", "2025-01-01T00:00:00-00:00", "2025-01-01T00:00:05Z", 5.0, False),
            ("with_md_sha256", "2025-01-01T08:59:45+09:00", "2025-01-01T00:00:00Z", 15.0, True),
        )
        for label, started, at, expected_dur, use_md in cases:
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                d = Path(tmp)
                extra = (
                    dict(source=md_name, source_sha256=md_sha,
                         component=f"{md_name}#Component", composition=f"{md_name}#Composition")
                    if use_md else {}
                )
                if use_md:
                    (d / md_name).write_bytes((self.directory / md_name).read_bytes())
                v = self.verdict(started_at=started, at=at, **extra)
                flow.record(d, v)
                flow.record(d, v)  # Identical resend is idempotent.
                lines = (d / "11.jsonl").read_bytes().splitlines()
                self.assertEqual(len(lines), 2)
                writers_row, verdict_row = (json.loads(line) for line in lines)
                self.assertEqual(writers_row["kind"], "writers")
                self.assertNotIn("started_at", writers_row)
                self.assertEqual(verdict_row["started_at"], started)
                self.assertEqual(verdict_row["at"], at)
                self.assertEqual(flow.records.duration_seconds(verdict_row), expected_dur)
                ready = self.step(directory=d)
                self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))
                before = (d / "11.jsonl").read_bytes()
                for changed in (
                    self.verdict(started_at="2025-01-01T00:00:00Z", at=at, **extra)
                    if started != "2025-01-01T00:00:00Z"
                    else self.verdict(started_at="2024-12-31T23:59:59Z", at=at, **extra),
                    self.verdict(at=at, **extra),
                ):
                    with self.assertRaisesRegex(ValueError, "conflicting id"):
                        flow.record(d, changed)
                    self.assertEqual((d / "11.jsonl").read_bytes(), before)

    def test_started_at_omitted_and_legacy_records_unchanged(self):
        self.ci("completed", "success")
        # Omitted started_at keeps legacy fractional `at` compatibility.
        legacy = self.verdict(id="review-1", at="2025-01-01T00:00:01.500000Z")
        flow.record(self.directory, legacy)
        lines = self.journal().splitlines()
        self.assertEqual(len(lines), 2)
        first_verdict = json.loads(lines[1])
        self.assertNotIn("started_at", first_verdict)
        self.assertIsNone(flow.records.duration_seconds(first_verdict))
        self.assertEqual(self.step()["action"], "merge_evidence")
        first_line_bytes = lines[1]

        # Appending a 2nd verdict WITH started_at preserves the legacy line unchanged.
        second = self.verdict(
            id="review-2", started_at="2025-01-01T00:00:00Z", at="2025-01-01T00:00:10Z",
        )
        flow.record(self.directory, second)
        lines2 = self.journal().splitlines()
        self.assertEqual(len(lines2), 4)
        self.assertEqual(lines2[1], first_line_bytes)
        second_writers, second_verdict = json.loads(lines2[2]), json.loads(lines2[3])
        self.assertEqual(second_writers["kind"], "writers")
        self.assertNotIn("started_at", second_writers)
        self.assertEqual(second_verdict["started_at"], "2025-01-01T00:00:00Z")
        self.assertEqual(flow.records.duration_seconds(second_verdict), 10.0)
        self.assertEqual(self.step()["action"], "merge_evidence")

        # Existing journal line with invalid or reversed started_at does not alter pass/fail.
        for bad_started in (True, "2025-01-01T00:00:20Z", "bad"):
            with self.subTest(bad_started=bad_started), TemporaryDirectory() as tmp:
                d = Path(tmp)
                writers_row = dict(
                    pr=11, id="w1", kind="writers", head=HEAD, families=["codex"],
                    complete=True, verified=True, at="2025-01-01T00:00:00Z", source="writers/1",
                )
                row = dict(
                    self.verdict(at="2025-01-01T00:00:10Z", started_at=bad_started),
                    family="antigravity", revoked=False,
                )
                (d / "11.jsonl").write_bytes(
                    flow.records.encode(writers_row) + flow.records.encode(row)
                )
                self.assertIsNone(flow.records.duration_seconds(row))
                ready = self.step(directory=d)
                self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))

    def test_started_at_reject_and_objection_records(self):
        self.ci("completed", "success")
        short = {k: v for k, v in self.verdict().items() if k in flow.OBJECTION}
        valid_cases = (
            ("full_reject", self.verdict(result="reject", started_at="2025-01-01T00:00:00Z")),
            ("minimal_objection", short | dict(result="reject", started_at="2025-01-01T00:00:00Z")),
            ("high_finding", self.verdict(
                findings=[dict(severity="High", title="synthetic")],
                started_at="2025-01-01T00:00:00Z",
            )),
        )
        for label, row in valid_cases:
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                d = Path(tmp)
                flow.record(d, row)
                saved = json.loads((d / "11.jsonl").read_bytes().splitlines()[-1])
                self.assertEqual(saved["started_at"], "2025-01-01T00:00:00Z")
                held = self.step(directory=d)
                self.assertEqual(held["action"], "hold")
                with TemporaryDirectory() as baseline_tmp:
                    base_d = Path(baseline_tmp)
                    flow.record(base_d, {k: v for k, v in row.items() if k != "started_at"})
                    self.assertEqual(held, self.step(directory=base_d))

        for verified_flag in (True, False):
            for bad_started, pattern in (
                (None, "invalid started_at"),
                ("", "invalid started_at"),
                (True, "invalid started_at"),
                (123, "invalid started_at"),
                ("2025-01-01T00:00:02Z", "started_at after at"),
                ("2100-01-01T00:00:00Z", "started_at after at"),
            ):
                with self.subTest(verified=verified_flag, bad_started=bad_started), TemporaryDirectory() as tmp:
                    d = Path(tmp)
                    row = short | dict(result="reject", verified=verified_flag, started_at=bad_started)
                    with self.assertRaises(ValueError) as ctx:
                        flow.record(d, row)
                    self.assertIs(type(ctx.exception), ValueError)
                    self.assertRegex(str(ctx.exception), pattern)
                    self.assertEqual(list(d.iterdir()), [])

    def test_started_at_rejects_malformed_reversed_and_future(self):
        bad_values = (
            None, True, False, 123, 1.5, float("nan"), [], {}, "",
            " 2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z\n",
            "2025-01-01T00:00:00", "2025-01-01 00:00:00Z",
            "2025-01-01t00:00:00z", "2025-01-01X00:00:00Z",
            "2025-01-01T24:00:00Z", "2025-01-01T00:00:60Z", "2025-02-30T00:00:00Z",
            "2025-01-01T00:59:59+00:60", "2025-01-01T00:00:00+24:00",
            "2025-01-01T00:00:00.500000Z", "2025-01-01T00:00:00+00:00:00.9",
            "２０２５-01-01T00:00:00Z",
            "0001-01-01T00:00:00+00:01", "9999-12-31T23:59:59-00:01",
        )
        for bad in bad_values:
            for field, row in (
                ("started_at", self.verdict(started_at=bad, at="2025-01-02T00:00:00Z")),
                ("at", self.verdict(started_at="2025-01-01T00:00:00Z", at=bad)),
            ):
                with self.subTest(field=field, bad=bad), TemporaryDirectory() as tmp:
                    d = Path(tmp)
                    with self.assertRaises(ValueError) as ctx:
                        flow.record(d, row)
                    self.assertIs(type(ctx.exception), ValueError)
                    self.assertRegex(str(ctx.exception), f"invalid {field}")
                    self.assertEqual(list(d.iterdir()), [])

        for started, at in (
            ("2025-01-01T00:00:02Z", "2025-01-01T00:00:01Z"),
            ("2025-01-01T09:00:02+09:00", "2025-01-01T00:00:01Z"),
            ("2025-01-01T01:00:01+01:00", "2025-01-01T00:00:00-00:00"),
        ):
            with self.subTest(reverse=(started, at)), TemporaryDirectory() as tmp:
                d = Path(tmp)
                with self.assertRaises(ValueError) as ctx:
                    flow.record(d, self.verdict(started_at=started, at=at))
                self.assertIs(type(ctx.exception), ValueError)
                self.assertRegex(str(ctx.exception), "started_at after at")
                self.assertEqual(list(d.iterdir()), [])

        fixed_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        future_cases = (
            ("future_started_past_at", "2100-01-01T00:00:00Z", "2025-01-01T00:00:01Z", "started_at after at"),
            ("future_pair", "2100-01-01T00:00:00Z", "2100-01-01T00:00:05Z", "future journal entry"),
            (
                "dynamic_future_pair",
                (fixed_now + timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                (fixed_now + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
                "future journal entry",
            ),
            ("future_started_earlier_future_at", "2100-01-01T00:00:06Z", "2100-01-01T00:00:05Z", "started_at after at"),
        )
        with patch.object(flow, "datetime", _FixedDatetime):
            for label, started, at, pattern in future_cases:
                with self.subTest(label=label), TemporaryDirectory() as tmp:
                    d = Path(tmp)
                    with self.assertRaises(ValueError) as ctx:
                        flow.record(d, self.verdict(started_at=started, at=at))
                    self.assertIs(type(ctx.exception), ValueError)
                    self.assertRegex(str(ctx.exception), pattern)
                    self.assertEqual(list(d.iterdir()), [])
            # Control: at == fixed_now with valid started_at <= at succeeds deterministically.
            with TemporaryDirectory() as tmp:
                d = Path(tmp)
                flow.record(d, self.verdict(
                    started_at=(fixed_now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                    at=fixed_now.isoformat().replace("+00:00", "Z"),
                ))
                self.assertEqual(len((d / "11.jsonl").read_bytes().splitlines()), 2)

    def test_started_at_correction_procedure_and_conflict(self):
        self.ci("completed", "success")
        # 1. Recording without started_at, then resending the SAME id with started_at fails cleanly.
        orig = self.verdict(id="review-1", at="2025-01-01T00:00:10Z")
        flow.record(self.directory, orig)
        before = self.journal()
        with self.assertRaisesRegex(ValueError, "conflicting id or unknown channel"):
            flow.record(self.directory, orig | dict(started_at="2025-01-01T00:00:00Z"))
        self.assertEqual(self.journal(), before)

        # 2. Recording a NEW id with the SAME at causes ambiguous reviews at merge verification.
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            flow.record(d, orig)
            flow.record(d, orig | dict(id="review-2", started_at="2025-01-01T00:00:00Z"))
            held = self.step(directory=d)
            self.assertEqual(held["action"], "hold")
            self.assertEqual(held["reason"], "ambiguous reviews")

        # 3. Recording a NEW id with a LATER at succeeds and preserves duration_seconds.
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            flow.record(d, orig)
            flow.record(d, orig | dict(
                id="review-2", started_at="2025-01-01T00:00:00Z", at="2025-01-01T00:00:11Z",
            ))
            ready = self.step(directory=d)
            self.assertEqual((ready["action"], ready["evidence"]["tree"]), ("merge_evidence", TREE))
            saved = json.loads((d / "11.jsonl").read_bytes().splitlines()[-1])
            self.assertEqual(flow.records.duration_seconds(saved), 11.0)

    def test_started_at_cli_workflow_duplicates_and_isolation(self):
        v11 = self.verdict(pr=11, started_at="2025-01-01T00:00:00Z", at="2025-01-01T00:00:10Z")
        v12 = self.verdict(pr=12, id="review-12", started_at="2025-01-01T00:00:02Z", at="2025-01-01T00:00:12Z")
        code, out = self.command(["record", self.directory], v11)
        self.assertEqual((code, json.loads(out)), (0, {"recorded": "review-1"}))
        code, out = self.command(["record", self.directory], v11)
        self.assertEqual((code, json.loads(out)), (0, {"recorded": "review-1"}))
        self.assertEqual(self.journal().count(b"\n"), 2)
        code, out = self.command(["record", self.directory], v12)
        self.assertEqual((code, json.loads(out)), (0, {"recorded": "review-12"}))

        before_11 = self.journal()
        before_12 = (self.directory / "12.jsonl").read_bytes()

        # Duplicate started_at JSON key fails cleanly.
        dup_raw = json.dumps(v11 | dict(id="review-dup")).encode().replace(
            b'"started_at":', b'"started_at": "2025-01-01T00:00:00Z", "started_at":',
        )
        code, out = self.command(["record", self.directory], None, dup_raw)
        self.assertEqual(code, 1)
        self.assertIn("duplicate", out)
        self.assertEqual(self.journal(), before_11)
        self.assertEqual((self.directory / "12.jsonl").read_bytes(), before_12)

        # Compound failures (invalid started_at + conflicting writers / missing md) leave both PRs intact.
        for bad in (
            self.verdict(pr=11, id="review-bad-w", writers=["claude"], started_at="2025-01-01T00:00:20Z"),
            self.verdict(
                pr=11, id="review-bad-md", source="missing.md", source_sha256="0" * 64,
                component="missing.md#A", composition="missing.md#B", started_at=123,
            ),
        ):
            code, out = self.command(["record", self.directory], bad)
            self.assertEqual(code, 1)
            self.assertIn("hold:", out)
            self.assertEqual(self.journal(), before_11)
            self.assertEqual((self.directory / "12.jsonl").read_bytes(), before_12)

        # Simulated fsync OSError on PR 11 does not harm PR 12, and a valid retry on PR 11 succeeds.
        retry = self.verdict(pr=11, id="review-retry", started_at="2025-01-01T00:00:11Z", at="2025-01-01T00:00:20Z")
        with patch.object(flow.os, "fsync", side_effect=OSError("disk full")):
            code, out = self.command(["record", self.directory], retry)
        self.assertEqual((code, out), (1, "hold: missing or unreadable evidence\n"))
        self.assertEqual((self.directory / "12.jsonl").read_bytes(), before_12)
        code, out = self.command(["record", self.directory], retry)
        self.assertEqual((code, json.loads(out)), (0, {"recorded": "review-retry"}))
        self.assertEqual((self.directory / "12.jsonl").read_bytes(), before_12)


if __name__ == "__main__":
    unittest.main()
