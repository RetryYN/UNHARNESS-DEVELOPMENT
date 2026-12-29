import unittest
from unittest.mock import patch

import wire74


def line(profile, seconds, capacity=2, service=1, buffer=2):
    return dict(sink="end", sources={"relay": profile}, service=service,
                buffer=buffer, seconds=seconds, links=[
                    dict(id="in", a="relay", b="mid", capacity=capacity),
                    dict(id="out", a="end", b="mid", capacity=capacity),
                ])


class WireTests(unittest.TestCase):
    def test_same_tick_forwarding_and_sink_queue(self):
        r = wire74.observe(line([5, 0, 0], 3), {})
        self.assertEqual(r, dict(total=5, delivered=3, pending=1, dropped=1,
                                 peak=3, max_delivered_wait_s=2, relay10_at=None,
                                 sink_dropped=0, sink_pending=1,
                                 duplicates=0, missing=0, hop_packets=8))

    def test_sink_counts_exclude_upstream_backlog_and_loss(self):
        r = wire74.observe(line([8], 2, capacity=4, buffer=1), {})
        self.assertEqual((r["dropped"], r["pending"]), (12, 2))
        self.assertEqual((r["sink_dropped"], r["sink_pending"]), (5, 1))

    def test_isolation_discards_newest_and_recovery_is_immediate(self):
        r = wire74.observe(line([1, 1, 0], 3, buffer=1),
                           dict(fail=["out"], end=2, switch=5))
        self.assertEqual((r["dropped"], r["max_delivered_wait_s"]), (1, 2))
        self.assertEqual(r["hop_packets"], 2)

    def test_tie_uses_first_local_link_and_failure_is_union(self):
        model = line([2], 1, capacity=1, service=2)
        model["links"].insert(0, dict(id="last", a="a", b="end", capacity=2))
        model["links"].append(dict(id="alt", a="relay", b="a", capacity=2, domain="d"))
        self.assertEqual(wire74.observe(model, {})["delivered"], 1)
        self.assertEqual(wire74.observe(model, dict(fail=["in"]))["delivered"], 2)
        r = wire74.observe(model, dict(fail=["in"], domains=["d"]))
        self.assertIsNone(r["max_delivered_wait_s"])
        self.assertEqual((r["pending"], r["hop_packets"]), (2, 0))

    def test_switch_includes_a_changed_suffix_only(self):
        model = line([1], 1)
        model["sources"]["side"] = [1]
        model["links"].extend([
            dict(id="backup", a="mid", b="side", capacity=2),
            dict(id="side", a="side", b="end", capacity=2),
        ])
        r = wire74.observe(model, dict(fail=["out"], switch=1))
        self.assertEqual((r["delivered"], r["pending"], r["hop_packets"]), (1, 1, 1))

    def test_relay_probe_is_first_id_and_waits_for_service(self):
        model = line([0] * 9 + [2, 2, 0], 12)
        self.assertEqual(wire74.observe(model, {})["relay10_at"], 11)
        self.assertIsNone(wire74.observe(model, dict(fail=["out"], start=10))["relay10_at"])

    def test_equal_counts_can_hide_duplicate_and_missing_ids(self):
        model = line([2], 1, service=2)
        with patch.object(wire74, "_transfer", return_value=1):
            r = wire74.observe(model, {})
        self.assertEqual((r["duplicates"], r["missing"]), (1, 1))

    def test_fractional_load_is_unsupported(self):
        with self.assertRaises(ValueError):
            wire74.observe(line([1.5], 1), {})


if __name__ == "__main__":
    unittest.main()
