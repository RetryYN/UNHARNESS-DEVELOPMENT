"""Regression fixtures only. No assertions about general search or model quality."""
from dataclasses import replace
import itertools
import json
import sqlite3
import unittest
from unittest.mock import patch

import retrieval
from evidence import A, B, EXPECTED, TRIALS, assess, first


class Retrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = json.loads(retrieval.read(retrieval.CATALOG))
        cls.queries = json.loads(retrieval.read(retrieval.HERE / "questions.json"))
        cls.expected = json.loads(retrieval.read(retrieval.HERE / "expected.json"))

    def test_holdout_is_separate_and_keeps_unknowns_and_misses(self):
        unseen = json.loads(retrieval.read(retrieval.HERE / "holdout.json"))
        results = retrieval.retrieve(self.corpus, unseen)
        targets = json.loads(retrieval.read(retrieval.HERE / "holdout_expected.json"))
        self.assertFalse(unseen.keys() & self.queries.keys())
        self.assertEqual({v for v in targets.values() if v}, {r["id"] for r in self.corpus})
        self.assertEqual(retrieval.score(results["at_all"], targets)["hits"], 12)
        score = retrieval.score(results["bm25_check"], targets)
        self.assertEqual((score["hits"], score["known"], score["shown"]), (16, 18, 44))
        self.assertEqual(score["missed"], ["h08", "h14"])
        self.assertEqual(len(score["unsupported"]), 4)

    def test_scope_and_outside_lead_never_merge(self):
        packet = retrieval.lookup(*self.queries["q19"])
        self.assertEqual(packet["status"], "unverified")
        self.assertEqual(packet["search"], "matched")
        self.assertEqual([r["id"] for r in packet["outside_review"]], ["handoff"])
        for r in packet["outside_review"]:
            self.assertNotIn(packet["at"], r["cases"])
            self.assertEqual(r["scope"], "outside")
        for r in packet["direct"]:
            self.assertEqual(list(r["cases"]), ["AT-24"])
        for r in packet["direct"] + packet["outside_review"]:
            self.assertEqual(r["status"], "unverified")
            self.assertTrue(r["sources"])

    def test_empty_search_does_not_erase_direct_leads(self):
        packet = retrieval.lookup(*self.queries["q24"])
        self.assertEqual(packet["search"], "no_match")
        self.assertTrue(packet["direct"])
        self.assertEqual(packet["outside_review"], [])
        self.assertEqual(packet["status"], "unverified")

    def test_missing_module_is_not_no_match(self):
        with patch("retrieval.fts5", side_effect=sqlite3.OperationalError("no such module: fts5")):
            packet = retrieval.lookup("AT-24", "設定")
            self.assertEqual(packet["search"], "unavailable")
            self.assertTrue(packet["direct"])

    def test_input_and_query_operators(self):
        for at, text in (("AT-90000", "監視"), ("AT-24", " ")):
            with self.assertRaises(ValueError):
                retrieval.lookup(at, text)
        self.assertEqual(retrieval.lookup("AT-55", '"*()!')['search'], "no_match")

    def test_two_character_terms(self):
        texts = [retrieval.normalize(" ".join(r[k] for k in ("boundary", "action", "observe")))
                 for r in self.corpus]
        counts = {"権限": 2, "監視": 1, "設定": 2, "受領": 6}
        got = retrieval.fts5(texts, {k: k for k in counts})
        self.assertEqual({k: len(v) for k, v in got.items()}, counts)
        for word in counts:
            self.assertEqual(set(got[word]), {i for i, text in enumerate(texts) if word in text})

    def test_coverage_and_cost(self):
        results = retrieval.retrieve(self.corpus, self.queries)
        self.assertEqual(self.expected.keys(), self.queries.keys())
        self.assertTrue(set(self.expected.values()) - {None} <= {r["id"] for r in self.corpus})
        for method, counts in (("at_all", (30, 73, 4)), ("bm25", (23, 91, 2)),
                               ("bm25_at", (23, 45, 2)), ("bm25_check", (32, 84, 4)),
                               ("bm25_extended", (32, 105, 4))):
            score = retrieval.score(results[method], self.expected)
            self.assertEqual((score["hits"], score["shown"], len(score["unsupported"])), counts)
        for key, base in results["at_all"].items():
            self.assertTrue(set(base) <= set(results["bm25_check"][key]))
            self.assertLessEqual(len(results["bm25_check"][key]), len(base) + 1)


class Evidence(unittest.TestCase):
    def test_missing_evidence_conflict_and_duplicates(self):
        for name, (rows, expected) in TRIALS.items():
            for order in itertools.permutations(rows):
                self.assertEqual(assess(order, A.target, EXPECTED), expected, name)
        self.assertEqual(sum(first(rs) == "supported" and gold != "supported"
                             for rs, gold in TRIALS.values()), 9)

    def test_unexpected_counterexample(self):
        extra = replace(B, source="another receipt", measured=False)
        self.assertEqual(assess([A, B, extra], A.target, EXPECTED), "conflict")
        with self.assertRaises(ValueError):
            assess([A, B], A.target, set())

    def test_primary_and_observed_are_separate(self):
        records = [replace(A, kind="primary"), replace(B, kind="primary"),
                   replace(A, measured=False), replace(B, measured=False)]
        self.assertEqual(assess(records, A.target, EXPECTED), "refuted")
        self.assertEqual(assess(records, A.target, EXPECTED, kind="primary"), "supported")
        self.assertEqual(assess(records[:2], A.target, EXPECTED), "unknown")
