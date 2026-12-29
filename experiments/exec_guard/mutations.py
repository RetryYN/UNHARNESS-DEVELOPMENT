"""Run the same assertions with one isolated fault per disposable site."""
from inspect import getsource
from textwrap import dedent
from time import monotonic
import unittest
from unittest.mock import patch

import guard
import test_guard


def omit(condition):
    original = guard.git

    def altered(path, *args, data=None):
        if args == ("update-ref", "--no-deref", "--stdin"):
            lines = []
            for line in data.splitlines():
                if line.startswith(condition + " "):
                    if condition == "update":
                        line = line.rsplit(" ", 1)[0]  # Drop the expected old base.
                    else:
                        continue
                lines.append(line)
            data = "\n".join(lines) + "\n"
        return original(path, *args, data=data)
    return patch.object(guard, "git", altered)


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(old)
    return source.replace(old, new)


def mutate_method(site, name, old, new):
    # Compile only the changed method of this fixture, leaving tracked files untouched.
    source = dedent(getsource(getattr(site, name)))
    namespace = {}
    exec(replace(source, old, new), vars(guard), namespace)
    setattr(site, name, namespace[name].__get__(site))


def run():
    start = monotonic()
    cases = {"test_coauthor": "review", "test_withdrawal_is_local": "review",
             "test_grant_revoked": "review", "test_generation_changed": "review",
             "test_unavailable": "review", "test_target_after_read": "verify",
             "test_base_after_read": "update", "test_existing_receipt_fences_publication": "create"}

    python = {
        "test_wrong_tree": ("_check", "shape.split() == [plan[\"tree\"],", "shape.split()[1:] == ["),
        "test_parent_order": ("_check", 'shape.split() == [plan["tree"], plan["base"], plan["head"]]',
                              'shape.split()[0] == plan["tree"]'),
        "test_decision_binding": ("_authorized", 'if (target["base"]', 'if False and (target["base"]'),
        "test_actor_binding": ("_eligible", "AND serial=:serial\n        AND worker=:actor AND target=:head AND generation=:generation ", ""),
        "test_plan_changed": ("_attempt", " and self._plan(db, operation) == plan", ""),
        "test_expired_at_commit": ("_eligible", " AND :now<expires", ""),
    }
    ts = {
        "test_later_pass": "decision.id === review.id",
        "test_findings": "review.openFindings === 0",
        "test_grant_decision": "review.id === grant.decision",
        "test_action": 'grant.action === "merge"',
        "test_revoked_type": "grant.revoked === false",
        "test_revision": "grant.revision === reviewRevision(input.current)",
        "test_epoch": "input.run.assignmentEpoch === generation",
        "test_expired_at_issuer": "grant.expires > Date.now()",
        "test_expired_both": "grant.expires > Date.now()",
    }
    python["test_expired_both"] = python["test_expired_at_commit"]
    cases.update(dict.fromkeys(sorted(python.keys() | ts.keys() | {"test_clock_rollback", "test_review_bundle"}),
                               "predicate"))
    published = set()

    class Mutant(test_guard.FinalCheck):
        def setUp(self):
            super().setUp()  # The initial check always runs unmodified.
            name = self._testMethodName
            fault = cases[name]
            if fault == "review":
                if name == "test_unavailable":
                    self.enterContext(patch.object(self.site, "_snapshot", return_value=()))
                method = "_eligible" if name in ("test_grant_revoked", "test_generation_changed") else "_authorized"
                self.enterContext(patch.object(self.site, method, return_value=True))
            elif fault != "predicate":
                self.enterContext(omit(fault))
            if name in python:
                mutate_method(self.site, *python[name])
            if name in ts:
                self.bridge_copy(lambda source: replace(source, ts[name], "true"))
            if name == "test_review_bundle":
                def strip_review(source):
                    for condition in set(ts.values()) - {"grant.expires > Date.now()"}:
                        source = replace(source, condition, "true")
                    return source
                self.bridge_copy(strip_review)
            if name == "test_clock_rollback":
                self.enterContext(patch.object(self.host.ledger, "_time", side_effect=lambda db: self.host.ledger.clock()))

        def tearDown(self):
            with guard.transaction(self.host.path) as db:
                expected = self.site._plan(db, "main")["merge_id"]
            if self.site._refs("main")[0] == expected:
                published.add(self._testMethodName)

    suite = unittest.TestSuite(Mutant(name) for name in cases)
    result = unittest.TestResult()
    suite.run(result)
    for case, trace in result.errors:
        print(case, trace)
    detected = {test._testMethodName for test, _ in result.failures}
    print(f"Detected {len(detected)}/{len(cases)}, published {len(published)} in {monotonic() - start:.3f}s")
    if result.errors or set(cases) != detected or published != detected:
        raise AssertionError(sorted(set(cases) - (detected & published)))


if __name__ == "__main__":
    run()
