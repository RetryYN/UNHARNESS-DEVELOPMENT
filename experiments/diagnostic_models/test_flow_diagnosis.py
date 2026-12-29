"""Regression for the synthetic capacity experiment, F-017 / AT-22."""
import json
import unittest

from diagnosis import diagnose
from flow_diagnosis import report


class FlowDiagnosis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_data = report()
        cls.predictions = cls.run_data["predictions"]

    def test_same_symptom_does_not_imply_one_cause(self):
        stages = self.run_data["diagnoses"]
        self.assertEqual(self.run_data["section_coverage"]["status"], "represented")
        self.assertEqual(stages["aggregate"]["candidates"], ["link", "receiver", "both"])
        self.assertEqual(stages["aggregate"]["next"], "sender_drop_mb")
        self.assertEqual(stages["sender_loss"]["candidates"], ["link", "both"])
        self.assertEqual(stages["sender_loss"]["status"], "hold:ambiguous")
        self.assertEqual(stages["sender_loss"]["next"], "link_trial_drop_mb")
        self.assertEqual(stages["receiver_loss"]["candidates"], ["receiver"])
        self.assertEqual(stages["control"]["candidates"], ["healthy"])
        self.assertEqual(json.loads(json.dumps(self.run_data, allow_nan=False)), self.run_data)

    def test_only_a_separate_trial_can_resolve_the_hidden_bottleneck(self):
        evidence = self.run_data["diagnoses"]["sender_loss"]["observed"]
        self.assertIsNone(evidence["link_trial_drop_mb"])
        for loss, candidate in [(0, "link"), (2, "both")]:
            result = diagnose(self.predictions, {**evidence, "link_trial_drop_mb": loss})
            self.assertEqual(result["candidates"], [candidate])
            self.assertEqual(result["status"], "candidate")
        self.assertIsNone(evidence["link_trial_drop_mb"])

    def test_missing_is_not_zero_and_contradictions_are_not_approximated(self):
        unknown = diagnose(self.predictions, {"sender_drop_mb": None})
        self.assertEqual(unknown["status"], "hold:missing")
        self.assertEqual(len(unknown["candidates"]), 4)
        self.assertEqual(diagnose(self.predictions, {"sender_drop_mb": 0})["candidates"],
                         ["healthy", "receiver"])
        wrong = diagnose(self.predictions, {"sender_drop_mb": 2, "receiver_drop_mb": 2})
        self.assertEqual(wrong["status"], "hold:unmodeled")
        self.assertEqual(wrong["candidates"], [])
        self.assertEqual(wrong["next"], "check_input_and_model")

    def test_changes_keep_demand_and_expose_shifted_loss(self):
        for name, losses in {"healthy": [0, 0, 0, 0], "link": [2, 0, 2, 0],
                             "receiver": [2, 2, 0, 0], "both": [2, 2, 2, 0]}.items():
            plans = self.run_data["changes"][name]
            self.assertEqual([plans[k]["dropped_mb"] for k in ("none", "link", "receiver", "both")],
                             losses)
            self.assertEqual(plans["rollback"], plans["none"])
            for plan in plans.values():
                self.assertEqual(plan["delivered_mb"] + plan["dropped_mb"] + plan["pending_mb"], 8)
        moved = self.run_data["changes"]["both"]["link"]
        self.assertEqual((moved["sender_drop_mb"], moved["receiver_drop_mb"]), (0, 2))
        self.assertEqual((moved["peak_mb"], moved["max_delivered_wait_s"]), (2, 2))
        self.assertEqual((moved["sender_peak_mb"], moved["receiver_peak_mb"]), (0, 2))

    def test_time_order_and_restoration(self):
        altered = [*self.predictions["link"]["timeline_mb"]]
        altered[0], altered[1] = altered[1], altered[0]
        self.assertEqual(diagnose(self.predictions, {"timeline_mb": altered})["candidates"], [])
        for name, (link, receiver) in {"healthy": (2, 2), "link": (1, 2),
                                       "receiver": (2, 1), "both": (1, 1)}.items():
            plans = self.run_data["changes"][name]
            rates = {k: (v["link_mb_s"], v["receiver_mb_s"]) for k, v in plans.items()}
            self.assertEqual(rates, {"none": (link, receiver), "link": (2, receiver),
                                     "receiver": (link, 2), "both": (2, 2), "rollback": (link, receiver)})
