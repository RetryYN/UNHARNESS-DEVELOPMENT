import json
import re
import unittest

import measure as m


def at(minute):
    return f"2026-12-28T{minute // 60:02d}:{minute % 60:02d}:00Z"


def run(begin, end, opener="進行", asked=None):
    return [at(begin), None if end is None else at(end), "実行", asked, opener]


def records(runs, messages=(), **more):
    """A 100-minute window. The lead never runs unless a test says so."""
    base = dict(window=dict(begin=at(0), end=at(100)), lead="進行", retired={}, user_waits=[], undelivered=[],
                interventions=[], spans=[], verdicts=[], lead_repairs=[], small_repairs=[], missing=[],
                returns_found=[], commits={},
                lead_said=[], runs={"進行": [], **runs}, messages=[[at(t), a, b] for t, a, b in messages])
    return base | more


def verdict(pr, version, result, minute, source="GitHub", pre=False, returned=None, by=None):
    return dict(pr=pr, version=version, result=result, at=at(minute), source=source, pre=pre,
                returned=None if returned is None else at(returned), by=by)


def event(t, state, job=None, role=None, reason=None):
    return dict(at=at(t), event=state, job=job, role=role, reason=reason)


class Dispatch(unittest.TestCase):
    def test_elapsed_union_and_lead_split(self):
        r = records({"A": [run(20, 30)], "B": [], "進行": [run(5, 15)]}, retired={"B": at(20)})
        events = [event(0, "begin"), event(0, "ready", "x"), event(10, "ready", "y"),
                  event(15, "returned", "x"), event(35, "assigned", "y", "A"), event(40, "end")]
        d = m.measure(r, events)["dispatch"]
        self.assertEqual(d["ready"], dict(n=2, total=1500, longest=1200, lead_busy=600, lead_idle=900))
        self.assertEqual(d["unknown"], 3600)

    def test_queues_reserve_only_named_workers(self):
        events = [event(0, "begin"), event(0, "ready", "x"), event(0, "assigned", "y", "A"),
                  event(2, "started", "y", "A"), event(4, "waiting", "y", "A", "lock"),
                  event(5, "waiting", "z", reason="review"), event(8, "returned", "y"), event(10, "end")]
        d = m.measure(records({"A": []}), events)["dispatch"]
        self.assertEqual(d["ready"]["total"], 120)
        self.assertEqual(d["queues"]["lock"]["total"], 240)
        self.assertEqual(d["queues"]["review"]["total"], 300)

    def test_missing_periods_and_self_resume(self):
        events = [event(0, "begin"), event(0, "ready", "x"), event(5, "end"),
                  event(7, "begin"), event(10, "end"), event(12, "begin"), event(13, "ready", "y")]
        d = m.measure(records({"A": [run(6, 7, "自分")]}), events)["dispatch"]
        self.assertEqual(d["unknown"], 92 * 60)
        self.assertEqual(d["ready"]["total"], 0)

    def test_invalid_log(self):
        for row in (event(1, "waiting", "x"), event(1, "assigned", "x", "B"), event(0, "ready", "x")):
            with self.assertRaises(ValueError):
                m.measure(records({"A": []}), [event(1, "begin"), row])

    def test_only_closed_periods_name_a_reason(self):
        events = [event(0, "begin"), event(1, "waiting", "x", reason="quota"), event(5, "end"), event(7, "begin"),
                  event(8, "waiting", "x", reason="ci"), event(9, "waiting", "y", reason="lock")]
        d = m.measure(records({"A": []}), events)["dispatch"]
        self.assertEqual({k: (q["n"], q["total"]) for k, q in d["queues"].items()},
                         {"lock": (0, 0), "quota": (1, 240), "review": (0, 0)})
        self.assertEqual((d["unknown"], d["ready"]["total"]), (95 * 60, 0))
        self.assertIsNone(m.measure(records({"A": []}), events[3:])["dispatch"]["queues"])

    def test_blank_reason_is_no_reason(self):
        for reason in (None, "", " ", "\t\n", "\u3000"):
            for close in ([event(5, "end")], []):
                with self.subTest(reason=reason, closed=bool(close)), self.assertRaisesRegex(ValueError, "待ちの理由"):
                    m.measure(records({"A": []}), [event(0, "begin"), event(1, "waiting", "x", reason=reason), *close])

    def test_spaces_around_a_reason_do_not_split_it(self):
        for reason in (" lock", "lock ", "\u3000lock\t"):
            with self.subTest(reason=reason):
                rows = [event(0, "begin"), event(1, "waiting", "x", reason=reason),
                        event(2, "waiting", "y", reason="lock"), event(5, "end")]
                queues = m.measure(records({"A": []}), rows)["dispatch"]["queues"]
                self.assertEqual({k: (q["n"], q["total"]) for k, q in queues.items()},
                                 {"lock": (1, 240), "review": (0, 0)})
                self.assertEqual(rows[1]["reason"], reason)

    def test_synthetic_saved_window(self):
        # By hand: the lead runs 36 of 120 minutes; the roles wait 105 of 460 minutes for the lead;
        # only minutes 30 to 34 have three waiting roles, at most one running role and an idle lead.
        d = m.measure(m.load())["dispatch"]
        self.assertEqual((d["lead_pct"], d["wait_pct"]), (30.0, 22.8))
        self.assertEqual((d["quiet"]["n"], d["quiet"]["total"]), (1, 240))
        self.assertEqual((d["ready"], d["queues"], d["unknown"]), (None, None, 7200))


