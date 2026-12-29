"""AT-56 cases on a synthetic work list. No scheduler, reservation or AI is involved."""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from design_views import DESIGN, read, read_feature
from next_work import isolate, select, start_blockers

EXAMPLE = DESIGN / "examples/next-work.json"


def task(key, **changes):
    return {"id": key, "title": key, "state": "open", "priority": 1,
            "registered": "2026-12-27T00:00:00Z", "owners": ["a"], **changes}


def board(*tasks, workers=("a",), observed=None):
    return {"workers": list(workers), "tasks": list(tasks), "observed": observed or {}}


def order(result):
    return [r["id"] for r in result["ready"]]


def reasons(result, key):
    return [r["reason"] for r in result["excluded"][key]]


class Selection(unittest.TestCase):
    def test_priority_then_registration_then_id_in_any_input_order(self):
        rows = [task("T-10"), task("T-9"), task("T-1", registered="2026-12-27T00:00:01Z"),
                task("T-0", priority=2, registered="2026-12-01T00:00:00Z")]
        results = [select(board(*p)) for p in permutations(rows)]
        self.assertEqual(order(results[0]), ["T-9", "T-10", "T-1", "T-0"])
        self.assertEqual([r["ahead_by"] for r in results[0]["ready"]],
                         ["作業ID", "登録時刻", "優先度", "次点なし"])
        self.assertTrue(all(r == results[0] for r in results))

    def test_registration_compares_instants_across_timezones(self):
        result = select(board(task("T-1", registered="2026-12-27T08:00:00Z"),
                              task("T-2", registered="2026-12-27T09:00:00+09:00")))
        self.assertEqual(order(result), ["T-2", "T-1"])

    def test_wrong_row_holds_only_what_may_depend_on_it(self):
        """F-901 needs F-900. A row whose feature cannot be read might belong to F-900."""
        parents = {"F-900": [], "F-901": ["F-900"], "F-902": []}

        def feature(key):
            if key not in parents:
                raise ValueError(f"bad feature ID {key}")
            return {"depends_on": parents[key]}

        rows = (task("T-1", feature="F-900", state="done"), task("T-3", feature="F-901"), task("T-4", needs=["T-2"]),
                task("T-5"), task("T-6", feature="F-902"))
        for change, waiting in (({"feature": "F-900", "title": 5}, {"T-3", "T-4"}),
                                ({"feature": "F-902", "title": 5}, {"T-4"}),
                                ({"title": 5}, {"T-4"}), ({"feature": 5}, {"T-3", "T-4"}),
                                ({"featur": "F-900"}, {"T-3", "T-4"})):
            with self.subTest(change), patch("next_work.read_feature", feature):
                found, faults = isolate(board(rows[0], task("T-2", **change), *rows[1:]))
                self.assertEqual(set(faults), {"T-2"})
                result = select(found)
                self.assertEqual({r["id"] for r in result["ready"]}, {"T-3", "T-4", "T-5", "T-6"} - waiting)
        twice, faults = isolate(board(task("T-2"), task("T-2", feature="F-900"), task("T-5")))
        self.assertEqual((set(faults), order(select(twice))), ({"T-2"}, ["T-5"]))
        for first in ([{"title": 5}], [{"feature": None}], [{"feature": "F-900"}, {"feature": "F-902"}],
                      [{"featur": "F-900"}]):
            for repeated in ([*first, {}], [{}, *first], [*first, {}, {}]):
                with self.subTest(repeated=repeated), patch("next_work.read_feature", feature):
                    found, faults = isolate(board(*rows, *(task("T-2", **change) for change in repeated)))
                    waiting = {"T-4"} if first == [{"title": 5}] else {"T-3", "T-4"}
                    self.assertEqual((set(faults), {r["id"] for r in select(found)["ready"]}),
                                     ({"T-2"}, {"T-3", "T-4", "T-5", "T-6"} - waiting))
        self.assertEqual(isolate(board(*rows)), (board(*rows), {}))

    def test_excluded_top_task_leaves_independent_work(self):
        for change, reason in (({"needs": ["T-3"]}, "dependency"),
                               ({"needs": ["T-4"]}, "dependency-unknown"),
                               ({"needs": ["T-99"]}, "dependency-unknown"),
                               ({"state": None}, "state-unknown"), ({"state": "reserved"}, "reserved"),
                               ({"owners": ["b"]}, "outside-scope"), ({"owners": []}, "outside-scope")):
            with self.subTest(change):
                result = select(board(task("T-1", **{"priority": 0, **change}), task("T-2"),
                                      task("T-3", state="reserved"), task("T-4", state=None),
                                      workers=("a", "b")), ["a"])
                self.assertEqual(reasons(result, "T-1"), [reason])
                self.assertEqual(result["assigned"], {"a": "T-2"})

    def test_no_work_unverified_work_and_failed_read_differ(self):
        self.assertEqual(select(board())["outcome"], "none")
        self.assertEqual(select(board(task("T-1", state="done")))["outcome"], "none")
        self.assertEqual(select(board(task("T-1", state=None)))["outcome"], "unverified")
        self.assertEqual(select({**board(), "tasks": None})["outcome"], "unavailable")

    def test_cycle_blocks_only_its_members(self):
        result = select(board(task("T-1", needs=["T-2"]), task("T-2", needs=["T-1"]), task("T-3")))
        self.assertEqual(order(result), ["T-3"])

    def test_free_workers_get_distinct_work_at_the_same_time(self):
        # Giving T-1 to the first worker and stopping there would leave b idle.
        flexible, only_a = task("T-1", owners=["a", "b"]), task("T-2", owners=["a"])
        result = select(board(flexible, only_a, task("T-3"), workers=("a", "b")))
        self.assertEqual(result["assigned"], {"a": "T-2", "b": "T-1"})
        self.assertEqual(result["idle"], [])
        # A worker who can do nothing is shown instead of taking someone else's work.
        result = select(board(task("T-1", priority=0), task("T-2"), workers=("a", "b")))
        self.assertEqual((result["assigned"], result["idle"]), ({"a": "T-1"}, ["b"]))

    def test_ambiguous_input_is_rejected(self):
        for rows in ([task("T-1"), task("T-1")], [task("T-1", state="ready")],
                     [task("T-1", priority=True)], [task("T-1", registered="2026-12-27T00:00:00")],
                     [task("T-1", owners=["z"])], [task("T-1", extra=1)],
                     [task("T-1", feature="../F-001")]):
            with self.subTest(rows), self.assertRaises(ValueError):
                select(board(*rows))


