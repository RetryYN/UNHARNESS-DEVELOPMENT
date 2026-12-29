"""Plan and route without contacting GitHub or starting work."""
import unittest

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
        check["conclusion"] = "failure"
        self.assertEqual(route()["action"], "check_ci")
        fixture.api["actions/runs/2"]["conclusion"] = "failure"
        self.assertEqual(route()["action"], "investigate")
        self.assertEqual(route()["jobs"], {"regression": 2})
        check["app"]["id"] = 123
        self.assertEqual(route()["action"], "unavailable")
        fixture.pr["head"]["sha"] = "0"*40
        self.assertEqual(route()["action"], "refresh")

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


if __name__ == "__main__":
    unittest.main()
