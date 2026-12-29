"""Synthetic comparisons. No external tools, models, repository writes or budget commitments."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from inspect_log import project
from allowance import Ledger, Policy, Reading, Window
from benchmarks import Evidence, Suite, Trial, score
from continuation import Route
from placement import Candidate, Need, Task, place


def sample():
    output = dict(model="model-v1", usage=dict(total_tokens=69))
    row = dict(id=1, uuid="u1", epoch=1, total_time=2.113, scores=dict(match=dict(value="C")),
               model_usage={"engine/model": dict(total_tokens=69)}, output=output,
               events=[dict(event="model", model="engine/model", output=deepcopy(output))])
    return dict(version=2, status="success", eval=dict(run_id="x", task="isolated", model="engine/model"),
                results=dict(completed_samples=1, total_samples=1), samples=[row])


def read(log):
    return project(log, run_id="x", task="isolated", model="engine/model", output_model="model-v1",
                   cases=("1",))


class Projection(unittest.TestCase):
    def test_external_match_needs_independent_grade_and_handoff(self):
        row, = read(sample())
        self.assertEqual((row.sample_ms, row.tokens), (2113, 69))
        for match, elapsed in [(None, 3000), (False, 3000), (True, 2112)]:
            with self.assertRaises(ValueError):
                row.bind(independent_match=match, time_to_receipt_ms=elapsed)
        trial = row.bind(independent_match=True, time_to_receipt_ms=3000)
        suite = Suite("research", "v1", "tools-1", "match", ("1",), ("1",), "tokens")
        proof = Evidence(suite, "route-1", "model-v1", 1, 9, True, (trial,))
        result = score(suite, "route-1", "model-v1", proof, 5)
        self.assertEqual((result.eligible, result.elapsed_ms, result.usage), (True, 3000, 69))
        self.assertFalse(score(suite, "route-1", "new-model", proof, 5).eligible)

    def test_rejections_are_not_a_free_or_successful_task(self):
        for changes in [dict(error_retries=["failure"]), dict(epoch=2), dict(total_time=None),
                        dict(output=dict(model="other")), dict(events=[]), dict(id=2),
                        dict(scores=dict(match=dict(value="P"))), dict(model_usage={}),
                        dict(model_usage={"engine/model": dict(total_tokens=63)})]:
            log = sample()
            log["samples"][0].update(changes)
            with self.subTest(fields=list(changes)), self.assertRaises(ValueError):
                read(log)
        for changes in [dict(status="cancelled"), dict(samples=[]), dict(version=3),
                        dict(results=dict(completed_samples=1, total_samples=2))]:
            with self.assertRaises(ValueError):
                read(dict(sample(), **changes))

    def test_no_repeated_cases_or_extra_model(self):
        log = sample()
        row = log["samples"][0]
        row["events"] *= 2
        with self.assertRaises(ValueError):
            read(log)
        row["events"].pop()
        row["model_usage"]["other"] = dict(total_tokens=4)
        with self.assertRaises(ValueError):
            read(log)
        del row["model_usage"]["other"]
        other = dict(row, id=2)
        log["samples"].append(other)
        log["results"] = dict(completed_samples=2, total_samples=2)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            project(log, run_id="x", task="isolated", model="engine/model", output_model="model-v1",
                    cases=("1", "2"))


class Switching(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.ledger = Ledger(Path(d.name) / "trial.sqlite")
        self.suite = Suite("implementation", "corpus", "tools", "v2", ("a", "b"), ("a",), "calls")
        self.job = Task("tenant", "contract", "project", "work", "rev", "work", self.suite, 2)
        self.w = Window("tenant", "contract", "group", "shared", "weekly", 0, 700, "bp")
        self.ledger.configure(self.w, Policy(review=1000, protect=True))
        self.ledger.observe(self.w, Reading(1, 100, 3500))

    def candidate(self, model, points, constraints="high+tool-v1"):
        route = Route("openai", model, "observed-adapter", constraints, "1")
        proof = Evidence(self.suite, route.key(), route.model, 1, 100, True,
                         tuple(Trial(c, True, 100, 1) for c in self.suite.cases))
        return Candidate(self.job, route, proof, (Need(self.w, points),), 100)

    def test_include_switching_expense_before_comparing(self):
        stay = self.candidate("A", 500)
        switch = self.candidate("B", 300)
        # Same quality. Rereading, rebuilding context and verification were omitted from the first quote.
        before = place(self.ledger, self.job, [stay, switch], 10)
        adjusted = replace(switch, needs=(Need(self.w, 300 + 250),))
        after = place(self.ledger, self.job, [stay, adjusted], 10)
        self.assertEqual((before["route"], after["route"]), (switch.route.key(), stay.route.key()))
        self.assertEqual(self.ledger.balance(self.w, 10).available, 2500)

    def test_same_name_different_effort_or_skill_cannot_borrow_grade(self):
        old = self.candidate("A", 500)
        for change in ("low+tool-v1", "high+tool-v2"):
            new = replace(old, route=replace(old.route, constraints=change))
            result = place(self.ledger, self.job, [new], 10)
            self.assertEqual(result["retest"], [new.route.key()])

    def test_two_operations_for_one_worker_may_both_be_unsettled(self):
        first = self.candidate("A", 300)
        second = replace(first, task=replace(self.job, operation="new-task"))
        for item in (first, second, first):
            place(self.ledger, item.task, [item], 10, reserve=True)
        self.assertEqual(self.ledger.balance(self.w, 11).unreflected, 600)
