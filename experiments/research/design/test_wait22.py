"""Check chronology, frozen panels and the matched-job comparison."""
import unittest
from unittest.mock import patch
import wait22 as w
import wait22_extra as extra


def job(run, created, wait, end, status="success"):
    return w.Job(run, 1, "test", created, wait, end, status)


class WaitForecast(unittest.TestCase):
    def test_same_second_not_available(self):
        target = job(7, 100, 45, 155)
        active = job(8, 99, 0, 100)
        just = job(5, 60, 40, 110)
        s, recent, _ = w.features([target, active, just])[100]
        self.assertEqual((s.queued, s.middle, s.busy, recent), (1, 40, 1, 0))

    def test_no_future_labels(self):
        first = [job(1, 15, 20, 60), job(2, 20, 35, 90)]
        other = [job(1, 15, 8, 36, "cancelled"), job(2, 20, 5, 45), job(3, 21, 1, 26)]
        self.assertEqual(w.features(first)[20], w.features(other)[20])

    def test_skip_and_cancel_never_targets(self):
        jobs = [job(5, 1, 0, 1, "skipped"), job(5, 2, 70, 75),
                job(5, 15, 80, 97, "cancelled"), job(5, 100, 20, 200, "failure")]
        rows = list(w.samples(jobs))
        self.assertEqual([(kind, t, true) for kind, _, t, _, true in rows],
                         [("run", 1, 70), ("job", 2, 70), ("job", 100, 20)])

    def test_distance_ties_not_order_dependent(self):
        x = (0, 0, 0, 0, 0, 0)
        y = (0, 0, 1, 0, 0, 0)
        z = (0, 0, 0, 1, 0, 0)
        fake = [("job", r, 0, (None, None, y if r < 60 else z), r) for r in range(120)]
        for ordered in (fake, list(reversed(fake))):
            with patch.object(w, "samples", return_value=ordered):
                self.assertEqual(w.train_model([])("job", x), 59.5)

    def test_reject_changed_panel(self):
        with patch.object(w, "load", side_effect=[[[8, []]], [[7, "t"]]]):
            with self.assertRaises(ValueError):
                w.read_new()


class Calendar(unittest.TestCase):
    def test_shared_group(self):
        result = extra.report()
        self.assertEqual(result["shared_runs"], 1)
        self.assertEqual(result["other_runs"], 6)
        self.assertTrue(w.report()["fresh"])
