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
from engine import HERE, PACKS
import focus_results

TEMPLATE = HERE.parents[1] / "docs/design/cartridge.template.json"
TARGET = "a" * 40


class FocusResults(unittest.TestCase):
    def setUp(self):
        self.items = cycle.collect(inputs=[TEMPLATE])["items"]
        self.item, = self.items
        self.tasks = self.assign()

    def assign(self):
        tasks, errors = focus_results.assignments(self.items, TARGET)
        self.assertEqual(errors, {})
        return tasks

    def row(self, n=0, state="observed", match=None, run="run-1", observed="旧版は保留", **kw):
        expect = next(t["expect"] for t in self.item["focus"] if t["id"] == self.tasks[n]["id"])
        return dict(self.tasks[n], run=run, state=state, observed=observed if state == "observed" else None,
                    match=match, expect=None if match is None else expect) | kw

    def settle(self, *rows, target=TARGET, ignored=None):
        items = deepcopy(self.items)
        self.assertEqual(focus_results.settle(items, list(rows), target), ignored or {})
        return items[0]

    def first(self, *rows, **kw):
        return self.settle(*rows, **kw)["focus"][0]["execution"]

    def test_the_observer_gets_every_decided_test_without_its_expectation(self):
        decided = [t for t in self.item["focus"] if t["expect"]]
        self.assertTrue(0 < len(decided) < len(self.item["focus"]))
        self.assertEqual([t["id"] for t in self.tasks], [t["id"] for t in decided])
        for task, test in zip(self.tasks, decided):
            self.assertEqual(task.keys(), {"id", "target", "tag", "action", "observe"})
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
        self.assertEqual(self.first(other, ignored={"other-target": 1}), "pending")
        self.assertEqual(self.first(other, self.row(match=False), ignored={"other-target": 1}), "mismatch")
        self.assertEqual(self.first(other, target="b" * 40), "matched")

    def test_all_matched_keeps_undecided_requirements_open(self):
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "incomplete")
        for t in self.items[0]["focus"]:
            t["expect"] = t["expect"] or "決めた期待"
        self.tasks = self.assign()
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "checked")
        for state in ("plan-only", "difference", "incomplete"):  # A result never improves the earlier state.
            self.items[0]["state"] = state
            self.assertEqual(self.settle(*rows)["state"], state)
            self.assertEqual(self.settle()["state"], state)

    def test_malformed_rows_are_refused(self):
        good = self.row(match=True)
        for bad in (self.row(id=""), self.row(id=[]), self.row(target=None), self.row(match=1), self.row(match=0.0), self.row(match="true"), self.row(run=""), self.row(state="done"),
                    self.row(observed=""), self.row(observed=" \n"), self.row(observed=1),
                    self.row(match=True, expect=None), self.row(match=True, expect=""), self.row(expect="x"), self.row(state="running", observed="x") | dict(observed="x"),
                    self.row(state="running", match=True), good | dict(extra="x"),
                    {k: v for k, v in good.items() if k != "run"}, [], None):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "results: "):
                self.settle(bad)
        for rows, target in (({}, TARGET), ([], None), ([], "")):
            with self.assertRaisesRegex(ValueError, "results: "):
                focus_results.settle(self.items, rows, target)
        self.assertRaises(ValueError, focus_results.assignments, self.items, "")

    def test_a_judgment_counts_only_for_the_expectation_it_used(self):
        question = self.item["focus"][-1]
        question["expect"] = "VERDICT_OLD"
        self.tasks = self.assign()
        judged, seen = self.row(-1, match=True), self.row(-1)
        self.assertEqual(self.settle(judged)["focus"][-1]["execution"], "matched")
        question["expect"] = "VERDICT_NEW"
        self.assertEqual(self.assign(), self.tasks)  # The observer cannot tell that the expectation changed.
        for rows, state in (([judged], "pending"), ([judged, seen], "observed"),
                            ([judged, self.row(-1, match=False)], "mismatch"),
                            ([judged, self.row(-1, match=True, run="run-2")], "matched")):
            for order in (rows, rows[::-1]):
                item = self.settle(*order, ignored={"changed-expectation": 1})
                self.assertEqual(item["focus"][-1]["execution"], state)
                self.assertEqual(question["id"] + " " + state in [f["reason"] for f in item["feedback"]], state != "matched")
        question["tag"] = "another"  # The same wording for another phenomenon is another test.
        self.assertEqual(self.settle(self.row(-1, match=True), ignored={"changed-test": 1})["focus"][-1]["execution"], "pending")

    def test_an_expectation_in_any_visible_field_is_not_assigned_or_counted(self):
        test = self.item["focus"][0]
        judged = self.row(match=True, expect="VERDICT NEW。")
        test["expect"] = "VERDICT NEW。"
        for field in ("tag", "action", "observe"):
            for shown in ("観測値が VERDICT NEW である", "ＶＥＲＤＩＣＴ ＮＥＷ", "判定:verdictnew"):
                old, test[field] = test[field], shown
                with self.subTest(field=field, shown=shown):
                    tasks, errors = focus_results.assignments(self.items, TARGET)
                    self.assertEqual([t["id"] for t in tasks], [t["id"] for t in self.tasks[1:]])
                    self.assertEqual(list(errors), [test["id"]])
                    self.assertNotIn("verdict", str(errors).lower())
                    item = self.settle(judged | {field: shown}, ignored={"exposed-expectation": 1})
                    self.assertEqual(item["focus"][0]["execution"], "pending")
                test[field] = old
        for expect, action in (("hold", "threshold を変える"), ("ready", "already 済みを送る"), ("1", "10件を送る"),
                               ("送信0件", "送信を止める")):
            test.update(expect=expect, action=action)
            with self.subTest(expect):
                self.assign()

    def test_every_registered_definition_can_still_be_assigned(self):
        for precedents in (False, True):
            self.items = cycle.collect(precedents=precedents)["items"]
            self.assertEqual(len(self.items), len(list(PACKS.glob("*.json"))))
            self.assertEqual(len(self.assign()), sum(bool(t["expect"]) for i in self.items for t in i["focus"]))
            expect = {t["id"]: t["expect"] for i in self.items for t in i["focus"]}
            rows = [dict(t, run="r", state="observed", observed="ok", match=True, expect=expect[t["id"]])
                    for t in self.assign()]
            self.assertEqual(focus_results.settle(self.items, rows, TARGET), {})
            self.assertEqual({t["execution"] for i in self.items for t in i["focus"] if t["expect"]}, {"matched"})

    def test_unrelated_rows_are_counted_without_hiding_the_others(self):
        undecided = self.item["focus"][-1]
        good = [self.row(n, match=True) for n in range(len(self.tasks))]
        unrelated = {"other-target": [self.row(target="b" * 40), self.row(target="b" * 40, id="cms/v1/focus-01"),
                                      dict(id="old", target="b" * 40)],
                     "unknown-test": [self.row(id="media/v1/focus-01"), self.row(id="daily-report/v0/focus-01")],
                     "changed-test": [self.row(**{k: "別の内容"}) for k in ("tag", "action", "observe")],
                     "undecided-test": [self.row(**{k: undecided[k] for k in ("id", "tag", "action", "observe")})]}
        every = [row for rows in unrelated.values() for row in rows]
        for rows in (good + every, every + good):
            item = self.settle(*rows, ignored={k: len(v) for k, v in unrelated.items()})
            self.assertEqual([t["execution"] for t in item["focus"]], ["matched"] * len(good) + ["undecided"])

    def test_an_observation_is_kept_as_written(self):
        for observed in ("first\nsecond", " x\t", "日本語"):
            self.assertEqual(self.first(self.row(observed=observed, match=True)), "matched")

    def test_command_roundtrip(self):
        def run(*args):
            return subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE / "cycle.py"), "--input", str(TEMPLATE), *args],
                                  capture_output=True, text=True, encoding="utf-8")

        with TemporaryDirectory() as tmp:
            expect = {t["id"]: t["expect"] for t in self.item["focus"]}
            path, view = Path(tmp) / "results.json", Path(tmp) / "view.html"
            tasks = run("--assign", "--target", TARGET)
            self.assertEqual(tasks.returncode, 0, tasks.stderr)
            rows = [dict(task, run="r", state="observed", observed="ok", match=True, expect=expect[task["id"]])
                    for task in json.loads(tasks.stdout)]
            path.write_text(json.dumps(rows), encoding="utf-8")
            done = run("--results", str(path), "--target", TARGET, "--json", "--html", str(view))
            report = json.loads(done.stdout)
            self.assertEqual(report["ignored"], {})
            item, = report["items"]
            self.assertEqual({t["execution"] for t in item["focus"]}, {"matched", "undecided"})
            self.assertEqual(done.returncode, 2)  # The undecided question is still open.
            self.assertEqual([t["id"] for t in item["focus"]], list(expect))
            self.assertIn('"execution": "matched"', view.read_text(encoding="utf-8"))
            self.assertIn(f"matched {len(rows)}件", run("--results", str(path), "--target", TARGET).stdout)
            self.assertNotEqual(run("--results", str(path)).returncode, 0)
            path.write_text("{", encoding="utf-8")
            self.assertEqual(run("--results", str(path), "--target", TARGET).returncode, 2)
            path.write_text(json.dumps([rows[0] | dict(match=False), rows[1] | dict(target="old")]), encoding="utf-8")
            done = run("--results", str(path), "--target", TARGET)
            self.assertEqual(done.returncode, 1)
            self.assertIn("使わなかった結果 other-target 1件", done.stdout)
            for extra in (["--results", str(path)], ["--json"], ["--html", str(Path(tmp) / "new.html")]):
                done = run("--assign", "--target", TARGET, *extra)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
            self.assertEqual(run("--target", TARGET).returncode, 2)

    def test_command_withholds_an_exposed_test_and_keeps_other_cases(self):
        pack = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        pack["review"]["questions"][0].update(expect="VERDICT_NEW", observe="判定値 VERDICT_NEW の出力")
        with TemporaryDirectory() as tmp:
            path, broken = Path(tmp) / "pack.json", Path(tmp) / "media.json"
            path.write_text(json.dumps(pack), encoding="utf-8")
            broken.write_text("{}", encoding="utf-8")
            args = [sys.executable, "-B", "-X", "utf8", str(HERE / "cycle.py"), "--pack", "cms",
                    "--input", str(path), "--input", str(broken), "--target", TARGET]
            done = subprocess.run([*args, "--assign"], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 2)
            self.assertNotIn("VERDICT_NEW", done.stdout + done.stderr)
            self.assertIn("daily-report/v1/focus-05  not assigned", done.stderr)
            self.assertIn("media.json", done.stderr)
            tasks = json.loads(done.stdout)
            self.assertEqual({t["id"].split("/")[0] for t in tasks}, {"cms", "daily-report"})
            row = dict(tasks[0], run="r", state="observed", observed="ok", match=None, expect=None)
            path.write_text(json.dumps([row, row | dict(id="media/v1/focus-01")]), encoding="utf-8")
            args[8:10] = []  # The results file replaces the definition that is no longer selected.
            done = subprocess.run([*args, "--results", str(path), "--json"], capture_output=True, text=True, encoding="utf-8")
            report = json.loads(done.stdout)
            self.assertEqual((done.returncode, report["ignored"], list(report["errors"])),
                             (2, {"unknown-test": 1}, [str(broken)]))
            self.assertEqual(report["items"][0]["focus"][0]["execution"], "observed")

    def test_without_the_options_the_output_stays_as_it_was(self):
        """Fixed values from main before this feature, not a second run of the same code."""
        def run(*args):
            done = subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE / "cycle.py"), "--input", str(TEMPLATE), *args],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return done.stdout

        report = json.loads(run("--json"))
        self.assertEqual(list(report), ["items", "errors"])
        self.assertEqual(report["errors"], {})
        item, = report["items"]
        self.assertEqual(list(item), ["id", "revision", "title", "limit", "plan", "executed", "simulation", "incident",
                                      "derived", "focus", "feedback", "examples", "guards", "trace", "changes", "probe",
                                      "requestedProbe", "state"])
        self.assertEqual((item["state"], len(item["focus"]), [f["step"] for f in item["feedback"]]),
                         ("checked", 5, ["design", "design", "spec"]))
        for t in item["focus"]:
            self.assertEqual(list(t), ["id", "tag", "status", "action", "expect", "observe", "back", "execution"])
            self.assertEqual(t["execution"], "pending")
        text = run().splitlines()
        self.assertEqual(text[-1], "この判定は選択したモデルの範囲です。重点試験案、製品の受入、配備は未実施です。")
        self.assertEqual(len(text), 7)


if __name__ == "__main__":
    unittest.main()
