from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from measure import load, measure
from review_forecast import feedback, predict


def at(minutes):
    return f"2029-03-01T10:{minutes:02d}:00Z"


def terms():
    return dict(target="sample cohort", revision="sample-v1", environment="sample environment",
                window=[at(5), at(35)], review_seconds=600, review_slots={"A": 8, "B": 1},
                rejection_rate=0.25, tolerance=dict(review_pending=0, merged=0.25),
                work=[dict(arrival=0, authors=["a"], merge_ready=0),
                      dict(arrival=0, authors=[" A "], merge_ready=None),
                      dict(arrival=0, authors=["A"], merge_ready=0)])


def observation(frozen, **changes):
    sample = frozen["terms"]
    return dict(target=sample["target"], revision=sample["revision"], environment=sample["environment"],
                window=sample["window"], as_of=at(40), metrics=dict(review_pending=1, merged=1)) | changes


class ReviewForecast(unittest.TestCase):
    def test_disjoint_counts_and_missing_observations(self):
        for size in range(4):
            sample = terms()
            sample["work"] = sample["work"][:size]
            sample["tolerance"] = dict(review_pending=3, merged=3)
            frozen = predict(sample, at(1))
            for pending in (None, 0, 1, 2, 3):
                for merged in (None, 0, 1, 2, 3):
                    with self.subTest(size=size, pending=pending, merged=merged):
                        counts = dict(review_pending=pending, merged=merged)
                        record = observation(frozen, metrics=counts)
                        if (pending or 0) + (merged or 0) > size:
                            with self.assertRaises(ValueError):
                                feedback(frozen, record)
                            continue
                        rows = feedback(frozen, record)["metrics"]
                        for key, count in counts.items():
                            self.assertEqual(rows[key]["actual"], count)
                            self.assertEqual(rows[key]["status"], "missing" if count is None else "within")


    def test_only_independent_slots_and_completions_before_cutoff_count(self):
        sample = terms()
        frozen = predict(sample, at(1))
        self.assertEqual(frozen["forecast"]["review_pending"]["value"], 1)
        self.assertEqual(frozen["forecast"]["merged"]["value"], 0.75)
        sample["review_slots"]["B"] = 2
        self.assertEqual(frozen["terms"]["review_slots"]["B"], 1)
        self.assertEqual(predict(sample, at(1))["forecast"]["review_pending"]["value"], 0)
        self.assertEqual(predict(sample, at(1))["forecast"]["merged"]["value"], 1.5)
        sample["review_slots"]["B"] = 0
        self.assertEqual(predict(sample, at(1))["forecast"]["review_pending"]["value"], 3)

    def test_feedback_routes_misses_missing_and_side_effects(self):
        frozen = predict(terms(), at(1))
        before = deepcopy(frozen)
        exact = feedback(frozen, observation(frozen))
        self.assertEqual([r["status"] for r in exact["metrics"].values()], ["within", "within"])
        record = observation(frozen, metrics=dict(merged=0),
                             effects=dict(extra_handoff=True))
        result = feedback(frozen, record)
        self.assertEqual(result["metrics"]["merged"]["error"], -0.75)
        self.assertEqual(result["metrics"]["merged"]["status"], "miss")
        self.assertEqual(result["metrics"]["review_pending"]["status"], "missing")
        self.assertEqual(result["effects"], {"extra_handoff": "unexpected"})
        self.assertEqual([(x["step"], x["state"], x["target"]) for x in result["followups"]],
                         [("observe", "pending", "F-032/AT-41"), ("derive", "pending", "F-034/AT-43"),
                          ("spec", "pending", "F-034/AT-43")])
        self.assertEqual(frozen, before)

    def test_observation_from_existing_measurement(self):
        records = load("records.json")
        measured = measure(records, load("runs.json"), records["windows"][0])
        sample = terms() | {"window": [measured["begin"], measured["end"]]}
        frozen = predict(sample, sample["window"][0], replay=True)
        record = observation(frozen, as_of=records["as_of"], metrics=dict(merged=measured["landed"]))
        self.assertEqual(feedback(frozen, record)["metrics"]["merged"]["actual"], 1)

    def test_wrong_revision_environment_or_window_suppresses_errors(self):
        frozen = predict(terms(), at(1))
        for field, different in (("revision", "sample-v2"), ("environment", "other"),
                                 ("target", "other cohort"), ("window", [at(6), at(35)])):
            with self.subTest(field=field):
                result = feedback(frozen, observation(frozen, **{field: different}))
                self.assertEqual(result["differences"], [field])
                self.assertEqual(result["metrics"]["merged"]["status"], "environment_difference")
                self.assertIsNone(result["metrics"]["merged"]["error"])
        missing = feedback(frozen, observation(frozen, revision=None))
        self.assertEqual(missing["missing_context"], ["revision"])
        self.assertEqual(missing["metrics"]["merged"]["status"], "missing")
        self.assertIsNone(missing["metrics"]["merged"]["error"])
        with self.assertRaises(ValueError):
            feedback(frozen, observation(frozen, as_of=at(34)))

    def test_rounds_keep_rechecks_and_partial_evidence(self):
        frozen = predict(terms(), at(1))
        rounds = [
            dict(pr=8, attempt=1, head="a", phases=dict(review=[[at(2), at(10)]],
                 rework=[[at(10), at(14)]], ci=[[at(8), at(12)]])),
            dict(pr=8, attempt=2, head="b", phases=dict(review=[[at(15), at(20)]],
                 rework=[], ci=[[at(13), at(15)]])),
            dict(pr=9, attempt=1, head="c", phases=dict(review=[[at(16), at(21)]],
                 rework=None, ci=[[at(14), at(18)]]))]
        source = observation(frozen, rounds=rounds)
        before = deepcopy(source)
        report = feedback(frozen, source)["phases"]
        self.assertEqual(source, before)
        self.assertEqual(report["by_phase_seconds"]["review"], 11 * 60)
        self.assertEqual(report["by_phase_seconds"]["ci"], 9 * 60)
        self.assertIsNone(report["by_phase_seconds"]["rework"])
        self.assertEqual(report["covered_seconds"], 16 * 60)
        self.assertEqual(report["unclassified_seconds"], 14 * 60)
        self.assertEqual([r["by_phase_seconds"]["rework"] for r in report["rounds"]], [240, 0, None])
        self.assertEqual([r["head"] for r in report["rounds"]], ["a", "b", "c"])

    def test_rounds_reject_ambiguous_evidence(self):
        frozen = predict(terms(), at(1))
        row = dict(pr=1, attempt=1, head="a", phases={})
        for changes in (dict(rounds=[]), dict(rounds=[row], phases={}),
                        dict(rounds=[row, dict(row, head="b")]),
                        dict(rounds=[dict(row, attempt=True)]), dict(rounds=[dict(row, head="")]),
                        dict(rounds=[dict(row, phases={"review": {}})])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                feedback(frozen, observation(frozen, **changes))

    def test_phase_clock_counts_coverage_and_overlaps_once(self):
        frozen = predict(terms(), at(1))
        phases = dict(review_wait=[[at(2), at(15)]], review=[[at(15), at(25)]],
                      rework=[[at(20), at(23)]], ci=[[at(10), at(21)], [at(15), at(19)]],
                      merge_permission_wait=None)
        report = feedback(frozen, observation(frozen, phases=phases))["phases"]
        self.assertEqual(report["by_phase_seconds"],
                         dict(review_wait=600, review=600, rework=180, ci=660, merge_permission_wait=None))
        self.assertEqual(report["covered_seconds"], 1200)
        self.assertEqual(report["unclassified_seconds"], 600)
        self.assertEqual({tuple(x["phases"]): x["seconds"] for x in report["overlaps"]},
                         {("review_wait", "ci"): 300, ("review", "ci"): 300,
                          ("review", "rework", "ci"): 60, ("review", "rework"): 120})

    def test_decimal_boundaries_and_cohort_limit(self):
        for count, rate, tolerance in [(3, 0.6, 0.2), (10, 0.9, 0)]:
            sample = terms()
            sample.update(review_seconds=1, rejection_rate=rate, work=sample["work"][:1] * count)
            sample["tolerance"]["merged"] = tolerance
            frozen = predict(sample, at(1))
            self.assertEqual(feedback(frozen, observation(frozen))["metrics"]["merged"]["status"], "within")
            with self.assertRaises(ValueError):
                feedback(frozen, observation(frozen, metrics={"merged": count + 1}))

    def test_missing_and_absent_effects(self):
        frozen = predict(dict(terms(), effects={"extra": True, "delay": True}), at(1))
        result = feedback(frozen, observation(frozen, effects={"extra": False}))
        self.assertEqual(result["effects"], {"extra": "absent", "delay": "missing"})
        self.assertEqual([(f["step"], f["effect"]) for f in result["followups"]],
                         [("observe", "delay"), ("design", "extra")])

    def test_phase_boundaries_and_scope(self):
        frozen = predict(terms(), at(1))
        for phases in ({"ci": [[at(9), at(8)]]}, {"ci": [[at(9), at(9)]]}, {"invalid": []},
                       {"ci": [[at(8)[:-1], at(9)]]}):
            with self.assertRaises(ValueError):
                feedback(frozen, observation(frozen, phases=phases))
        record = observation(frozen, phases={"ci": [[at(34), at(39)]]})
        self.assertEqual(feedback(frozen, record)["phases"]["covered_seconds"], 60)
        self.assertIsNone(feedback(frozen, dict(record, window=[at(4), at(35)]))["phases"])
        for key in ("revision", "environment"):
            result = feedback(frozen, dict(record, **{key: "other"}))
            self.assertEqual(result["followups"][0]["step"], "observe")

    def test_arrival_and_clearance_at_cutoff(self):
        sample = terms()
        sample["work"] = [dict(arrival=1200, authors=["a"], merge_ready=0),
                          dict(arrival=0, authors=["a"], merge_ready=1800)]
        forecast = predict(sample, at(1))["forecast"]
        self.assertEqual(forecast["review_pending"]["value"], 1)
        self.assertEqual(forecast["merged"]["value"], 0)

    def test_first_reviews_in_replay_exclude_previously_reviewed_work(self):
        for slots, waiting, candidates in [(1, 1, 4), (2, 0, 5)]:
            sample = dict(terms(), window=["2027-01-01T09:49:00Z", "2027-01-01T11:59:00Z"],
                          review_seconds=1440, rejection_rate=2/3, review_slots={"B": slots},
                          tolerance=dict(review_pending=0, merged=0),
                          work=[dict(arrival=t, authors=["A"], merge_ready=0)
                                for t in (917, 1019, 1337, 1545, 5522)])
            frozen = predict(sample, at(1), replay=True)
            result = feedback(frozen, observation(frozen, metrics=dict(review_pending=0, merged=0)))
            self.assertEqual(result["metrics"]["review_pending"]["error"], -waiting)
            self.assertAlmostEqual(result["metrics"]["merged"]["error"], -candidates / 3)
            self.assertEqual([f["target"] for f in result["followups"]],
                             (["F-032/AT-41"] if waiting else []) + ["F-034/AT-43"])

    def test_cli_never_replaces_existing_forecast(self):
        with self.assertRaises(ValueError):
            predict(terms(), at(5))
        script = Path(__file__).with_name("review_forecast.py")
        with TemporaryDirectory() as tmp:
            source, saved, observed = (Path(tmp) / n for n in ("terms.json", "forecast.json", "obs.json"))
            source.write_text(json.dumps(terms()), encoding="utf-8")
            args = [sys.executable, "-B", str(script), "predict", str(source), str(saved), "--replay"]
            subprocess.run(args, check=True, capture_output=True)
            original = saved.read_bytes()
            source.write_text(json.dumps(terms() | {"rejection_rate": 1}), encoding="utf-8")
            self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)
            self.assertEqual(saved.read_bytes(), original)
            observed.write_text(json.dumps(observation(json.loads(original))), encoding="utf-8")
            result = subprocess.check_output([sys.executable, "-B", str(script), "feedback", str(saved),
                                              str(observed)])
            self.assertEqual(json.loads(result)["kind"], "replay")
            self.assertEqual(saved.read_bytes(), original)
