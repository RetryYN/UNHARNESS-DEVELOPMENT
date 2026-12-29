"""Synthetic observations only. No model, subprocess or network access."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import permutations
import json
from pathlib import Path
import re
import unittest

from crew_fixture import prepare, score
from measure import load


def submit(unit, observed, **changes):
    return dict(dict(unit=unit, observed=observed, revision=1, submitted_s=30, received_s=45,
                     target="v1", verified_target="v1", checks=True, independent=True), **changes)


class Small(unittest.TestCase):
    def setUp(self):
        self.inputs, self.key = self.enterContext(prepare())
        self.public = load(self.inputs[0])
        self.private = load(self.key)

    def grade(self, rows, transition=60):
        common = {k: self.public[k] for k in ("goal", "base")}
        return score(self.key, "trial-1", (dict(common, trial="trial-1") | r for r in rows), transition)

    def test_repeatable_separate_and_disposable(self):
        original = self.inputs[0].read_bytes()
        (self.key.parent / "past.json").write_text("prior solutions and scores")
        with prepare() as (other, key):
            self.assertEqual(key.read_bytes(), self.key.read_bytes())
            for path in self.inputs + other:
                self.assertEqual(list(path.parent.iterdir()), [path])
                self.assertEqual(path.read_bytes(), original)
                self.assertNotIn(self.key.parent, path.parents)
        self.assertFalse(key.parent.exists())
        self.assertTrue(all(not p.parent.exists() for p in other))

    def test_four_inputs_do_not_interfere(self):
        original, key = self.inputs[0].read_bytes(), self.key.read_bytes()
        for changed in range(4):
            with self.subTest(changed=changed), prepare() as (inputs, path):
                self.assertEqual(len({p.parent for p in inputs}), 4)
                self.assertEqual(inputs, sorted(inputs))  # Random names, not creation order, set positions.
                inputs[changed].write_bytes(b"first result")
                others = inputs[:changed] + inputs[changed + 1:]
                self.assertEqual([p.read_bytes() for p in others], [original] * 3)
                self.assertEqual(path.read_bytes(), key)  # Expected results and hidden boundary cases.

    def test_order_examples_are_balanced(self):
        text = Path(__file__).with_name("crew_cases.md").read_text(encoding="utf8")
        orders = re.findall(r"^\| \d \| ([①②③④]{4}) \|$", text, re.M)
        self.assertEqual(len(orders), 4)
        for position in zip(*orders):
            self.assertEqual(sorted(position), list("①②③④"))
        adjacent = Counter(a + b for order in orders for a, b in zip(order, order[1:]))
        self.assertEqual(adjacent, Counter(map("".join, permutations("①②③④", 2))))

    def test_no_answers(self):
        self.assertEqual(set(self.public), set("base roadmap goal limit_s permissions recipient priority tasks sample".split()))
        raw = self.inputs[0].read_text(encoding="utf8")
        for marker in ("007", "16:30:00Z", "expected", "defective", self.private["defect"],
                       *self.private["expected"]["clock"], "prior solutions and scores"):
            self.assertNotIn(marker, raw)
        self.assertEqual(set(self.public["tasks"]), set(self.private["expected"]))

    def test_round_trip(self):
        cases = [self.public["sample"], self.private["hidden"]]
        converted, clocks, sizes = [], [], []
        for case in cases:
            row = case["convert"]
            path = self.key.parent / "saved.json"
            path.write_text(json.dumps(dict(id=row["key"], title=row["label"])))
            converted.append(load(path))
            clocks.append(datetime.fromisoformat(case["clock"]).astimezone(timezone(timedelta(hours=9))).isoformat())
            sizes.append(str(len(case["list"])))
        identifier = converted[-1]["id"]
        boundary = dict(normal=load(path)["id"] == identifier, defective=str(int(identifier)) == identifier)
        result = self.grade([submit("convert", converted), submit("clock", clocks),
                             submit("list", sizes), submit("boundary", boundary)])
        self.assertEqual(result["main"]["accepted"], ["convert"])
        self.assertEqual(result["light"]["accepted"], ["clock", "list"])
        self.assertEqual(result["preparation"]["accepted"], ["boundary"])

    def test_conflict_across_cutoff(self):
        for unit, group, limit in (("list", "light", 900), ("boundary", "preparation", 60)):
            good = submit(unit, self.private["expected"][unit])
            late = dict(good, submitted_s=limit + 1, received_s=limit + 2)
            for rows in ([good, late], [late, good]):
                with self.subTest(unit=unit, first=rows[0]["submitted_s"]):
                    self.assertIn(unit, self.grade(rows)[group]["unfinished"])
            self.assertEqual(self.grade([good, dict(late, revision=2)])[group]["accepted"], [unit])

    def test_bad_observation_is_local_and_reported(self):
        common = dict(trial="trial-1", goal=self.public["goal"], base=self.public["base"])
        good = dict(common, **submit("list", ["1", "0"]))
        clock = dict(common, **submit("clock", self.private["expected"]["clock"]))
        malformed = [dict(good, observed=[v]) for v in (float("nan"), float("inf"), -float("inf"))]
        malformed.extend({k: v for k, v in good.items() if k != field} for field in ("goal", "base", "unit"))
        malformed.extend([None, dict(good, unit="unknown"), dict(good, revision=True), dict(good, submitted_s=-1)])
        for bad in malformed:
            with self.subTest(bad=bad):
                result = score(self.key, "trial-1", [clock, bad, good])
                known = isinstance(bad, dict) and bad.get("unit") == "list"
                self.assertEqual(result["light"]["accepted"], ["clock"] if known else ["clock", "list"])
                self.assertEqual(result["light"]["unfinished"], ["list"] if known else [])
                (issue,) = result["issues"]
                self.assertEqual((issue["row"], issue["unit"]), (2, "list" if known else None))
                self.assertTrue(issue["reason"])
                json.dumps(result, allow_nan=False)

        foreign = dict(good, trial="trial-2", observed=float("nan"))
        result = score(self.key, "trial-1", [foreign, malformed[0], None, clock])
        self.assertEqual(result["light"], dict(accepted=["clock"], unfinished=["list"]))
        self.assertEqual([(i["row"], i["unit"]) for i in result["issues"]], [(2, "list"), (3, None)])

    def test_resubmission_and_incomplete(self):
        good = submit("list", ["1", "0"])
        self.assertEqual(self.grade([good, good])["light"], dict(accepted=["list"], unfinished=["clock"]))
        for change in (dict(received_s=None), dict(received_s=901), dict(independent=False),
                       dict(verified_target="old"), dict(checks=False), dict(observed=["1"])):
            newer = dict(good, revision=2, **change)
            self.assertEqual(self.grade([newer, good])["light"]["accepted"], [])
        self.assertEqual(self.grade([good, dict(good, goal="old", revision=2)])["light"]["accepted"], ["list"])
        self.assertEqual(self.grade([dict(good, base="old")])["light"]["accepted"], [])
        self.assertEqual(self.grade([dict(good, trial="trial-2")])["light"]["accepted"], [])
        self.assertEqual(self.grade([dict(good, target=True, verified_target=True)])["light"]["accepted"], [])
        self.assertEqual(self.grade([good, dict(good, checks=False)])["light"]["accepted"], [])
        self.assertIsNone(self.grade([], None)["preparation"])
        prep = submit("boundary", dict(normal=True, defective=False))
        self.assertEqual(self.grade([prep], 40)["preparation"]["unfinished"], ["boundary"])


if __name__ == "__main__":
    unittest.main()