class Start(unittest.TestCase):
    def setUp(self):
        self.board = board(task("T-1", sources={"S-1": "v1", "S-2": "v1"}),
                           task("T-2", sources={"S-2": "v1"}),
                           observed={k: {"version": "v1", "reviewed": True} for k in ("S-1", "S-2")})

    def test_one_changed_source_stops_only_its_task_after_selection(self):
        self.assertEqual(select(self.board)["assigned"], {"a": "T-1"})
        for current, reason in (({"version": "v1", "reviewed": False}, "source-unreviewed"),
                                (None, "source-unavailable"), ({"version": "v1"}, "source-unavailable"),
                                ({"version": "v2", "reviewed": True}, "source-changed")):
            with self.subTest(current):
                now = deepcopy(self.board)
                now["observed"]["S-1"] = current
                self.assertEqual([r["reason"] for r in start_blockers(now, "T-1", "a")], [reason])
                self.assertEqual(start_blockers(now, "T-2", "a"), [])
                self.assertEqual(select(now)["assigned"], {"a": "T-2"})

    def test_work_taken_since_selection_or_missing_cannot_start(self):
        self.board["tasks"][0]["state"] = "reserved"
        self.assertEqual(start_blockers(self.board, "T-1", "a")[0]["reason"], "reserved")
        self.assertEqual(start_blockers(self.board, "T-9", "a")[0]["reason"], "state-unknown")
        unread = {**self.board, "tasks": None}
        self.assertEqual(start_blockers(unread, "T-1", "a")[0]["reason"], "state-unknown")


