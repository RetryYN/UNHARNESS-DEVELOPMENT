"""Recorder extensions for the same synthetic trial as the success scorer."""
from copy import deepcopy
import unittest

import supervisor_efficiency as efficiency
from test_supervisor_metrics import example


def observed():
    plan, log = example()
    for change, run in log["changes"].items():
        run.update(usage_complete=True, usage=[
            dict(ref=change + "-runner", unit="runner-ms", amount=6),
            dict(ref=change + "-work", unit="model-input-tokens", amount=30)])
    return plan, log


class Efficiency(unittest.TestCase):
    def test_actuals_include_incomplete_and_assisted_work(self):
        plan, log = observed()
        a, b, c = (log["changes"][key] for key in "ABC")
        a["events"] *= 2
        a["usage"] *= 2
        b["events"].insert(-1, dict(kind="intervention", at=b["events"][-1]["at"], ref="prompt"))
        c["events"].pop()
        before = deepcopy(log)
        report = efficiency.measure(plan, log)
        self.assertEqual(before, log)
        self.assertEqual(report["accepted"], 2)
        self.assertNotIn("autonomous", report)
        self.assertEqual(report["usage"], {
            "runner-ms": dict(total=18, per_accepted=9),
            "model-input-tokens": dict(total=90, per_accepted=45)})

    def test_no_receipts_missing_charges_and_conflicting_postings(self):
        plan, log = observed()
        for run in log["changes"].values():
            run["events"].pop()
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 0)
        self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=None))
        run = log["changes"]["A"]
        run["usage_complete"] = False
        self.assertIsNone(efficiency.measure(plan, log)["usage"])
        run["usage_complete"] = True
        run["usage"].append(run["usage"][0] | dict(amount=1))
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])

    def test_reusing_a_settlement_on_another_request_is_ambiguous(self):
        plan, log = observed()
        log["changes"]["B"]["usage"].append(log["changes"]["A"]["usage"][0])
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        self.assertEqual(report["accepted"], 3)

    def test_cumulative_and_child_charges_need_reconciliation(self):
        plan, log = observed()
        usage = log["changes"]["A"]["usage"]
        usage[1].update(scope="cumulative", includes=["child"])
        usage.append(dict(ref="child", unit=usage[1]["unit"], amount=6))
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        self.assertEqual(report["accepted"], 3)

    def test_unassigned_wall_time_and_serial_reasons(self):
        plan, log = example()
        log["windows"][1].update(serial_reason="dispatch")
        observed = efficiency.measure(plan, log)["observed"]
        self.assertEqual(observed["serial_ms"], {"dispatch": 8})
        self.assertEqual(observed["unassigned_ms"], 12)
        self.assertEqual(observed["parallel_rate"], 8/18)
        log["windows"].pop(0)
        del log["windows"][0]["serial_reason"]
        observed = efficiency.measure(plan, log)["observed"]
        self.assertEqual(observed["serial_ms"], {"unknown": 8})
        self.assertEqual(observed["unknown_ms"], 2)
        log["windows"] = []
        observed = efficiency.measure(plan, log)["observed"]
        self.assertIsNone(observed["unassigned_ms"])
        self.assertIsNone(observed["serial_ms"])


if __name__ == "__main__":
    unittest.main()
