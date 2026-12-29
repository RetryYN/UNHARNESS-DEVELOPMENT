"""合成の静的対照（pr_merge.json）と、同時撤去・循環・失効の小例。時間は仮定。"""
import unittest
from pathlib import Path

from order import cycles, established, load, run, survey

ROWS = load([Path(__file__).with_name("pr_merge.json")])
NOW = set(ROWS) - {"cli-direct-import"}
SWITCH = ("add", "cli-direct-import")
DROP = ("remove", "gate-reexport")
FILES = [("review-merge-gate", "run-pr-merge")]
MINUTES = {SWITCH: 30, DROP: 10}  # 仮定


def fixed_tasks(events):
    """対照: 仕事と時間を固定し、並べ替えた後の状態だけを採点する。"""
    return sum(MINUTES[e] for e in events), run(ROWS, NOW, events)["endpoint"]


def row(ident, part, guarantee, needs=(), **extra):
    return dict(ROWS["gate-judge"], id=ident, part=part, guarantee=guarantee, needs=list(needs),
                removal="removable", used_by=[], frees=[], **extra)


class OrderTest(unittest.TestCase):
    def test_four_static_states(self):
        cases = [([], True, FILES), ([DROP], False, []), ([SWITCH], True, FILES), ([SWITCH, DROP], True, [])]
        for events, callable_, mutual in cases:
            present = run(ROWS, NOW, events)["present"]
            self.assertEqual(("pr-merge-cli" in established(ROWS, present), cycles(ROWS, present)),
                             (callable_, mutual), events)

    def test_difference_from_fixed_tasks(self):
        bad, good = [DROP, SWITCH], [SWITCH, DROP]
        self.assertEqual(fixed_tasks(bad), fixed_tasks(good))  # 40分・成立で区別できない
        self.assertTrue(run(ROWS, NOW, bad)["first"].startswith("保証の喪失: CLIがrunPrMergeを呼べる"))
        self.assertEqual(run(ROWS, NOW, bad)["steps"][1]["broken"], [])  # 後で戻っても最初の欠落は残る
        self.assertEqual(run(ROWS, NOW, bad)["endpoint"], "成立")
        result = run(ROWS, NOW, good)
        self.assertEqual((result["verdict"], result["first"]), ("保留", None))  # 外部の利用者は未確認
        self.assertIn("3ファイル外", result["held"][0])

    def test_no_difference_when_order_keeps_everything(self):
        self.assertEqual((run(ROWS, NOW, [SWITCH])["verdict"], fixed_tasks([SWITCH])[1]), ("成立", "成立"))

    def test_alternatives_are_not_both_removable(self):
        rows = {r["id"]: r for r in (row("a", "a", "検査"), row("b", "b", "検査"), row("c", "c", "記録"))}
        report = survey(rows, set(rows))
        self.assertEqual([pair[:2] for pair in report["pairs"]], [("a", "b")])
        self.assertTrue(run(rows, set(rows), [("remove", "a"), ("remove", "b")])["first"].startswith("保証の喪失: 検査"))

    def test_circular_needs_and_unknown_are_not_established(self):
        rows = {r["id"]: r for r in (row("a", "a", "A", [["b"]]), row("b", "b", "B", [["a"]]),
                                     row("u", "u", "U", basis="unknown"), row("e", "e", "E", [["ext:ci"]]))}
        self.assertEqual(established(rows, set(rows)), set())
        self.assertEqual(survey(rows, set(rows))["cycles"], [("a", "b")])
        self.assertEqual(established(rows, set(rows), {"ext:ci"}), {"e"})
        self.assertIn("条件不足", run(rows, set(), [("add", "a")])["first"])

    def test_lapse_cascades_and_switch_releases_consumer(self):
        rows = {r["id"]: r for r in (row("base", "base", "基盤"), row("top", "top", "上位", [["base"]], restore="手で確認"))}
        lapsed = run(rows, set(rows), [("lapse", "base")])["steps"][0]
        self.assertEqual((len(lapsed["broken"]), len(lapsed["restore"])), (2, 2))
        rows = {"old": row("old", "old", "窓口") | {"used_by": ["旧GUI"]}, "new": row("new", "new", "窓口")}
        self.assertEqual(run(rows, set(rows), [("remove", "old")])["first"], "利用先が未切替: 旧GUI -> old")
        self.assertIsNone(run(rows, set(rows), [("switch", "old", "旧GUI"), ("remove", "old")])["first"])

    def test_switching_an_unidentified_consumer_stays_on_hold(self):
        unknown = ROWS[DROP[1]]["used_by"][1]
        self.assertEqual(run(ROWS, NOW, [SWITCH, ("switch", DROP[1], unknown), DROP])["verdict"], "保留")
        rows = {"u": row("u", "u", "U", basis="unknown") | {"used_by": ["旧GUI"]}}  # 成立未確認の行にも利用先はある
        self.assertEqual(run(rows, {"u"}, [("remove", "u")])["first"], "利用先が未切替: 旧GUI -> u")

    def test_guarantee_is_compared_per_version_and_entry(self):
        for other in (dict(version="other"), dict(entry="different")):
            rows = {"a": row("a", "a", "G"), "b": row("b", "b", "G") | other}
            self.assertEqual(run(rows, set(rows), [("remove", "a")])["verdict"], "不成立", other)
            self.assertEqual(survey(rows, set(rows))["pairs"], [])

    def test_switch_history_is_carried_and_each_step_reports_changes(self):
        rows = {"old": row("old", "old", "G") | {"used_by": ["GUI"]},
                "new": row("new", "new", "G") | {"frees": ["old"], "enables": ["画面を整理"]}}
        result = run(rows, {"old"}, [("add", "new"), ("switch", "old", "GUI")])
        added, switched = result["steps"]
        self.assertEqual((added["opened"], added["freed"]), (["画面を整理"], []))
        self.assertEqual(switched["freed"], ["old"])
        self.assertEqual(survey(rows, result["present"], switched=result["switched"])["removable"], ["old"])
        again = run(rows, result["present"], [("remove", "old")], switched=result["switched"])
        self.assertEqual(again["verdict"], "成立")

    def test_lapse_reports_followers_that_stop(self):
        rows = {"base": row("base", "base", "基盤"), "top": row("top", "top", "上位", [["base"]], enables=["配布"]),
                "next": row("next", "next", "次", [["top"]])}
        lapsed = run(rows, {"base", "top"}, [("lapse", "base")])["steps"][0]
        self.assertEqual(lapsed["closed"], ["next", "top", "配布"])

    def test_dependence_on_assumed_rows_is_shown(self):
        result = run(ROWS, NOW, [SWITCH, DROP])
        self.assertEqual(result["assumed"], ["cli-direct-import"])
        self.assertEqual(result["steps"][0]["assumed"], ["cli-direct-import"])
        self.assertEqual(survey(ROWS, result["present"])["assumed"], ["cli-direct-import"])
        self.assertEqual(run(ROWS, NOW, [])["assumed"], [])

    def test_needs_are_all_within_a_group_and_any_between_groups(self):
        rows = {i: row(i, i, i) for i in "abc"} | {"t": row("t", "t", "T", [["a", "b"], ["c"]])}
        for present, ok in (("a", False), ("b", False), ("ab", True), ("c", True), ("ac", True)):
            self.assertEqual("t" in established(rows, set(present) | {"t"}), ok, present)

    def test_removing_or_switching_what_does_not_exist_fails_first(self):
        rows = {"base": row("base", "base", "基盤"), "win": row("win", "win", "窓口", [["base"]]),
                "u": row("u", "u", "U", basis="unknown")}
        for present, event in (({"base"}, ("remove", "win")), ({"base"}, ("switch", "win", "GUI")),
                               ({"win"}, ("remove", "win"))):  # 無い、または条件が欠けて成立していない
            result = run(rows, present, [event, ("add", "win")])
            self.assertEqual((result["verdict"], result["first"]), ("不成立", "対象が成立していない: win"), event)
        unsure = run(rows, {"u"}, [("remove", "u")])  # 成立未確認は、無いとは断定しない
        self.assertEqual((unsure["verdict"], unsure["held"]), ("保留", ["対象の成立が未確認: u"]))

    def test_unobserved_external_condition_is_held_not_rejected(self):
        rows = {"a": row("a", "a", "A", [["ext:event"]]), "b": row("b", "b", "B", [["ext:event", "gone"]]),
                "gone": row("gone", "gone", "C")}
        for event in (("remove", "a"), ("switch", "a", "GUI")):
            result = run(rows, {"a"}, [event])
            self.assertEqual((result["verdict"], result["held"]), ("保留", ["対象の成立が未確認: a"]), event)
        self.assertEqual(run(rows, {"b"}, [("remove", "b")])["first"], "対象が成立していない: b")  # 行も欠ける

    def test_a_switch_that_did_not_hold_is_not_carried_over(self):
        def make(**old):
            return {"old": row("old", "old", "G") | {"used_by": ["GUI"]} | old, "new": row("new", "new", "G")}
        cases = (("保留", make(needs=[["ext:x"]]), {"old", "new"}),      # 外部条件が未観測
                 ("保留", make(basis="unknown"), {"old", "new"}),        # 根拠が未確認
                 ("不成立", make(), {"new"}))                            # 対象が無い
        for verdict, rows, present in cases:
            first = run(rows, present, [("switch", "old", "GUI")])
            self.assertEqual((first["verdict"], first["switched"]), (verdict, set()))
            later = run(rows, first["present"] | {"old"}, [("remove", "old")], {"ext:x"}, first["switched"])
            self.assertNotEqual(later["verdict"], "成立", verdict)

    def test_an_operation_that_cannot_happen_leaves_the_state(self):
        rows = {"a": row("a", "a", "A", [["ext:x"]]), "k": row("k", "k", "K") | {"removal": "keep"},
                "u": row("u", "u", "U", basis="unknown"), "b": row("b", "b", "B", [["a"]])}
        for present, event in ((set(), ("add", "a")), (set(), ("add", "b")), ({"k"}, ("remove", "k")),
                               ({"u"}, ("remove", "u")), ({"b"}, ("remove", "b"))):
            result = run(rows, present, [event])
            self.assertNotEqual(result["verdict"], "成立", event)
            self.assertEqual(result["present"], present, event)
        self.assertEqual(run(rows, {"k"}, [("lapse", "k")])["present"], set())  # 失効は起きた事実

    def test_a_later_segment_does_not_erase_an_earlier_failure(self):
        sole = {"a": row("a", "a", "G"), "z": row("z", "z", "Z")}
        both = {"old": row("old", "old", "G"), "new": row("new", "new", "G"), "z": row("z", "z", "Z")}
        for user, rows, present, verdict in (("", sole, {"a"}, "不成立"), ("GUI", both, {"old", "new"}, "不成立"),
                                             ("unknown:GUI", both, {"old", "new"}, "保留")):
            target = "a" if rows is sole else "old"
            rows = dict(rows, **{target: rows[target] | {"used_by": [user] if user else []}})
            head = run(rows, present, [("remove", target)])
            alone = run(rows, head["present"], [("add", "z")], switched=head["switched"])
            self.assertEqual((head["verdict"], alone["verdict"]), (verdict, "成立"))  # 区間だけの判定
            joined = run(rows, head["present"], [("add", "z")], switched=head["switched"], prior=head)
            self.assertEqual((joined["verdict"], joined["first"], joined["held"]),
                             (verdict, head["first"], head["held"]))

    def test_survey_of_current_state(self):
        report = survey(ROWS, NOW)
        self.assertEqual((report["ready"], report["removable"]), (["cli-direct-import"], []))


if __name__ == "__main__":
    unittest.main()
