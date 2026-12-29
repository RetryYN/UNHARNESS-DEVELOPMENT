# Synthetic examples only. No historical timings, review records or real pull requests.
import unittest
from compare import compare, ci, lane, grade, load, poll, Inbox, Notice


class Compare(unittest.TestCase):
    def test_synthetic_lane_receipts(self):
        report = compare(lane())
        self.assertEqual([report[k] for k in ("notices", "requests", "first", "median_s", "p90_s", "later")],
                         [6, 4, 3, 9, 10, 2])
        self.assertEqual(report["lost_first_if_one"], 1)
        self.assertEqual(report["different_first_if_one"], 2)

    def test_every_prefix_all_attempts(self):
        for repo, n, expected in (("alpha", 4, 13), ("beta", 5, 16)):
            history = ci(repo)
            r = compare(history)
            self.assertEqual((r["requests"], r["first"], r["notices"], r["mismatches"]), (n, n, expected, 0))
            self.assertEqual(r["later"], 0)

    def test_repeated_attempt_same_run_same_result(self):
        first = load("../runtime_history/alpha")["rows"][0]
        again = dict(first, attempt=2, jobs=[dict(j, id="again-"+j["id"]) for j in first["jobs"]])
        self.assertEqual(compare(ci("alpha", [first, again]))["first"], 2)

    def test_independent_extractions(self):
        ids = {r["id"] for repo in ("alpha", "beta") for r in load(repo)}
        self.assertEqual(len(ids), 24)
        self.assertEqual(ids, set(load("signals")))
        self.assertEqual(ids, set(load("direct")))
        for repo in ("alpha", "beta"):
            out = grade(repo)
            self.assertFalse(out["direct_errors"] or out["signal_errors"] or out["unsafe"])
            self.assertEqual(out["necessary_stops_preserved"], 4)
            self.assertEqual(len(out["wrong_if_assume_complete"]), 4)
            self.assertEqual(out["conservative_review_errors"], ["B08"] if repo == "beta" else [])
            self.assertEqual(out["reference"], {"proceed": 4, "check": 4, "defer": 4})

    def test_notice_delay_never_extends_original_deadline(self):
        for repo in ("alpha", "beta"):
            rows = load("../runtime_history/" + repo)["rows"]
            for latency in (0, 5, 30, 60, 90, None):
                self.assertEqual(poll(rows, fallback=60, delay=latency)["slower"], 0)
            self.assertGreater(poll(rows, fallback=300, delay=None)["slower"], 0)

    def test_scope_change_gaps_edits_and_repeated_events(self):
        for changed, cursor in ((Notice("a", 10, "claude", ("other",)), 0),
                                (Notice("b", 30, "agent"), 2),
                                (Notice("z", 5, "agent"), 1)):
            inbox = Inbox("A")
            msg = Notice("a", 10, "claude", ("codex", "other"))
            inbox.push("A", 0, msg)
            self.assertEqual(inbox.push("A", 0, msg), ())
            with self.assertRaises(ValueError):
                inbox.push("B", 0, msg)
            self.assertEqual(len(inbox.waiting(19)), 2)
            with self.assertRaises(ValueError):
                inbox.push("A", cursor, changed)
            with self.assertRaises(ValueError):
                inbox.snapshot()

    def test_same_second_no_inferred_order_other_recipient_kept(self):
        inbox = Inbox("A")
        inbox.push("A", 0, Notice("a", 10, "origin", ("other", "worker")))
        inbox.push("A", 1, Notice("b", 10, "other", answers=("a",)))
        inbox.push("A", 2, Notice("c", 11, "worker", answers=("a", "a")))
        inbox.push("A", 3, Notice("d", 12, "worker", answers=("a",)))
        self.assertEqual(inbox.waiting(35), {("a", "other"): 25})
        self.assertEqual(inbox.snapshot()["a", "worker"], ("c", "d"))
