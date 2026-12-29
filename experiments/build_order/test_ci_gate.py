import json
from pathlib import Path
import unittest

from ci_gate import passes

# 合成の結果。失敗の形は、その値を一つだけ変えたもの。
HEAD = "a" * 40
LEGS = ["classify", "harness-check-pr-discipline", "harness-check-static", "harness-check-linux",
        "harness-check-windows", "node-generation-linux", "node-generation-windows"]
GREEN = [(name, "success", HEAD, 1) for name in LEGS]
CONDITIONS = ("expected", "head", "attempt", "success")


def windows(conclusion="success", sha=HEAD, attempt=1):
    return [(n, conclusion, sha, attempt) if n == "harness-check-windows" else (n, c, s, a)
            for n, c, s, a in GREEN]


# 名前: (結果, 今の実行回, どれか一つを落とすと見逃す条件)。版で除いた結果は、必要一覧がないと欠けと分からない。
MISSES = {
    "検査0件": ([], 1, {"expected"}),
    "一部が集約に無い": ([r for r in GREEN if r[0] != "harness-check-windows"], 1, {"expected"}),
    "旧版の成功": (windows(sha="b" * 40), 1, {"head", "expected"}),
    "前の実行回の成功": ([(n, c, s, 1 if n == "harness-check-windows" else 2) for n, c, s, _ in GREEN], 2, {"attempt", "expected"}),
    "取消し": (windows("cancelled"), 1, {"success"}),
    "skip": (windows("skipped"), 1, {"success"}),
}


class GateTest(unittest.TestCase):
    def test_complete_current_success_passes(self):
        self.assertTrue(passes(LEGS, GREEN, HEAD, 1))

    def test_dropping_a_needed_condition_misses(self):
        self.assertEqual(set().union(*(needed for _, _, needed in MISSES.values())), set(CONDITIONS))
        for name, (results, attempt, needed) in MISSES.items():
            with self.subTest(name):
                self.assertFalse(passes(LEGS, results, HEAD, attempt))
                for condition in CONDITIONS:
                    missed = passes(LEGS, results, HEAD, attempt, drop=(condition,))
                    self.assertEqual(missed, condition in needed, condition)

    def test_an_empty_required_list_is_refused(self):
        with self.assertRaises(ValueError):
            passes([], [], HEAD, 1)

    def test_each_condition_of_the_split_keeps_the_coverage(self):
        path = Path(__file__).with_name("cases") / "ci.json"
        rows = {row["id"]: row for row in json.loads(path.read_text(encoding="utf-8"))["rows"]}

        def holds(removed):
            done = set()
            while more := {i for i in set(rows) - removed - done if not rows[i]["needs"]
                           or any(set(group) <= done for group in rows[i]["needs"])}:
                done |= more
            return "ci-linux-coverage" in done

        serial = "ci-serial-linux-job"
        self.assertTrue(holds({serial}))
        for need in next(group for group in rows["ci-linux-coverage"]["needs"] if serial not in group):
            with self.subTest(need):
                self.assertFalse(holds({serial, need}))
        self.assertTrue(holds({"ci-job-split"}))  # 直列jobが残る間は、分割がなくても保たれる

    def test_no_coverage_guarantee_remains_without_the_aggregate(self):
        path = Path(__file__).with_name("cases") / "ci.json"
        rows = {row["id"]: row for row in json.loads(path.read_text(encoding="utf-8"))["rows"]}

        def key(row):  # order.py と同じく、保証は文言・版・入口で数える
            return row["guarantee"], row["version"], row["entry"]

        def guarantees(present):
            done = set()
            while more := {i for i in present - done if not rows[i]["needs"]
                           or any(set(group) <= done for group in rows[i]["needs"])}:
                done |= more
            return {key(rows[i]) for i in done}

        coverage = key(rows["ci-linux-coverage"])
        self.assertIn(coverage, guarantees(set(rows)))
        for present in ({"ci-universal-trigger", "ci-serial-linux-job"}, set(rows) - {"ci-aggregate"}):
            self.assertNotIn(coverage, guarantees(present))
        # 同じ保証を複数の行が持つのは、置換の前後の2行だけ
        self.assertEqual({i for i in rows if [key(r) for r in rows.values()].count(key(rows[i])) > 1},
                         {"ci-serial-linux-job", "ci-linux-coverage"})

    def test_failure_is_never_a_pass(self):
        self.assertFalse(passes(LEGS, windows("failure"), HEAD, 1, drop=("success",)))


if __name__ == "__main__":
    unittest.main()
