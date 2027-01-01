"""The proposals always come from the real cycle and its real plan, never from a handwritten list."""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import cycle
from engine import HERE
import focus_results

TEMPLATE = HERE.parents[1] / "docs/design/cartridge.template.json"
TARGET = "a" * 40


class FocusResults(unittest.TestCase):
    def setUp(self):
        self.items = cycle.collect(inputs=[TEMPLATE])["items"]
        self.item, = self.items
        self.tasks = focus_results.assignments(self.items, TARGET)

    def row(self, n=0, state="observed", match=None, run="run-1", observed="旧版は保留", **kw):
        return dict(self.tasks[n], run=run, state=state, observed=observed if state == "observed" else None,
                    match=match) | kw

    def settle(self, *rows, target=TARGET):
        items = deepcopy(self.items)
        focus_results.settle(items, list(rows), target)
        return items[0]

    def first(self, *rows, **kw):
        return self.settle(*rows, **kw)["focus"][0]["execution"]

    def test_the_observer_gets_every_decided_test_without_its_expectation(self):
        decided = [t for t in self.item["focus"] if t["expect"]]
        self.assertTrue(0 < len(decided) < len(self.item["focus"]))
        self.assertEqual([t["id"] for t in self.tasks], [t["id"] for t in decided])
        for task, test in zip(self.tasks, decided):
            self.assertEqual(task.keys(), {"id", "target", "action", "observe"})
            self.assertNotIn(test["expect"], json.dumps(task, ensure_ascii=False))

    def test_states_stay_apart_and_open_tests_reach_the_next_step(self):
        cases = {"pending": [], "running": [self.row(state="running")], "observed": [self.row()],
                 "matched": [self.row(match=True)], "mismatch": [self.row(match=False)]}
        before = len(self.item["feedback"])
        for state, rows in cases.items():
            with self.subTest(state):
                item = self.settle(*rows)
                self.assertEqual(item["focus"][0]["execution"], state)
                self.assertEqual({t["execution"] for t in item["focus"][1:]}, {"pending", "undecided"})
                self.assertTrue(all((t["execution"] == "undecided") == (not t["expect"]) for t in item["focus"]))
                self.assertEqual(item["state"], "difference" if state == "mismatch" else "incomplete")
                carried = [row["reason"] for row in item["feedback"][before:]]
                self.assertEqual(carried, [f"{t['id']} {t['execution']}" for t in item["focus"]
                                           if t["execution"] not in ("matched", "undecided")])
                self.assertTrue(all(row["step"] == "observe" for row in item["feedback"][before:]))

    def test_resent_and_progressing_reports_count_once_in_any_order(self):
        steps = [self.row(state="running"), self.row(), self.row(match=True), self.row(match=True)]
        for rows in permutations(steps):
            self.assertEqual(self.first(*rows), "matched")

    def test_contradictory_reports_are_held(self):
        for rows in ([self.row(state="running"), self.row(state="running", run="run-2")],
                     [self.row(match=True), self.row(match=True, run="run-2")],
                     [self.row(match=True), self.row(match=False)],
                     [self.row(), self.row(observed="別の観測", match=True)]):
            for order in (rows, rows[::-1]):
                item = self.settle(*order)
                self.assertEqual((item["focus"][0]["execution"], item["state"]), ("held", "incomplete"))
                self.assertIn(self.tasks[0]["id"] + " held", [row["reason"] for row in item["feedback"]])

    def test_another_version_proves_nothing(self):
        other = self.row(match=True, target="b" * 40)
        self.assertEqual(self.first(other), "pending")
        self.assertEqual(self.first(other, self.row(match=False)), "mismatch")
        self.assertEqual(self.first(other, target="b" * 40), "matched")

    def test_all_matched_keeps_undecided_requirements_open(self):
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "incomplete")
        for t in self.items[0]["focus"]:
            t["expect"] = t["expect"] or "決めた期待"
        self.tasks = focus_results.assignments(self.items, TARGET)
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "checked")
        for state in ("plan-only", "difference", "incomplete"):  # A result never improves the earlier state.
            self.items[0]["state"] = state
            self.assertEqual(self.settle(*rows)["state"], state)
            self.assertEqual(self.settle()["state"], state)

    def test_unknown_changed_or_malformed_rows_are_refused(self):
        undecided = next(t for t in self.item["focus"] if not t["expect"])
        good = self.row(match=True)
        for bad in (self.row(id="unharness/v1/focus-01"), self.row(action="別の操作"), self.row(observe="別の観測先"),
                    self.row(match=1), self.row(match=0.0), self.row(match="true"), self.row(run=""), self.row(state="done"),
                    self.row(observed=""), self.row(state="running", observed="x") | dict(observed="x"),
                    self.row(state="running", match=True), good | dict(expect="x"),
                    {k: v for k, v in good.items() if k != "run"}, [], None):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "results: "):
                self.settle(bad)
        for rows, target in (({}, TARGET), ([], None), ([], "")):
            with self.assertRaisesRegex(ValueError, "results: "):
                focus_results.settle(self.items, rows, target)
        self.assertRaises(ValueError, focus_results.assignments, self.items, "")
        # An observation cannot decide a requirement that has no expectation.
        row = dict(good, id=undecided["id"], action=undecided["action"], observe=undecided["observe"])
        item = self.settle(row)
        self.assertEqual({t["execution"] for t in item["focus"] if t["id"] == undecided["id"]}, {"undecided"})

    def test_command_roundtrip(self):
        def run(*args):
            return subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE / "cycle.py"), "--input", str(TEMPLATE), *args],
                                  capture_output=True, text=True, encoding="utf-8")

        with TemporaryDirectory() as tmp:
            path, view = Path(tmp) / "results.json", Path(tmp) / "view.html"
            plain = json.loads(run("--json").stdout)
            tasks = run("--assign", "--target", TARGET)
            self.assertEqual(tasks.returncode, 0, tasks.stderr)
            rows = [dict(task, run="r", state="observed", observed="ok", match=True) for task in json.loads(tasks.stdout)]
            path.write_text(json.dumps(rows), encoding="utf-8")
            done = run("--results", str(path), "--target", TARGET, "--json", "--html", str(view))
            item, = json.loads(done.stdout)["items"]
            self.assertEqual({t["execution"] for t in item["focus"]}, {"matched", "undecided"})
            self.assertEqual(done.returncode, 2)  # The undecided question is still open.
            self.assertEqual([t["id"] for t in item["focus"]], [t["id"] for t in plain["items"][0]["focus"]])
            self.assertIn('"execution": "matched"', view.read_text(encoding="utf-8"))
            self.assertIn(f"matched {len(rows)}件", run("--results", str(path), "--target", TARGET).stdout)
            self.assertNotEqual(run("--results", str(path)).returncode, 0)
            path.write_text("{", encoding="utf-8")
            self.assertEqual(run("--results", str(path), "--target", TARGET).returncode, 2)
            # Without the option the result and its exit code stay as they were.
            self.assertEqual(json.loads(run("--json").stdout), plain)


if __name__ == "__main__":
    unittest.main()