class FeatureOrder(unittest.TestCase):
    def test_required_feature_cannot_be_skipped(self):
        # F-001 needs F-003. The task itself does not declare it.
        rows = [task("T-1", feature="F-001", priority=0), task("T-2", feature="F-003", state="reserved")]
        result = select(board(*rows))
        self.assertEqual(result["excluded"]["T-1"], [{"reason": "dependency", "detail": "T-2"}])
        rows[1]["state"] = "done"
        self.assertEqual(order(select(board(*rows))), ["T-1"])

    def test_unconfirmed_feature_holds_only_the_task_that_needs_it(self):
        for feature, reason, detail in (("F-001", "feature-unplanned", "F-003"),
                                        ("F-999", "feature-unavailable", "F-999")):
            with self.subTest(feature):
                now = board(task("T-1", feature=feature, priority=0), task("T-2"))
                result, found = select(now), [{"reason": reason, "detail": detail}]
                self.assertEqual(result["excluded"], {"T-1": found})
                self.assertEqual(result["assigned"], {"a": "T-2"})
                self.assertEqual(start_blockers(now, "T-1", "a"), found)
                self.assertEqual(start_blockers(now, "T-2", "a"), [])
                self.assertEqual(select(board(now["tasks"][0]))["outcome"], "unverified")

    def test_unreadable_upstream_feature_is_not_taken_as_no_dependency(self):
        def reading(key):
            if key == "F-003":
                raise ValueError("unreadable")
            return read_feature(key)

        rows = [task("T-1", feature="F-001", priority=0), task("T-2"),
                task("T-3", feature="F-003", state="done")]
        with patch("next_work.read_feature", reading):
            result = select(board(*rows))
        self.assertEqual(reasons(result, "T-1"), ["feature-unavailable"])
        self.assertEqual(result["assigned"], {"a": "T-2"})

    def test_example_runs_three_workers_and_holds_the_third_step(self):
        result = select(read(EXAMPLE))
        self.assertEqual(result["excluded"]["W-3"], [{"reason": "dependency", "detail": "W-2"}])
        self.assertEqual(result["assigned"], {"claude": "W-6", "codex": "W-4", "antigravity": "W-5"})


class Command(unittest.TestCase):
    def run_tool(self, *args, **options):
        tool = str(Path(__file__).with_name("next_work.py"))
        return subprocess.run([sys.executable, "-B", "-X", "utf8", tool, *args],
                              capture_output=True, encoding="utf-8", **options)

    def test_exit_status_separates_blocked_start_from_bad_input(self):
        self.assertEqual(self.run_tool(str(EXAMPLE), "--start", "W-4", "codex").returncode, 0)
        blocked = self.run_tool(str(EXAMPLE), "--start", "W-3", "codex")
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("前提が未完（W-2）", blocked.stdout)
        self.assertEqual(self.run_tool("-", input='{"tasks": [], "tasks": []}').returncode, 2)

    def test_recheck_keeps_the_free_worker_limit(self):
        now = json.dumps(board(task("T-1", owners=["b"]), task("T-2"), workers=("a", "b")))
        for free, code in (("a", 1), ("b", 0), ("z", 2)):
            with self.subTest(free):
                result = self.run_tool("-", "--free", free, "--start", "T-1", "b", "--json", input=now)
                self.assertEqual(result.returncode, code)
                if code == 1:
                    self.assertEqual([r["reason"] for r in json.loads(result.stdout)], ["outside-scope"])

    def test_failed_read_is_not_shown_as_no_work(self):
        result = self.run_tool("-", input=json.dumps({**board(), "tasks": None}))
        self.assertIn("判定不能", result.stdout)
        self.assertNotIn("着手できる作業なし", result.stdout)


if __name__ == "__main__":
    unittest.main()
