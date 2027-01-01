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
