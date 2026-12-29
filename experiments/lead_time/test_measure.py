import re
import unittest

import measure as m


def at(clock):
    return f"2026-12-28T{clock}:00+09:00"


def verdict(result, github=None, log=None, pre=False, before=False):
    return dict(version="a" * 40, result=result, pre=pre, github=github and at(github), log=log and at(log),
                before_creation=before)


def pr(n, created, verdicts=(), landed=None, operation=None, closed=None, rejected=None):
    return dict(n=n, created=at(created), landed=landed and at(landed), operation=operation or (landed and f"#{n}"),
                closed=closed and at(closed), rejected=rejected and at(rejected), verdicts=list(verdicts))


def run(id_, tree, started, ended, event="pull_request", conclusion="success", workflow="design"):
    return dict(id=id_, workflow=workflow, event=event, tree=tree, conclusion=conclusion,
                started=at(started), ended=at(ended))


def result(prs, runs=(), waits=(), begin="10:00", end="11:00", rule="github"):
    records = dict(as_of=at("12:00"), waits=list(waits), prs=prs)
    return m.measure(records, list(runs), dict(name="x", begin=at(begin), end=at(end)), rule)


def wait(begin, end, kind="user"):
    return dict(kind=kind, begin=at(begin), end=end and at(end), source="test")


class FirstReview(unittest.TestCase):
    def test_unfinished_is_reported_apart_with_elapsed_time(self):
        r = result([pr(1, "10:10"), pr(2, "10:20", [verdict("P", "11:30")]), pr(3, "10:30", [verdict("F", "10:40")])])
        self.assertEqual(r["first"]["open"], [(1, 50), (2, 40)])
        self.assertEqual(r["first"]["done"], [(3, 10, "github")])

    def test_missing_time_and_earlier_verdict_are_not_zero(self):
        r = result([pr(1, "10:10", [verdict("F"), verdict("P", "10:50")]),
                    pr(2, "10:10", [verdict("P", "10:05", before=True)]), pr(3, "10:10", closed="10:20")])
        self.assertEqual((r["first"]["done"], r["first"]["open"]), ([], []))
        self.assertEqual((r["first"]["unknown"], r["first"]["before_creation"]), ([1], [2]))
        self.assertEqual(r["first"]["withdrawn"], [3])

    def test_withdrawn_before_review_counts_where_it_closed(self):
        prs = [pr(1, "09:50", closed="10:20"), pr(2, "10:10", closed="11:20"), pr(3, "10:10", landed="10:30")]
        first = result(prs)["first"]
        self.assertEqual((first["withdrawn"], first["open"], first["unknown"]), ([1], [(2, 50)], [3]))

    def test_pre_review_is_not_the_first_review(self):
        first = result([pr(1, "10:10", [verdict("F", "10:15", pre=True), verdict("F", "10:40"), verdict("P", "10:50")]),
                        pr(2, "10:20", [verdict("P", log="10:30", pre=True), verdict("P", "11:30", pre=True)]),
                        pr(3, "10:10", [verdict("F", "10:20"), verdict("F", "10:30", pre=True)]),
                        pr(4, "10:50", [verdict("F", "11:10", pre=True)])])["first"]
        self.assertEqual((first["done"], first["open"]), ([(1, 30, "github"), (3, 10, "github")], [(2, 40), (4, 10)]))
        self.assertEqual(first["pre"], [1, 2])

    def test_github_time_wins_unless_asked(self):
        prs = [pr(1, "10:10", [verdict("P", "10:40", "10:20")])]
        self.assertEqual(result(prs)["first"]["done"], [(1, 30, "github")])
        self.assertEqual(result(prs, rule="earliest")["first"]["done"], [(1, 10, "log")])
        self.assertEqual(result([pr(1, "10:10", [verdict("P", log="10:20")])])["first"]["done"], [(1, 10, "log")])


