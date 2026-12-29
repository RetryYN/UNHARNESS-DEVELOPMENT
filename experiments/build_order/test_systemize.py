"""後継を置かない撤去の見落としを、合成の事例で部品の成立・撤去の順に再生する。"""
import importlib.util
import json
import unittest
from pathlib import Path

HERE = Path(__file__).parent
CASE = HERE / "cases" / "systemize.json"
ORDER = HERE / "order.py"
RECORD = "層の判定と理由を書くことを求める"
OLD_ONLY = ["plan-layer-impact-gate", "plan-route-gate", "plan-fullback-three-layers"]
BEFORE = {"po-r3-confirmation", "plan-layer-impact-record", "reverse-r4-exit", *OLD_ONLY}
REPLACE = [("add", "reverse-intent-source"), ("add", "reverse-layer-decision-record")]


class ReplayTest(unittest.TestCase):
    def replay(self, present, events):
        spec = importlib.util.spec_from_file_location("order", ORDER)
        order = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(order)
        result = order.run(order.load([CASE]), present, events)
        return result, [b for step in result["steps"] for b in step["broken"]]

    def test_removal_without_successor_is_rejected(self):
        result, broken = self.replay(BEFORE, [("remove", "plan-layer-impact-record")])
        self.assertEqual("不成立", result["verdict"])
        self.assertTrue(any(RECORD in b for b in broken))
        self.assertTrue(any("reverse-r4-exit" in b for b in broken))

    def test_successor_first_keeps_only_the_common_guarantee(self):
        """旧い範囲に固有の保証は、ここに置いた後継（文書の2行）では引き継がれない。"""
        events = REPLACE + [("remove", i) for i in OLD_ONLY + ["plan-layer-impact-record"]]
        _, broken = self.replay(BEFORE, events)
        lost = [b for b in broken if b.startswith("保証の喪失")]
        self.assertFalse(any(RECORD in b for b in lost))
        self.assertEqual(len(OLD_ONLY), len(lost))

    def test_unlisted_guarantee_goes_unnoticed(self):
        """反例: PLAN の写しだけを棚卸しすると、同時に消える検査には気づけない。"""
        present = {"plan-contract-copy", "issue-and-design-doc"}
        result, _ = self.replay(present, [("remove", "plan-contract-copy")])
        self.assertEqual("成立", result["verdict"])


class CaseTest(unittest.TestCase):
    def test_references_and_successors_are_consistent(self):
        rows = json.loads(CASE.read_text(encoding="utf-8"))["rows"]
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(len(rows), len(by_id))
        needed = {(ref, row["id"]) for row in rows for group in row["needs"] for ref in group if ref in by_id}
        used = {(row["id"], user) for row in rows for user in row["used_by"] if user in by_id}
        self.assertEqual(needed, used)
        same = ("guarantee", "version", "entry")
        for row in rows:
            self.assertTrue(set(row["enables"]) <= set(by_id), row["id"])
            if row["removal"] == "replace_then_remove":
                others = [r for r in rows if r is not row and all(r[k] == row[k] for k in same)]
                self.assertTrue(others, row["id"])


if __name__ == "__main__":
    unittest.main()
