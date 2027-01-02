"""Regression for the synthetic capacity experiment, legacy F-017 / AT-22."""
import json
import os
import re
import subprocess
import sys
import unittest
from collections import UserDict, UserList
from pathlib import Path
from types import MappingProxyType

import flow_diagnosis
from diagnosis import diagnose
from flow_diagnosis import report

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
EXPECTED_SCOPE = (
    "synthetic example, not acceptance; derived from legacy F-017/AT-22; "
    "see UH-32..35 / F-032..035 / AT-41..44"
)
EXPECTED_TOP_KEYS = {
    "section_coverage", "scope", "demand_mb_per_second", "buffer_mb_per_queue",
    "timeline_columns", "predictions", "diagnoses", "changes",
}
BASELINE_SECTION_COVERAGE = {
    "status": "represented",
    "distinguished": ["receiver_drop_mb", "sender_drop_mb"],
    "collapsed": [],
    "unobserved": [],
}
BASELINE_LOSS = [[2, 1, 0, 1], [4, 2, 0, 2], [6, 3, 1, 2],
                 [8, 4, 2, 2], [8, 5, 2, 1], [8, 6, 2, 0]]
BASELINE_CONTROL = [[n, n, 0, 0] for n in (2, 4, 6, 8, 8, 8)]
BASELINE_DIAGNOSES = {
    "control": {
        "observed": {"timeline_mb": BASELINE_CONTROL, "sender_drop_mb": 0,
                     "receiver_drop_mb": 0, "link_trial_drop_mb": None},
        "status": "candidate", "candidates": ["healthy"], "next": None,
    },
    "aggregate": {
        "observed": {"timeline_mb": BASELINE_LOSS, "sender_drop_mb": None,
                     "receiver_drop_mb": None, "link_trial_drop_mb": None},
        "status": "hold:ambiguous", "candidates": ["link", "receiver", "both"],
        "next": "sender_drop_mb",
    },
    "sender_loss": {
        "observed": {"timeline_mb": BASELINE_LOSS, "sender_drop_mb": 2,
                     "receiver_drop_mb": 0, "link_trial_drop_mb": None},
        "status": "hold:ambiguous", "candidates": ["link", "both"],
        "next": "link_trial_drop_mb",
    },
    "receiver_loss": {
        "observed": {"timeline_mb": BASELINE_LOSS, "sender_drop_mb": 0,
                     "receiver_drop_mb": 2, "link_trial_drop_mb": None},
        "status": "candidate", "candidates": ["receiver"], "next": None,
    },
}
BASELINE_PREDICTIONS = {
    "healthy": {"timeline_mb": [[2.0, 2.0, 0.0, 0.0], [4.0, 4.0, 0.0, 0.0], [6.0, 6.0, 0.0, 0.0],
                                [8.0, 8.0, 0.0, 0.0], [8.0, 8.0, 0.0, 0.0], [8.0, 8.0, 0.0, 0.0]],
                "sender_drop_mb": 0.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 0.0},
    "link": {"timeline_mb": [[2.0, 1.0, 0.0, 1.0], [4.0, 2.0, 0.0, 2.0], [6.0, 3.0, 1.0, 2.0],
                             [8.0, 4.0, 2.0, 2.0], [8.0, 5.0, 2.0, 1.0], [8.0, 6.0, 2.0, 0.0]],
             "sender_drop_mb": 2.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 0.0},
    "receiver": {"timeline_mb": [[2.0, 1.0, 0.0, 1.0], [4.0, 2.0, 0.0, 2.0], [6.0, 3.0, 1.0, 2.0],
                                 [8.0, 4.0, 2.0, 2.0], [8.0, 5.0, 2.0, 1.0], [8.0, 6.0, 2.0, 0.0]],
                 "sender_drop_mb": 0.0, "receiver_drop_mb": 2.0, "link_trial_drop_mb": 2.0},
    "both": {"timeline_mb": [[2.0, 1.0, 0.0, 1.0], [4.0, 2.0, 0.0, 2.0], [6.0, 3.0, 1.0, 2.0],
                             [8.0, 4.0, 2.0, 2.0], [8.0, 5.0, 2.0, 1.0], [8.0, 6.0, 2.0, 0.0]],
             "sender_drop_mb": 2.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 2.0},
}
BASELINE_CHANGES = {
    "healthy": {k: (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0)
                for k in ("none", "link", "receiver", "both", "rollback")},
    "link": {"none": (1, 2, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2),
             "link": (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0),
             "receiver": (1, 2, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2),
             "both": (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0),
             "rollback": (1, 2, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2)},
    "receiver": {"none": (2, 1, 0.0, 2.0, 0.0, 2.0, 6.0, 2.0, 0.0, 2.0, 2),
                 "link": (2, 1, 0.0, 2.0, 0.0, 2.0, 6.0, 2.0, 0.0, 2.0, 2),
                 "receiver": (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0),
                 "both": (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0),
                 "rollback": (2, 1, 0.0, 2.0, 0.0, 2.0, 6.0, 2.0, 0.0, 2.0, 2)},
    "both": {"none": (1, 1, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2),
             "link": (2, 1, 0.0, 2.0, 0.0, 2.0, 6.0, 2.0, 0.0, 2.0, 2),
             "receiver": (1, 2, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2),
             "both": (2, 2, 0.0, 0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0),
             "rollback": (1, 1, 2.0, 0.0, 2.0, 0.0, 6.0, 2.0, 0.0, 2.0, 2)},
}
CHANGE_FIELDS = ("link_mb_s", "receiver_mb_s", "sender_peak_mb", "receiver_peak_mb",
                 "sender_drop_mb", "receiver_drop_mb", "delivered_mb", "dropped_mb",
                 "pending_mb", "peak_mb", "max_delivered_wait_s")