class Rereview(unittest.TestCase):
    def test_withdrawn_pass_starts_a_wait_and_a_pass_does_not(self):
        r = result([pr(1, "09:00", [verdict("P", "10:05"), verdict("V", "10:10"), verdict("F", "10:30"),
                                    verdict("P", "10:35"), verdict("P", "10:50")])])
        self.assertEqual([v[1] for v in r["formal"]["done"]], [20, 5])

    def test_pre_reviews_only_in_the_wider_count(self):
        r = result([pr(1, "09:00", [verdict("F", "10:00"), verdict("F", "10:10", pre=True), verdict("P", "10:30")])])
        self.assertEqual([v[1] for v in r["formal"]["done"]], [30])
        self.assertEqual([v[1] for v in r["all_reviews"]["done"]], [10, 20])

    def test_unfinished_and_unobserved(self):
        r = result([pr(1, "09:00", [verdict("F", "10:30")]), pr(2, "09:00", [verdict("F", "10:30"), verdict("P", "11:10")]),
                    pr(3, "09:00", [verdict("F"), verdict("P", "10:30")]),
                    pr(4, "09:00", [verdict("F", "10:30")], closed="10:40")])
        self.assertEqual(r["formal"], dict(done=[], open=[(1, 30), (2, 30)], unknown=[3]))

    def test_github_source_needs_both_ends(self):
        r = result([pr(1, "09:00", [verdict("F", log="10:00"), verdict("F", "10:10"), verdict("F", "10:20"),
                                    verdict("P", log="10:30")])])
        self.assertEqual([v[2] for v in r["formal"]["done"]], ["log", "github", "log"])


class Merge(unittest.TestCase):
    def test_batch_counts_every_pr_and_one_operation(self):
        r = result([pr(n, "09:00", [verdict("P", "10:20")], "10:30", "#9") for n in (1, 2, 3)])
        self.assertEqual((r["landed"], r["operations"]), (3, 1))
        self.assertEqual([v[1] for v in r["merge"]["done"]], [10, 10, 10])

    def test_user_wait_is_split_from_the_rest(self):
        waits = [wait("10:10", "10:20"), wait("10:20", "10:25", "missed"), wait("10:40", None)]
        r = result([pr(1, "09:00", [verdict("P", "10:00")], "10:30"), pr(2, "09:00", [verdict("P", "10:30")])], waits=waits)
        self.assertEqual(r["merge"]["done"][0][2], {"user": 10, "missed": 5, "その他": 15})
        self.assertEqual(r["merge"]["open"][0][2], {"user": 20, "missed": 0, "その他": 10})

    def test_only_the_pass_in_force_counts(self):
        r = result([pr(1, "09:00", [verdict("P", "10:00"), verdict("V", "10:10"), verdict("P", "10:20")], "10:30"),
                    pr(2, "09:00", [verdict("P", "10:00"), verdict("F", "10:10")]),
                    pr(3, "09:00", [verdict("F", "10:10")], "10:30"), pr(4, "09:00", [verdict("P")], "10:30")])
        self.assertEqual([v[:2] for v in r["merge"]["done"]], [(1, 10)])
        self.assertEqual((r["merge"]["open"], r["merge"]["unknown"]), ([], [3, 4]))

    def test_rejected_proposal_is_not_waiting_to_merge(self):
        r = result([pr(1, "09:00", [verdict("P", "10:00")], rejected="10:30"),
                    pr(2, "09:00", [verdict("P", "10:00")], rejected="11:30"),
                    pr(3, "09:00", [verdict("P", "10:00"), verdict("P", "10:40")], rejected="10:30"),
                    pr(4, "09:00", [verdict("P")], rejected="10:30")])
        self.assertEqual([v[:2] for v in r["merge"]["open"]], [(2, 60), (3, 20)])
        self.assertEqual((r["merge"]["rejected"], r["merge"]["unknown"]), ([1, 4], []))
        self.assertEqual(r["backlog_end"]["count"], 4)

    def test_window_edges_count_once(self):
        prs = [pr(1, "09:00", [verdict("P", "09:30")], "10:00"), pr(2, "09:00", [verdict("P", "09:30")], "11:00")]
        self.assertEqual([result(prs, begin=a, end=b)["landed"] for a, b in (("09:00", "10:00"), ("10:00", "11:00"))], [0, 1])

    def test_backlog(self):
        r = result([pr(1, "09:00"), pr(2, "09:30", landed="10:30"), pr(3, "09:40", closed="10:10"), pr(4, "10:50")])
        self.assertEqual([(r[k]["count"], r[k]["oldest"], r[k]["max"]) for k in ("backlog_begin", "backlog_end")],
                         [(3, 1, 60), (2, 1, 120)])


