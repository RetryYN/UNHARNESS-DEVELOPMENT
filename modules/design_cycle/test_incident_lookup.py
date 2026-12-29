"""Check source traceability, unknown signals and reverse coverage without network access."""
import json
from itertools import combinations
import unittest
from unittest.mock import patch

from incident_lookup import CATALOGUE, lookup


class IncidentLookup(unittest.TestCase):
    def test_single_symptom_leaves_alternative_causes_open(self):
        retry, late, unknown = lookup(["retry", "late", "unseen", "retry"], [])["forward"]
        self.assertEqual(retry["status"], "partial")
        self.assertCountEqual([s["missing"] for s in retry["sources"]], [["observer"], ["invalid"]])
        self.assertEqual(late["status"], "candidate")
        self.assertEqual(late["sources"][0]["url"], "https://aws.amazon.com/message/101925/")
        self.assertEqual((unknown["status"], unknown["sources"]), ("unmatched", []))
        self.assertTrue(unknown["check"])
        self.assertEqual(lookup(["other"], [])["forward"][0]["status"], "unmatched")

    def test_one_candidate_does_not_erase_companion_gaps(self):
        result = lookup(["retry", "observer"], ["retry", "invalid", "invalid"])
        retry = result["forward"][0]
        self.assertEqual(retry["status"], "candidate")
        self.assertCountEqual([s["missing"] for s in retry["sources"]], [[], ["invalid"]])
        missing, = result["reverse"]
        self.assertEqual((missing["tag"], missing["status"]), ("invalid", "uncovered"))
        self.assertTrue(missing["check"])
        self.assertEqual(missing["sources"][0]["url"],
                         "https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW")
        self.assertEqual(result, json.loads(json.dumps(result)))

    def test_reverse_scope_never_suppresses_forward_or_adds_unrelated_cases(self):
        tags = ["observer", "retry", "invalid", "late"]
        groups = [list(s) for n in range(len(tags) + 1) for s in combinations(tags, n)]
        for signals in groups:
            for scope in groups:
                result = lookup(signals, scope)
                self.assertEqual([r["tag"] for r in result["forward"]], signals)
                self.assertEqual([r["tag"] for r in result["reverse"]], [s for s in scope if s not in signals])

    def test_malformed_inputs_and_uncatalogued_scope(self):
        for invalid in [None, "late", [None], [[]], [" "], ["late\n"], [False]]:
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                lookup(invalid, [])
        for invalid in ("late", ["not-a-known-tag"], ["other"]):
            with self.subTest(scope=invalid), self.assertRaises(ValueError):
                lookup([], invalid)

    def test_reverse_scope_guides_correction_without_hiding_unmatched_signals(self):
        with self.assertRaisesRegex(ValueError, r"review\.scope: .*backlog.*overflow.*retry"):
            lookup(["overflow"], ["late", "overflow", "backlog"])
        result = lookup(["overflow"], ["late"])
        self.assertEqual(result["forward"][0]["status"], "unmatched")
        self.assertEqual(result["reverse"][0]["status"], "uncovered")

    def test_bad_sources_cannot_masquerade_as_no_precedent(self):
        raw = CATALOGUE.read_text(encoding="utf-8")
        data = json.loads(raw)
        report = data["reports"][0]
        edits = [dict(tags=["late", "late"]), dict(tags=["missing"]), dict(url="file:///a"),
                 dict(url=data["reports"][1]["url"]), dict(summary="")]
        bad = [raw.replace('"reports":', '"reports": [], "reports":', 1)]
        bad.extend(json.dumps({**data, "reports": [{**report, **edit}, *data["reports"][1:]]})
                   for edit in edits)
        for contents in bad:
            with patch("incident_lookup.CATALOGUE") as catalogue:
                catalogue.read_text.return_value = contents
                with self.assertRaises(ValueError):
                    lookup(["late"], [])


if __name__ == "__main__":
    unittest.main()
