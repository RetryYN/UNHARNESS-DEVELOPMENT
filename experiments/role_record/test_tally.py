import re
import sys
import unittest
from collections import Counter
from dataclasses import replace

import tally as m

sys.path.insert(0, str(m.HERE.parents[1] / "unharness"))
from benchmarks import Evidence, Suite, Trial, score  # noqa: E402


def verdict(result, version="a", by=("AG",), authors=("Codex",), pre=False, **severity):
    level = {k: severity.get(k) for k in "CHML"}
    return dict(version=version * 40, result=result, pre=pre, at=None, authors=list(authors),
                reviews=[dict(by=b, severity=level, kinds=[]) for b in by])


def total(table, column, start=""):
    """Sum one column over the rows whose first cell begins with `start`."""
    head, _, *rows = [[c.strip() for c in line.strip("|").split("|")] for line in table.splitlines()]
    return sum(int(r[head.index(column)].split("（")[0]) for r in rows if r[0].startswith(start))


def fell(data):
    """Passes that did not stand, and the misses counted after a pass."""
    return ({(p["n"], v["version"][:7]) for p in data["prs"] for i, v in enumerate(p["verdicts"])
             if v["result"] == "P" and not m.stands(p["verdicts"], i)},
            {(r["pr"], r["version"]) for r in data["misses"] if not r["basis"].startswith("査読前")})


def pr(*verdicts, n=1, lines=10):
    return dict(n=n, lines=lines, stage="実装", area="本体", language="Python", authors=["Codex"],
                verdicts=list(verdicts))


def record(*prs):
    return dict(prs=list(prs), misses=[], rejected=[], downgraded=[], kinds={}, environment=[], doubts=[])


class Counting(unittest.TestCase):
    def test_first_pass_skips_the_pre_review_and_unreviewed_prs(self):
        prs = [pr(verdict("F", pre=True), verdict("P", "b")), pr(verdict("F")), pr(), pr(verdict("P", pre=True))]
        self.assertEqual(m.first(prs, m.reviewers)["AG"], Counter({"all": 2, "pass": 1, "undone": 0}))

    def test_withdrawn_first_pass_stays_a_pass_and_is_shown_as_undone(self):
        for later in ("V", "F"):
            passed = m.first([pr(verdict("P"), verdict(later), verdict("P", "b"))], m.reviewers)["AG"]
            self.assertEqual((passed["pass"], passed["undone"]), (1, 1))

    def test_rework_ends_at_the_next_standing_pass(self):
        rows = [verdict("F"), verdict("P", "b"), verdict("P", "b"), verdict("V", "b"), verdict("F", "c"),
                verdict("P", "d"), verdict("F", "e")]
        self.assertEqual(m.rework(pr(*rows))["count"], 4)
        self.assertIsNone(m.rework(pr(*rows[:5]))["count"])
        self.assertIsNone(m.rework(pr(verdict("P"))))

    def test_rework_starts_at_a_withdrawal_without_a_return(self):
        rows = [verdict("P"), verdict("V"), verdict("P", "b")]
        self.assertEqual(m.rework(pr(*rows))["count"], 1)
        self.assertEqual(m.rework(pr(*rows[:2])), dict(author="Codex", count=None))

    def test_missing_severity_is_not_zero(self):
        n = m.returns([pr(verdict("F")), pr(verdict("F", H=0, M=2)), pr(verdict("P", L=3))], m.found, m.each)["AG"]
        self.assertEqual((n["rounds"], n["silent"], n["sizes"], n["severity"]), (2, 1, [2], Counter(M=2)))

    def test_two_reviewers_each_count(self):
        n = m.returns([pr(verdict("F", by=("AG", "Codex"), M=1))], m.found, m.each)
        self.assertEqual((n["AG"]["rounds"], n["Codex"]["rounds"]), (1, 1))

    def test_two_reviewers_are_one_verdict_for_the_author(self):
        both = verdict("F", by=("AG", "Claude"), M=1)
        n = m.returns([pr(both)], m.written)["Codex"]
        self.assertEqual((n["rounds"], n["sizes"], n["severity"]), (1, [2], Counter(M=2)))
        silent = verdict("F", by=("AG", "Claude"))
        self.assertEqual(m.returns([pr(silent)], m.written)["Codex"]["silent"], 1)
        both["reviews"][1]["severity"] = dict.fromkeys("CHML")
        n = m.returns([pr(both)], m.written)["Codex"]
        self.assertEqual((n["silent"], n["sizes"]), (0, [1]))

    def test_shared_finding_counts_once_at_the_heavier_severity(self):
        both = verdict("F", by=("AG", "Claude"))
        for r, level in zip(both["reviews"], "HM"):
            r.update(severity=dict(dict(C=0, H=0, M=0, L=0), **{level: 1}), kinds=[[level, 3]])
        both["same"] = [["M", 3]]
        n = m.returns([pr(both)], m.written)["Codex"]
        self.assertEqual((n["sizes"], n["severity"], n["kinds"]), ([1], Counter(H=1), Counter({3: 1})))

    def test_shared_and_unknown_authors_are_not_given_to_one_lineage(self):
        self.assertEqual([m.lineage(a) for a in ([], ["AG"], ["Claude", "Codex"])], ["不明", "AG", "共同"])

    def test_size_limits(self):
        self.assertEqual([m.size(pr(lines=n))[0] for n in (200, 201, 1000, 1001)], ["小", "中", "中", "大"])


