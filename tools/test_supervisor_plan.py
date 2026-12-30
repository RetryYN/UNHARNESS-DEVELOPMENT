"""Plan and route without contacting GitHub or starting work."""
import unittest
from unittest.mock import patch

import supervisor_plan as supervisor
from test_merge_evidence import BASE, HEAD, REPO
import test_merge_evidence as api
from test_next_work import board, task


class Planning(unittest.TestCase):
    def test_recompute_without_losing_other_work_or_conjuring_authority(self):
        present = task("scope", feature="F-017")
        parallel = task("independent", owners=["b"], feature="F-010")
        waiting = task("more", feature="F-045")
        data = board(present, parallel, waiting, workers=["a", "b"])
        result = supervisor.plan(data, ["a", "b"])
        self.assertEqual(result["assigned"], {"a": "scope", "b": "independent"})
        self.assertIn("F-009", result["unplanned"])  # earlier phase prerequisite
        self.assertNotIn("F-017", result["unplanned"])
        self.assertEqual(len(data["tasks"]), 3)
        self.assertTrue(all("owners" not in item for item in result["proposals"]))
        present["state"] = "done"
        result = supervisor.plan(data, ["a"])
        self.assertEqual(result["assigned"], {"a": "more"})
        self.assertNotIn("F-017", result["remaining"])
        data["tasks"] = None
        self.assertIsNone(supervisor.plan(data, ["a"])["remaining"])

    def test_ci_is_a_signal_for_the_exact_attempt_only(self):
        fixture = api.Gate()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def read(url):
            return fixture.api[url.removeprefix(f"repos/{REPO}/")]

        def route():
            return supervisor.ci_route(REPO, 1, BASE, HEAD, read)

        self.assertEqual(route()["action"], "check_independent_review")
        check = fixture.checks[1]
        fixture.api["actions/runs/2/attempts/1/jobs?per_page=100"]["jobs"][0]["conclusion"] = "failure"
        check["conclusion"] = "failure"
        self.assertEqual(route()["action"], "check_ci")
        fixture.api["actions/runs/2"]["conclusion"] = "failure"
        self.assertEqual(route()["action"], "investigate")
        self.assertEqual(route()["jobs"], {"regression": 2})
        check["app"]["id"] = 123
        self.assertEqual(route()["action"], "unavailable")
        fixture.pr["head"]["sha"] = "0"*40
        self.assertEqual(route()["action"], "refresh")

    def test_finished_abnormal_checks_request_only_current_attempt_investigation(self):
        fixture = api.Gate()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def read(url):
            return fixture.api[url.removeprefix(f"repos/{REPO}/")]

        def route():
            result = supervisor.ci_route(REPO, 1, BASE, HEAD, read)
            return result["action"], result["jobs"]

        job, run = fixture.checks[1], fixture.api["actions/runs/2"]
        actual = fixture.api["actions/runs/2/attempts/1/jobs?per_page=100"]["jobs"][0]
        for outcome in ("cancelled", "timed_out", "failure", "action_required",
                        "startup_failure", "stale", "skipped", "neutral"):
            with self.subTest(outcome=outcome):
                actual["conclusion"] = job["conclusion"] = run["conclusion"] = outcome
                self.assertEqual(route(), ("investigate", {"regression": 2}))
                with self.assertRaises(ValueError):
                    fixture.check(fixture.writers, fixture.approval)
        for job["conclusion"], run["conclusion"] in (("timed_out", "failure"), ("skipped", "success")):
            actual["conclusion"] = job["conclusion"]
            self.assertEqual(route(), ("investigate", {"regression": 2}))
        actual["conclusion"] = job["conclusion"] = run["conclusion"] = "cancelled"
        for state in ("queued", "in_progress"):
            run["status"] = state
            self.assertEqual(route(), ("check_ci", {}))
        run["status"] = "completed"
        fixture.pr["draft"] = True
        self.assertEqual(route(), ("investigate", {"regression": 2}))
        fixture.pr["head"]["sha"] = "0"*40
        self.assertEqual(route(), ("refresh", {}))

    def test_superseded_cancellation_never_starts_investigation(self):
        fixture = api.Gate()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        job, run = fixture.checks[1], fixture.api["actions/runs/2"]
        job["conclusion"] = run["conclusion"] = "cancelled"
        # The run remains bound to the old PR revision even as a new head arrives.
        run["pull_requests"] = [dict(fixture.pr, head={"sha": HEAD})]

        def read(url):
            row = fixture.api[url.removeprefix(f"repos/{REPO}/")]
            if url.endswith("actions/runs/2"):
                fixture.pr["head"]["sha"] = "f"*40
            return row

        result = supervisor.ci_route(REPO, 1, BASE, HEAD, read)
        self.assertEqual((result["action"], result["jobs"]), ("refresh", {}))
        fixture.pr["head"]["sha"] = HEAD
        run["pull_requests"][0]["head"]["sha"] = "e"*40
        result = supervisor.ci_route(REPO, 1, BASE, HEAD, read)
        self.assertEqual((result["action"], result["jobs"]), ("unavailable", {}))

    def test_race_during_ci_lookup(self):
        fixture = api.Gate()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def read(url):
            entry = fixture.api[url.removeprefix(f"repos/{REPO}/")]
            if url.endswith("actions/runs/2"):
                fixture.pr["draft"] = True
            return entry

        result = supervisor.ci_route(REPO, 1, BASE, HEAD, read)
        self.assertEqual((result["action"], result["jobs"]), ("refresh", {}))


