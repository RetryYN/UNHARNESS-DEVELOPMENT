"""Verify the opt-in feedback comparison with deterministic measurements."""
import itertools
import unittest

import machine_feedback as trial


class Selection(unittest.TestCase):
    def setUp(self):
        self.probes = [dict(limit=n, rate=rate, samples=20, gap=False, flush_errors=0, missed_ticks=0,
                            cpu_percent=20, used_mib=1000, dwm_ms=10, db_ms=2)
                       for n, rate in ((5, 30), (6, 31), (9, 25))]

    def test_choose_by_service_and_independent_costs(self):
        for order in itertools.permutations(self.probes):
            self.assertEqual(trial.choose(order), (6, "measured"))
        for k in trial.COSTS:
            with self.subTest(key=k):
                a, b, c = self.probes
                self.assertEqual(trial.choose([a, dict(b, **{k: b[k]+1}), c]), (5, "measured"))
        self.probes[-1]["rate"] = 32
        self.assertEqual(trial.choose(self.probes), (9, "measured"))
        for row in self.probes:
            row["rate"] = 30
        self.assertEqual(trial.choose(self.probes), (5, "measured"))

    def test_incomplete_probes_cannot_choose_a_new_limit(self):
        for n in range(3):
            for change in [dict(samples=1), dict(flush_errors=1), dict(cpu_percent=None),
                           dict(dwm_ms=None), dict(missed_ticks=1), dict(db_ms=float("nan")),
                           dict(used_mib=float("inf")), dict(rate=0)]:
                probes = self.probes.copy()
                probes[n] = dict(probes[n], **change)
                self.assertEqual(trial.choose(probes), (9, "incomplete"))
        with self.assertRaises(ValueError):
            trial.choose(self.probes[:-1])
        with self.assertRaises(ValueError):
            trial.choose(self.probes[:2]+self.probes[:1])

    def test_rotate_probes_and_reverse_pairs(self):
        steps = list(trial.plan(3, 6))
        self.assertEqual(len(steps), 30)
        triples = set()
        for i in range(3, 9):
            batch = [(role, width) for n, role, width in steps if n == i]
            self.assertEqual([role for role, _ in batch[:3]], ["probe"] * 3)
            triples.add(tuple(width for _, width in batch[:3]))
            pair = [("fixed", None), ("feedback", None)]
            self.assertEqual(batch[3:], pair[::-1] if (i + i//6) % 2 else pair)
        self.assertEqual(triples, set(itertools.permutations((5, 6, 9))))

    def test_each_probe_order_uses_both_pair_orders(self):
        steps = list(trial.plan(0, 12))
        visited = {(tuple(n for _, _, n in steps[i:i+3]), steps[i+3][1])
                   for i in range(0, len(steps), 5)}
        self.assertEqual(len(visited), 12)

    def test_shortened_and_stalled_traces_cannot_win(self):
        ms = 1_000_000
        span = (0, 900*ms)

        def sample(t, duration=8):
            return (t*ms, (t+duration)*ms, 9*t, 10*t, 1000, duration, 0)

        def read(rows):
            obs = trial.frame_stats(rows, span)
            times = dict(span=span, retries=0, db_ms=[1], held_ms=[1], durations=[(0, 1, 1)]*36)
            return trial.metrics(5, obs, times)

        healthy = [sample(t) for t in range(0, 900, 50)]
        for trace in [healthy[:2]+[sample(100, 1200)], healthy[-2:], healthy[:-2],
                      healthy[:4]+healthy[5:], [sample(-20, 1000)],
                      healthy[:-1]+[sample(850, 51)], [sample(-50, 60)]+healthy]:
            self.assertEqual(trial.choose([read(trace), *self.probes[1:]]), (9, "incomplete"))
        self.assertEqual(trial.choose([read(healthy), *self.probes[1:]]), (5, "measured"))
        edges = read([sample(t) for t in range(-5, 900, 50)])
        self.assertEqual(edges["edges"], 2)
        self.assertTrue(trial.complete(edges))

    def test_both_sides_and_probes_must_be_complete(self):
        rows = [dict(row, round=3, label="probe", wall_ns=10) for row in self.probes]
        rows.extend([dict(rows[1], label="feedback", wall_ns=7), dict(rows[2], label="fixed")])
        self.assertEqual(trial.comparison(rows),
                         dict(round=3, complete=True, probe_wall_ns=30, fixed_wall_ns=10,
                              feedback_wall_ns=7))
        self.assertEqual(trial.exclusions(rows), dict(excluded_pairs=0, incomplete_blocks=[]))
        for i in range(5):
            changed = rows.copy()
            changed[i] = dict(rows[i], gap=True)
            if i < 3:
                changed[3] = dict(rows[3], limit=9)
            self.assertFalse(trial.comparison(changed)["complete"])
            cause = dict(round=3, label=rows[i]["label"], limit=rows[i]["limit"])
            self.assertEqual(trial.exclusions(changed), dict(excluded_pairs=1, incomplete_blocks=[cause]))
        with self.assertRaises(ValueError):
            trial.comparison(rows[:-1])
        with self.assertRaises(ValueError):
            trial.comparison(rows[:-1]+[dict(rows[-1], round=4)])

    def test_multiple_causes_count_each_excluded_pair_once(self):
        blocks = [dict(row, round=i, label="probe") for i in (7, 8, 9) for row in self.probes]
        blocks[0]["samples"] = 1
        blocks[1]["gap"] = True
        blocks[8]["flush_errors"] = 1
        self.assertEqual(trial.exclusions(blocks), dict(excluded_pairs=2, incomplete_blocks=[
            dict(round=7, label="probe", limit=5),
            dict(round=7, label="probe", limit=6),
            dict(round=9, label="probe", limit=9),
        ]))

    def test_output_uses_actual_duration_and_flags_unavailable_counters(self):
        readings = dict(samples=0, gap=True, edges=0, flush_errors=0, missed_ticks=0, cpu_percent=None,
                        used_mib=None, dwm_ms=None)
        timings = dict(span=[10, 1_000_000_010], retries=2, db_ms=[2]*14, held_ms=[.5]*14,
                       durations=[(0, 50, 50), (20, 980, 1000)])
        row = trial.metrics(5, readings, timings)
        self.assertIsNone(row["dwm_ms"])
        self.assertEqual([row[k] for k in ("rate", "queue_ms", "total_ms", "db_ms")], [2, 20, 1000, 2])
        self.assertEqual(trial.choose([row, *self.probes[1:]]), (9, "incomplete"))
