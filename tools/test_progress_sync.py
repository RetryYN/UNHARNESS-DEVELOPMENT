"""Host PR reconciliation across missed notifications, partial reads and revised plans."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import current_state
import progress_sync as sync
from test_development import batch, case, receipts
from test_issue_intake import issue as issue_row
import test_merge_evidence as api_fixture
from test_merge_evidence import BASE, HEAD, MERGE, REPO, TREE
from test_next_work import task


CURRENT_BODY = current_state.generated(["old automatic"]) + "\nkeep"


class Progress(unittest.TestCase):
    def setUp(self):
        api = api_fixture.Gate()
        api.setUp()
        self.addCleanup(api.doCleanups)
        self.pr, self.api = api.pr, api.api
        self.pr["updated_at"] = "2026-12-29T00:00:00Z"
        for key in ("base", "head"):
            self.pr[key]["repo"] = dict(full_name=REPO)
        self.host = batch("A", ".", BASE)
        self.host["live"]["A"]["accepted_head"] = HEAD
        self.tasks = self.host["board"]["tasks"]
        self.tasks.extend([task("B", owners=["ag"], needs=["A"]), task("C", owners=["ag"])])
        self.link = dict(repo=REPO, number=1, head=HEAD, recipient="owner",
                         run=self.host["live"]["A"]["snapshot"]["run"])
        self.links = {"A": self.link, "B": None, "C": None}
        self.snapshot = dict(repo=REPO, base=BASE, pulls=[dict(number=1, head=HEAD, updated=self.pr["updated_at"])],
                             invalid_pulls=[], missing_pulls=[])

    def read(self, path):
        return self.api[path.removeprefix(f"repos/{REPO}/")]

    def project(self):
        return sync.rebuild(self.host, self.snapshot, self.links, self.read)

    def decide(self, kind):
        self.link["decision"] = dict(repo=REPO, number=self.link["number"], head=HEAD, base=BASE, run=self.link["run"],
                                     kind=kind, verified=True, ref="original", commit=MERGE,
                                     recipient="owner", valid=True)

    def merge(self):
        self.snapshot.update(pulls=[], base=MERGE)
        self.pr.update(state="closed", merged=True)
        self.main_query = f"actions/runs?event=push&branch=main&head_sha={MERGE}&per_page=100"
        self.runs, self.jobs = [], []
        self.api[self.main_query] = dict(total_count=2, workflow_runs=self.runs)
        for i, (name, path) in enumerate(sync.merge_evidence.WORKFLOWS.items(), 3):
            result = dict(head_sha=MERGE, run_attempt=2, status="completed", conclusion="success")
            self.runs.append(dict(result, id=i, repository=dict(full_name=REPO), head_branch="main",
                                  event="push", path=path))
            job = dict(result, id=i+10, run_id=i, name=name)
            self.jobs.append(job)
            self.api[f"actions/runs/{i}/attempts/2/jobs?per_page=100"] = dict(total_count=1, jobs=[job])

    def record_receipt(self):
        self.link.update(request=self.host["orders"]["A"]["run"], base=BASE)
        self.decide("received")
        self.link["decision"]["request"] = self.link["request"]

    def reader(self, body=CURRENT_BODY):
        """Answer the real paginated inventory and PR detail reads."""
        prefix = f"repos/{REPO}/"
        issue = issue_row(1)
        issue["body"] = body
        pulls = [dict(pr, html_url=f"https://github.com/{REPO}/pull/{pr['number']}",
                      head=dict(pr["head"], ref="topic"))
                 for path, pr in self.api.items() if path.startswith("pulls/") and pr is not None]
        issues = [issue] + [dict(pr, pull_request={}) for pr in pulls]

        def get(path, paginate):
            path = path.removeprefix(prefix)
            if path.startswith("issues?"):
                return [issues] if paginate else [max(issues, key=lambda row: row["number"])]
            if path.startswith("pulls?"):
                return [[pr for pr in pulls if pr["state"] == "open"]]
            if path == "git/ref/heads/main":
                return {"object": {"sha": self.snapshot["base"]}}
            if path == "issues/1":
                return issue
            return self.read(prefix + path)

        return get

    def refresh(self, *, previous=None, body=CURRENT_BODY):
        get = self.reader(body)
        if previous is None:
            return sync.refresh(self.host, REPO, self.links, get)
        return sync.refresh(self.host, REPO, self.links, get, previous=previous)

    def renumber_pr(self, number=11):
        self.pr["number"] = self.link["number"] = self.snapshot["pulls"][0]["number"] = number
        self.api[f"pulls/{number}"] = self.api.pop("pulls/1")

    def add_draft(self, number=12):
        pr = self.api[f"pulls/{number}"] = deepcopy(self.pr)
        pr.update(number=number, state="open", merged=False, draft=True)
        return pr

    def test_full_refresh_without_notification_and_no_duplicate_assignment(self):
        self.tasks[0]["state"] = "done"
        original = deepcopy(self.host)
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.decide("reviewed")
        self.assertEqual(self.project()["states"]["A"], "merge")
        self.decide("rejected")
        self.assertEqual(self.project()["states"]["A"], "rejected")
        self.link.pop("decision")
        self.merge()
        before = self.project()
        self.assertEqual(before["states"]["A"], "receive")
        self.assertEqual(before["roadmap"]["assigned"], {"ag": "C"})
        self.decide("received")
        after = self.project()
        self.assertEqual(after, self.project())
        self.assertEqual(after["remaining"], ["B", "C"])
        self.assertEqual(after["roadmap"]["assigned"], {"ag": "B"})
        self.assertEqual(original, self.host)
        self.assertIn("Open PR 0 件", after["block"])
        self.assertIn("#1 受領済み", after["block"])
        self.assertIn("ボードの残作業 2 件", after["block"])
        self.assertIn(f"未計画機能 {len(after['roadmap']['unplanned'])} 件", after["block"])
        self.host["orders"]["A"]["run"] = "revised"
        self.assertEqual(self.project()["states"]["A"], "refresh")
        self.assertIn("A", self.project()["remaining"])

    def test_no_acceptance_on_mismatched_receipts_or_unmerged_close(self):
        self.merge()
        for field, bad in (("number", 2), ("repo", "other/owner"), ("commit", BASE), ("base", HEAD),
                           ("run", "old"), ("head", BASE), ("recipient", "other"), ("verified", False)):
            self.decide("received")
            self.link["decision"][field] = bad
            with self.subTest(field=field):
                self.assertIn("A", self.project()["remaining"])
        self.decide("received")
        self.pr["merged"] = False
        self.assertEqual(self.project()["states"]["A"], "closed")

    def test_main_push_wait_incident_and_success_before_receipt(self):
        self.renumber_pr()
        self.merge()
        # A later main commit cannot substitute for the particular merge.
        self.snapshot["base"] = TREE
        self.api[f"compare/{MERGE}...{TREE}"] = {"behind_by": 0}
        run, job = self.runs[1], self.jobs[1]
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            run.update(status=status, conclusion=None)
            waiting = self.refresh()
            self.assertEqual(waiting["states"], {"A": "check_main_ci"})
            self.assertIn("#11 本線 CI 待ち", waiting["preview"])
            self.assertEqual(waiting["checkpoint"]["pending"], [11])
            self.assertEqual(waiting["roadmap"]["assigned"], {"ag": "C"})
        run["status"] = "completed"
        for run["conclusion"], job["conclusion"] in (("failure", "timed_out"), ("success", "skipped"),
                                                      ("cancelled", "cancelled")):
            failed = self.refresh(previous=waiting["checkpoint"])
            self.assertEqual(failed["states"], {"A": "investigate_main_ci"})
            self.assertIn("#11 本線 CI 異常", failed["preview"])
            self.assertEqual(failed["roadmap"]["assigned"], {"ag": "C"})
            with patch.dict(self.runs[0], status="in_progress", conclusion=None):
                self.assertEqual(self.refresh()["states"]["A"], "investigate_main_ci")
        run["conclusion"] = job["conclusion"] = "success"
        ready = self.refresh(previous=failed["checkpoint"])
        self.assertEqual(ready["states"], {"A": "receive"})
        self.assertIn("#11 受領担当", ready["preview"])
        self.assertEqual(ready["roadmap"]["assigned"], {"ag": "C"})

    def test_main_run_without_jobs_can_only_trigger_investigation(self):
        self.renumber_pr()
        self.merge()
        self.snapshot["base"] = TREE
        self.api[f"compare/{MERGE}...{TREE}"] = {"behind_by": 0}
        run = self.runs[0]
        self.api["actions/runs/3/attempts/2/jobs?per_page=100"] = dict(total_count=0, jobs=[])
        for outcome in ("startup_failure", "action_required", "cancelled", "timed_out",
                        "failure", "stale", "skipped", "neutral"):
            with self.subTest(outcome=outcome):
                run["conclusion"] = outcome
                report = self.refresh()
                self.assertEqual(report["states"]["A"], "investigate_main_ci")
                self.assertIn("#11 本線 CI 異常", report["preview"])
                self.assertEqual(report["checkpoint"]["pending"], [11])
                self.assertEqual(report["roadmap"]["assigned"], {"ag": "C"})
        run["conclusion"] = "startup_failure"
        with patch.dict(self.runs[1], status="queued", conclusion=None):
            self.assertEqual(self.refresh()["states"]["A"], "investigate_main_ci")
        with patch.dict(self.runs[1], head_sha=TREE):
            self.assertEqual(self.refresh()["states"]["A"], "unavailable")
        with patch.dict(self.jobs[1], run_attempt=1):
            self.assertEqual(self.refresh()["states"]["A"], "unavailable")

    def test_empty_main_jobs_require_a_verified_terminal_run_and_complete_list(self):
        self.renumber_pr()
        self.merge()
        run = self.runs[1]
        run["conclusion"] = "startup_failure"
        path = "actions/runs/4/attempts/2/jobs?per_page=100"
        self.api[path] = empty = dict(total_count=0, jobs=[])
        for record, change in (
            (run, dict(conclusion="success")), (run, dict(conclusion=None)), (run, dict(conclusion="unknown")),
            (run, dict(status="queued")), (run, dict(head_sha=HEAD)), (run, dict(event="pull_request")),
            (empty, dict(total_count=1)), (empty, dict(total_count=False)), (empty, dict(jobs=None)),
            (empty, dict(jobs={})),
            (empty, dict(total_count=2, jobs=[dict(self.jobs[1], conclusion=run["conclusion"])])),
            (empty, dict(total_count=1, jobs=[dict(self.jobs[1], name="other", conclusion="failure")])),
        ):
            with self.subTest(change=change), patch.dict(record, change):
                held = self.refresh()
                self.assertEqual(held["states"]["A"], "unavailable")
                self.assertIsNone(held["preview"])
                self.assertEqual(held["checkpoint"]["pending"], [11])
        for missing in ("jobs", "total_count"):
            with self.subTest(missing=missing), patch.dict(empty):
                del empty[missing]
                self.assertEqual(self.refresh()["states"]["A"], "unavailable")
        del self.api[path]
        self.assertEqual(self.refresh()["states"]["A"], "unavailable")

    def test_old_empty_attempt_cannot_report_a_new_main_run_as_cancelled(self):
        self.merge()
        self.runs[1]["conclusion"] = "cancelled"
        path = "actions/runs/4/attempts/2/jobs?per_page=100"
        self.api[path] = dict(total_count=0, jobs=[])

        def read(url):
            if url.endswith(path):
                self.runs[1].update(run_attempt=3, status="queued", conclusion=None)
            return self.read(url)

        held = sync.rebuild(self.host, self.snapshot, self.links, read)
        self.assertEqual(held["states"]["A"], "unavailable")
        self.assertEqual(self.project()["states"]["A"], "check_main_ci")
        self.runs[1].update(status="completed", conclusion="success")
        self.api["actions/runs/4/attempts/3/jobs?per_page=100"] = dict(
            total_count=1, jobs=[dict(self.jobs[1], run_attempt=3)])
        self.assertEqual(self.project()["states"]["A"], "receive")

    def test_main_push_requires_complete_bound_current_attempts(self):
        self.renumber_pr()
        self.merge()
        run, job = self.runs[0], self.jobs[0]
        jobs = self.api["actions/runs/3/attempts/2/jobs?per_page=100"]
        for record, change in (
            (jobs, dict(total_count=0)), (jobs, dict(total_count=2)),
            (jobs, dict(total_count=2, jobs=[job, dict(job, name="other")])),
            (jobs, dict(total_count=2, jobs=[job, dict(job, id=15)])),
            (self.api[self.main_query], dict(total_count=3)),
            (self.api[self.main_query], dict(total_count=1, workflow_runs=self.runs[:1])),
            (self.api[self.main_query], dict(total_count=3, workflow_runs=self.runs+[run])),
            (run, dict(event="pull_request")), (run, dict(head_branch="topic")),
            (run, dict(repository=dict(full_name="other/project"))), (run, dict(head_sha=HEAD)),
            (run, dict(path=self.runs[1]["path"])), (run, dict(status="unknown")),
            (run, dict(status="waiting", conclusion="success")), (job, dict(status="in_progress")),
            (job, dict(run_id=4)), (job, dict(run_attempt=1)), (job, dict(head_sha=HEAD)),
            (job, dict(name="other")), (job, dict(conclusion="failure")),
        ):
            with self.subTest(change=change), patch.dict(record, change):
                held = self.refresh()
                self.assertEqual(held["states"], {"A": "unavailable"})
                self.assertIsNone(held["preview"])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
        del self.api[self.main_query]
        self.assertEqual(self.refresh()["states"], {"A": "unavailable"})
        self.decide("received")
        self.assertEqual(self.refresh()["states"], {"A": "received"})
        self.record_receipt()
        self.assertEqual(self.refresh()["states"], {"A": "received"})

    def test_main_workflows_cannot_share_a_job(self):
        self.renumber_pr()
        self.merge()
        (first, second), (one, two) = self.runs, self.jobs
        self.assertEqual(self.refresh()["states"], {"A": "receive"})
        for outcomes in (("success", "success"), ("success", "failure"), ("failure", "success"),
                         ("cancelled", "timed_out")):
            for record, outcome in zip(((first, one), (second, two)), outcomes):
                for row in record:
                    row["conclusion"] = outcome
            expected = "receive" if outcomes == ("success", "success") else "investigate_main_ci"
            with self.subTest(outcomes=outcomes):
                with patch.dict(two, id=one["id"]):
                    held = self.refresh()
                    self.assertEqual(held["states"], {"A": "unavailable"})
                    self.assertIsNone(held["preview"])
                    self.assertEqual(held["checkpoint"]["pending"], [11])
                    self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
                self.assertEqual(self.refresh()["states"], {"A": expected})

    def test_shared_job_check_covers_extra_jobs_but_not_unread_runs(self):
        self.merge()
        run, (one, two) = self.runs[1], self.jobs
        jobs = self.api["actions/runs/4/attempts/2/jobs?per_page=100"]
        for extra, expected in ((one["id"], "unavailable"), (99, "receive")):
            with self.subTest(extra=extra), patch.dict(
                    jobs, total_count=2, jobs=[two, dict(two, id=extra, name="other")]):
                self.assertEqual(self.project()["states"], {"A": expected})
        # Jobs of an unfinished run are not evidence yet, so they are not read.
        with patch.dict(two, id=one["id"]), patch.dict(run, status="in_progress", conclusion=None):
            self.assertEqual(self.project()["states"], {"A": "check_main_ci"})
            with patch.dict(self.runs[0], conclusion="failure"), patch.dict(one, conclusion="failure"):
                self.assertEqual(self.project()["states"], {"A": "investigate_main_ci"})
        with patch.dict(run, conclusion="startup_failure"), patch.dict(jobs, total_count=0, jobs=[]):
            self.assertEqual(self.project()["states"], {"A": "investigate_main_ci"})

    def test_rerun_during_main_job_lookup_holds_stale_results(self):
        self.merge()
        self.runs[0]["conclusion"] = self.jobs[0]["conclusion"] = "failure"

        def read(path):
            if path.endswith("runs/4/attempts/2/jobs?per_page=100"):
                self.runs[0].update(run_attempt=3, status="queued", conclusion=None)
            return self.read(path)

        result = sync.rebuild(self.host, self.snapshot, self.links, read)
        self.assertEqual(result["states"], {"A": "unavailable"})
        self.assertEqual(self.project()["states"], {"A": "check_main_ci"})

    def test_missing_merge_evidence_stays_pending_across_a_replan(self):
        self.renumber_pr()
        self.merge()
        self.decide("received")
        for field, value, state in (("recipient", "other", "unavailable"), ("commit", HEAD, "unavailable"),
                                    ("run", "other", "unavailable")):
            with self.subTest(field=field), patch.dict(self.link["decision"], {field: value}):
                held = self.refresh()
                self.assertEqual(held["states"]["A"], state)
                self.assertIsNone(held["preview"])
                self.assertEqual(held["checkpoint"]["pending"], [11])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
                self.assertEqual(self.refresh(previous=held["checkpoint"])["checkpoint"], held["checkpoint"])
        with patch.dict(self.pr["base"], sha="f" * 40):
            held = self.refresh()
            self.assertEqual(held["states"]["A"], "refresh")
            self.assertEqual(held["checkpoint"]["pending"], [11])
        for key, value in (("number", 91), ("number", 1), ("number", 9), ("repo", "another/owner")):
            with self.subTest(key=key), patch.dict(self.link, {key: value}):
                self.assertEqual(self.refresh()["checkpoint"]["pending"], [])
        with patch.dict(self.links, B=self.link):
            ambiguous = self.refresh()
            self.assertEqual(ambiguous["checkpoint"]["pending"], [11])
            self.assertEqual(ambiguous["pulls"], {})
            self.assertIsNone(ambiguous["preview"])
        previous = json.loads(json.dumps(held["checkpoint"]))
        self.assertEqual(self.refresh(previous=previous)["checkpoint"]["pending"], [])
        self.tasks.pop(0)
        self.links.pop("A")
        after = self.refresh(previous=previous)
        self.assertEqual(after["pulls"][11], "unmatched_merge")
        self.assertEqual(after["checkpoint"], previous)
        self.assertEqual(after, self.refresh(previous=after["checkpoint"]))

    def test_first_incomplete_read_survives_removal_of_the_task_and_link(self):
        self.renumber_pr()
        self.merge()
        self.record_receipt()
        for cause, change in (
                ("no details", patch.object(self, "read", side_effect=OSError)),
                ("missing merge", patch.dict(self.pr, merged=None)),
                ("different head", patch.dict(self.link, head=BASE)),
                ("different request", patch.dict(self.host["orders"]["A"], run="revised"))):
            with self.subTest(cause=cause):
                with change:
                    held = self.refresh()
                self.assertIsNone(held["preview"])
                self.assertEqual(held["pulls"], {})
                self.assertEqual(held["checkpoint"]["pending"], [11])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
                with patch.dict(self.links), patch.dict(self.host["board"], tasks=self.tasks[2:]):
                    del self.links["A"]
                    recovered = self.refresh(previous=held["checkpoint"])
                    self.assertEqual(recovered["pulls"], {11: "unmatched_merge"})
                    self.assertIn("#11 合流済み", recovered["preview"])
                    with patch.dict(self.pr, merged=False):
                        closed = self.refresh(previous=held["checkpoint"])
                        self.assertEqual(closed["checkpoint"]["pending"], [])
                self.assertEqual(self.refresh(previous=recovered["checkpoint"])["checkpoint"]["pending"], [])

    def test_changed_pr_base_requires_a_matching_plan_even_after_receipt(self):
        self.merge()
        self.decide("received")
        self.pr["base"]["sha"] = self.link["decision"]["base"] = "f"*40
        held = self.project()
        self.assertEqual(held["states"]["A"], "refresh")
        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})

    def test_drift_and_partial_records_do_not_block_independent_work(self):
        self.snapshot["pulls"].append(dict(number=2))
        self.assertEqual(self.project()["pulls"][2], "unbound")
        self.pr["head"]["sha"] = BASE
        self.assertEqual(self.project()["states"]["A"], "refresh")
        self.api.clear()
        held = self.project()
        self.assertEqual(held["states"]["A"], "unavailable")
        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
        self.snapshot["missing_pulls"] = [3]
        with self.assertRaises(ValueError):
            self.project()

    def test_public_preview_is_bounded_and_idempotent(self):
        self.pr["draft"] = True
        block = self.project()["block"]
        self.assertIn("#1 作成者", block)
        self.assertNotIn(self.link["run"], block)
        body = "## Header\n" + CURRENT_BODY
        first = current_state.place(body, block)
        self.assertEqual(current_state.place(first, block), first)
        self.assertTrue(first.endswith("keep"))

    def test_refresh_preserves_text_and_refuses_a_moving_inventory(self):
        issue = dict(title="progress", comments=0, user={"login": "owner"},
                     updated_at=self.pr["updated_at"], html_url=f"https://github.com/{REPO}/issues/1",
                     body=CURRENT_BODY)
        self.api["issues/1"] = issue
        digest = sha256(json.dumps(["progress", issue["body"], 0, "owner"]).encode()).hexdigest()
        self.snapshot["issues"] = {"1": dict(updated=issue["updated_at"], url=issue["html_url"], digest=digest)}

        def refresh():
            return sync.refresh(self.host, REPO, self.links, lambda path, _: self.read(path))

        with patch.object(sync.intake, "collect", return_value=self.snapshot):
            result = refresh()
            self.assertTrue(result["preview"].endswith("keep"))
            self.assertIn("進行役が独立判定を確認", result["preview"])
            self.assertEqual(result["issue_digest"], digest)
            with patch.dict(self.api, {"pulls/1": None}):
                held = refresh()
                self.assertIsNone(held["preview"])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
        with patch.object(sync.intake, "collect", side_effect=[self.snapshot, dict(self.snapshot, base=MERGE)]):
            with self.assertRaisesRegex(ValueError, "during projection"):
                refresh()
        with patch.object(sync.intake, "collect", return_value=self.snapshot):
            issue["body"] += " same-second edit"
            with self.assertRaises(ValueError):
                refresh()

    def test_absent_body_holds_only_the_preview(self):
        self.renumber_pr()
        held = self.refresh(body=None)
        self.assertIsNone(held["preview"])
        self.assertIn("missing issue body", held["preview_hold"])
        self.assertEqual(held["states"], {"A": "check_independent_review"})
        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})

    def test_mixed_legacy_body_holds_publication_until_manual_migration(self):
        self.renumber_pr()
        begin, end = current_state.BEGIN, current_state.END
        notes = "## 運用記録\r\n\r\n差戻し理由\r\n復旧課題\r\n"
        legacy = f"{begin}\r\n基準 aaaaaaa / Open PR 9 件\r\n{notes}{end}\r\nkeep"
        hold = self.refresh(body=legacy)
        self.assertIsNone(hold["preview"])
        self.assertIn("manual migration", hold["preview_hold"])
        self.assertEqual(hold["states"], {"A": "check_independent_review"})
        self.assertEqual(hold["roadmap"]["assigned"], {"ag": "C"})

        migrated = f"{begin}\r\n{end}\r\n\r\n{notes}keep"
        after = self.refresh(previous=hold["checkpoint"], body=migrated)
        preview = after["preview"]
        self.assertEqual(preview, migrated.replace(f"{begin}\r\n{end}", after["block"].replace("\n", "\r\n")))
        self.assertNotIn("Open PR 9 件", preview)
        self.assertEqual(self.refresh(previous=after["checkpoint"], body=preview)["preview"], preview)

    def test_missing_link_never_confirms_or_reassigns_a_task(self):
        self.links.pop("A")
        for state in ("open", "done"):
            self.tasks[0]["state"] = state
            result = self.project()
            self.assertIn("A", result["remaining"])
            self.assertEqual(result["roadmap"]["assigned"], {"ag": "C"})
            self.assertEqual(result["pulls"], {1: "unbound"})

    def test_closed_pr_receipt_must_still_be_in_main(self):
        self.merge()
        self.decide("received")
        self.host["live"]["A"].update(enabled=False, expires=0)
        self.assertEqual(self.project()["states"]["A"], "received")
        main = self.snapshot["base"] = "e"*40
        info = self.api[f"compare/{MERGE}...{main}"] = {}
        for behind in (1, False, None, "0"):
            info["behind_by"] = behind
            self.assertIn("A", self.project()["remaining"])
        info["behind_by"] = 0
        self.assertNotIn("A", self.project()["remaining"])
        self.decide("rejected")
        self.link["decision"]["base"] = HEAD
        self.assertNotEqual(self.project()["states"]["A"], "rejected")

    def test_unknown_pr_is_not_published_under_a_wrong_number(self):
        self.link.update(number=91, repo="another/owner")
        result = self.project()
        self.assertNotIn("#91", result["block"])
        self.assertIn("A", result["remaining"])

    def test_invalid_and_ambiguous_links_are_not_evidence(self):
        self.merge()
        self.decide("received")
        for n in (True, False, "1", 0, -1, [], 91):
            with self.subTest(number=n), patch.dict(self.link, number=n):
                result = self.project()
                self.assertEqual(result["pulls"], {})
                self.assertIn("A", result["remaining"])
        self.links["B"] = self.link
        result = self.project()
        self.assertEqual(result["pulls"], {})
        self.assertEqual(result["roadmap"]["assigned"], {"ag": "C"})

    def test_only_current_decisions_and_sources_apply(self):
        self.decide("rejected")
        self.link["decision"]["base"] = HEAD
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.decide("reviewed")
        self.link["decision"]["valid"] = False
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.merge()
        self.decide("received")
        self.host["board"]["observed"]["issue-1"]["version"] = "v2"
        self.assertEqual(self.project()["states"]["A"], "refresh")

    def test_parallel_merge_and_receipt_are_publishable_with_a_confirmed_old_base(self):
        self.renumber_pr()
        task_b, order, live = case("B", ".", BASE)
        self.tasks[1] = task_b
        self.host["orders"]["B"], self.host["live"]["B"] = order, live
        pr_b = self.add_draft()
        live["accepted_head"] = HEAD
        self.links["B"] = dict(self.link, number=12, run=live["snapshot"]["run"])
        for i in (1, 2):
            self.api[f"actions/runs/{i}"]["pull_requests"].append(pr_b)
        initial = self.refresh()
        self.assertEqual(initial["states"], {"A": "check_independent_review", "B": "draft"})
        self.assertIn("#12 作成者", initial["preview"])

        self.merge()
        comparison = self.api[f"compare/{BASE}...{MERGE}"] = {"behind_by": 0}
        pending = self.refresh()
        self.assertEqual(pending["states"], {"A": "receive", "B": "update_base"})
        self.assertIn("#11 受領担当", pending["preview"])
        self.assertIn("#12 旧基準のため更新待ち", pending["preview"])
        self.assertEqual(pending["roadmap"]["assigned"], {"ag": "C"})

        self.record_receipt()
        received = self.refresh()
        self.assertIn("#11 受領済み", received["preview"])
        self.assertEqual(received["remaining"], ["B", "C"])
        self.assertEqual(received, self.refresh())

        self.link["decision"]["ref"] = ""
        self.assertIsNone(self.refresh()["preview"])
        self.link["decision"]["ref"] = "original"
        self.assertIsNotNone(self.refresh()["preview"])
        for behind in (1, False, None):
            comparison["behind_by"] = behind
            with self.subTest(behind=behind):
                self.assertIsNone(self.refresh()["preview"])
        comparison.clear()
        self.assertIsNone(self.refresh()["preview"])
        comparison["behind_by"] = 0
        pr_b["base"]["sha"] = HEAD
        self.assertIsNone(self.refresh()["preview"])

        pr_b["base"]["sha"] = MERGE
        head_comparison = self.api[f"compare/{MERGE}...{HEAD}"] = {"behind_by": 1}
        self.assertIn("#12 旧基準のため更新待ち", self.refresh()["preview"])
        for behind in (0, "1", True):
            head_comparison["behind_by"] = behind
            with self.subTest(updated_base_ref_behind=behind):
                self.assertIsNone(self.refresh()["preview"])

    def test_verified_receipt_survives_policy_and_source_revisions_for_the_same_request(self):
        self.renumber_pr()
        self.merge()
        self.record_receipt()
        self.assertIn("#11 受領済み", self.refresh()["preview"])

        self.host["board"]["observed"]["issue-1"]["version"] = "v2"
        self.assertIn("#11 受領済み", self.refresh()["preview"])
        self.tasks[0]["sources"]["issue-1"] = "v2"
        with patch.object(sync.dev, "binding", return_value="process:revised-policy"):
            self.host["live"]["A"]["snapshot"]["run"] = "process:revised-policy"
            received = self.refresh()
            self.assertIn("#11 受領済み", received["preview"])
            self.assertEqual(received["remaining"], ["B", "C"])
            self.assertEqual(received["roadmap"]["assigned"], {"ag": "B"})
            for bad in (dict(request="different-request"), dict(run="process:revised-policy"),
                        dict(base=HEAD), dict(head=BASE), dict(commit=BASE), dict(recipient="other"),
                        dict(ref=" "), dict(verified=False), dict(valid=False), dict(revoked=True)):
                with self.subTest(record=bad), patch.dict(self.link["decision"], bad):
                    held = self.refresh()
                    self.assertIsNone(held["preview"])
                    self.assertIn("A", held["remaining"])
                    self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
            self.host["orders"]["A"]["run"] = "new-request"
            replaced = self.refresh()
            self.assertEqual(replaced["states"]["A"], "refresh")
            self.assertIn("A", replaced["remaining"])
            self.assertEqual(replaced["roadmap"]["assigned"], {"ag": "C"})

    def received_pr(self, archived, *steps):
        """The PR is merged and received. The process has the receipts of the given steps."""
        self.host["live"]["A"]["snapshot"].update(attempts=[], as_of=30)
        receipts(self.host, *steps)
        if archived:
            self.record_receipt()
        else:
            for key in ("request", "base"):
                self.link.pop(key, None)
            self.decide("received")
        return self.host["live"]["A"]["snapshot"]

    def retarget(self, target):
        """The order names another target from the start, so its run is another one as well."""
        order, snap = self.host["orders"]["A"], self.host["live"]["A"]["snapshot"]
        order["target"] = snap["target"] = target
        self.link["run"] = snap["run"] = sync.dev.identity(self.tasks[0], order)["run"]

    def expect(self, state):
        report = self.refresh()
        self.assertEqual(report["states"], {"A": state})
        done = state == "received"
        self.assertEqual(report["roadmap"]["assigned"], {"ag": "B" if done else "C"})
        self.assertEqual("A" in report["remaining"], not done)
        self.assertEqual(report["checkpoint"]["pending"], [] if done else [11])
        return report

    def test_receipt_needs_no_later_process_steps(self):
        self.renumber_pr()
        self.merge()
        build = ("scope", "spec", "red", "build")
        for archived in (False, True):
            for steps in ((), build, build + ("test", "observe", "judge", "feedback")):
                with self.subTest(archived=archived, steps=steps):
                    self.received_pr(archived, *steps)
                    self.expect("received")
            with self.subTest(archived=archived, live=None), patch.dict(self.host["live"]):
                del self.host["live"]["A"]
                self.assertEqual(self.refresh()["states"]["A"], "received" if archived else "unavailable")

    def test_process_return_reopens_a_received_pr_until_it_is_received_again(self):
        self.renumber_pr()
        self.merge()
        for archived in (False, True):
            for cause, back in (("実装差", "build"), ("証拠不足", "observe")):
                with self.subTest(archived=archived, cause=cause):
                    snap = self.received_pr(archived, "scope", "spec", "red", "build", "test", "observe", "judge")
                    snap["attempts"][-1]["cause"] = cause
                    self.assertIn("#11 受領後の差戻しまたは保留", self.expect("reopened")["preview"])
                    snap["covered"].remove("scope")  # The return itself can no longer be confirmed.
                    self.expect("reopened")
                    snap["covered"].insert(0, "scope")
                    # Starting the rework does not settle the return. Neither does receiving only a part of it.
                    redo = ("build", "test", "observe", "judge") if back == "build" else ("observe", "judge")
                    for step in redo:
                        receipts(self.host, step)
                        row = snap["attempts"][-1]
                        end = row.pop("received")
                        self.expect("reopened")
                        row["received"] = end
                        self.expect("received" if step == "judge" else "reopened")

    def test_rework_must_start_after_the_return(self):
        self.renumber_pr()
        self.merge()
        snap = self.received_pr(True, "scope", "spec", "red", "build", "test", "observe", "judge")
        returned = snap["attempts"][-1]
        returned["cause"] = "実装差"
        receipts(self.host, "build", "test", "observe", "judge")
        self.expect("received")
        snap["attempts"][7]["start"] = returned["received"]  # The same second does not prove a new start.
        self.expect("reopened")

    def test_return_from_beyond_the_target_reopens_until_its_source_is_received_again(self):
        self.renumber_pr()
        self.merge()
        done = ("scope", "spec", "red", "build", "test", "observe", "judge", "feedback")
        for archived in (False, True):
            for target, source, cause, back in (("judge", "feedback", "再発例", "red"),
                                                ("build", "judge", "期待の誤り", "spec"),
                                                ("build", "judge", "実装差", "build")):
                self.retarget(target)
                with self.subTest(archived=archived, target=target, cause=cause):
                    snap = self.received_pr(archived)
                    path = done[:done.index(source)+1]
                    receipts(self.host, *path)
                    self.expect("received")
                    returned = snap["attempts"][-1]
                    returned["cause"] = cause
                    self.expect("reopened")
                    with patch.dict(returned, received_version="v0"):
                        self.expect("reopened")
                    snap["covered"].remove(source)
                    self.expect("reopened")
                    snap["covered"].append(source)
                    for step in path[path.index(back):]:
                        receipts(self.host, step)
                        row = snap["attempts"][-1]
                        ends = {key: row.pop(key) for key in ("delivered", "received")}
                        self.expect("reopened")  # Running.
                        row["delivered"] = ends["delivered"]
                        self.expect("reopened")  # Delivered, but not received.
                        row["received"] = ends["received"]
                        self.expect("received" if step == source else "reopened")

    def test_undelivered_return_reopens_a_received_pr(self):
        self.renumber_pr()
        self.merge()
        snap = self.received_pr(True, "scope", "spec", "red", "build", "test", "observe", "judge")
        row = snap["attempts"][-1]
        row["cause"] = "実装差"
        with patch.dict(row, received_version="v0"):  # The author has not received this version of the return.
            self.expect("reopened")

    def test_new_run_settles_an_earlier_return_only_by_redoing_the_work(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        for old in (dict(run="process:first"), dict(plan="older"), dict(run="process:first", plan="older")):
            with self.subTest(old=old):
                snap = self.received_pr(True, *path)
                for row in snap["attempts"]:
                    row.update(old)
                self.expect("received")
                returned = snap["attempts"][-1]
                returned["cause"] = "実装差"
                self.expect("reopened")
                for step in path:
                    receipts(self.host, step)
                    self.expect("received" if step == "judge" else "reopened")
                with patch.dict(returned, cause="対応のない原因"):
                    if "plan" in old:
                        self.expect("reopened")
                    else:
                        self.assertEqual(self.refresh()["states"]["A"], "unavailable")
                with patch.dict(returned):
                    del returned["received"]
                    if "plan" in old:
                        self.expect("reopened")
                    else:
                        self.assertEqual(self.refresh()["states"]["A"], "unavailable")
                rebuilt = next(row for row in snap["attempts"][len(path):] if row["step"] == "build")
                with patch.dict(returned, received=rebuilt["start"]):  # The same second proves no new start.
                    self.expect("reopened")
                    # The new run can still do it again later, here after a return of its own.
                    snap["attempts"][-1]["cause"] = "実装差"
                    receipts(self.host, "build", "test", "observe", "judge")
                    self.expect("received")

    def test_rework_of_the_returned_run_does_not_date_an_older_receipt_of_another_run(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        for other in (dict(run="process:other"), dict(plan="other")):
            with self.subTest(other=other):
                snap = self.received_pr(True, *path, *path, "build")
                for row in snap["attempts"][len(path):]:
                    row.update(other)
                self.expect("received")
                snap["attempts"][-2]["cause"] = "実装差"
                self.expect("reopened")

    def test_new_run_redoes_only_a_return_that_was_received(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        for old in (dict(run="process:first"), dict(plan="older")):
            with self.subTest(old=old):
                snap = self.received_pr(True, *path)
                for row in snap["attempts"]:
                    row.update(old)
                returned = snap["attempts"][-1]
                returned["cause"] = "実装差"
                receipts(self.host, *path)
                self.expect("received")
                with patch.dict(returned, received_version="v0"):
                    self.expect("reopened")
                # The handoff form keeps one receipt per recipient. It is complete with the last of them.
                event = lambda who, at: dict(recipient=who, received_version="v1", received=at)
                rebuilt = next(row for row in snap["attempts"][len(path):] if row["step"] == "build")
                for events, state in (([event("author", 20)], "reopened"),
                                         ([event("author", 20), event("lead", 20)], "received"),
                                         ([event("author", 20), event("lead", rebuilt["start"])], "reopened"),
                                         ([event("author", 20), event("lead", rebuilt["start"]-1)], "received")):
                    for stale in ({}, dict(received=20, received_version="v1")):
                        with self.subTest(receipts=events, stale=stale), patch.dict(returned):
                            del returned["received"], returned["received_version"]
                            returned.update(stale, recipients=["author", "lead"], receipts=events)
                            self.expect(state)

    def test_attempt_that_was_not_counted_does_not_date_the_rework(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        for other in (dict(run="process:other"), dict(plan="other")):
            with self.subTest(other=other):
                snap = self.received_pr(True, *path, *path)
                for row in snap["attempts"][len(path):]:
                    row.update(other)
                snap["attempts"][-1]["cause"] = "実装差"
                receipts(self.host, "build")
                # This return names an input that was not used, so it is excluded and resets nothing.
                snap["attempts"][-1].update(cause="仕様の不足", input_attempts={"red": "other"})
                self.expect("reopened")
                receipts(self.host, "test", "observe", "judge")
                self.expect("reopened")

    def test_return_with_ambiguous_inputs_stays_open_in_its_own_run(self):
        self.renumber_pr()
        self.merge()
        for repeated, state in (((), "received"), (("build",), "reopened")):
            with self.subTest(repeated=repeated):
                snap = self.received_pr(True, "scope", "spec", "red", "build", *repeated, "test")
                snap["attempts"][-1]["cause"] = "実装差"
                receipts(self.host, "build", "test")
                self.expect(state)

    def test_run_that_was_ahead_redoes_the_work_from_the_destination(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        for other in (dict(run="process:other"), dict(plan="other")):
            for cause, back in (("実装差", "build"), ("期待の誤り", "spec")):
                with self.subTest(other=other, cause=cause):
                    snap = self.received_pr(True, *path, *path)
                    for row in snap["attempts"][len(path):]:
                        row.update(other)
                    snap["attempts"][-1]["cause"] = cause
                    for step in path[path.index(back):]:
                        self.expect("reopened")
                        receipts(self.host, step)
                    self.expect("received")

    def test_run_that_was_ahead_keeps_the_receipts_before_the_destination(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        snap = self.received_pr(True, *path[:3])
        snap["attempts"][-1]["cause"] = "何をもって失敗とするか不明"  # Its own return was settled, so spec has two attempts.
        receipts(self.host, *path[1:])
        spec = snap["attempts"][3]
        at = spec.pop("received")
        spec.pop("received_version")
        spec.update(recipients=["author", "lead"], receipts=[
            dict(recipient=who, received_version="v1", received=at) for who in ("author", "lead")])
        self.expect("received")
        done = len(snap["attempts"])
        receipts(self.host, *path)
        for row in snap["attempts"][done:]:
            row["run"] = "process:other"
        snap["attempts"][-1]["cause"] = "実装差"
        for step in path[3:]:
            self.expect("reopened")
            receipts(self.host, step)
        self.expect("received")

    def test_one_redo_settles_the_returns_of_two_runs(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        snap = self.received_pr(True, *path, "judge")
        # The run returned to spec itself. Before it started again, another run returned to build.
        snap["attempts"][-2]["cause"] = "期待の誤り"
        snap["attempts"][-1].update(run="process:other", cause="実装差")
        for step in path[1:]:
            self.expect("reopened")
            receipts(self.host, step)
        self.expect("received")

    def test_excluded_return_is_settled_by_a_receipt_of_its_step_alone(self):
        self.renumber_pr()
        self.merge()
        snap = self.received_pr(True, "scope", "spec", "red", "build")
        receipts(self.host, "judge")
        snap["attempts"][-1]["cause"] = "実装差"  # Its inputs were not received, so it returns nothing.
        self.expect("reopened")
        receipts(self.host, "test", "observe", "judge")
        self.expect("received")

    def test_return_from_a_step_unknown_to_the_current_plan_stays_open(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        snap = self.received_pr(True, *path)
        for row in snap["attempts"]:
            row["plan"] = "older"
        snap["attempts"][-1].update(step="audit", cause="実装差")
        receipts(self.host, *path)
        self.expect("reopened")
        # A finished step that the current plan does not know is no objection.
        snap["attempts"][-len(path)-1].pop("cause")
        snap["attempts"][-len(path)-2].update(step="judge", cause="実装差")
        self.expect("received")

    def test_unreadable_return_of_another_plan_confirms_nothing(self):
        self.renumber_pr()
        self.merge()
        path = ("scope", "spec", "red", "build", "test", "observe", "judge")
        snap = self.received_pr(True, *path)
        for row in snap["attempts"]:
            row["plan"] = "older"
        returned = snap["attempts"][-1]
        returned["cause"] = "実装差"
        receipts(self.host, *path)
        self.expect("received")
        for bad in (dict(received=returned["delivered"]-1), dict(received=snap["as_of"]+1), dict(received=returned["received"]+.5),
                    dict(start=-1), dict(start=returned["received"]), dict(delivered=None)):
            with self.subTest(bad=bad), patch.dict(returned, bad):
                held = self.refresh()
                self.assertEqual(held["states"], {"A": "unavailable"})
                self.assertIsNone(held["preview"])

    def test_every_end_of_a_wider_plan_is_read(self):
        self.renumber_pr()
        self.merge()
        full = batch("A", ".", BASE, "Full")
        self.host["orders"], self.host["live"] = full["orders"], full["live"]
        self.host["live"]["A"]["accepted_head"] = HEAD
        self.link["run"] = full["live"]["A"]["snapshot"]["run"]
        plan = sync.dev._compile(full["orders"]["A"]["config"])
        ends = plan["steps"].keys() - {parent for step in plan["steps"] for parent in plan["depends"][step]}
        self.assertGreater(len(ends), 1)
        order = [step for wave in plan["waves"] for step in wave]
        for end in sorted(ends):
            with self.subTest(end=end):
                snap = self.received_pr(True, *order)
                self.expect("received")
                cause, back = next(iter(plan["steps"][end]["back"].items()))
                next(row for row in snap["attempts"] if row["step"] == end)["cause"] = cause
                self.expect("reopened")
                receipts(self.host, *(step for step in order if step in sync.scope(plan, end)
                                      and back in sync.scope(plan, step)))
                self.expect("received")

    def test_return_settled_before_a_revision_stays_settled(self):
        self.renumber_pr()
        self.merge()
        snap = self.received_pr(True, "scope", "spec", "red", "build", "test", "observe", "judge")
        snap["attempts"][-1]["cause"] = "実装差"
        for settled in (False, True):
            if settled:
                receipts(self.host, "build", "test", "observe", "judge")
            for run in (snap["run"], "process:revised"):  # The record may still name the run of the receipt.
                with (self.subTest(settled=settled, run=run), patch.dict(snap, run=run),
                      patch.object(sync.dev, "binding", return_value="process:revised")):
                    self.expect("received" if settled else "reopened")
                    with patch.dict(snap, holds={"judge": "査読の原本を照合中"}):
                        self.expect("reopened")

    def test_record_of_another_target_or_run_never_confirms_a_receipt(self):
        self.renumber_pr()
        self.merge()
        for archived in (False, True):
            snap = self.received_pr(archived, "scope", "spec", "red", "build", "test", "observe", "judge")
            for change in (dict(target="scope"), dict(run="other")):
                for cause in ({}, dict(cause="実装差")):
                    with (self.subTest(archived=archived, change=change, cause=cause),
                          patch.dict(snap, change), patch.dict(snap["attempts"][-1], cause)):
                        held = self.refresh()
                        self.assertEqual(held["states"], {"A": "refresh"})
                        self.assertIsNone(held["preview"])
                        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})

    def test_hold_beyond_the_target_reopens_a_received_pr(self):
        self.renumber_pr()
        self.merge()
        self.retarget("build")
        for archived in (False, True):
            with self.subTest(archived=archived):
                snap = self.received_pr(archived)
                receipts(self.host, "scope", "spec", "red", "build")
                snap["holds"] = {"judge": "査読の原本を照合中"}
                self.expect("reopened")
                del snap["holds"]
                self.expect("received")

    def test_process_hold_reopens_a_received_pr_until_it_is_lifted(self):
        self.renumber_pr()
        self.merge()
        for archived in (False, True):
            for steps in (("scope", "spec", "red", "build"),
                          ("scope", "spec", "red", "build", "test", "observe", "judge")):
                with self.subTest(archived=archived, steps=steps):
                    snap = self.received_pr(archived, *steps)
                    snap["holds"] = {"judge": "査読の原本を照合中"}
                    self.expect("reopened")
                    del snap["holds"]
                    self.expect("received")

    def test_unreadable_process_record_never_confirms_a_receipt(self):
        self.renumber_pr()
        self.merge()
        self.received_pr(True)
        live = self.host["live"]["A"]
        # A hold does not hide a damaged record of an earlier run.
        snap = self.received_pr(True, "scope", "spec", "red", "build")
        for row in snap["attempts"]:
            row["run"] = "process:first"
        for holds in ({}, {"judge": "照合中"}):
            with (self.subTest(holds=holds), patch.dict(snap, holds=holds),
                  patch.dict(snap["attempts"][-1], step="unknown")):
                held = self.refresh()
                self.assertEqual(held["states"], {"A": "unavailable"})
                self.assertIsNone(held["preview"])
        with patch.dict(self.host["live"], A={}):
            self.assertEqual(self.refresh()["states"], {"A": "unavailable"})
        for change, state in ((dict(invalid_reason="lineage"), "refresh"), (dict(snapshot=None), "unavailable"),
                              (dict(snapshot=dict(live["snapshot"], plan="other")), "unavailable")):
            with self.subTest(change=change), patch.dict(live, change):
                held = self.refresh()
                self.assertEqual(held["states"], {"A": state})
                self.assertIsNone(held["preview"])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})

    def test_removed_binding_and_previously_unbound_pr_stay_visible_after_merge(self):
        self.renumber_pr()
        unbound = self.add_draft()
        unbound["head"]["repo"]["full_name"] = "fork/project"
        abandoned = self.add_draft(13)
        before = self.refresh()
        self.assertIn("#12 進行役が作業との対応を確認", before["preview"])

        self.tasks.pop(0)
        self.merge()
        unbound.update(state="closed", merged=True, merge_commit_sha=TREE)
        abandoned["state"] = "closed"
        self.api[f"compare/{TREE}...{MERGE}"] = {"behind_by": 0}
        self.assertIn("#11 合流済み・作業との対応は未照合", self.refresh()["preview"])
        self.links.pop("A")  # A plan revision also removed the task's original binding.
        previous = json.loads(json.dumps(before["checkpoint"]))
        after = self.refresh(previous=previous)
        self.assertIn("#11 合流済み・作業との対応は未照合", after["preview"])
        self.assertIn("#12 合流済み・作業との対応は未照合", after["preview"])
        self.assertEqual(after["remaining"], ["B", "C"])
        self.assertEqual(after["roadmap"]["assigned"], {"ag": "C"})
        self.assertEqual(after["checkpoint"]["pending"], [11, 12])
        self.assertEqual(after, self.refresh(previous=after["checkpoint"]))

        del self.api["pulls/12"]
        held = self.refresh(previous=after["checkpoint"])
        self.assertEqual(held["pulls"][12], "unavailable")
        self.assertIsNone(held["preview"])
        self.assertEqual(held["checkpoint"], after["checkpoint"])

    def test_invalid_pr_free_board_row_keeps_its_fault_and_independent_work(self):
        self.tasks[1]["priority"] = "wrong"
        report = self.project()
        self.assertIn("B", report["remaining"])
        self.assertEqual(report["roadmap"]["faults"], {"B": "B: invalid priority"})
        self.assertEqual(report["roadmap"]["assigned"], {"ag": "C"})
        self.assertNotIn("invalid priority", report["block"])

    def test_pr_version_and_review_must_agree_with_the_open_inventory(self):
        self.decide("reviewed")
        self.assertEqual(self.project()["states"]["A"], "merge")
        for field, value in (("head", BASE), ("mismatch", True), ("updated", "2026-12-30T00:00:00Z")):
            with self.subTest(field=field), patch.dict(self.snapshot["pulls"][0], {field: value}):
                self.assertEqual(self.project()["states"]["A"], "refresh")
        with patch.dict(self.host["live"]["A"], accepted_head=BASE):
            self.assertEqual(self.project()["states"]["A"], "refresh")
        # Defaulting a missing review validity flag cannot enable the merge action.
        self.link["decision"].pop("valid")
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
