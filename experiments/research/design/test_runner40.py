import unittest
from unittest.mock import patch

import runner40 as jobs


class WorkloadCheck(unittest.TestCase):
    def test_full_tail_and_wide_batch(self):
        for case in jobs.cases():
            key = case["id"]
            fn, _, count, batch, _ = jobs.TASKS[key]
            self.assertEqual((count,batch), fn.__code__.co_varnames[:2])
            for n in (1, 65, 257):
                data, truth = jobs.fixture(key,n)
                for width in (1, 8, 64, 128):
                    with self.subTest(workload=key, n=n, b=width):
                        self.assertEqual(fn(data,width), truth)

    def test_time_and_repetitions(self):
        for case in jobs.cases():
            with patch.object(jobs, "process_time_ns", side_effect=[10,41,100,125]):
                self.assertEqual(jobs.measure(case["id"], 11, 4, 2), [31,25])

    def test_reject_wrong_output(self):
        fn = lambda records, batch: []
        with patch.dict(jobs.TASKS, {"A": (fn,1,"records","batch","")}):
            with self.assertRaises(ValueError):
                jobs.measure("A", 11, 4, 1)

    def test_boundaries(self):
        for args in (("A",0,8,2), ("B",1,0,1), ("C",1,129,1), ("D",1,1,0)):
            with self.assertRaises(ValueError):
                jobs.measure(*args)