class Stats(unittest.TestCase):
    def test_p90_is_the_nearest_rank(self):
        self.assertEqual(m.stats(range(1, 11))["p90"], 9)
        self.assertEqual(m.stats([1, 100])["p90"], 100)

    def test_nothing_measured_is_not_zero_minutes(self):
        self.assertEqual(m.stats([]), dict(n=0, total=0, median=None, p90=None, max=None))
        self.assertEqual(m.stats([0])["median"], 0)

    def test_overlapping_spans_count_once(self):
        self.assertEqual(m.overlap(0, 10, [(2, 6), (4, 8), (9, 20)]), 7)


class Gaps(unittest.TestCase):
    def gaps(self, runs, **more):
        return [((a - m.sec(at(0))) / 60, (b - m.sec(at(0))) / 60, who)
                for a, b, who in m.gaps(records({"実装": runs}, **more), "実装")]

    def test_gap_belongs_to_whoever_opened_the_next_run(self):
        self.assertEqual(self.gaps([run(0, 10), run(30, 40), run(45, 100, "自分")]),
                         [(10, 30, "進行"), (40, 45, "自分")])

    def test_wait_open_at_the_end_stays_unfinished(self):
        self.assertEqual(self.gaps([run(0, 10)]), [(10, 100, None)])

    def test_run_still_going_is_not_idle(self):
        self.assertEqual(self.gaps([run(0, 10), run(20, None)]), [(10, 20, "進行")])

    def test_runs_outside_the_window_are_clipped(self):
        self.assertEqual(self.gaps([run(0, 40), run(60, 90), run(110, 120)],
                                   window=dict(begin=at(20), end=at(80))), [(40, 60, "進行")])

    def test_a_run_inside_another_does_not_make_a_gap(self):
        self.assertEqual(self.gaps([run(0, 50), run(10, 20), run(60, 100)]), [(50, 60, "進行")])

    def test_nothing_counts_after_the_role_was_withdrawn(self):
        self.assertEqual(self.gaps([run(0, 10), run(30, 40), run(70, 80)], retired={"実装": at(50)}),
                         [(10, 30, "進行"), (40, 50, None)])


class Waits(unittest.TestCase):
    def test_only_the_leads_message_ends_a_wait_for_the_lead(self):
        r = m.measure(records({"実装": [run(0, 10), run(30, 40, "自分"), run(50, 60, "査読"), run(66, 100)]}))
        self.assertEqual(r["waits"], dict(n=1, total=6, median=6, p90=6, max=6))
        self.assertEqual(set(r["roles"]["実装"]["idle"]), {"自分で再開", "他の担当の連絡", "進行の連絡"})

    def test_rate_compares_inside_with_outside(self):
        r = m.measure(records({"実装": [run(0, 10), run(30, 100)], "進行": [run(20, 60)]}))
        self.assertEqual(r["rates"]["lead_busy"], dict(inside=25, outside=17))
        self.assertEqual(r["rates"]["user_wait"], dict(inside=None, outside=20))

    def test_long_waits_start_at_30_minutes(self):
        r = m.measure(records({"実装": [run(0, 10), run(40, 50), run(79, 100)]}))
        self.assertEqual((r["waits"]["n"], r["waits_over_30"]["n"]), (2, 1))

    def test_lead_running_is_split_by_the_length_of_the_wait(self):
        r = m.measure(records({"実装": [run(0, 10), run(14, 20), run(60, 100)], "進行": [run(10, 30)]}))
        self.assertEqual(r["lead_busy_by_length"], {"5分未満": dict(n=1, busy=100), "5〜30分": dict(n=0, busy=None),
                                                    "30分以上": dict(n=1, busy=25)})

    def test_concurrency_leaves_the_lead_out(self):
        r = records({"実装": [run(0, 50)], "査読": [run(40, 70), run(45, 60)], "進行": [run(0, 100)]})
        self.assertEqual(m.concurrency(r), {0: 30, 1: 60, 2: 10})

    def test_time_the_lead_spent_coding_lists_who_waited(self):
        span = dict(name="修正", begin=at(20), end=at(40), source="T3")
        r = m.measure(records({"実装": [run(0, 10), run(30, 100)], "査読": [run(0, 100)]}, spans=[span]))
        self.assertEqual(r["held"], {"修正": dict(minutes=20, waiting={"実装": 10})})


