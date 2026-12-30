"""One PR from waiting CI to receipt, and the refusals. Synthetic responses from the existing fixtures."""
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pr_flow as flow
import test_progress_sync as progress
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
        self.host.links["A"] = flow.receipt(done, self.host.link, given)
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
                (dict(writers_complete=False), "hold", "incomplete writer"),
                (dict(tree="e"*40), "independent_review", "no current"),
                (dict(head="e"*40), "hold", "incomplete writer"),
                (dict(base="e"*40), "independent_review", "no current"),
                (dict(expires="2025-01-02T00:00:00Z"), "independent_review", "no current"),
                (dict(verified=False), "hold", "incomplete writer"),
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

    def test_incomplete_or_conflicting_verdicts_leave_the_journal_alone(self):
        bad = [{k: v for k, v in self.verdict().items() if k != key} for key in flow.VERDICT]
        bad += [self.verdict(**changes) for changes in (
            dict(issues=[]), dict(kind="check"), dict(result="withdrawn"), dict(writers=[]), dict(writers="gpt"),
            dict(component=" "), dict(composition=None), dict(expires="2100-01-01T00:00:00"),
            dict(mission=""), dict(repository=""), dict(findings={}), dict(findings=[{}]),
            dict(findings=[dict(severity=" ")]), dict(at="2100-01-01T00:00:00Z"), dict(tree=None),
            dict(source=""), dict(independent="yes"))]
        for verdict in bad:
            with self.subTest(verdict=verdict), self.assertRaises((ValueError, KeyError, TypeError)):
                flow.record(self.directory, verdict)
        self.assertEqual(self.journal(), b"")
        flow.record(self.directory, self.verdict())
        before = self.journal()
        with self.assertRaisesRegex(ValueError, "conflicting id"):
            flow.record(self.directory, self.verdict(result="reject"))
        self.assertEqual(self.journal(), before)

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
        with patch.object(flow.gate, "verify", return_value=dict(base=BASE, head=TREE)):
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
        self.merge()
        held = self.step(moving(self.host.main_query, merge_commit_sha=TREE))
        self.assertEqual((held["action"], held["reason"]), ("hold", "PR changed during observation"))

    def test_receipt_needs_the_passed_main_ci_and_the_confirmed_receiver(self):
        self.merge()
        done, link = self.step(), self.host.link
        given = dict(ref="example/receipt/1", recipient="owner", verified=True)
        for step, row, value in (
                (dict(done, action="wait_main_ci"), link, given),
                (done, dict(link, head=BASE), given), (done, dict(link, number=2), given),
                (done, link, dict(given, recipient="other")), (done, link, dict(given, verified=False)),
                (done, link, dict(given, ref=" ")), (done, link, dict(ref="x", recipient="owner")),
                (done, link, dict(given, revoked=True))):
            with self.subTest(step=step["action"], value=value), self.assertRaises(ValueError):
                flow.receipt(step, row, value)
        archived = flow.receipt(done, dict(link, request="original", base=BASE), given)
        self.assertEqual(archived["decision"]["request"], "original")

    def test_commands_keep_the_journal_outside_and_pass_the_receipt_to_refresh(self):
        def run(argv, value):
            out = StringIO()
            with patch("sys.argv", ["pr_flow.py", *argv]), patch("sys.stdout", out), patch("sys.stderr", out), \
                    patch("sys.stdin", SimpleNamespace(buffer=BytesIO(json.dumps(value).encode()))):
                return flow.main(), out.getvalue()

        self.assertEqual(run(["record", str(flow.ROOT / "journal")], self.verdict())[0], 1)
        self.assertFalse((flow.ROOT / "journal").exists())
        self.assertEqual(run(["record", str(self.directory)], self.verdict())[0], 0)
        host, links = self.directory / "host.json", self.directory / "links.json"
        host.write_text(json.dumps(self.host.host), encoding="utf-8")
        links.write_text(json.dumps(self.host.links), encoding="utf-8")
        self.merge()
        with patch.object(flow, "pages", lambda path, _: self.host.read(path)), \
                patch.object(flow.sync, "refresh", return_value={"states": {}}) as refresh:
            code, out = run(["receive", str(host), str(links), "A"],
                            dict(ref="example/receipt/1", recipient="owner", verified=True))
        self.assertEqual(code, 0, out)
        self.assertEqual(refresh.call_args.args[2]["A"]["decision"]["commit"], MERGE)


if __name__ == "__main__":
    unittest.main()
