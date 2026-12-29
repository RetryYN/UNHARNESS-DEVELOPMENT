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

    def test_receipts_survive_missing_activity_with_or_without_intervention(self):
        for assisted in (False, True):
            with self.subTest(assisted=assisted):
                plan, log = observed()
                if assisted:
                    log["changes"]["A"]["events"].append(
                        dict(kind="intervention", at=25, ref="helped"))
                log["windows"] = log["windows"][3:]
                report = efficiency.measure(plan, log)
                self.assertEqual(report["accepted"], 3)
                self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=6))
                self.assertEqual(report["observed"]["unknown_ms"], 18)

    def test_empty_windows_preserve_valid_receipts_but_not_pending_or_incomplete(self):
        plan, log = observed()
        log["windows"] = []
        log["changes"]["B"]["events"].pop()
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 2)
        self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=9))
        self.assertEqual(report["observed"]["unknown_ms"], log["through_ms"])
        self.assertIsNone(report["observed"]["parallel_rate"])
        log["changes"]["C"]["complete"] = False
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 1)
        self.assertIsNone(report["usage"])

    def test_duplicate_claims_exclude_every_matching_receipt_despite_missing_activity(self):
        for field in ("head", "tree"):
            for damage in ("none", "wrong-recipient"):
                with self.subTest(field=field, damage=damage):
                    plan, log = observed()
                    log["windows"] = []
                    for key in "AB":
                        for event in log["changes"][key]["events"][-4:]:
                            event[field] = "d" * 40
                    if damage == "wrong-recipient":
                        log["changes"]["B"]["events"][-1]["recipient"] = "someone-else"
                    report = efficiency.measure(plan, log)
                    self.assertEqual(report["accepted"], 1)
                    if damage == "none":
                        self.assertEqual(report["usage"]["runner-ms"],
                                         dict(total=18, per_accepted=18))
                    else:
                        self.assertIsNone(report["usage"])

    def test_zero_ms_receipt_counts_without_activity_and_wrong_version_does_not(self):
        plan, log = observed()
        log["windows"] = []
        a, b, c = (log["changes"][key]["events"] for key in "ABC")
        a[-1]["at"] = a[-2]["at"]
        b[-1]["tree"] = "e" * 40
        c.pop()
        self.assertEqual(efficiency.measure(plan, log)["accepted"], 1)

    def test_null_window_is_invalid(self):
        plan, log = observed()
        log["windows"] = [None]
        with self.assertRaises((TypeError, ValueError)):
            efficiency.measure(plan, log)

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