class Jobless(unittest.TestCase):
    def setUp(self):
        self.gate = api.Gate()
        self.gate.setUp()
        self.addCleanup(self.gate.doCleanups)
        self.api = self.gate.api
        self.run = self.gate.runs[1]
        self.run.update(run_attempt=2, conclusion="startup_failure")
        self.empty = dict(total_count=0, jobs=[])
        self.path = "actions/runs/2/attempts/2/jobs?per_page=100"
        self.api[self.path] = self.empty

    def route(self, after=None):
        def read(url):
            entry = self.api[url.removeprefix(f"repos/{REPO}/")]
            if after and url.endswith(self.path):
                after()
            return entry

        return supervisor.ci_route(REPO, 1, BASE, HEAD, read)

    def test_no_job_never_lends_an_old_check_to_merge(self):
        for outcome in ("startup_failure", "failure", "cancelled", "timed_out", "action_required",
                        "stale", "skipped", "neutral"):
            with self.subTest(outcome=outcome):
                self.run["conclusion"] = outcome
                signal = self.route()
                self.assertEqual((signal["action"], signal["jobs"], signal["runs"]),
                                 ("investigate", {}, {"regression": {"id": 2, "attempt": 2}}))
                with self.assertRaises(ValueError):
                    self.gate.check(self.gate.writers, self.gate.approval)
        self.run.update(conclusion="success")
        self.assertEqual(self.route()["action"], "unavailable")
        with self.assertRaises(ValueError):
            self.gate.check(self.gate.writers, self.gate.approval)

    def test_first_attempt_without_check_and_running_contrast(self):
        self.gate.checks.pop()
        self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"]["total_count"] = 1
        self.api["actions/runs/2/attempts/1/jobs?per_page=100"] = self.empty
        self.run.update(run_attempt=1)
        self.assertEqual(self.route()["runs"], {"regression": {"id": 2, "attempt": 1}})
        self.run.update(status="queued", conclusion=None)
        self.assertEqual(self.route()["action"], "check_ci")

    def test_multiple_empty_attempts_do_not_hide_either_failure(self):
        self.run.update(run_attempt=4)
        for n in (3, 4):
            self.api[f"actions/runs/2/attempts/{n}/jobs?per_page=100"] = self.empty
        self.assertEqual(self.route()["runs"], {"regression": {"id": 2, "attempt": 4}})
        with self.assertRaises(ValueError):
            self.gate.check(self.gate.writers, self.gate.approval)
        previous = self.api["actions/runs/2/attempts/1/jobs?per_page=100"]["jobs"][0]
        self.gate.checks[1]["conclusion"] = previous["conclusion"] = "failure"
        self.run.update(status="queued", conclusion=None)
        self.assertEqual(self.route()["action"], "check_ci")
        self.run.update(status="completed", conclusion="timed_out")
        self.gate.checks[0]["conclusion"] = self.gate.runs[0]["conclusion"] = "failure"
        self.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["conclusion"] = "failure"
        signal = self.route()
        self.assertEqual(signal["jobs"], {"design": 1})
        self.assertEqual(signal["runs"], {"regression": {"id": 2, "attempt": 4}})
        self.api[self.path] = dict(total_count=1, jobs=[dict(previous, id=9, run_attempt=2)])
        self.assertEqual(self.route()["action"], "unavailable")
        self.api[self.path] = dict(total_count=1, jobs=[])
        self.assertEqual(self.route()["action"], "unavailable")

    def test_another_app_cannot_supply_or_shadow_a_required_check(self):
        self.gate.checks.append(dict(self.gate.checks[0], id=9, app={"id": 123}))
        page = self.api[f"commits/{HEAD}/check-runs?filter=latest&per_page=100"]
        page["total_count"] += 1
        self.assertEqual(self.route()["action"], "investigate")
        with patch.dict(self.gate.checks[0]["app"], id=15368.0):
            self.assertEqual(self.route()["action"], "unavailable")
        self.gate.checks.pop(0)
        page["total_count"] -= 1
        self.assertEqual(self.route()["action"], "unavailable")

    def test_keep_job_and_run_incidents_distinct(self):
        self.gate.pr["draft"] = True
        self.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["conclusion"] = "failure"
        self.gate.checks[0]["conclusion"] = self.gate.runs[0]["conclusion"] = "failure"
        signal = self.route()
        self.assertEqual(signal["jobs"], {"design": 1})
        self.assertEqual(signal["runs"], {"regression": {"id": 2, "attempt": 2}})

    def test_second_run_without_job_cannot_borrow_green_checks(self):
        self.run.update(run_attempt=1, conclusion="success")
        self.gate.runs.append(dict(self.run, id=3, conclusion="startup_failure"))
        self.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"]["total_count"] = 3
        self.assertEqual(self.route()["action"], "unavailable")
        with self.assertRaises(ValueError):
            self.gate.check(self.gate.writers, self.gate.approval)

    def test_incomplete_ambiguous_or_moved_attempt_is_not_an_incident(self):
        runs = self.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"]
        previous = self.api["actions/runs/2/attempts/1/jobs?per_page=100"]["jobs"][0]
        for obj, change in (
                (self.empty, dict(total_count=1)), (self.empty, dict(total_count=False)),
                (self.empty, dict(jobs=None)), (runs, dict(total_count=3)),
                (runs, dict(total_count=3, workflow_runs=self.gate.runs + [dict(self.run, id=7)])),
                (self.run, dict(repository=dict(full_name="other/repo"))),
                (self.run, dict(run_attempt=True)), (self.run, dict(pull_requests=[])),
                (previous, dict(run_attempt=2)), (previous, dict(run_id=7)),
                (previous, dict(conclusion="failure")), (previous, dict(id=8))):
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertEqual(self.route()["action"], "unavailable")
        self.assertEqual(self.route(lambda: self.run.update(run_attempt=3))["action"], "unavailable")
        self.run.update(run_attempt=2)
        self.assertEqual(self.route(lambda: self.gate.pr["head"].update(sha="f"*40))["action"], "refresh")


if __name__ == "__main__":
    unittest.main()
