"""Synthetic totals only. No API, subprocess, provider runtime, credentials or customer content."""
import unittest

from providers import calls_report, history


class Evidence(unittest.TestCase):
    def test_history_and_measurement_boundaries(self):
        result = history()
        self.assertEqual(result["maintenance"], dict(items=3, sol_finding_fixed=2, rechecked=3))
        self.assertEqual(result["handoff_aligned"], dict(codex=2, claude=1, ag=2))
        self.assertEqual(result["child_operations_passed"], dict(codex=2, claude=1))
        self.assertEqual(result["ag_tokens"], 4000)
        self.assertEqual(result["ag_calls"], 10)
        self.assertEqual(result["ag_resumed_calls"], 12)
        self.assertEqual(result["unmatched_scope_gap_pp"], 42.25)
        self.assertEqual(result["visual"], dict(same_score=3, total=4, received=3, planned=6))

    def row(self, call, **updates):
        sample = dict(call_id=call, provider="ag", owner="same-desk", stage="review",
                      case="same-task", revision="v1", requested_model="same-child")
        return dict(sample, **updates)

    def test_distinct_parents_shared_desk_unknown_and_continuation(self):
        a = self.row("A", caller="codex", parent_run="p1", call_tokens=20, rating="half", matched=True)
        cont = self.row("A2", caller="codex", parent_run="p1", call_tokens=7, rating="miss", matched=False)
        b = self.row("B", caller="claude", parent_run="p2", call_tokens=12, rating="hit")
        old = self.row("C", call_tokens=9, caller="codex")
        groups = {r["caller"]: r for r in calls_report([a, cont, a, b, old])}
        self.assertEqual(set(groups), {"codex", "claude", "unknown"})
        self.assertEqual(sum(r["measured"]["call_tokens"]["known_sum"] for r in groups.values()), 48)
        self.assertEqual(groups["codex"]["matched"], 1)
        self.assertEqual(groups["codex"]["checked"], 2)
        self.assertIsNone(groups["claude"]["matched"])
        self.assertEqual(groups["codex"]["adoption"]["miss"]["known_tokens"], 7)
        self.assertEqual(groups["unknown"]["actual_model"], "unknown")

    def test_distinct_measurement_units(self):
        one = self.row("a")
        self.assertEqual(calls_report([one])[0]["unit"], "call")
        with self.assertRaises(ValueError):
            calls_report([one, self.row("b", unit="turn")])
        with self.assertRaises(ValueError):
            calls_report([self.row("c", unit="account")])

    def test_version_and_model_isolation(self):
        groups = calls_report([self.row("A", actual_model="x"), self.row("B", actual_model="y"),
                               self.row("C", actual_model="x", revision="v2")])
        self.assertEqual(len(groups), 3)
        self.assertTrue(all(x["measured"]["call_tokens"]["known_sum"] is None for x in groups))

    def test_zero_unknown_and_failed_calls_separate(self):
        (result,) = calls_report([self.row("a", call_tokens=0), self.row("b", call_tokens=None),
                                  self.row("c", call_tokens=4, rating="miss")])
        self.assertEqual(result["calls"], 3)
        self.assertEqual(result["measured"]["call_tokens"], {"measured": 2, "known_sum": 4})
        self.assertEqual(result["adoption"]["unrated"], {"calls": 2, "measured": 1, "known_tokens": 0})

    def test_conflicting_duplicate_and_raw_fields_rejected(self):
        x = self.row("A", call_tokens=3)
        with self.assertRaises(ValueError):
            calls_report([x, dict(x, call_tokens=8)])
        for comment in ({"prompt": "not allowed"}, {"conv_tokens": 100}, {"rating": "pass"},
                        {"call_tokens": True}, {"call_tokens": -1}, {"seconds": float("nan")},
                        {"matched": 1}, {"case": "not an id"}):
            with self.assertRaises(ValueError):
                calls_report([dict(x, **comment)])
