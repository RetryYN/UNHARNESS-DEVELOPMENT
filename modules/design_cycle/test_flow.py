"""Counterexamples and analytic comparisons for the flow experiment."""
import copy
import json
import unittest
from itertools import product

from flow import simulate


def ring(**overrides):
    links = [{"id": edge, "a": edge[0], "b": edge[1], "capacity": 8,
              "domain": "inlet" if "M" in edge else "outer"}
             for edge in ("MR", "RW", "WP", "PM")]
    return {"sink": "M", "service": 16, "buffer": 20, "seconds": 60,
            "links": links, "sources": {"R": [2], "W": [1], "P": [4]}, **overrides}


class Flow(unittest.TestCase):
    def test_delivery_observer_preserves_accounting(self):
        model = ring()
        for scenario in ({}, {"fail": ["MR"], "switch": 2, "start": 0, "end": 40}):
            deliveries = []
            result = simulate(model, scenario, on_delivery=lambda *row: deliveries.append(row))
            self.assertEqual(result, simulate(model, scenario))
            self.assertGreater(len(deliveries), 0)
            self.assertEqual(sum(row[3] for row in deliveries), result["delivered"])
            for source, born, arrival, amount in deliveries:
                self.assertIn(source, model["sources"])
                self.assertLessEqual(born, arrival)
                self.assertGreater(amount, 0)

    def test_single_cut_capacity_simplex_against_all_paths(self):
        # A cut adjacent to M forces every source onto the other inlet.
        # On a connected equal-rate ring no edge can demand more than their sum.
        for rates in product((0, 1, 4, 8), repeat=3):
            m = ring(seconds=1, sources={k: [v] for k, v in zip("RWP", rates)})
            cases = [simulate(m, {"fail": [link["id"]]}) for link in m["links"]]
            self.assertTrue(all(not case["isolated"] for case in cases))
            self.assertEqual(max(case["pending"] for case in cases), max(sum(rates) - 8, 0))

    def test_reproducible_ties_no_input_edits_and_json_ready(self):
        model = ring()
        scenario = {"fail": ["MR"], "switch": 2, "start": 0, "end": 40}
        inputs = copy.deepcopy((model, scenario))
        result = simulate(model, scenario)
        self.assertEqual((model, scenario), inputs)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), simulate(*inputs))
        self.assertEqual(result["normal_paths"]["W"], ["W", "R", "M"])
        self.assertEqual(result["paths"]["R"], ["R", "W", "P", "M"])
        self.assertEqual(result["switching"], ["R", "W"])
        self.assertEqual([t["state"] for t in result["timeline"][:3]], ["switching", "switching", "fault"])
        self.assertEqual(result["timeline"][40]["state"], "restored")
        self.assertEqual(result["timeline"][0]["delivered"], 4)
        self.assertEqual(result["peak"], 6)

    def test_physical_parallel_links_use_identity_not_endpoint_pair(self):
        m = ring(links=[{"id": name, "a": "R", "b": "M", "domain": name, "capacity": rate}
                        for name, rate in [("primary", 10), ("backup", 4)]],
                 seconds=3, sources={"R": [5]})
        normal = simulate(m, {})
        backup = simulate(m, {"domains": ["primary"], "switch": 1})
        self.assertEqual(normal["paths"], backup["paths"])
        self.assertEqual(normal["path_edges"]["R"], ["primary"])
        self.assertEqual(backup["path_edges"]["R"], ["backup"])
        self.assertEqual(backup["switching"], ["R"])
        self.assertEqual(backup["pending"], 7)

    def test_burst_and_switch_hypotheses(self):
        for burst, switch, scope, expected in [
                (False, 0, "all", 0), (True, 0, "all", 6), (False, 2, "all", 14),
                (True, 2, "all", 20), (True, 2, "affected", 12)]:
            with self.subTest(burst=burst, switch=switch, scope=scope):
                model = ring()
                if burst:
                    model["sources"] = {"R": [4, 0], "W": [2, 0], "P": [8, 0]}
                result = simulate(model, {"fail": ["MR"], "switch": switch, "switch_scope": scope})
                self.assertEqual(result["total"], 420)
                self.assertEqual(result["peak"], expected)
                self.assertEqual(result["dropped"], 0)

    def test_domain_overlap_isolation_and_recovery(self):
        model = ring(seconds=5, sources={"W": [2]}, buffer=3)
        result = simulate(model, {"domains": ["inlet"], "fail": ["MR"], "start": 1, "end": 3})
        self.assertEqual(result["failed"], ["MR", "PM"])
        self.assertEqual(result["isolated"], ["W"])
        self.assertEqual(result["paths"], {"W": []})
        self.assertEqual([tick["pending"] for tick in result["timeline"]], [0, 2, 3, 0, 0])
        self.assertEqual(result["dropped"], 1)
        self.assertEqual(result["delivered"], 9)
        self.assertEqual(result["max_delivered_wait_s"], 2)

    def test_non_ring_manager_limit_decimals_and_queue_conservation(self):
        m = ring(links=[{"id": "slow", "a": "remote", "b": "local", "capacity": 0.2},
                        {"id": "fast", "a": "local", "b": "M", "capacity": 1}],
                 service=0.1, seconds=3, buffer=0.2, sources={"remote": [0.3]})
        result = simulate(m, {})
        self.assertEqual(result["total"], 0.9)
        self.assertEqual(result["delivered"], 0.3)
        self.assertEqual(result["queues"]["remote"], {"peak": 0.2, "dropped": 0.1, "pending": 0.2})
        self.assertEqual(result["queues"]["M"], {"peak": 0.2, "dropped": 0.1, "pending": 0.2})
        self.assertEqual(result["queues"]["local"]["peak"], 0)
        for tick in result["timeline"]:
            self.assertAlmostEqual(tick["total"], tick["delivered"] + tick["pending"] + tick["dropped"])

    def test_fifo_and_zero_buffer(self):
        model = ring(sources={"R": [3, 1, 1]}, service=1, seconds=3, buffer=2)
        self.assertEqual(simulate(model, {})["max_delivered_wait_s"], 2)
        result = simulate({**model, "buffer": 0}, {})
        self.assertEqual((result["delivered"], result["dropped"], result["peak"]), (3, 2, 0))
        isolated = simulate(model, {"domains": ["inlet"]})
        self.assertIsNone(isolated["max_delivered_wait_s"])
        self.assertEqual((isolated["pending"], isolated["dropped"]), (2, 3))

    def test_bad_model_or_fault_rejected(self):
        for override in [{"service": 0}, {"buffer": -1}, {"seconds": True}, {"sink": "?"}, {"links": []},
                         {"links": ring()["links"] * 2}, {"sources": {"M": [1]}}, {"sources": {"Q": [2]}},
                         {"sources": {"W": []}}, {"sources": {"W": [float("nan")]}},
                         {"sources": {"R": [float("inf")]}}, {"sources": {"R": [True]}}]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                simulate(ring(**override), {})
        for event in [{"fail": ["?"]}, {"domains": ["missing"]}, {"start": 2, "end": 1},
                      {"fail": ["MR"], "start": 1, "end": 1}, {"switch": -1},
                      {"switch_scope": "?"}, {"fail": "MR"}, {"fail": ["MR", "MR"]}]:
            with self.subTest(event=event), self.assertRaises(ValueError):
                simulate(ring(), event)


if __name__ == "__main__":
    unittest.main()
