"""Synthetic recorder example. References identify events in a private ledger."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import supervisor_metrics as metrics


def example(mode="trial"):
    plan = dict(mode=mode, fixed_ms=0, config="host-1-settings-2-roster-3", changes=[])
    observed = dict(through_ms=100, changes={}, windows=[
        dict(begin=0, end=20, eligible={"a": "w1", "b": "w2"}, running=[]),
        dict(begin=20, end=60, eligible={"a": "w1", "b": "w2"}, running=["a", "b"]),
        dict(begin=60, end=100, eligible={"c": "w1"}, running=["c"]),
    ])
    for key, offset in zip("ABC", (0, 30, 60)):
        item = dict(id=key, request=key + "-v1", target="base-" + key, recipient="owner")
        plan["changes"].append(item)
        head = "revision-" + key

        def event(kind, at, **extra):
            return dict(kind=kind, at=offset + at, ref=key + "-" + kind, **extra)

        events = [event("reserved", 1), event("started", 2), event("failed", 3),
                  event("repair_started", 7), event("checked", 12, head=head),
                  event("reviewed", 15, head=head, independent=True, expires=offset + 28),
                  event("completed", 18, head=head), event("received", 24, head=head, recipient="owner")]
        observed["changes"][key] = dict(request=item["request"], target=item["target"], config=plan["config"],
                                         mode=mode, complete=True, events=events)
    return plan, observed


class Metrics(unittest.TestCase):
    def test_trial_and_replay(self):
        plan, records = example()
        records["changes"]["A"]["events"] *= 2
        before = deepcopy(records)
        report = metrics.measure(plan, records)
        self.assertEqual(records, before)
        self.assertTrue(report["consecutive"])
        self.assertFalse(report["live_confirmed"])
        self.assertIsNone(report["handoff_resume_ms"])
        self.assertEqual(report["changes"]["A"]["repair_ms"], [4])
        self.assertEqual(report["changes"]["A"]["receipt_ms"], 6)
        self.assertEqual(report["capacity"], dict(unassigned_ms=20, dispatch_wait_ms={"a": 20, "b": 20},
                         unknown_ms=0, possible_ms=60, parallel_ms=40, parallel_rate=2/3))

    def test_guidance_example(self):
        plan, records = example("live")
        a, b, c = (records["changes"][key]["events"] for key in "ABC")
        a.insert(-1, dict(kind="decision", at=19, ref="planned"))
        b.insert(-1, dict(kind="intervention", at=51, ref="reminder"))
        c.pop()
        report = metrics.measure(plan, records)
        self.assertEqual(report["rate"], 1/3)
        self.assertFalse(report["consecutive"])
        self.assertEqual(report["changes"]["B"]["interventions"], 1)
        self.assertEqual(report["changes"]["C"]["pending_receipt_ms"], 22)

    def test_booking_and_open_failure(self):
        plan, records = example()
        del records["changes"]["A"]["events"][1:]
        del records["changes"]["B"]["events"][3:]
        del records["changes"]["C"]
        report = metrics.measure(plan, records)
        self.assertEqual(report["autonomous"], 0)
        self.assertEqual(report["changes"]["A"]["state"], "not-started")
        self.assertEqual(report["changes"]["B"]["pending_repair_ms"], 67)
        self.assertEqual(report["changes"]["C"]["state"], "unobserved")

    def test_invalid_evidence_does_not_close_that_change(self):
        for change, event, values in (
            ("A", None, dict(complete=False)), ("B", None, dict(mode="live")),
            ("C", None, dict(config="different")), ("A", None, dict(request="v2")),
            ("A", None, dict(target="old")), ("B", -1, dict(recipient="other")),
            ("C", -1, dict(head="old")), ("A", -4, dict(head="old")),
            ("A", -3, dict(independent=False)), ("A", -3, dict(expires=24)),
            ("A", -1, dict(at=101)), ("A", -1, dict(at=10)), ("A", 1, dict(ref="A-reserved")),
        ):
            with self.subTest(values=values):
                plan, records = example()
                run = records["changes"][change]
                (run if event is None else run["events"][event]).update(values)
                self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)

    def test_revoked_review_duplicate_receipt_and_duplicate_plan(self):
        plan, records = example()
        records["changes"]["A"]["events"].insert(-1, dict(kind="revoked", at=20, ref="revoked"))
        events = records["changes"]["B"]["events"]
        events.append(events[-1] | {"ref": "other"})
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 1)
        plan["changes"][1] = plan["changes"][0]
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)

    def test_windows_exclude_gaps_and_overlap(self):
        plan, records = example()
        records["windows"] = records["windows"][-1:]
        report = metrics.measure(plan, records)
        self.assertFalse(report["consecutive"])
        self.assertIsNone(report["capacity"]["parallel_rate"])
        self.assertEqual(report["capacity"]["unknown_ms"], 60)
        records["windows"] *= 2
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)

    def test_handoff_is_a_separate_exercise(self):
        plan, records = example("live")
        records["handoff"] = dict(operation="X", switched_ms=1000, started_operation="Y", started_ms=1030)
        self.assertIsNone(metrics.measure(plan, records)["handoff_resume_ms"])
        records["handoff"]["started_operation"] = "X"
        report = metrics.measure(plan, records)
        self.assertEqual(report["handoff_resume_ms"], 30)
        self.assertTrue(report["live_confirmed"])

    def test_command(self):
        with TemporaryDirectory() as tmp:
            files = [Path(tmp) / name for name in ("plan.json", "observations.json")]
            for path, value in zip(files, example()):
                path.write_text(json.dumps(value), encoding="utf-8")
            raw = subprocess.check_output([sys.executable, "-B", metrics.__file__, *files])
            self.assertEqual(json.loads(raw)["autonomous"], 3)

    def test_renaming_one_request_or_backfilling_review_is_not_a_new_success(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[-3], events[-2] = events[-2] | {"at": 15}, events[-3] | {"at": 18}
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)
        plan["changes"][1]["request"] = plan["changes"][0]["request"]
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)


if __name__ == "__main__":
    unittest.main()
