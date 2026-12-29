"""Check time confounding without running the timed benchmark."""
import unittest

import effect28 as lab


def synthetic(fake_gain=0):
    rows = []
    for meta in lab.schedule():
        task, mode, block, method, first = meta
        wait = lab.DELAY[mode][block >= 16]
        gain = fake_gain if task == "placebo" else 2
        durations = [(10 + wait - gain * arm) * 1_000_000
                     for arm in lab.arms(method, first)]
        rows.append(meta + durations)
    return rows


class Effects(unittest.TestCase):
    def test_schedule(self):
        plan = list(lab.schedule())
        self.assertEqual(plan, list(lab.schedule()))
        self.assertEqual(len(plan), 64 + 9 * 32 * 2)
        for _, _, block, method, first in plan:
            if method == "before":
                self.assertEqual(first, int(block >= 16))
            else:
                self.assertEqual(set(lab.arms(method, first)), {0, 1})

    def test_bias(self):
        result = lab.score(synthetic())
        self.assertEqual(result["timer/rise"]["before"], -3)
        self.assertEqual(result["timer/fall"]["before"], 7)
        self.assertEqual(result["timer/rise"]["switch"], 2)
        self.assertEqual(result["summary"]["before"]["within20"], 2)
        self.assertEqual(result["summary"]["switch"]["within20"], 6)
        self.assertTrue(result["candidate"])

    def test_placebo_and_incomplete_run(self):
        self.assertFalse(lab.score(synthetic(fake_gain=2))["candidate"])
        with self.assertRaises(ValueError):
            lab.score(synthetic()[1:])
        rows = synthetic()
        rows[0][-1] = 0
        with self.assertRaises(ValueError):
            lab.score(rows)