AT43_EFFECTS = ("sender_drop_mb", "receiver_drop_mb", "sender_peak_mb", "receiver_peak_mb",
                "dropped_mb", "delivered_mb")
HELD = dict.fromkeys(AT43_EFFECTS, "hold:missing")


class At43Comparison(unittest.TestCase):
    def setUp(self):
        # Rerun under the current conditions. Nothing is converted from a stored legacy result.
        self.plans = report()["changes"]["both"]

    def record(self, plan, **observed):
        values = self.plans[plan]
        return {"acceptance": "AT-43",
                "conditions": {"demand_mb_per_second": [2, 2, 2, 2, 0, 0], "buffer_mb_per_queue": 2,
                               "link_mb_s": values["link_mb_s"], "receiver_mb_s": values["receiver_mb_s"]},
                "observed": {**{k: values[k] for k in AT43_EFFECTS}, **observed}}

    def compare(self, before, after):
        return flow_diagnosis.compare_at43(before, after)

    def expect(self, *states):
        return dict(zip(AT43_EFFECTS, states))

    def test_rerun_under_current_conditions_is_compared(self):
        same, up, down = "unchanged", "improved", "worsened"
        for plan, expected in {"none": (same,) * 6, "rollback": (same,) * 6,
                               "link": (up, down, up, down, same, same),
                               "receiver": (same,) * 6,
                               "both": (up, same, up, same, up, up)}.items():
            with self.subTest(plan=plan):
                self.assertEqual(self.compare(self.record("none"), self.record(plan)), self.expect(*expected))
        # Provenance may stay on a record that was rerun.
        rerun = {**self.record("both"), "derived_from": "F-017/AT-22"}
        self.assertEqual(self.compare(self.record("none"), rerun)["dropped_mb"], "improved")

    def test_missing_section_is_held_on_either_side_and_zero_is_not_missing(self):
        complete = self.compare(self.record("none"), self.record("link"))
        for field in AT43_EFFECTS:
            lost = {field: None}
            for sides in ((lost, {}), ({}, lost), (lost, lost)):
                with self.subTest(field=field, sides=sides):
                    result = self.compare(self.record("none", **sides[0]), self.record("link", **sides[1]))
                    self.assertEqual(result, {**complete, field: "hold:missing"})
        absent = self.record("link")
        del absent["observed"]["receiver_drop_mb"]
        self.assertEqual(self.compare(self.record("none"), absent)["receiver_drop_mb"], "hold:missing")
        zero = self.compare(self.record("none", sender_drop_mb=0), self.record("link", sender_drop_mb=0))
        self.assertEqual(zero["sender_drop_mb"], "unchanged")

    def test_unexecuted_record_is_held(self):
        good = self.record("none"), self.record("both")
        for empty in (None, {}, {**good[1], "observed": None}, {**good[1], "observed": {}}):
            for pair in ((good[0], empty), (empty, good[1]), (empty, empty)):
                with self.subTest(pair=pair):
                    self.assertEqual(self.compare(*pair), HELD)

    def test_condition_of_another_type_or_size_is_held(self):
        pair = [self.record("none"), self.record("both")]
        demand = pair[0]["conditions"]["demand_mb_per_second"]
        # repr() refuses an integer this large, and hides the type of a UserList.
        scalars = [2.0, 1.0, True, "2", [2], {}, 0, -2, 10 ** 4300]
        cases = [(key, value) for key in ("buffer_mb_per_queue", "link_mb_s", "receiver_mb_s") for value in scalars]
        cases += [("demand_mb_per_second", value) for value in (
            [*map(float, demand)], [*demand[:4], False, False], [*demand[:3], 2.0, 0, 0], tuple(demand),
            UserList(demand), "222200", [*demand, 0], demand[:-1], [], [*demand[:5], 10 ** 4300], 10 ** 4300)]
        for key, value in cases:
            for side in (0, 1):
                changed = [*pair]
                changed[side] = {**pair[side], "conditions": {**pair[side]["conditions"], key: value}}
                # Name the type only: a subtest prints its parameters, and this value may be too large.
                with self.subTest(key=key, side=side, type=type(value).__name__):
                    self.assertEqual(self.compare(*changed), HELD)

    def test_any_mapping_is_read_like_a_dict(self):
        before, after = self.record("none"), self.record("both")
        expected = self.compare(before, after)
        self.assertEqual(expected["dropped_mb"], "improved")
        for wrap in (UserDict, MappingProxyType):
            for wrapped in (wrap(after), {**after, "conditions": wrap(after["conditions"])},
                            {**after, "observed": wrap(after["observed"])}):
                with self.subTest(wrap=wrap.__name__):
                    self.assertEqual(self.compare(before, wrapped), expected)

    def test_damaged_value_holds_only_its_effect(self):
        complete = self.compare(self.record("none"), self.record("both"))
        for field in AT43_EFFECTS:
            for value in ("0", "", [0], {}, True, False, float("nan"), float("inf"), float("-inf"), -1):
                for sides in (({field: value}, {}), ({}, {field: value}), ({field: value},) * 2):
                    with self.subTest(field=field, value=value, sides=sides):
                        result = self.compare(self.record("none", **sides[0]), self.record("both", **sides[1]))
                        self.assertEqual(result, {**complete, field: "hold:missing"})
        # An integer beyond the float range is still a finite number and must not overflow.
        for size in (400, 4300):
            huge = self.compare(self.record("none"), self.record("both", dropped_mb=10 ** size))
            self.assertEqual(huge["dropped_mb"], "worsened")

    def test_damaged_container_is_held(self):
        before, after = self.record("none"), self.record("both")
        for damaged in ([1], "x", 1, True):
            for broken in (damaged, {**after, "conditions": damaged}, {**after, "observed": damaged}):
                for pair in ((before, broken), (broken, after)):
                    with self.subTest(pair=pair):
                        self.assertEqual(self.compare(*pair), HELD)

    def test_legacy_result_is_held_even_after_its_id_is_converted(self):
        before, after = self.record("none"), self.record("both")
        for label in ("AT-22", "F-017", "AT-41", None):
            for pair in (({**before, "acceptance": label}, after), (before, {**after, "acceptance": label})):
                with self.subTest(label=label, pair=pair):
                    self.assertEqual(self.compare(*pair), HELD)
        legacy = [{"acceptance": "AT-22", "observed": r["observed"]} for r in (before, after)]
        self.assertEqual(self.compare(*legacy), HELD)
        self.assertEqual(self.compare(*({**r, "acceptance": "AT-43"} for r in legacy)), HELD)

    def test_missing_or_different_conditions_are_held(self):
        before, after = self.record("none"), self.record("both")
        changes = {"demand_mb_per_second": [2, 2, 2, 0, 0, 0], "buffer_mb_per_queue": 3,
                   "link_mb_s": 3, "receiver_mb_s": 3}
        for key, other in changes.items():
            for value in (None, other):
                for side in (0, 1):
                    pair = [before, after]
                    pair[side] = {**pair[side], "conditions": {**pair[side]["conditions"], key: value}}
                    with self.subTest(key=key, value=value, side=side):
                        self.assertEqual(self.compare(*pair), HELD)
        # AT-43 starts from 1 MB/s on both sections.
        self.assertEqual(self.compare(self.record("link"), after), HELD)


    def test_empty_weak_mapping_and_string_id(self):
        from enum import Enum
        from weakref import WeakKeyDictionary

        class Id(str, Enum):
            current = "AT-43"

        before, after = self.record("none"), self.record("both")
        self.assertEqual(self.compare(before, dict(after, acceptance=Id.current)), self.compare(before, after))
        for broken in (WeakKeyDictionary(), dict(before, conditions=WeakKeyDictionary()),
                       dict(before, observed=WeakKeyDictionary())):
            self.assertEqual(self.compare(broken, after), HELD)
        self.assertEqual(self.compare(self.record("link"), after), HELD)
        before["observed"].pop("sender_drop_mb")
        self.assertEqual(self.compare(before, after)["sender_drop_mb"], "hold:missing")
        before["observed"]["sender_drop_mb"] = 10**400
        after["observed"]["sender_drop_mb"] = 0.5
        self.assertEqual(self.compare(before, after)["sender_drop_mb"], "improved")


