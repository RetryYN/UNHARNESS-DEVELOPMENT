"""Exercise the real comparison with synthetic REST responses and a private journal."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import merge_evidence as gate
import review_records as records


BASE, HEAD, TREE, MERGE = (c * 40 for c in "abcd")
REPO = "example/project"


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.pr = {"base": {"ref": "main", "sha": BASE}, "head": {"sha": HEAD}, "number": 1,
                   "state": "open", "draft": False, "merged": False, "mergeable": True, "merge_commit_sha": MERGE}
        self.checks = []
        self.api = {"pulls/1": self.pr, "git/ref/heads/main": {"object": {"sha": BASE}},
                    f"compare/{BASE}...{HEAD}": {"behind_by": 0},
                    f"commits/{MERGE}": {"parents": [{"sha": BASE}, {"sha": HEAD}], "commit": {"tree": {"sha": TREE}}},
                    f"commits/{HEAD}/check-runs?filter=latest&per_page=100": {"total_count": 2, "check_runs": self.checks}}
        self.pr["base"]["repo"] = dict(full_name=REPO)
        self.runs = []
        self.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"] = dict(
            total_count=2, workflow_runs=self.runs)
        for i, (name, path) in enumerate(gate.WORKFLOWS.items(), 1):
            result = dict(status="completed", conclusion="success", head_sha=HEAD)
            self.checks.append(dict(result, name=name, app={"id": 15368}, id=i, check_suite={"id": i},
                                    details_url=f"https://github.com/{REPO}/actions/runs/{i}/job/{i}"))
            run = dict(result, id=i, path=path, event="pull_request", repository=dict(full_name=REPO),
                       run_attempt=1, check_suite_id=i, pull_requests=[self.pr])
            self.runs.append(run)
            self.api[f"actions/runs/{i}"] = run
            self.api[f"actions/runs/{i}/attempts/1/jobs?per_page=100"] = dict(
                total_count=1, jobs=[dict(result, id=i, name=name, run_id=i, run_attempt=1)])
        self.approval = dict(repository=REPO, pr=1, id="case", source="record", kind="external", result="pass",
                             independent=True, family="Claude", verified=True, at="2025-01-01T00:00:01Z",
                             base=BASE, head=HEAD, tree=TREE, mission="red-team", revoked=False,
                             component="component/1", composition="composition/1", expires="2100-01-01T00:00:00Z")
        self.writers = dict(pr=1, id="writers", source="writers", kind="writers", head=HEAD,
                            families=["Codex"], complete=True, verified=True, at="2025-01-01T00:00:00Z")

    def check(self, *rows, before_read=None):
        def read(url):
            if before_read:
                before_read(url)
            return self.api[url.removeprefix(f"repos/{REPO}/")]

        for row in rows:
            records.append(self.directory, 1, row)
        return gate.verify(REPO, 1, self.directory, read)

    def test_match_real_job_names_and_review(self):
        with self.assertRaisesRegex(ValueError, "no review journal"):
            self.check()
        with self.assertRaisesRegex(ValueError, "no current"):
            self.check(self.writers)
        self.assertEqual(self.check(self.approval), dict(repository=REPO, pr=1, base=BASE,
                         head=HEAD, tree=TREE, jobs={"design": 1, "regression": 2}))

    def test_future_authorship_cannot_exclude_a_writer(self):
        with self.assertRaisesRegex(ValueError, "incomplete writer"):
            self.check(self.writers | {"at": "2100-01-01T00:00:00Z"}, self.approval)

    def test_no_approval_by_writer_stale_version_or_untrusted_source(self):
        for override in ({"family": "OpenAI Codex"}, {"verified": False}, {"repository": "other/project"},
                         {"tree": "e"*40}, {"base": "e"*40}, {"head": "e"*40}, {"mission": "ordinary"},
                         {"independent": False}, {"composition": "component/1"}, {"revoked": True},
                         {"expires": "2025-01-02T00:00:00Z"}, {"findings": [{"severity": "High"}]}):
            with self.subTest(override=override), TemporaryDirectory() as tmp:
                self.directory = Path(tmp)
                with self.assertRaises(ValueError):
                    self.check(self.writers, self.approval | override)

    def test_stale_checks_and_failed_or_duplicate_runs_hold(self):
        for obj, key, replacement in ((self.api["actions/runs/1"], "path", "other.yml"),
                                      (self.api["actions/runs/2"], "event", "push"),
                                      (self.api["actions/runs/1"], "pull_requests", []),
                                      (self.api[f"compare/{BASE}...{HEAD}"], "behind_by", 1),
                                      (self.checks[0], "app", {"id": 1}), (self.checks[1], "name", "design"),
                                      (self.checks[1], "conclusion", "skipped"), (self.pr, "draft", True)):
            original, obj[key] = obj[key], replacement
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(self.writers, self.approval)
            obj[key] = original

    def test_change_in_flight(self):
        def move(url):
            if url.endswith("actions/runs/2"):
                self.pr["merge_commit_sha"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "moved"):
            self.check(self.writers, self.approval, before_read=move)

    def test_objection_and_withdrawal(self):
        self.check(self.writers, self.approval)
        with self.assertRaisesRegex(ValueError, "no current"):
            self.check(self.approval | dict(id="remove", withdraws="case", result="withdrawn",
                                             at="2025-01-01T00:00:02Z"))
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.check(self.approval | dict(id="objection", family="AG", result="reject"),
                       self.approval | dict(id="next", at="2025-01-01T00:00:03Z"))

    def test_fix_author_can_only_resolve_their_own_rejection(self):
        rejected = self.approval | dict(id="returned", family="AG", result="reject", head="e"*40)
        resolved = self.approval | dict(id="reply", family="AG", result="resolved", resolves=["returned"],
                                       independent=False, at="2025-01-01T00:00:03Z")
        with self.assertRaisesRegex(ValueError, "no current"):
            self.check(self.writers | {"families": ["Codex", "AG"]}, rejected, resolved)
        self.assertEqual(self.check(self.approval | {"at": "2025-01-01T00:00:04Z"})["tree"], TREE)

    def _add_job(self, run_id, attempt, job_id, name="extra"):
        page = self.api[f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"]
        page["jobs"].append(dict(status="completed", conclusion="success", head_sha=HEAD,
                                 id=job_id, name=name, run_id=run_id, run_attempt=attempt))
        page["total_count"] = len(page["jobs"])

    def test_duplicate_job_ids_across_required_workflows_hold(self):
        for label, extra in (("design-reuses-regression-id", [(1, 1, 2, "extra")]),
                             ("regression-reuses-design-id", [(2, 1, 1, "extra")]),
                             ("shared-extra-job-id", [(1, 1, 9, "extra-a"), (2, 1, 9, "extra-b")])):
            with self.subTest(case=label):
                self.setUp()
                for args in extra:
                    self._add_job(*args)
                with self.assertRaisesRegex(ValueError, "duplicate workflow job"):
                    self.check(self.writers, self.approval)

    def test_duplicate_job_id_in_prior_attempt_holds(self):
        self.runs[1].update(run_attempt=2, conclusion="startup_failure")
        self.api["actions/runs/2/attempts/2/jobs?per_page=100"] = dict(total_count=0, jobs=[])
        self._add_job(2, 1, 1, "extra")
        read = lambda url: self.api[url.removeprefix(f"repos/{REPO}/")]
        with self.assertRaisesRegex(ValueError, "duplicate workflow job"):
            gate.observe_actions(read, 1, BASE, HEAD, REPO)

    def test_distinct_extra_jobs_prior_attempt_and_jobless_incident_preserved(self):
        self._add_job(1, 1, 10, "extra-design")
        self._add_job(2, 1, 20, "extra-regression")
        self.assertEqual(self.check(self.writers, self.approval)["jobs"], {"design": 1, "regression": 2})

        read = lambda url: self.api[url.removeprefix(f"repos/{REPO}/")]
        self.runs[1].update(run_attempt=2, conclusion="startup_failure")
        self.api["actions/runs/2/attempts/2/jobs?per_page=100"] = dict(total_count=0, jobs=[])
        observed = gate.observe_actions(read, 1, BASE, HEAD, REPO)
        self.assertEqual(observed["design"]["outcome"], "success")
        self.assertEqual(observed["regression"]["incident"], {"id": 2, "attempt": 2})
        with self.assertRaises(ValueError):
            self.check(self.writers, self.approval)

        self.setUp()
        self.checks.pop()
        self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"]["total_count"] = 1
        self.runs[1].update(conclusion="startup_failure")
        self.api["actions/runs/2/attempts/1/jobs?per_page=100"] = dict(total_count=0, jobs=[])
        observed = gate.observe_actions(read, 1, BASE, HEAD, REPO)
        self.assertEqual(observed["regression"]["incident"], {"id": 2, "attempt": 1})

    def _holds(self, message, *rows, before_read=None):
        with self.assertRaisesRegex(ValueError, message):
            self.check(self.writers, *(rows or (self.approval,)), before_read=before_read)

    def test_future_review_holds(self):
        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, self.approval)
        evidence = records.evidence(self.directory, 1, BASE, HEAD, TREE)
        at = datetime.fromisoformat(self.approval["at"])
        gate.check_review(evidence, REPO, 1, at)
        with self.assertRaisesRegex(ValueError, "future review"):
            gate.check_review(evidence, REPO, 1, at - timedelta(seconds=1))

    def test_duplicate_reviews_of_one_family_hold(self):
        self._holds("ambiguous reviews", self.approval, self.approval | dict(id="again"))

    def test_pr_not_ready_holds(self):
        for override in ({"state": "closed"}, {"merged": True}, {"mergeable": False}, {"mergeable": None},
                         {"base": {"ref": "release"}}):
            with self.subTest(override=override):
                self.setUp()
                if "base" in override:
                    self.pr["base"].update(override["base"])
                else:
                    self.pr.update(override)
                self._holds("PR is not ready")

    def test_run_bound_to_another_pr_version_holds(self):
        for side in ("base", "head"):
            with self.subTest(side=side):
                self.setUp()
                self.runs[0]["pull_requests"] = [self.pr | {side: self.pr[side] | {"sha": "e" * 40}}]
                self._holds("wrong PR revision")

    def test_merge_result_with_other_parents_holds(self):
        for parents in (("e" * 40, HEAD), (BASE, "e" * 40), (HEAD, BASE), (BASE,)):
            with self.subTest(parents=parents):
                self.setUp()
                self.api[f"commits/{MERGE}"]["parents"] = [{"sha": sha} for sha in parents]
                self._holds("merge parents changed")

    def test_single_run_differing_from_list_holds(self):
        self.api["actions/runs/1"] = self.runs[0] | {"run_attempt": 2}
        self._holds("workflow changed")

    def test_run_changing_after_its_jobs_were_read_holds(self):
        def rerun(url):
            if url.endswith("actions/runs/2/attempts/1/jobs?per_page=100"):
                self.runs[0]["run_attempt"] = 2

        self._holds("CI changed during observation", before_read=rerun)

    def _lists(self):
        return (("runs", f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100", "workflow_runs"),
                ("checks", f"commits/{HEAD}/check-runs?filter=latest&per_page=100", "check_runs"),
                ("jobs", "actions/runs/1/attempts/1/jobs?per_page=100", "jobs"))

    def test_list_with_wrong_count_holds(self):
        for label, url, _ in self._lists():
            with self.subTest(list=label):
                self.setUp()
                self.api[url]["total_count"] += 1
                self._holds("incomplete Actions list")

    def test_list_with_repeated_id_holds(self):
        for label, url, field in self._lists():
            with self.subTest(list=label):
                self.setUp()
                page = self.api[url]
                page[field].append(page[field][0] | dict(name="extra", path="extra.yml"))
                page["total_count"] = len(page[field])
                self._holds("invalid Actions IDs")

    def test_run_of_another_repository_or_revision_holds(self):
        for key, value in (("repository", {"full_name": "other/project"}), ("head_sha", "e" * 40)):
            with self.subTest(key=key):
                self.setUp()
                self.runs[0][key] = value
                self._holds("wrong workflow or revision")

    def test_check_of_another_repository_revision_or_run_holds(self):
        for key, value in (("head_sha", "e" * 40), ("check_suite", {"id": 9}),
                           ("details_url", "https://github.com/other/project/actions/runs/1/job/1"),
                           ("details_url", f"https://github.com/{REPO}/actions/runs/9/job/1")):
            with self.subTest(key=key, value=value):
                self.setUp()
                self.checks[0][key] = value
                self._holds("unbound check")

    def test_job_of_another_revision_or_run_holds(self):
        for key, value in (("run_id", 9), ("head_sha", "e" * 40), ("run_attempt", 2), ("id", 9)):
            with self.subTest(key=key):
                self.setUp()
                self.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0][key] = value
                self._holds("wrong attempt")

    def test_review_directory_inside_the_repository_holds(self):
        root = Path(gate.__file__).resolve().parents[1]
        for directory, status in ((root, 1), (root / "reviews", 1), (self.directory, 0)):
            out, err = StringIO(), StringIO()
            with self.subTest(directory=directory), \
                    patch("sys.argv", ["merge_evidence.py", REPO, "1", str(directory)]), \
                    patch.object(gate, "verify", return_value={}) as verify, \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(gate.main(), status)
                self.assertEqual(verify.called, status == 0)
                self.assertEqual("use a separate review directory" in err.getvalue(), status == 1)

    def _write_md_approval(self, name="claude-review.md", verdict="PASS", result="pass",
                           family="Claude", head=HEAD, tree=TREE, **changes):
        import hashlib
        text = (
            f"# PR #1 {verdict}\n"
            f"Reviewer: {family}\n"
            f"base: {BASE}\n"
            f"head: {head}\n"
            f"tree: {tree}\n\n"
            "## Component\nComponent details verified.\n\n"
            "## Composition\nComposition details verified.\n"
        )
        raw = text.encode("utf-8")
        path = self.directory / name
        path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        row = self.approval | dict(
            source=name, source_sha256=sha, result=result, family=family,
            head=head, tree=tree,
            component=f"{name}#Component", composition=f"{name}#Composition",
        ) | changes
        return path, row

    def test_markdown_approval_tamper_and_delete_propagate_specific_error(self):
        path, row = self._write_md_approval()
        self.assertEqual(self.check(self.writers, row)["tree"], TREE)
        # Tamper 1 byte -> must raise specific hash mismatch (not "no current").
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError) as ctx:
            self.check()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "review markdown hash mismatch")
        # Delete file -> must raise specific missing review markdown.
        path.unlink()
        with self.assertRaises(ValueError) as ctx:
            self.check()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "missing review markdown")

    def test_tampered_reject_markdown_holds_gate(self):
        _, pass_row = self._write_md_approval()
        rej_path, rej_row = self._write_md_approval(
            name="ag-reject.md", verdict="REJECT", result="reject",
            family="AG", id="rej1", head="e" * 40,
        )
        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, pass_row)
        records.append(self.directory, 1, rej_row)
        rej_path.write_bytes(rej_path.read_bytes() + b"x")
        with self.assertRaises(ValueError) as ctx:
            self.check()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "review markdown hash mismatch")

    def test_unhashed_markdown_approval_rejected_in_check_review(self):
        _, row = self._write_md_approval()
        del row["source_sha256"]
        fake_evidence = {"writers": {"1": {"families": ["codex"], "complete": True}}, "verdicts": [row]}
        with self.assertRaises(ValueError) as ctx:
            gate.check_review(fake_evidence, REPO, 1, datetime.fromisoformat(row["at"]))
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "unhashed review markdown")

    def test_hand_edited_jsonl_without_source_sha256_blocked(self):
        _, row = self._write_md_approval()
        del row["source_sha256"]
        journal_path = self.directory / "1.jsonl"
        journal_path.write_bytes(records.encode(self.writers) + records.encode(row))
        with self.assertRaises(ValueError) as ctx:
            self.check()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "unhashed review markdown")

    def test_old_or_withdrawn_unhashed_markdown_does_not_lock_gate(self):
        _, hashed = self._write_md_approval(id="new-pass", at="2025-01-01T00:00:05Z")
        _, old_unhashed = self._write_md_approval(
            name="claude-old-review.md", id="old-ver", head="e" * 40, at="2025-01-01T00:00:01Z",
        )
        del old_unhashed["source_sha256"]
        withdrawn_unhashed = hashed | dict(id="old-cur", at="2025-01-01T00:00:02Z")
        del withdrawn_unhashed["source_sha256"]
        withdrawal = withdrawn_unhashed | dict(
            id="withdraw-old-cur", result="withdrawn", withdraws="old-cur", at="2025-01-01T00:00:03Z",
        )
        journal_path = self.directory / "1.jsonl"
        journal_path.write_bytes(
            records.encode(self.writers)
            + records.encode(old_unhashed)
            + records.encode(withdrawn_unhashed)
            + records.encode(withdrawal)
            + records.encode(hashed)
        )
        self.assertEqual(self.check()["tree"], TREE)

    def test_unhashed_current_resolved_rejected(self):
        _, row = self._write_md_approval(id="res1", result="resolved", independent=False, resolves=["rej1"])
        del row["source_sha256"]
        fake_evidence = {"writers": {"1": {"families": ["codex"], "complete": True}}, "verdicts": [row]}
        with self.assertRaises(ValueError) as ctx:
            gate.check_review(fake_evidence, REPO, 1, datetime.fromisoformat(row["at"]), current=(BASE, HEAD, TREE))
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), "unhashed review markdown")

    def test_stale_pr_base_after_main_advances_holds(self):
        # Synthetic #262: PR base, merge_commit parents, compare behind_by=0, Actions and journal all match BASE.
        for new_main in ("e" * 40, BASE[:-1] + "e"):
            with self.subTest(new_main=new_main):
                self.setUp()
                self.api["git/ref/heads/main"] = {"object": {"sha": new_main}}
                with self.assertRaisesRegex(ValueError, "^main differs from PR base; update the PR$"):
                    self.check(self.writers, self.approval)
                with TemporaryDirectory() as tmp:
                    self.directory = Path(tmp)
                    with self.assertRaisesRegex(ValueError, "^main differs from PR base; update the PR$"):
                        self.check()

    def test_main_moved_during_verification_holds(self):
        new_main = BASE[:-1] + "e"
        for point in ("actions/runs/2", "second_pr"):
            with self.subTest(point=point), TemporaryDirectory() as tmp:
                self.setUp()
                self.directory = Path(tmp)
                pulls_reads = 0

                def move(url, point=point):
                    nonlocal pulls_reads
                    if url.endswith("pulls/1"):
                        pulls_reads += 1
                        if point == "second_pr" and pulls_reads == 2:
                            self.api["git/ref/heads/main"] = {"object": {"sha": new_main}}
                    elif point == "actions/runs/2" and url.endswith("actions/runs/2"):
                        self.api["git/ref/heads/main"] = {"object": {"sha": new_main}}

                with self.assertRaisesRegex(ValueError, "^main moved during verification$"):
                    self.check(self.writers, self.approval, before_read=move)

        # Control: when both main and PR move before target() re-read, target() holds first.
        with TemporaryDirectory() as tmp:
            self.setUp()
            self.directory = Path(tmp)

            def move_both(url):
                if url.endswith("actions/runs/2"):
                    self.api["git/ref/heads/main"] = {"object": {"sha": new_main}}
                    self.pr["merge_commit_sha"] = "f" * 40

            with self.assertRaisesRegex(ValueError, "^PR moved during verification$"):
                self.check(self.writers, self.approval, before_read=move_both)

    def test_review_withdrawn_during_final_main_read_holds(self):
        for kind in ("record", "markdown"):
            with self.subTest(kind=kind), TemporaryDirectory() as tmp:
                self.setUp()
                self.directory = Path(tmp)
                if kind == "markdown":
                    _, row = self._write_md_approval()
                else:
                    row = self.approval
                records.append(self.directory, 1, self.writers)
                records.append(self.directory, 1, row)
                main_reads = 0

                def withdraw_on_final_main(url):
                    nonlocal main_reads
                    if url.endswith("git/ref/heads/main"):
                        main_reads += 1
                        if main_reads == 2:
                            records.append(
                                self.directory, 1,
                                row | dict(id=f"wd-{kind}", result="withdrawn", withdraws=row["id"],
                                           at="2025-01-01T00:00:02Z"),
                            )
                    return self.api[url.removeprefix(f"repos/{REPO}/")]

                with self.assertRaisesRegex(ValueError, "^no current independent integration review$"):
                    gate.verify(REPO, 1, self.directory, withdraw_on_final_main)
                self.assertEqual(main_reads, 2)

    def test_unreadable_main_head_holds(self):
        import subprocess
        bad_responses = (
            None, [], {}, {"object": None}, {"object": {}},
            {"object": {"sha": "short"}},
            {"object": {"sha": BASE[:39]}},
            {"object": {"sha": BASE + "a"}},
            {"object": {"sha": BASE + "\n"}},
            {"object": {"sha": BASE.upper()}},
            {"ref": "refs/heads/other", "object": {"sha": BASE}},
            {"object": {"sha": BASE, "type": "tag"}},
        )
        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, self.approval)

        def check_bad(read):
            with self.assertRaises(ValueError) as ctx:
                gate.verify(REPO, 1, self.directory, read)
            self.assertIs(type(ctx.exception), ValueError)
            self.assertEqual(str(ctx.exception), "cannot read main head")

        del self.api["git/ref/heads/main"]
        check_bad(lambda url: self.api[url.removeprefix(f"repos/{REPO}/")])
        for exc in (OSError("offline"), subprocess.CalledProcessError(1, ["gh"])):
            with self.subTest(exc=type(exc).__name__):
                def fail(url, exc=exc):
                    if url.endswith("git/ref/heads/main"):
                        raise exc
                    return self.api[url.removeprefix(f"repos/{REPO}/")]
                check_bad(fail)
        for bad in bad_responses:
            with self.subTest(bad=bad):
                self.api["git/ref/heads/main"] = bad
                check_bad(lambda url: self.api[url.removeprefix(f"repos/{REPO}/")])

        # Second read failure (after check_actions) must also report cannot read main head.
        for second in ("delete", "corrupt", "trailing"):
            with self.subTest(second=second):
                self.api["git/ref/heads/main"] = {"object": {"sha": BASE}}

                def break_second(url, second=second):
                    if url.endswith("actions/runs/2"):
                        if second == "delete":
                            del self.api["git/ref/heads/main"]
                        elif second == "corrupt":
                            self.api["git/ref/heads/main"] = {"object": {"sha": "bad"}}
                        else:
                            self.api["git/ref/heads/main"] = {"object": {"sha": BASE + "a"}}
                    return self.api[url.removeprefix(f"repos/{REPO}/")]

                check_bad(break_second)

        # CLI main() must propagate the specific reason.
        out, err = StringIO(), StringIO()
        orig_verify = gate.verify

        def cli_read(url):
            if url.endswith("git/ref/heads/main"):
                raise subprocess.CalledProcessError(1, ["gh"])
            return self.api[url.removeprefix(f"repos/{REPO}/")]

        with patch("sys.argv", ["merge_evidence.py", REPO, "1", str(self.directory)]), \
                patch.object(gate, "verify", side_effect=lambda r, n, d: orig_verify(r, n, d, cli_read)), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(gate.main(), 1)
        self.assertEqual(err.getvalue().strip(), "hold: cannot read main head")

    def test_wrong_repo_or_pr_number_holds_without_reading_main(self):
        for label, mutate in (
                ("repo", lambda pr: pr["base"]["repo"].__setitem__("full_name", "other/project")),
                ("number", lambda pr: pr.__setitem__("number", 2)),
                ("bool_number", lambda pr: pr.__setitem__("number", True))):
            with self.subTest(case=label):
                self.setUp()
                mutate(self.pr)
                urls = []

                def read(url):
                    urls.append(url)
                    return self.api[url.removeprefix(f"repos/{REPO}/")]

                records.append(self.directory, 1, self.writers)
                records.append(self.directory, 1, self.approval)
                with self.assertRaisesRegex(ValueError, "^PR is not ready$"):
                    gate.verify(REPO, 1, self.directory, read)
                self.assertNotIn(f"repos/{REPO}/git/ref/heads/main", urls)

    def test_non_main_base_pr_holds_without_reading_main(self):
        self.pr["base"]["ref"] = "release"
        urls = []

        def read(url):
            urls.append(url)
            return self.api[url.removeprefix(f"repos/{REPO}/")]

        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, self.approval)
        with self.assertRaisesRegex(ValueError, "^PR is not ready$"):
            gate.verify(REPO, 1, self.directory, read)
        self.assertNotIn(f"repos/{REPO}/git/ref/heads/main", urls)

    def test_happy_path_output_and_call_count_add_only_two_main_reads(self):
        urls = []
        events = []

        def read(url):
            urls.append(url)
            events.append(url)
            return self.api[url.removeprefix(f"repos/{REPO}/")]

        orig_vjm = records.verify_journal_markdown
        orig_cr = gate.check_review

        def wrap_vjm(*args, **kwargs):
            events.append("verify_journal_markdown")
            return orig_vjm(*args, **kwargs)

        def wrap_cr(*args, **kwargs):
            events.append("check_review")
            return orig_cr(*args, **kwargs)

        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, self.approval)
        with patch.object(gate.records, "verify_journal_markdown", side_effect=wrap_vjm), \
                patch.object(gate, "check_review", side_effect=wrap_cr):
            result = gate.verify(REPO, 1, self.directory, read)
        self.assertEqual(result, dict(repository=REPO, pr=1, base=BASE,
                         head=HEAD, tree=TREE, jobs={"design": 1, "regression": 2}))
        main_url = f"repos/{REPO}/git/ref/heads/main"
        expected = [
            f"repos/{REPO}/pulls/1",
            main_url,
            f"repos/{REPO}/commits/{MERGE}",
            f"repos/{REPO}/compare/{BASE}...{HEAD}",
            f"repos/{REPO}/actions/runs?event=pull_request&head_sha={HEAD}&per_page=100",
            f"repos/{REPO}/commits/{HEAD}/check-runs?filter=latest&per_page=100",
            f"repos/{REPO}/actions/runs/1",
            f"repos/{REPO}/actions/runs/1/attempts/1/jobs?per_page=100",
            f"repos/{REPO}/actions/runs/2",
            f"repos/{REPO}/actions/runs/2/attempts/1/jobs?per_page=100",
            f"repos/{REPO}/actions/runs?event=pull_request&head_sha={HEAD}&per_page=100",
            f"repos/{REPO}/pulls/1",
            main_url,
        ]
        self.assertEqual(urls, expected)
        self.assertEqual(
            events[-5:],
            [
                f"repos/{REPO}/pulls/1",
                main_url,
                "verify_journal_markdown",
                "check_review",
                "verify_journal_markdown",
            ],
        )

    def test_journal_changed_during_verification_holds(self):
        for kind in ("record", "markdown"):
            for point in ("after_evidence", "during_check_review", "deleted_during_check_review",
                          "after_check_review"):
                with self.subTest(kind=kind, point=point), TemporaryDirectory() as tmp:
                    self.setUp()
                    self.directory = Path(tmp)
                    if kind == "markdown":
                        _, row = self._write_md_approval()
                    else:
                        row = self.approval
                    records.append(self.directory, 1, self.writers)
                    records.append(self.directory, 1, row)
                    withdrawal = row | dict(
                        id=f"wd-{kind}-{point}", result="withdrawn", withdraws=row["id"],
                        at="2025-01-01T00:00:02Z",
                    )

                    def append_in_thread():
                        t = threading.Thread(target=records.append, args=(self.directory, 1, withdrawal))
                        t.start()
                        t.join()

                    orig_ev = gate.records.evidence
                    orig_vjm = gate.records.verify_journal_markdown
                    orig_cr = gate.check_review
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
                        res = orig_vjm(*args, **kwargs)
                        if vjm_calls == 2 and point == "deleted_during_check_review":
                            (self.directory / "1.jsonl").unlink()
                        return res

                    def wrap_cr(*args, **kwargs):
                        res = orig_cr(*args, **kwargs)
                        if point == "after_check_review":
                            append_in_thread()
                        return res

                    with patch.object(gate.records, "evidence", side_effect=wrap_ev), \
                            patch.object(gate.records, "verify_journal_markdown", side_effect=wrap_vjm), \
                            patch.object(gate, "check_review", side_effect=wrap_cr), \
                            self.assertRaisesRegex(ValueError, "^review journal changed during verification$"):
                        gate.verify(REPO, 1, self.directory,
                                    lambda url: self.api[url.removeprefix(f"repos/{REPO}/")])
                    self.assertEqual(vjm_calls, 2)

    def test_m3_non_dict_actions_response_keeps_type_error(self):
        for bad in (None, [], 123, True, "text"):
            with self.subTest(bad=bad):
                self.setUp()
                self.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"] = bad
                with self.assertRaises(TypeError):
                    gate.observe_actions(lambda url: self.api[url], 1, BASE, HEAD, REPO)
                err = StringIO()
                with patch("sys.argv", ["merge_evidence.py", REPO, "1", str(self.directory)]), \
                        patch.object(gate, "github", side_effect=lambda url: self.api[url.removeprefix(f"repos/{REPO}/")]), \
                        redirect_stderr(err):
                    self.assertEqual(gate.main(), 1)
                self.assertEqual(err.getvalue(), "hold: missing or unreadable evidence\n")

    def test_l3_and_l4_extracted_helper_boundaries(self):
        from datetime import timezone
        now = datetime(2025, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
        # L3: direct check_review accepts truthy non-bool verified identically to base.
        for truthy in (1, "yes", ["ok"]):
            row = self.approval | dict(verified=truthy, at="2025-01-01T00:00:00Z", expires="2025-01-02T00:00:01Z")
            ev = {"writers": {"1": {"families": ["codex"], "complete": True}}, "verdicts": [row]}
            gate.check_review(ev, REPO, 1, now, directory=self.directory, current=(BASE, HEAD, TREE))
        # L4: is_valid_approval rejects expires == now, blank refs, and missing revoked.
        base_ok = self.approval | dict(verified=True, expires="2025-01-02T00:00:01Z")
        self.assertTrue(gate.is_valid_approval(base_ok, now))
        self.assertFalse(gate.is_valid_approval(base_ok | dict(expires="2025-01-02T00:00:00Z"), now))
        self.assertFalse(gate.is_valid_approval(base_ok | dict(component="   "), now))
        self.assertFalse(gate.is_valid_approval(base_ok | dict(composition="   "), now))
        no_rev = dict(base_ok)
        del no_rev["revoked"]
        self.assertFalse(gate.is_valid_approval(no_rev, now))
        # L4: verify_journal rejects expected_bytes mismatch and future verdict when now is passed.
        records.append(self.directory, 1, self.writers)
        records.append(self.directory, 1, self.approval)
        raw = (self.directory / "1.jsonl").read_bytes()
        gate.verify_journal(self.directory, REPO, 1, BASE, HEAD, TREE, now, expected_bytes=raw)
        with self.assertRaisesRegex(ValueError, "review journal changed during verification"):
            gate.verify_journal(self.directory, REPO, 1, BASE, HEAD, TREE, now, expected_bytes=raw + b"x")
        with self.assertRaisesRegex(ValueError, "future journal entry|incomplete writer history"):
            gate.verify_journal(
                self.directory, REPO, 1, BASE, HEAD, TREE,
                datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc), expected_bytes=raw,
            )

    def test_pr300_l4_run_identity_approval_and_verify_journal_now(self):
        from datetime import timezone
        # _run_identity: wrong workflow path on single-run re-read (list run stays valid) holds.
        self.api["actions/runs/1"] = self.runs[0] | {"path": ".github/workflows/other.yml"}
        with self.assertRaisesRegex(ValueError, "wrong workflow or revision"):
            gate.observe_actions(lambda url: self.api[url], 1, BASE, HEAD, REPO)
        with self.assertRaisesRegex(ValueError, "wrong workflow or revision"):
            gate._run_identity(self.runs[0] | {"path": ".github/workflows/other.yml"},
                               gate.WORKFLOWS["design"], 1, BASE, HEAD, REPO)
        self.api["actions/runs/1"] = self.runs[0]

        # _run_identity: PR number binding rejects other PR number and boolean True with same SHAs.
        for bad_num in (2, True):
            with self.subTest(bad_pr_number=bad_num):
                bad_run = self.runs[0] | {"pull_requests": [self.pr | {"number": bad_num}]}
                with self.assertRaises(ValueError):
                    gate._run_identity(bad_run, gate.WORKFLOWS["design"], 1, BASE, HEAD, REPO)

        # is_valid_approval: verified and result == "pass" checks must hold directly.
        now = datetime(2025, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
        base_ok = self.approval | dict(verified=True, expires="2025-01-02T00:00:01Z")
        self.assertTrue(gate.is_valid_approval(base_ok, now))
        for bad_verified in (False, 0, None):
            self.assertFalse(gate.is_valid_approval(base_ok | dict(verified=bad_verified), now))
        no_verified = dict(base_ok)
        del no_verified["verified"]
        self.assertFalse(gate.is_valid_approval(no_verified, now))
        for bad_result in ("reject", "resolved", "withdrawn", "", None):
            self.assertFalse(gate.is_valid_approval(base_ok | dict(result=bad_result), now))

        # verify_journal: `now` must be forwarded to check_review (not replaced with wall clock).
        # Case 1: approval expired relative to wall clock (2025-01-02) must PASS when now is earlier.
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            records.append(d, 1, self.writers)
            records.append(d, 1, self.approval | dict(expires="2025-01-02T00:00:00Z"))
            gate.verify_journal(d, REPO, 1, BASE, HEAD, TREE,
                                datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc))
            with self.assertRaisesRegex(ValueError, "no current independent integration review"):
                gate.verify_journal(d, REPO, 1, BASE, HEAD, TREE,
                                    datetime(2025, 1, 2, 0, 0, 1, tzinfo=timezone.utc))
        # Case 2: approval valid at wall clock (expires 2090) must FAIL when now is after expiry.
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            records.append(d, 1, self.writers)
            records.append(d, 1, self.approval | dict(expires="2090-01-01T00:00:00Z"))
            with self.assertRaisesRegex(ValueError, "no current independent integration review"):
                gate.verify_journal(d, REPO, 1, BASE, HEAD, TREE,
                                    datetime(2095, 1, 1, 0, 0, 0, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
