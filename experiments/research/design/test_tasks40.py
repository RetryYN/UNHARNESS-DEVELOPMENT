import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import tasks40 as jobs
else:
    import tasks40 as jobs


class WorkloadCheck(unittest.TestCase):
    def test_descriptors_and_all_widths(self):
        cases = jobs.cases()
        self.assertEqual([case["id"] for case in cases], ["E", "F"])
        for case in cases:
            key = case["id"]
            fn = jobs.TASKS[key][0]
            self.assertEqual(set(case), {"id", "text", "source", "count", "batch"})
            self.assertEqual(fn.__code__.co_varnames[:2], (case["count"], case["batch"]))
            self.assertIn("def " + fn.__name__, case["source"])
            for n in (1, 51, 128, 257):
                data, expected = jobs.fixture(key, n)
                self.assertEqual(len(data), n)
                for b in range(1, 129):
                    with self.subTest(key=key, n=n, b=b):
                        self.assertEqual(fn(data, b), expected)
                self.assertEqual((data, expected), jobs.fixture(key, n))

    def test_boundaries_between_batches(self):
        self.assertEqual(jobs.render(["", "<&", "", "'"], 2), "\n&lt;&amp;\n\n&#x27;")
        self.assertEqual(jobs.stock([8, -2, 4, -10, 7], 2), [8, 6, 10, 0, 7])

    def test_clock_and_checks(self):
        for key in jobs.TASKS:
            with patch.object(jobs, "process_time_ns", side_effect=[3, 8, 9, 16]):
                self.assertEqual(jobs.measure(key, 51, 4, 2), [5, 7])
            with patch.object(jobs, "process_time_ns", return_value=10):
                with self.assertRaisesRegex(ValueError, "non-positive"):
                    jobs.measure(key, 51, 4, 1)
            _, expected = jobs.fixture(key, 51)
            for i, stage in enumerate(("warmup", "measured", "measured")):
                bad = Mock(side_effect=[expected] * i + [None])
                with patch.dict(jobs.TASKS, {key: (bad, 1, "data", "width", "")}):
                    with patch.object(jobs, "process_time_ns", side_effect=range(4)):
                        with self.assertRaisesRegex(ValueError, stage):
                            jobs.measure(key, 51, 4, 2)

    def test_invalid_parameters(self):
        for args in (("A", 1, 1, 1), ("E", 0, 1, 1), ("F", 1, 0, 1),
                     ("E", 1, 129, 1), ("F", 1, 1, 0), ("E", 1, True, 1),
                     ("F", 1.0, 1, 1)):
            with self.assertRaises(ValueError):
                jobs.measure(*args)

    def test_small_smoke(self):
        for key in jobs.TASKS:
            # A short run can fall entirely within a single CPU clock tick.
            with patch.object(jobs, "process_time_ns", side_effect=[100, 111]):
                times = jobs.measure(key, 51, 8, 1)
            self.assertEqual(len(times), 1)
            self.assertEqual(times[0], 11)
