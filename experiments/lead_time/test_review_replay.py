import unittest

from review_replay import blockers, load, replay

DATA = load()


def final(pr):
    return [r for r in DATA["judgments"] if r["pr"] == pr][-1]["sha"]


class ReviewReplayTest(unittest.TestCase):
    def test_record(self):
        rows = DATA["judgments"]
        self.assertEqual((10, 10), (len(rows), len({r["sha"] for r in rows})))
        self.assertEqual(4, sum(r["findings"] for r in rows))
        self.assertTrue(all(len(r["sha"]) == 40 for r in rows))
        self.assertEqual(sorted(r["at"] for r in rows), [r["at"] for r in rows])

    def test_orders(self):
        now, batched, strict = (replay(DATA, n) for n in ("current", "batched", "batched_strict"))
        self.assertEqual((10, 7), (now["formal"], now["rejudged"]))
        self.assertEqual({"fix": 3, "carried_fix": 1, "status": 2, "subject": 1}, now["reasons"])
        self.assertEqual((3, 7, 0), (batched["formal"], batched["precheck"], batched["rejudged"]))
        self.assertEqual((5, 2), (strict["formal"], strict["rejudged"]))

    def test_missed_precheck_costs_a_formal_review(self):
        got = replay(DATA, "batched", missed=("101", "103"))
        self.assertEqual((5, {"precheck_missed": 2}), (got["formal"], got["reasons"]))
        with self.assertRaises(ValueError):
            replay(DATA, "batched", missed=("102",))

    def test_reusing_old_pass_is_rejected(self):
        got = replay(DATA, "reuse")
        self.assertEqual((7, 3, False), (got["formal"], got["stale_pass"], got["adopted"]))

    def test_recorded_merges_pass_the_common_gate(self):
        merged = []
        for pr, row in sorted(DATA["prs"].items(), key=lambda x: x[1]["merged_at"]):
            self.assertEqual([], blockers(DATA, pr, final(pr), row["merged_at"], merged), pr)
            merged.append(pr)

    def test_gate_stops(self):
        self.assertEqual(["公開保留", "必須CI未完"], blockers(DATA, "101", final("101"), "02:04:00"))
        self.assertIn("設計依存", blockers(DATA, "102", final("102"), "02:30:00"))
        self.assertIn("未解消の FLAG", blockers(DATA, "101", final("101"), "01:10:00"))
        old = "1012" * 10  # 合格したが、必須CIが通っていない版
        self.assertIn("必須CI未完", blockers(DATA, "101", old, "02:11:00"))
        self.assertIn("現行版の PASS なし", blockers(DATA, "101", "0" * 40, "02:11:00"))

    def test_state_only_changes_alter_ci(self):
        by = {r["sha"][:8]: r for r in DATA["judgments"]}
        for before, after, change in (("10121012", "10131013", "status"), ("10221022", "10231023", "subject")):
            self.assertEqual(("failure", "success", change), (by[before]["ci"], by[after]["ci"], by[after]["change"]))
        self.assertEqual(0, by["10231023"]["diff"][0])

    def test_head_moved_before_submit(self):
        case = DATA["other_case"]
        self.assertEqual(3, len({case["passed"], case["requested"], case["current"]}))


if __name__ == "__main__":
    unittest.main()
