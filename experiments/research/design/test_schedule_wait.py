import unittest

from schedule_wait import Job, recent_estimates, retry, scores


def job(run, start, wait, end, status="success", name="a", attempt=1):
    return Job(run, attempt, name, start, wait, end, status)


class History(unittest.TestCase):
    def test_prior_completed_only_and_no_same_instant_leak(self):
        jobs = [job(1, 0, 20, 25), job(2, 1, 30, 42), job(3, 2, 40, 45),
                job(4, 3, 1, 50), job(5, 4, 1, 61), job(6, 50, 3, 55),
                job(7, 800, 100, 905)]
        predicted = recent_estimates(jobs[::-1])
        self.assertEqual(predicted[jobs[0]], 3)
        self.assertEqual(predicted[jobs[5]], 30)
        self.assertEqual(predicted[jobs[6]], 3)

    def test_another_failure_is_not_full_recovery(self):
        jobs = [job(1, 1, 1, 3, "failure", "pipeline-windows (1/3)"),
                job(1, 4, 0, 8, "failure", "pipeline"),
                job(1, 9, 1, 11, "success", "pipeline-windows (1/3)", 2),
                job(1, 9, 1, 11, "failure", "other", 2),
                job(1, 12, 1, 14, "failure", "pipeline", 2),
                job(1, 16, 1, 20, "success", "pipeline", 3)]
        self.assertEqual(retry(jobs)["target_recovered"], 1)
        self.assertEqual(retry(jobs)["aggregate_recovered"], 0)
        self.assertEqual(retry(jobs)["rule_hits"], 0)
        self.assertEqual(retry(jobs[:2])["scored"], 0)

    def test_thirty_is_not_over_thirty(self):
        m = scores([(0, 30), (30, 31), (31, 30), (31, 33)])
        self.assertEqual([m[k] for k in ("tp", "missed", "false_positive")], [1, 1, 1])
        self.assertEqual(m["mae_s"], 8.5)
        self.assertEqual(m["p95_s"], 30)

    def test_sustained_wait_uses_only_prior_workflow_jobs(self):
        jobs = [job(1, 0, 40, 45), job(2, 0, 70, 80), job(3, 0, 20, 85),
                job(4, 90, 40, 140), job(5, 91, 50, 151), job(6, 92, 60, 156),
                job(7, 157, 20, 201)]
        result = recent_estimates(jobs, sustained=True)
        self.assertEqual(result[jobs[3]], 3)
        self.assertEqual(result[jobs[-1]], 50)


    def test_creation_order_does_not_include_jobs_still_running(self):
        jobs = [job(1, 0, 60, 105), job(2, 1, 70, 104), job(3, 90, 1, 93),
                job(4, 91, 2, 94), job(5, 92, 3, 95), job(6, 93, 55, 200),
                job(7, 106, 3, 110)]
        self.assertEqual(recent_estimates(jobs)[jobs[-1]], 60)
        self.assertEqual(recent_estimates(jobs, by_creation=True)[jobs[-1]], 2)


class Sample(unittest.TestCase):
    def test_retry_denominators(self):
        from schedule_wait import report
        sample = report()
        self.assertEqual(sample["reruns"]["scored"], 6)
        self.assertEqual(sample["reruns"]["aggregate_recovered"], 4)