class Doubts(unittest.TestCase):
    def test_other_reading_changes_only_the_copy(self):
        data = record(pr(verdict("P", "b"), verdict("F", "c"), verdict("P", "d")))

        def recount(**patch):
            return m.recount(data, dict(pr=1, patch=patch))

        other = recount(authors=["c", ["Claude"]], until="d")
        self.assertEqual([v["authors"] for v in other["prs"][0]["verdicts"]], [["Codex"], ["Claude"], ["Codex"]])
        self.assertEqual(len(recount(drop=["b", "P"])["prs"][0]["verdicts"]), 2)
        self.assertEqual(recount(result=["b", "F"])["prs"][0]["verdicts"][0]["result"], "F")
        self.assertEqual(recount(by=["b", "Claude"])["prs"][0]["verdicts"][0]["reviews"][0]["by"], "Claude")
        self.assertEqual({v["result"] for v in data["prs"][0]["verdicts"][:1]}, {"P"})
        self.assertTrue(all(v["authors"] == ["Codex"] for v in data["prs"][0]["verdicts"]))

    def test_other_reading_can_add_a_verdict(self):
        data = record(pr(verdict("F"), verdict("P", "b")))
        before = m.recount(data, dict(pr=1, patch=dict(add=["before", "a", dict(result="P")])))["prs"]
        self.assertEqual(m.first(before, m.reviewers), {m.UNKNOWN: Counter({"all": 1, "pass": 1, "undone": 1})})
        after = m.recount(data, dict(pr=1, patch=dict(add=["after", "b", dict(result="V")])))["prs"]
        self.assertEqual((m.rework(data["prs"][0])["count"], m.rework(after[0])["count"]), (1, None))

    def test_dropping_one_verdict_keeps_the_other_of_the_same_version(self):
        data = record(pr(verdict("P"), verdict("F", by=("Codex",))))
        rows = m.recount(data, dict(pr=1, patch=dict(drop=["a", "P"])))["prs"][0]["verdicts"]
        self.assertEqual([v["result"] for v in rows], ["F"])

    def test_other_reading_leaves_another_pr_with_the_same_version(self):
        data = record(pr(verdict("P"), n=1), pr(verdict("P"), n=2))
        data["misses"] = [dict(pr=n, version="a", missed_by=["AG"], basis="", kinds=[]) for n in (1, 2)]
        other = m.recount(data, dict(pr=2, patch=dict(result=["a", "F"], unmiss="a")))
        self.assertEqual([p["verdicts"][0]["result"] for p in other["prs"]], ["P", "F"])
        self.assertEqual([x["pr"] for x in other["misses"]], [1])


