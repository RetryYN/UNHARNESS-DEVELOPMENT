"""Synthetic ledgers only. No operation, person or request here is real."""
from pathlib import Path
import json
import tempfile
import unittest

from flow_read import aggregate, instant, published, snapshot


def question(key, verdict="不要な確認", resumed="", who="", at=25):
    return f"{key}\t{at}\tid1\tworker\tcase-x\twait\torder\t{verdict}\tPRIVATE\t40\t{resumed}\t{who}\t\n"


RUN = "30\tcase-x\t前/作成 → 後/照合\t自走\t-\t1\n"


class TestFlow(unittest.TestCase):
    def test_published_overlap(self):
        out = published()
        self.assertEqual(out["before_same_six"], [90, 100])
        self.assertEqual(out["reported_after"], [20, 20])
        self.assertEqual(out["if_one_additional_eligible_pct"], 95.24)
        self.assertEqual(out["pending_at_cutoff_min"], 240)
        self.assertEqual(out["answered_after_min"], 360)
        self.assertEqual(out["overlap_with_open_pr_min"], 300)
        self.assertIsNone(out["causal_speed_gain"])

    def test_match_lane_mix_and_count_pending_sensitivity(self):
        out = published()
        self.assertEqual(out["before_weighted_like_after_pct"], 92.15)
        self.assertEqual(out["before_weighted_with_one_long_pct"], 91.57)
        rates = out["after_if_zero_to_three_additional_eligible_pct"]
        self.assertEqual(rates, [100.0, 95.24, 90.91, 86.96])
        self.assertGreater(rates[2], out["before_pct"])
        self.assertLess(rates[3], out["before_pct"])
        self.assertIsNone(out["causal_autonomy_gain"])

    def test_both_tail_shapes_and_rejudgment(self):
        one = {"step": "引き渡し", "got": False, "t": 5}
        state = {"at": 90, "tails": {"old": one, "new": [dict(one, t=29), dict(one, got=True)]}}
        runs = RUN * 2 + RUN.replace("30", "31").replace("自走", "PO") + RUN.replace("30", "32").replace("自走", "合否")
        cases = question("a") + question("a", resumed=50, who="PO") + question("b", at=5) + question("c", "要調査")
        out = aggregate(state, runs, cases, 10)
        self.assertEqual(out["transitions"]["closed_only_pct"], 50)
        self.assertEqual(out["transitions"]["duplicates"], 1)
        self.assertEqual(out["unreceived_handoffs"], 2)
        self.assertEqual(out["max_handoff_age_s"], 85)
        self.assertEqual(out["judged_questions_open"], 1)
        self.assertEqual(out["max_open_question_age_s"], 85)
        self.assertEqual(out["resumed_questions"], 1)
        self.assertEqual(out["resumed_by_owner"], 1)
        self.assertEqual(out["median_resumed_s"], 25)
        self.assertEqual(out["unresolved_classifications"], 1)
        self.assertIsNone(out["all_opportunities_pct"])

    def test_future_outcomes_and_owner_approval_not_credited(self):
        runs = RUN.replace("自走", "合否") + RUN.replace("30", "91")
        out = aggregate({"at": 90, "tails": {}}, runs, question("a", resumed=100), 10)
        self.assertIsNone(out["transitions"]["closed_only_pct"])
        self.assertEqual(out["judged_questions_open"], 1)
        self.assertIsNone(out["median_resumed_s"])

    def test_partial_and_conflicting_records_are_unobserved(self):
        for runs, cases in ((RUN + RUN.replace("自走", "合否"), ""),
                            ("", question("same") + question("same", at=31)), ("truncated", "")):
            with self.assertRaises(ValueError):
                aggregate({"at": 90, "tails": {}}, runs, cases, 10)
        with self.assertRaises(ValueError):
            instant("2030-01-01T10:00")

    def test_only_read_noncontent_ledgers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "flow_watch.json").write_text('{"at":90,"tails":{}}')
            (root / "flow_runs.tsv").write_text(RUN, encoding="utf-8")
            (root / "flow_watch.pending.json").write_text("not JSON")
            with self.assertRaises(ValueError):
                snapshot(root, 10)
            (root / "flow_cases.tsv").write_text(question("s"), encoding="utf-8")
            files = lambda: {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
            before = files()
            output = json.dumps(snapshot(root, 10))
            self.assertNotIn("PRIVATE", output)
            self.assertNotIn("case-x", output)
            self.assertEqual(before, files())