class Checks(unittest.TestCase):
    def test_only_the_same_workflow_and_tree_is_a_repeat(self):
        runs = [run(1, "t", "09:50", "09:55"), run(2, "t", "10:00", "10:05"), run(3, "u", "10:00", "10:05"),
                run(4, "t", "10:00", "10:05", workflow="regression"), run(5, "t", "10:10", "10:12", event="push"),
                run(6, None, "10:10", "10:12"), run(7, None, "10:20", "10:22")]
        c = result([], runs)["checks"]
        self.assertEqual((c["runs"], c["minutes"], c["unknown"]), (6, 21, 2))
        self.assertEqual((c["repeat_pr"], c["after_merge"]), ([5], [2]))

    def test_cancelled_run_is_neither_a_check_nor_the_first_one(self):
        c = result([], [run(1, "t", "10:00", "10:01", conclusion="cancelled"), run(2, "t", "10:02", "10:05")])["checks"]
        self.assertEqual((c["cancelled"], c["runs"], c["repeat_pr"]), (1, 1, []))


class Saved(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records, cls.runs = m.load("records.json"), m.load("runs.json")
        cls.by = {w["name"]: m.measure(cls.records, cls.runs, w) for w in cls.records["windows"]}

    def test_population_of_the_synthetic_record(self):
        a, b = self.by["前"], self.by["後1"]
        self.assertEqual([a["minutes"], b["minutes"], self.by["後2"]["minutes"]], [60, 60, 60])
        self.assertEqual([a["landed"], b["landed"], a["created"], b["created"]], [1, 1, 2, 2])  # #3 lands exactly when 後1 ends, so it counts in 後2.
        self.assertEqual([(x["count"], x["oldest"], round(x["max"]), round(x["median"]))
                          for x in (a["backlog_begin"], a["backlog_end"], b["backlog_end"])],
                         [(2, 1, 40, 25), (3, 2, 70, 40), (3, 3, 100, 50)])

    def test_backlog_adds_up(self):
        for r in self.by.values():
            begin, end = (m.sec(r[k]) for k in ("begin", "end"))
            withdrawn = sum(p["closed"] is not None and begin <= m.sec(p["closed"]) < end for p in self.records["prs"])
            self.assertEqual(r["backlog_begin"]["count"] + r["created"] - r["landed"] - withdrawn, r["backlog_end"]["count"])

    def test_readme_shows_the_current_table(self):
        text = (m.HERE / "README.md").read_text(encoding="utf-8")
        self.assertIn(m.table(list(self.by.values()), self.records["waits"]), text)

    def test_unfinished_window_is_refused(self):
        with self.assertRaises(ValueError):
            m.measure(dict(self.records, as_of="2030-01-01T12:30:00+09:00"), self.runs, self.records["windows"][2])

    def test_records_are_consistent_and_hold_no_private_data(self):
        for p in self.records["prs"]:
            self.assertFalse(p["landed"] and p["closed"], p["n"])
            for v in p["verdicts"]:
                self.assertRegex(v["version"], r"^[0-9a-f]{40}$")
                self.assertIn(v["result"], "FPV")
        text = "".join(p.read_text(encoding="utf-8") for p in m.HERE.iterdir() if p.suffix in (".json", ".md"))
        self.assertIsNone(re.search(r"[A-Za-z]:[\\/](?!/)|/Users/|/home/|[0-9a-f]{8}-[0-9a-f]{4}-", text))


if __name__ == "__main__":
    unittest.main()