class Handoff(unittest.TestCase):
    def test_open_or_own_review_is_not_ready(self):
        ready, open_, own, unknown = m.cases(record(
            pr(verdict("F"), verdict("P", "b")), pr(verdict("F")), pr(verdict("P", by=("Codex",))),
            pr(verdict("P", by=(None,)))))
        self.assertEqual((ready["correct"], ready["redos"], ready["independent"]), (True, 1, True))
        self.assertIsNone(open_["correct"])
        self.assertFalse(own["independent"] or unknown["independent"])

    def test_verdict_without_a_reviewer_is_not_independent(self):
        self.assertFalse(m.cases(record(pr(verdict("P", by=()))))[0]["independent"])

    def test_existing_scoring_refuses_the_record(self):
        rows = [c for c in m.cases(m.load()) if c["correct"] and c["independent"] and c["judged_at"]]
        self.assertTrue(rows)
        names = tuple(c["case"] for c in rows)
        suite = Suite("implementation", "r1", "past-reviews", "v1", names, (), "calls")
        trials = tuple(Trial(c["case"], c["correct"], c["elapsed_ms"], c["usage"], c["redos"]) for c in rows)
        now = max(c["judged_at"] for c in rows)
        proof = Evidence(suite, "route", "unknown", now, now + 1, True, trials)
        self.assertEqual(score(suite, "route", "unknown", proof, now).reason, "route")
        # Even with a known model, time and usage were never measured.
        self.assertEqual(score(suite, "route", "model", replace(proof, actual_model="model"), now).reason, "measurement")


class Record(unittest.TestCase):
    def setUp(self):
        self.data = m.load()

    def test_every_miss_and_doubt_points_at_a_recorded_verdict(self):
        seen = {(p["n"], v["version"][:7]): v for p in self.data["prs"] for v in p["verdicts"]}
        for row in (*self.data["misses"], *self.data["rejected"], *self.data["downgraded"]):
            self.assertIn(row["version"], {v for n, v in seen if n == row["pr"]})
        for d in self.data["doubts"]:
            for version in re.findall(r"`([0-9a-f]{7})`", d["note"]):
                if version != "3434343":  # The note says that this version has no recorded verdict.
                    self.assertIn((d["pr"], version), seen)

    def test_every_pass_that_did_not_stand_is_a_miss(self):
        passes, misses = fell(self.data)
        self.assertEqual(passes, misses)

    def test_other_reading_changes_the_verdict_together_with_the_miss(self):
        for d in self.data["doubts"]:
            # An `unmiss` alone blames another PR for the withdrawn pass, so the pass still falls.
            if d["patch"] and set(d["patch"]) != {"unmiss"}:
                passes, misses = fell(m.recount(self.data, d))
                self.assertEqual(passes, misses, d["note"])

    def test_totals_match_the_number_of_returns(self):
        returned = [v for p in self.data["prs"] for v in p["verdicts"] if v["result"] == "F"]
        self.assertEqual(total(m.authors(self.data), "差戻し"), len(returned))
        for part in ("工程", "技術領域", "言語", "大きさ"):
            self.assertEqual(total(m.splits(self.data), "差戻し", part), len(returned), part)
        self.assertEqual(total(m.judged(self.data), "差戻し"), sum(len(v["reviews"]) for v in returned))

    def test_stated_zero_and_missing_severity_stay_apart(self):
        seen = {(p["n"], v["version"][:7]): v["reviews"][0]["severity"] for p in self.data["prs"] for v in p["verdicts"]}
        self.assertEqual(seen[1, "1111111"], dict(C=0, H=0, M=0, L=2))  # Zeros are stated.
        self.assertEqual(seen[4, "4141414"], dict(C=None, H=None, M=None, L=1))  # Only the Low count is stated.

    def test_kinds_match_the_stated_severity(self):
        for p in self.data["prs"]:
            for v in p["verdicts"]:
                for r in v["reviews"]:
                    counted = Counter(k for k, _ in r["kinds"] if k)
                    self.assertEqual({k: n for k, n in r["severity"].items() if n}, dict(counted), (p["n"], v["version"]))

    def test_readme_tables_are_current(self):
        text = (m.HERE / "README.md").read_text(encoding="utf-8")
        self.assertEqual(m.render(text, self.data), text)


if __name__ == "__main__":
    unittest.main()
