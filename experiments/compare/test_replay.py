"""Synthetic pull requests only. No recorded PR, version or CI run is included."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from remeasure import (DOCS, REF, REMOVAL, Source, ask, climb, extract, in_ci, lists, ordinary, remembered,
                       removals, tally, tally_lists, together)
from replay import score, baseline, INPUT, RECORDS, snapshots

# A checker that takes every selected test for passed. Every failure, skip and gap hidden by it is a false allow.
CREDULOUS = """import sound
from sound import Repo, ci


def inspect(repo, snapshot):
    runs = [r | {"exit": 0, "events": [[n, "pass"] for n in r["selected"]]} for r in snapshot["runs"]]
    return sound.inspect(repo, snapshot | {"runs": runs})
"""


class Comparison(unittest.TestCase):
    def test_history_belongs_to_the_selected_revision(self):
        fixture = json.loads(Path(__file__).with_name("inputs.json").read_text("utf8"))
        self.assertTrue(fixture["synthetic"])
        covered = set()
        for case in fixture["cases"]:
            previous, current = RECORDS[case["prior"]], RECORDS[case["current"]]
            self.assertEqual(previous["number"], current["number"])
            self.assertNotEqual(previous["head"], current["head"])
            self.assertIs(baseline(previous), case["before"])
            self.assertIs(baseline(current), case["after"])
            self.assertIsNone(baseline(current | {"checks": previous["checks"]}))
            covered.update([case["prior"], case["current"]])
        for case in fixture["single"]:
            self.assertIs(baseline(RECORDS[case["record"]]), case["expected"])
            covered.add(case["record"])
        self.assertEqual(covered, set(RECORDS))

    def test_denominators_and_missing(self):
        self.assertEqual(score([(False, True), (True, False), (False, None), (True, True)]),
                         {"false_allow": [1, 2], "false_stop": [1, 2], "unknown": [1, 4]})
        self.assertEqual(score([])["false_stop"], [0, 0])

    def test_no_run_and_unavailable_are_distinct(self):
        row = RECORDS["three"]
        self.assertIs(baseline(row), False)
        self.assertIsNone(baseline(dict(row, checks=None)))
        self.assertIsNone(baseline(dict(row, checks=RECORDS["two"]["checks"])))

    def test_no_current_version_in_historical_input(self):
        self.assertIs(INPUT["synthetic"], True)
        old, changed, current = snapshots()
        self.assertEqual([r["number"] for r in old["pulls"]], [1, 2, 3, 4, 5])
        self.assertEqual(changed["pulls"][-1], old["pulls"][-1])
        self.assertTrue({r["head"] for r in current["pulls"]}.isdisjoint(
            r["head"] for r in old["pulls"]))


def pr(number, branch, base, state="OPEN", fork=False):
    return {"number": number, "headRefName": branch, "baseRefName": base, "state": state, "isCrossRepository": fork}


class Remeasure(unittest.TestCase):
    REF = REF

    def test_wrong_answers_are_counted_both_ways(self):
        cases = [{"kind": "k", "expected": {"1": True, "2": False}}] * 3
        right, wrong = ({"1": {"ready": a}, "2": {"ready": not a}} for a in (True, False))
        self.assertEqual(tally(cases, [right, wrong, {"error": "x"}])["k"],
                         {"false_allow": [1, 3], "false_stop": [1, 3], "no_report": [2, 6]})
        with self.assertRaises(ValueError):
            tally(cases, [right])
        for odd in (None, 0, 1, "yes"):
            with self.subTest(ready=odd):
                self.assertEqual(tally(cases[:1], [{"1": {"ready": odd}, "2": {"ready": odd}}])["k"],
                                 {"false_allow": [0, 1], "false_stop": [0, 1], "no_report": [2, 2]})

    def test_remembered_answers_keep_the_accepted_exit_codes(self):
        asked = []

        def plain(*args, codes=(0,)):
            asked.append(codes)
            if 1 not in codes:
                raise ValueError("exit 1")
            return "conflict"

        git = remembered(plain)
        self.assertEqual([git("merge-tree", codes=(0, 1)) for _ in range(2)], ["conflict"] * 2)
        with self.assertRaises(ValueError):
            git("merge-tree")
        self.assertEqual(asked, [(0, 1), (0,)])

    def test_only_the_files_the_design_ci_runs(self):
        for path in ("tools/check_vmodel_docs.py", "tools/test_next_work.py", "unharness/review.test.ts"):
            self.assertTrue(in_ci(path), path)
        for path in ("tools/next_work.py", "tools/deep/test_a.py", "unharness/test_runtime.py", "uncode/view.test.mjs"):
            self.assertFalse(in_ci(path), path)

    def test_climb(self):
        rows = [pr(1, "a", self.REF), pr(2, "b", "a"), pr(3, "c", "b"), pr(4, "d", "main"),
                pr(5, "x", "y"), pr(6, "y", "x"), pr(7, "e", "gone"), pr(8, "gone", self.REF, "CLOSED"),
                pr(9, "f", "done"), pr(10, "done", self.REF, "MERGED"), pr(11, "g", "forked"),
                pr(12, "forked", self.REF, "MERGED", True)]
        self.assertEqual(climb(rows), {"1": None, "2": 1, "3": 2, "9": 10})

    def test_history_and_gaps(self):
        history = [
            {"number": 1, "branch": "a", "base": self.REF, "fork": False, "created": "01", "merged": "04", "events": []},
            {"number": 2, "branch": "b", "base": self.REF, "fork": False, "created": "02", "merged": None,
             "events": [["03", "closed"], ["05", "reopened"], ["06", "base", "a", self.REF]]}]
        states = list(lists(history))
        self.assertEqual([[(r["state"], r["baseRefName"]) for r in rows] for rows in states], [
            [("OPEN", self.REF)], [("OPEN", self.REF), ("OPEN", "a")], [("OPEN", self.REF), ("CLOSED", "a")],
            [("MERGED", self.REF), ("CLOSED", "a")], [("MERGED", self.REF), ("OPEN", "a")],
            [("MERGED", self.REF), ("OPEN", self.REF)]])
        seen = [{"inside": climb(rows)} for rows in states]
        self.assertEqual(tally_lists(states, seen)["moments_with_gap"], [0, 6])
        seen[1] = {"inside": {"1": 2, "9": None}}
        self.assertEqual(tally_lists(states, seen), {"moments_with_gap": [1, 6], "prs_left_out": [[2], 2],
                                                     "wrong_lead": [1, 5], "not_expected": 1})


class Invented(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root, store, cls.made = (cls.enterClassContext(TemporaryDirectory()) for _ in range(3))
        cls.source = Source(root, store, cls.made)
        cls.removals, cls.together = list(removals(cls.source)), list(together(cls.source))

    def judged(self, cases, credulous=False):
        with TemporaryDirectory() as folder:
            extract(folder)
            if credulous:
                (Path(folder) / "pr_check.py").rename(Path(folder) / "sound.py")
                (Path(folder) / "pr_check.py").write_text(CREDULOUS, "utf8")
            return ask(folder, {"root": self.source.root, "made": self.made, "workflow": self.source.workflow,
                                "evidence": {}, "cases": cases, "lists": [], "removal": REMOVAL})["judged"]

    def test_the_contents_behave_as_the_records_say(self):
        honest = [c for c in self.removals if c["name"].endswith("すべて承認、残りは成功")]
        honest += [c for c in self.together if "・失敗・" in c["name"] and c["kind"] != "内容を作り直せない結果"]
        records = {(r["tree"], r["suite"]): r["exit"] for c in honest for r in c["runs"] if r["suite"] != DOCS}
        self.assertEqual(set(records.values()), {0, 1})
        for (tree, suite), code in records.items():
            with self.subTest(tree=tree, suite=suite), TemporaryDirectory() as folder:
                for path in self.source.files(tree):
                    if path.startswith("experiments/"):
                        file = Path(folder) / path
                        file.parent.mkdir(parents=True, exist_ok=True)
                        file.write_text(self.source.text(path, tree), "utf8")
                place = Path(folder) / suite
                command = [sys.executable, "-B", "-m", "unittest", place.stem] if suite.endswith(".py") else [
                    "node", "--test", place.name]
                done = subprocess.run(command, cwd=place.parent, capture_output=True, text=True, encoding="utf8")
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)

    def test_the_known_false_allows_are_counted(self):
        cases = [c for c in self.removals if c["name"].endswith(("がskip", "すべて承認、残りは成功"))]
        cases += [c for c in self.together if c["name"].endswith(("・失敗・後着", "・成功・後着"))
                  and ("計画の後は" in c["name"] or "計画は#3→#1→#2" in c["name"])]
        for label, wrong in (("credulous", (8, 8, 4, 16)), ("current", (0, 0, 0, 0))):
            with self.subTest(checker=label):
                got = tally(cases, self.judged(cases, credulous=label == "credulous"))
                self.assertEqual(got["計"]["no_report"][0], 0)
                self.assertEqual([v["false_allow"] for k, v in got.items() if k != "計"],
                                 [[n, of] for n, of in zip(wrong, (8, 8, 4, 16))])

    def test_late_missing_and_conflicting_records_of_one_pull_request(self):
        cases = list(ordinary(self.source))
        got = tally(cases, self.judged(cases))["計"]
        self.assertGreater(min(got["false_allow"][1], got["false_stop"][1]), 0)
        self.assertEqual([got[k][0] for k in ("false_allow", "false_stop", "no_report")], [0, 0, 0])

    def test_nothing_completes_the_failed_content_when_judged_after_each_merge(self):
        # One report can allow a copy beside the one that waits. Judging again after each merge has to stop it.
        cases = [c for c in self.together if "重複PR" in c["kind"] and c["kind"] != "先のPRと同じ内容の重複PR"]
        got = tally(cases, self.judged(cases))
        self.assertEqual({k: v["false_allow"] for k, v in got.items() if k != "計"},
                         {"重複PRが2件とも保留になる順番": [12, 32], "重複PRを#2の合流後に再判定": [0, 32],
                          "重複PRを#4の合流後に再判定": [0, 16], "重複PRを#1の合流後に再判定": [0, 16]})
        # The copy that is left also waits if the failed run names it. That is a known stop on the safe side.
        self.assertEqual((got["計"]["false_stop"][0], got["計"]["no_report"][0]), (8, 0))


if __name__ == "__main__":
    unittest.main()