class Evidence(unittest.TestCase):
    def test_readme_replay_on_narrow_output(self):
        from flow_evidence import rerun
        command = ("import json; from flow_evidence import rerun, reconcile; rows = rerun(); "
                   "print(json.dumps({k: (v, rows[k]['origin'], rows[k]['unverified']) "
                   "for k, v in reconcile(rows).items()}))")
        self.assertIn(f'python -B -c "{command}"', (HERE / "README.md").read_text(encoding="utf-8"))
        expected = {k: ["reproduced", v["origin"], v["unverified"]] for k, v in rerun().items()}
        for encoding in ("ascii", "cp1252", "utf-8", "cp932"):
            with self.subTest(encoding=encoding):
                output = subprocess.check_output([sys.executable, "-B", "-c", command], cwd=HERE,
                                                 env=dict(os.environ, PYTHONIOENCODING=encoding))
                self.assertEqual(json.loads(output.decode(encoding)), expected)

    def test_replay_scope_and_nested_values(self):
        from flow_evidence import reconcile, rerun
        rows = rerun()
        run = report()
        self.assertEqual(rows["AT-42"]["observed"], {k: run[k] for k in ("diagnoses", "section_coverage")})
        for invalid in (None, [], "old", 1):
            self.assertEqual(reconcile(invalid), dict.fromkeys(rows, "hold:missing current ID"))
        for key, row in rows.items():
            for field in ("origin", "unverified"):
                changed = row.copy()
                del changed[field]
                for candidate in (changed, dict(row, **{field: "production run"})):
                    self.assertEqual(reconcile({key: candidate})[key], "hold:wrong or missing scope")
        key = "AT-43"
        for value in (None, {}, [], ""):
            self.assertEqual(reconcile({key: dict(rows[key], observed=value)})[key], "hold:no observation")
        for field, value, reason in (("acceptance", "AT-22", "missing current ID"),
                                     ("revision", True, "wrong or missing conditions")):
            self.assertEqual(reconcile({key: dict(rows[key], **{field: value})})[key], "hold:" + reason)
        for field, value in (("dropped_mb", False), ("dropped_mb", 1), ("extra", 0)):
            altered = rerun()
            altered[key]["observed"]["plans"]["both"][field] = value
            self.assertEqual(reconcile(altered)[key], "hold:observation differs from replay")
        rows[key]["conditions"]["rates"].clear()
        self.assertTrue(rows["AT-41"]["conditions"]["rates"])

    def test_replay_is_specific_to_each_output(self):
        from flow_evidence import reconcile, rerun
        rows = json.loads(json.dumps(rerun()))
        ids = {"AT-41", "AT-42", "AT-43", "AT-44"}
        self.assertEqual(reconcile(rows), dict.fromkeys(ids, "reproduced"))
        self.assertEqual(rows["AT-43"]["observed"]["all_zero_loss"], ["both"])
        self.assertEqual(rows["AT-43"]["observed"]["single_zero_loss"], [])
        self.assertEqual(rows["AT-44"]["observed"]["missing"]["status"], "hold:missing")
        self.assertEqual(rows["AT-44"]["observed"]["conflict"]["status"], "hold:unmodeled")
        for key in ids:
            row = rows[key]
            self.assertIn("F-017/AT-22", row["origin"])
            self.assertIn(key, row["unverified"])
            self.assertTrue(reconcile({})[key].startswith("hold:"))
            old = dict(row, conditions=dict(row["conditions"], buffer_mb_per_queue=2.0))
            self.assertTrue(reconcile({key: old})[key].startswith("hold:"))
            for field, value in (("acceptance", "AT-22"), ("conditions", {}), ("observed", None),
                                 ("revision", True), ("target", ""), ("observed", {}), ("observed", {"old": 1})):
                with self.subTest(key=key, field=field):
                    result = reconcile({**rows, key: dict(row, **{field: value})})
                    self.assertTrue(result.pop(key).startswith("hold:"))
                    self.assertEqual(set(result.values()), {"reproduced"})
            self.assertTrue(reconcile({key: dict(report(), acceptance=key)})[key].startswith("hold:"))
            if key != "AT-41":
                copied = dict(rows["AT-41"], acceptance=key)
                self.assertTrue(reconcile({key: copied})[key].startswith("hold:"))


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

    def test_scope_and_top_level_keys_exact(self):
        proc = subprocess.run([sys.executable, "-B", str(HERE / "flow_diagnosis.py")],
                              capture_output=True, text=True, encoding="ascii", check=True)
        self.assertTrue(proc.stdout.isascii())
        cli_data = json.loads(proc.stdout)
        self.assertEqual(cli_data, self.run_data)
        self.assertEqual(set(cli_data.keys()), EXPECTED_TOP_KEYS)
        self.assertEqual(cli_data["scope"], EXPECTED_SCOPE)

        def walk(node):
            if isinstance(node, dict):
                for value in node.values():
                    yield value
                    yield from walk(value)
            elif isinstance(node, list):
                for item in node:
                    yield item
                    yield from walk(item)

        for value in walk(cli_data):
            self.assertNotIsInstance(value, bool)

    def test_cli_succeeds_under_cp1252_and_ascii_stdout(self):
        for enc in ("cp1252", "ascii"):
            env = {**os.environ, "PYTHONIOENCODING": enc}
            proc = subprocess.run([sys.executable, "-B", str(HERE / "flow_diagnosis.py")],
                                  capture_output=True, text=True, encoding=enc, env=env, check=True)
            self.assertEqual(json.loads(proc.stdout), self.run_data)

    def test_all_baseline_outputs_unchanged(self):
        self.assertEqual(self.run_data["demand_mb_per_second"], [2, 2, 2, 2, 0, 0])
        self.assertEqual(self.run_data["buffer_mb_per_queue"], 2)
        self.assertEqual(self.run_data["timeline_columns"], ["total", "delivered", "dropped", "pending"])
        self.assertEqual(self.run_data["section_coverage"], BASELINE_SECTION_COVERAGE)
        self.assertEqual(self.run_data["diagnoses"], BASELINE_DIAGNOSES)
        self.assertEqual(self.run_data["predictions"], BASELINE_PREDICTIONS)
        actual_changes = {
            case: {plan: tuple(values[f] for f in CHANGE_FIELDS) for plan, values in plans.items()}
            for case, plans in self.run_data["changes"].items()
        }
        self.assertEqual(actual_changes, BASELINE_CHANGES)

    def test_readme_table_matches_feature_definitions_and_unverified_actions(self):
        readme = (HERE / "README.md").read_text(encoding="utf-8")
        self.assertIn("受入試験の合格実績ではありません", readme)
        rows = [
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in readme.splitlines()
            if line.strip().startswith("|")
        ]
        mapping_rows = [
            row for row in rows
            if len(row) == 6 and re.search(r"F-\d{3}", row[1])
        ]
        self.assertEqual(len(mapping_rows), 4)
        features_dir = REPO_ROOT / "docs" / "design" / "features"
        seen = set()
        required_action_phrases = {
            "AT-41": ("容量上限の直前・一致・直後", "負荷変化", "照会前後の結果"),
            "AT-42": ("事例にない現象", "上流の遮断と隔離先での復旧", "類似した公開仕様"),
            "AT-43": ("全候補と単独変更のみの候補群", "区間記録の欠測", "着手時刻だけを動かす"),
            "AT-44": ("親子両方・片方の終了記録、遅着、経路障害と復旧", "代表例と導出例の順を入れ替え", "期待未定と確定後の2条件"),
        }
        for row in mapping_rows:
            uh_ids = re.findall(r"UH-\d+", row[1])
            f_ids = re.findall(r"F-\d{3}", row[1])
            at_ids = re.findall(r"AT-\d+", row[1])
            self.assertEqual((len(uh_ids), len(f_ids), len(at_ids)), (1, 1, 1))
            uh_id, f_id, at_id = uh_ids[0], f_ids[0], at_ids[0]
            feature_path = features_dir / f"{f_id}.json"
            self.assertTrue(feature_path.is_file(), f"missing {feature_path}")
            feature = json.loads(feature_path.read_text(encoding="utf-8"))
            self.assertEqual(feature["id"], f_id)
            self.assertEqual(feature["source"], uh_id)
            case = next(c for c in feature["cases"] if c["id"] == at_id)
            self.assertIn("89190ee9", row[2])
            self.assertIn(f"{f_id}.json", row[2])
            self.assertIn("[未実施]", row[5])
            for phrase in required_action_phrases[at_id]:
                self.assertIn(phrase, case["action"])
                self.assertIn(phrase, row[5])
            seen.add((uh_id, f_id, at_id))
        self.assertEqual(seen, {
            ("UH-32", "F-032", "AT-41"),
            ("UH-33", "F-033", "AT-42"),
            ("UH-34", "F-034", "AT-43"),
            ("UH-35", "F-035", "AT-44"),
        })
