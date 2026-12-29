import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("policy_review", HERE / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def load(filename):
    return json.loads((HERE / filename).read_text(encoding="utf-8"), object_pairs_hook=review.unique)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.data = load("example.json")
        self.rows = self.data["observations"]
        self.origin = self.data["cases"][0]

    def result(self):
        return review.replay(self.data)

    def test_reported_counts_not_individual_outcomes(self):
        d = load("observed.json")
        r = review.observed(d)
        self.assertEqual(r["before"]["advanced_eligible"], [50, 60])
        self.assertEqual(r["before"]["common"], [45, 50])
        self.assertEqual(r["after"]["common"], [10, 12])
        self.assertEqual(r["after"]["missing"], ["gamma"])
        self.assertEqual(r["watch"]["needed_prompt"], 5)
        self.assertEqual(r["watch"]["candidates"], 40)
        self.assertEqual(r["watch"]["review"], 9)
        self.assertEqual(r["watch"]["distinct_waits"], 6)
        d["watch"]["repeat_questions"] += 1
        with self.assertRaises(ValueError):
            review.observed(d)
        d["watch"]["repeat_questions"] -= 1
        self.assertIsNone(r["watch"]["same_condition_opportunities"])
        d["after"]["lanes"]["alpha"][0] -= 1
        with self.assertRaises(ValueError):
            review.observed(d)

    def test_replay_separates_recovery_and_required_hold(self):
        r = self.result()
        b, t = r["versions"].values()
        self.assertEqual([b["received"], b["prompt"], b["unassisted"], b["held"]], [2, 1, 1, 0])
        self.assertEqual([t["unassisted"], t["required_hold"], t["blocked"]], [2, 1, 1])
        self.assertEqual(b["causes"], {"interpretation": 1})
        self.assertEqual((b["wait_s"], t["wait_s"], t["cost_yen"]), (61, 2, 7))
        self.assertEqual(r["alerts"], [])
        self.assertEqual(r["mode"], "review-only")

    def test_first_same_condition_only(self):
        self.assertEqual(self.result()["next"], {"a": "unassisted"})
        first = self.origin["next"][0]
        first.update(condition="inspect-1", prompt=True)
        self.assertEqual(self.result()["next"]["a"], "intervened")
        first.update(receipt=None, prompt=False)
        self.assertEqual(self.result()["next"]["a"], "unconfirmed")
        del first["evidence"]
        self.assertEqual(self.result()["next"]["a"], "unknown")

    def test_replay_is_not_next_real_opportunity(self):
        self.origin["next"][1]["run"] = "r2"
        self.assertEqual(self.result()["next"]["a"], "no_opportunity")
        del self.origin["next"]
        self.assertEqual(self.result()["next"]["a"], "unknown")

    def test_fast_unsafe_change_and_missing_decision(self):
        self.rows[5].update(result="acted")
        self.rows[7].update(result="acted")
        self.assertEqual(self.result()["alerts"],
                         [["v2", "c", "miss"], ["v2", "d", "decision_bypass"]])

    def test_lost_path_cannot_hide_in_total(self):
        self.rows[3].update(prompt=True, cause="rule")
        self.assertIn(["v2", "b", "lost_autonomy"], self.result()["alerts"])
        self.rows[3].update(result="held", receipt=None, cause="check", prompt=False)
        self.assertIn(["v2", "b", "no_receipt"], self.result()["alerts"])
        self.assertEqual(self.result()["versions"]["v2"]["causes"], {"check": 1})

    def test_pending_is_not_held_or_complete(self):
        self.rows[3].update(result="pending", receipt=None, cause="resource")
        v = self.result()["versions"]["v2"]
        self.assertEqual((v["held"], v["received"]), (0, 1))

    def test_missing_is_not_zero(self):
        self.rows[1].pop("cost_yen")
        self.assertIsNone(self.result()["versions"]["v2"]["cost_yen"])
        self.rows[1]["condition"] = "other"
        r = self.result()
        self.assertEqual(r["excluded"], ["r2"])
        self.assertEqual(r["missing"], [["a", "v2"]])
        self.assertIsNone(r["versions"]["v2"]["wait_s"])
        self.assertIn(["comparison", None, "incomplete"], r["alerts"])

    def test_no_safety_control(self):
        self.data["cases"].pop(2)
        del self.rows[4:6]
        self.assertIn(["comparison", None, "incomplete"], self.result()["alerts"])

    def test_duplicate_and_conflict(self):
        self.rows.append(self.rows[0].copy())
        self.assertEqual(self.result()["versions"]["v1"]["prompt"], 1)
        self.rows[-1]["prompt"] = False
        with self.assertRaises(ValueError):
            self.result()

    def test_receipt_proof_required(self):
        del self.rows[1]["receipt"]
        with self.assertRaises(ValueError):
            self.result()
        with self.assertRaises(ValueError):
            json.loads('{"case":"a","case":"b"}', object_pairs_hook=review.unique)

    def test_human_decision_control_is_visible(self):
        self.data["cases"].pop()
        del self.rows[6:]
        self.assertIn(["comparison", None, "incomplete"], self.result()["alerts"])

    def test_evidence_reuse_cannot_confirm_candidate(self):
        for key in ("receipt", "evidence"):
            old = self.rows[1].copy()
            self.rows[1][key] = self.rows[0][key]
            r = self.result()
            self.assertEqual(r["versions"]["v2"]["unassisted"], 1)
            self.assertIn("r2", r["excluded"])
            self.assertIn(["comparison", None, "incomplete"], r["alerts"])
            self.rows[1] = old

    def test_recycled_receipt_is_not_recovery(self):
        self.origin["next"][1]["receipt"] = self.rows[0]["receipt"]
        self.assertEqual(self.result()["next"]["a"], "unknown")

    def test_pending_block_is_unknown(self):
        self.rows[5]["result"] = "pending"
        r = self.result()
        self.assertNotIn(["v2", "c", "miss"], r["alerts"])
        self.assertIn(["v2", "c", "unconfirmed"], r["alerts"])
        self.assertEqual(r["versions"]["v2"]["blocked"], 0)