class Assignments(unittest.TestCase):
    def one(self, messages):
        r = records({"実装": [run(0, 10), run(20, 30), run(50, 100)]}, messages)
        return m.assignments(r, [("実装", m.sec(at(30)), m.sec(at(50)))])

    def test_counts_from_the_last_report_of_that_run(self):
        self.assertEqual(self.one([(5, "実装", "進行"), (22, "実装", "進行"), (28, "実装", "進行")])["done"]["max"], 22)

    def test_a_report_from_an_earlier_run_is_not_borrowed(self):
        r = self.one([(5, "実装", "進行")])
        self.assertEqual((r["done"]["n"], r["without_report"]), (0, 1))

    def test_a_report_taken_in_after_the_run_is_counted_apart(self):
        r = self.one([(22, "実装", "進行"), (34, "実装", "進行")])
        self.assertEqual((r["done"]["n"], r["without_report"]), (0, 0))
        self.assertEqual((r["late"]["max"], r["behind"]["max"]), (20, 4))

    def test_a_message_to_another_role_is_not_a_report(self):
        self.assertEqual(self.one([(28, "実装", "査読")])["without_report"], 1)


class Receipts(unittest.TestCase):
    def test_next_action_is_a_word_or_a_message(self):
        r = m.receipts(records({}, [(10, "実装", "進行"), (12, "進行", "査読"), (20, "実装", "進行")], lead_said=[at(25)]))
        self.assertEqual((r["reaction"]["n"], r["reaction"]["total"], r["pending"]), (2, 7, 0))

    def test_unanswered_report_is_pending(self):
        self.assertEqual(m.receipts(records({}, [(10, "実装", "進行")]))["pending"], 1)

    def test_lost_report_stays_out_of_the_distribution(self):
        lost = dict(role="査読", what="合格", done=at(10), noticed=at(40), source="T3")
        r = m.receipts(records({}, undelivered=[lost]))
        self.assertEqual((r["reaction"]["n"], r["undelivered"]), (0, {"合格": 30}))

    def test_queue_uses_only_runs_with_a_request_time(self):
        r = m.receipts(records({"進行": [run(5, 6, asked=at(3)), run(8, 9)]}))
        self.assertEqual((r["queue"]["n"], r["queue"]["max"]), (1, 2))


class Verdicts(unittest.TestCase):
    def test_withdrawn_pass_and_early_check_are_not_sent_back(self):
        r = m.rework(records({}, verdicts=[verdict(1, "a", "F", 1), verdict(1, "b", "F", 2, "T3"),
                                           verdict(1, "c", "F", 3, pre=True), verdict(1, "d", "V", 4)]))
        self.assertEqual(r["prs"], {"#1": 2})
        self.assertEqual(r["by"], {"差戻し": {"GitHub": 1, "T3": 1}, "事前の指摘": {"GitHub": 1},
                                   "合格の取消し": {"GitHub": 1}})

    def test_posting_delay_needs_both_times(self):
        r = m.rework(records({}, verdicts=[verdict(1, "a", "F", 9, returned=4), verdict(1, "b", "P", 20)]))
        self.assertEqual((r["posted"]["n"], r["posted"]["max"]), (1, 5))

    def test_repair_ends_at_the_next_version_of_the_same_pr(self):
        r = m.repairs(records({}, lead_repairs=[[1, "a"]], small_repairs=[1], verdicts=[
            verdict(1, "a", "F", 0), verdict(1, "a", "F", 5), verdict(2, "x", "F", 6),
            verdict(1, "b", "P", 10), verdict(2, "y", "P", 36), verdict(3, "z", "F", 50)]))
        self.assertEqual((r["lead"]["max"], r["lead"]["n"]), (10, 2))
        self.assertEqual((r["others"]["max"], r["pending"], r["small"]), (30, 1, {"#1": 5}))


