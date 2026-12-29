"""Check a synthetic selector replay without invoking Nx. No recorded run is included."""
from collections import Counter
import json
from pathlib import Path
import unittest

import union


class UnionReplay(unittest.TestCase):
    def test_fallback(self):
        full = {"a", "b", "c"}
        for needed, nx, complete, expected, reason in (
                ({"a"}, {"b"}, True, {"a", "b"}, None),
                (set(), {"b"}, True, full, "empty selector"),
                ({"a"}, set(), True, full, "empty selector"),
                ({"a"}, {"b"}, False, full, "unconfirmed mapping")):
            with self.subTest(needed=needed, nx=nx, complete=complete):
                self.assertEqual(union.choose("fallback", needed, nx, full, complete), (expected, reason))

    def test_synthetic_selections(self):
        source = json.loads(Path(__file__).with_name("results.json").read_bytes())
        replay = json.loads(Path(__file__).with_name("union.json").read_bytes())
        self.assertIs(source["synthetic"] and replay["synthetic"], True)
        replay = replay["cases"]
        tests = source["control"]["tests"]
        self.assertEqual(set(replay), set(union.trial.MUTATIONS))
        self.assertEqual(len(replay), 6)
        totals = Counter()
        for name, rows in replay.items():
            reference = source[name]
            changed = set(reference["changed"])
            totals["changed"] += len(changed)
            suites = {key.split("::")[0] for key in tests}
            needed = suites.intersection(reference["needed"])
            nx = {s for s in suites if s.rsplit("/", 1)[0].replace("/", "-") in reference["projects"]["nx"]}
            expected = dict(needed=needed, nx=nx, union=needed | nx,
                            fallback=needed | nx if needed and nx else suites)
            self.assertEqual(set(rows), set(expected))
            for mode, selected in expected.items():
                with self.subTest(case=name, mode=mode):
                    reason = "empty selector" if mode == "fallback" and not (needed and nx) else None
                    self.assertEqual(union.choose(mode, needed, nx, suites, True), (selected, reason))
                    ids = {key for key in tests if key.split("::")[0] in selected}
                    self.assertEqual(len(rows[mode]), 2)
                    for row in rows[mode]:
                        self.assertCountEqual(row["suites"], selected)
                        self.assertEqual(row["reason"], reason)
                        self.assertEqual(row["count"], len(ids))
                        self.assertEqual(row["missed"], sorted(changed - ids))
                        self.assertEqual(row["extra"], len(ids - changed))
                    totals[mode] += len(ids)
                    totals[mode, "missed"] += len(changed - ids)
                    totals[mode, "extra"] += len(ids - changed)
        self.assertEqual(totals["changed"], 15)
        for mode, counts in {"needed": (23, 7, 15), "nx": (60, 2, 47),
                             "union": (63, 0, 48), "fallback": (72, 0, 57)}.items():
            self.assertEqual((totals[mode], totals[mode, "missed"], totals[mode, "extra"]), counts)


if __name__ == "__main__":
    unittest.main()
