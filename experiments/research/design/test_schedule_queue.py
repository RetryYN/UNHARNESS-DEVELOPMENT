import unittest

from schedule_queue import DAY, State, estimates, read_data, report, snapshots
from schedule_rerun import (Retry, copied_start, first_only, follow_up, forecast,
                      trials, REVIEWED)
from schedule_wait import Job


def job(run, t, wait, end, status="success", name="job", attempt=1):
    return Job(run, attempt, name, t, wait, end, status)


class Timeline(unittest.TestCase):
    def test_events_at_same_second_cannot_change_the_forecast(self):
        rows = [job(1, 0, 5, 9), job(2, 1, 8, 12), job(3, 5, 1, 8)]
        out = snapshots(rows, [5, 6, 7, 9, 10, 13, 3613])
        self.assertEqual(out[5], State(2, 5, 4.5, 0, 0))
        self.assertEqual(out[6], State(2, 5, 3, 1, 0))
        self.assertEqual(out[7].busy, 2)
        self.assertEqual(out[9], State(1, 8, 8, 1, 1))
        self.assertEqual(out[10], State(0, 0, 0, 1, 1))
        self.assertEqual((out[13].spare, out[3613].spare), (2, 0))

    def test_outcome_and_later_start_cannot_change_the_waiting_set(self):
        a = job(1, 1, 10, 81)
        b = job(1, 1, 20, 71, "cancelled")
        self.assertEqual(snapshots([a], [8]), snapshots([b], [8]))
        self.assertEqual(snapshots([b], [72])[72].busy, 0)

    def test_past_completion_never_occupies_a_new_slot(self):
        rows = [job(1, 5, -3, 3), job(2, 6, 0, 5, "skipped")]
        self.assertEqual(snapshots(rows, [7])[7], State(0, 0, 0, 0, 0))

    def test_queue_estimates_distinguish_empty_and_busy_capacity(self):
        state = State(2, 100, 60, 2, 3)
        self.assertEqual(estimates(state)["slots"], 40)
        self.assertEqual(estimates(state)["middle"], 60)
        self.assertEqual(estimates(state._replace(spare=0))["slots"], 100)
        self.assertEqual(estimates(State(0, 0, 0, 0, 0))["middle"], 3)


class Recovery(unittest.TestCase):
    def test_at_issue_time_only_completed_first_attempts_are_accepted(self):
        state = State(0, 0, 0, 1, 2)
        jobs = [job(1, 0, 1, 601, "failure", "pipeline-linux"),
                job(1, 601, 1, 620, "failure", "pipeline")]
        self.assertEqual(first_only(jobs, 621, state)[0], (False, True, True))
        with self.assertRaises(ValueError):
            first_only(jobs, 620, state)
        with self.assertRaises(ValueError):
            first_only(jobs + [job(1, 701, 2, 721, attempt=2)], 800, state)

    def test_history_has_to_finish_before_day_boundary(self):
        def example(i, t, end, status):
            return Retry(i, t, end, status, True, False, (True, True, True), ((1,),)*4)
        current = example(2, DAY+10, DAY+50, True)
        first = example(1, 0, DAY, True)
        self.assertEqual(forecast([first, current])[2]["slots"], .5)
        self.assertGreater(forecast([first._replace(end=DAY-1), current])[2]["slots"], .5)
        self.assertEqual(forecast([first, current])[2],
                         forecast([current._replace(success=False), first])[2])

    def test_five_second_probe_does_not_use_result_or_later_record(self):
        a = job(1, 1, 1, 4)
        b = job(1, 14, -12, 4, attempt=2)
        self.assertTrue(copied_start([a, b], 10))
        self.assertTrue(copied_start([a, b._replace(status="failure", completed=40)], 10))
        self.assertFalse(copied_start([a, b._replace(name="different")], 10))
        self.assertFalse(copied_start([a, b._replace(created=15, wait=-13)], 10))


class Sample(unittest.TestCase):
    def test_separate_periods(self):
        from schedule_rerun import report as rerun
        groups, marks, fresh = read_data()
        self.assertIn("previous", report(groups))
        self.assertEqual(len(trials(groups, marks)), len(marks))
        self.assertEqual(rerun(groups, marks, fresh)["after_start"]["panel"]["repeated"], len(fresh))