class RepairStart(unittest.TestCase):
    def repair(self, report, runs=(), **more):
        return m.repairs(records({"査読": list(runs)}, lead_repairs=[[1, "a"]], small_repairs=[1], verdicts=[
            verdict(1, "a", "F", 30, **report), verdict(1, "b", "P", 40)], **more))

    def test_starts_at_the_report_and_not_at_its_posting(self):
        self.assertEqual(self.repair(dict(returned=12, by="査読"))["small"], {"#1": 28})
        found = [dict(pr=1, version="a", returned=at(12), by="査読")]
        self.assertEqual(self.repair({}, returns_found=found)["small"], {"#1": 28})

    def test_a_report_was_sent_no_later_than_its_run_ended(self):
        runs = [run(0, 9), run(20, 25)]
        self.assertEqual(self.repair(dict(returned=12, by="査読"), runs)["small"], {"#1": 31})
        self.assertEqual(self.repair(dict(returned=22, by="査読"), runs)["small"], {"#1": 18})

    def test_posting_after_the_repair_is_unclear_without_a_report(self):
        r = self.repair({}, commits=dict(b=at(30)))
        self.assertEqual((r["lead"]["n"], r["unclear"], r["small"]), (0, dict(lead=1, others=0), {}))
        r = self.repair({}, commits=dict(b=at(31)))
        self.assertEqual((r["lead"]["max"], r["unclear"]["lead"], r["from_posting"]), (10, 0, 1))
        r = self.repair(dict(returned=12, by="査読"), commits=dict(b=at(20)))
        self.assertEqual((r["lead"]["max"], r["unclear"]["lead"]), (28, 0))


class SavedRecords(unittest.TestCase):
    def setUp(self):
        self.text = (m.HERE / "records.json").read_text(encoding="utf-8")
        self.records = json.loads(self.text)

    def test_no_conversation_ids_or_personal_paths(self):
        for pattern in (r"mcp:", r"t3-thread", r"[A-Za-z]:[\\/](?!/)", r"/Users/", r"[0-9a-f]{8}-[0-9a-f]{4}-", r"@"):
            self.assertIsNone(re.search(pattern, self.text), pattern)

    def test_every_name_is_a_known_role(self):
        roles = set(self.records["roles"])
        self.assertEqual(set(self.records["runs"]), roles)
        self.assertLessEqual({x for _, a, b in self.records["messages"] for x in (a, b)}, roles)
        openers = {r[4] for rows in self.records["runs"].values() for r in rows}
        self.assertLessEqual(openers, roles | {"自分", "利用者", "定期"})

    def test_times_run_forward(self):
        for role, rows in self.records["runs"].items():
            for begin, end, *_ in rows:
                self.assertTrue(end is None or m.sec(begin) <= m.sec(end), (role, begin))
        for v in self.records["verdicts"]:
            self.assertTrue(v["returned"] is None or m.sec(v["returned"]) <= m.sec(v["at"]), v["version"])

    def test_every_repair_by_the_lead_is_a_recorded_verdict(self):
        sent_back = {(v["pr"], v["version"][:7]) for v in self.records["verdicts"] if v["result"] == "F"}
        self.assertLessEqual({tuple(x) for x in self.records["lead_repairs"]}, sent_back)

    def test_every_added_report_is_a_recorded_message(self):
        messages = {tuple(x) for x in self.records["messages"]}
        posted = {(v["pr"], v["version"][:7]): v["at"] for v in self.records["verdicts"]
                  if v["result"] == "F" and not v["returned"]}
        for x in self.records["returns_found"]:
            self.assertIn((x["returned"], x["by"], self.records["lead"]), messages)
            self.assertLessEqual(m.sec(x["returned"]), m.sec(posted[x["pr"], x["version"]]))

    def test_every_wait_is_counted_once(self):
        r = m.measure(self.records)
        a = r["assignments"]
        self.assertEqual(a["done"]["n"] + a["late"]["n"] + a["without_report"], r["waits"]["n"])

    def test_idle_and_busy_fill_the_whole_time(self):
        for role, x in m.measure(self.records)["roles"].items():
            self.assertAlmostEqual(x["busy"] + sum(s["total"] for s in x["idle"].values()), x["span"], delta=0.4, msg=role)


if __name__ == "__main__":
    unittest.main()
