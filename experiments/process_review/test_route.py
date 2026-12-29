"""Synthetic routing tests. The owner of an operation still checks actual authority."""
import unittest
from route import SAMPLE, compile_plan, demo, read, research, revision, route
from review import sample


class Routes(unittest.TestCase):
    def setUp(self):
        self.plan = compile_plan(read(SAMPLE))
        self.snap = demo(self.plan)
        self.q = self.plan["questions"]["cap"]
        self.data = self.snap["inquiries"]["cap"]
        self.first, self.second = self.data["records"]

    def out(self, **overrides):
        return route(self.plan, dict(self.snap, **overrides))

    def test_migration_gap_limits_integration_without_blocking_tests(self):
        plan = compile_plan(read(SAMPLE.with_name("replay-review.json")))
        version = revision(plan)
        attempts = [dict(a, plan=version) for a in self.snap["attempts"]]
        snap = dict(self.snap, plan=version, attempts=attempts, inquiries={}, suggestions={})
        q = plan["questions"]["reissue"]
        first = route(plan, snap)
        self.assertEqual(first["questions"]["reissue"]["branch"], "hold")
        self.assertEqual(first["steps"]["integrate"]["action"], "review_question")
        self.assertEqual(first["steps"]["judge"]["questions"], ["reissue"])
        self.assertEqual(set(first["candidates"]), {"test", "observe", "recovery"})
        # Synthetic observations exercise the transition. They do not certify the product.
        records = []
        snap["inquiries"]["reissue"] = dict(records=records)
        for source in ("control", "terminal"):
            records.append(dict(claim=q["claim"], kind=q["kind"], measure=q["measure"],
                                source=source, target=q["target"], current=True, measured=True,
                                counter=q["counter"], locator="fixture/" + source))
            result = route(plan, snap)
            self.assertEqual("integrate" in result["candidates"], source == "terminal")
        self.assertNotIn("judge", result["candidates"])
        self.assertEqual(result["mode"], "review-only")

    def test_old_receiver_prevents_only_dependent_work(self):
        report = route(self.plan, self.snap, search=True)
        cap = report["questions"]["cap"]
        self.assertEqual((cap["branch"], cap["method"], cap["missing"]), ("deepen", "observation", ["receiver"]))
        self.assertEqual(cap["review_suggestion"], "reuse")
        self.assertEqual(cap["leads"]["status"], "unverified")
        self.assertEqual(report["questions"]["term"]["branch"], "note")
        self.assertEqual(set(report["candidates"]), {"test", "observe", "recovery"})
        self.assertEqual(report["review_proposals"], {"integrate": "review_question", "judge": "review_question"})
        self.assertEqual(report["steps"]["test"]["back"]["実装差"], "build")
        self.assertEqual(report["steps"]["integrate"]["state"], "unstarted")

    def test_counter_matching_source_and_scope(self):
        self.second.update(target=self.q["target"])
        ok = self.out()
        self.assertIn("integrate", ok["candidates"])
        self.assertEqual(ok["questions"]["cap"]["branch"], "reuse")
        self.assertEqual(ok["steps"]["judge"]["action"], "wait")
        for field, value in (("claim", "別の主張"), ("current", False), ("kind", "primary"),
                             ("kind", "secondary"), ("measured", None), ("source", "runner")):
            row = dict(self.second, **{field: value})
            branch = research(self.q, dict(self.data, records=[self.first, row]))
            self.assertEqual(branch["finding"], "unknown")
        self.second["counter"] = "違う反例"
        self.data.update(allowed=["counter"])
        self.assertEqual(self.out()["questions"]["cap"]["method"], "counter")

    def test_same_number_but_different_unit_or_coverage(self):
        self.second.update(target=self.q["target"])
        for bad in (dict(unit="turns"), dict(scope="per_child")):
            self.second["measure"] = dict(self.q["measure"], **bad)
            cap = self.out()["questions"]["cap"]
            self.assertEqual((cap["finding"], cap["measure_mismatch"]), ("unknown", ["receiver"]))
            self.assertNotIn("integrate", self.out()["candidates"])

    def test_conflict_is_not_a_vote_and_disproof_returns_to_spec(self):
        self.second.update(target=self.q["target"], measured=False)
        self.data.update(allowed=["compare"], records=[self.first] * 8 + [self.second])
        self.assertEqual(self.out()["questions"]["cap"]["method"], "compare")
        self.first.update(measured=False)
        cap = self.out()["questions"]["cap"]
        self.assertEqual((cap["branch"], cap["back"]), ("revise", "spec"))

    def test_exhaustion_and_failed_lookups_never_imply_completion(self):
        for patch in (dict(remaining=0), dict(remaining=None), dict(tried=["observation"]), dict(allowed=[])):
            answer = research(self.q, dict(self.data, **patch))
            self.assertEqual(answer["branch"], "hold")
            self.assertIn("resume", answer)
        direct = research(dict(self.q, kind="primary"), dict(self.data, allowed=["primary"]))
        self.assertEqual(direct["branch"], "lookup")

    def test_bad_evidence_or_wrong_plan(self):
        for patch in (dict(remaining=True), dict(allowed=["override"]), dict(done=True)):
            with self.assertRaises(ValueError):
                research(self.q, dict(self.data, **patch))
        self.second.update(target=self.q["target"], locator=self.first["locator"])
        with self.assertRaises(ValueError):
            self.out()
        with self.assertRaises(ValueError):
            self.out(plan="older")

    def test_target_specific_no_duplicate_work(self):
        self.snap["covered"].remove("observe")
        r = self.out(holds={"recovery": "別の実行枠を照合中"}, proposed=["observe", "audit", "recovery"])
        self.assertEqual(r["review_proposals"],
                         {"observe": "reconcile", "audit": "outside_plan", "recovery": "wait"})
        self.assertNotIn("cap", self.out(target="test")["questions"])
        self.assertEqual(self.out(target="test")["review_proposals"]["integrate"], "outside_target")

    def test_micro_preserves_handoffs_and_separates_review(self):
        plan = compile_plan(read(SAMPLE.with_name("local.json")))
        snap = sample(plan)
        snap["proposed"] = ["test", "judge", "release"]
        self.assertEqual(route(plan, snap)["candidates"], ["observe"])
        snap["attempts"] = snap["attempts"][:5]
        snap["attempts"][-1]["received"] = 11
        snap["attempts"].append(dict(snap["attempts"][-1], step="observe"))
        self.assertEqual(route(plan, snap)["review_proposals"]["judge"], "separate_review")

    def test_omission_text_cannot_supply_evidence(self):
        config = read(SAMPLE.with_name("connector.json"))
        config["omit"]["research"] = "大丈夫"
        plan = compile_plan(config)
        snap = dict(plan=revision(plan), run="c", target="spec", as_of=1,
                    covered=list(plan["steps"]), attempts=[])
        self.assertEqual(route(plan, snap)["questions"]["scope_check"]["branch"], "define")
        plan = compile_plan(dict(read(SAMPLE), omit={"research": "同じ版と仮定"}))
        snap.update(plan=revision(plan), target="integrate", covered=list(plan["steps"]))
        self.assertEqual(route(plan, snap)["questions"]["cap"]["back"], "replan")
