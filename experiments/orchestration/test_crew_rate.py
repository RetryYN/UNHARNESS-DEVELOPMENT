"""合成の値だけを使う。実契約・実担当・ネットワークは使わない。"""
import copy
from dataclasses import replace
import unittest

from crew_backcast import NOW
from crew_parallel import CREWS, PARAMS
from crew_rate import EXAMPLES, FREE_HANDOFF, MIN, evaluate, example, recommend, table

PLAN = dict.fromkeys("acb", ("codex", "claude"))
ONE_POINT = {n: dict(v, switch_pt=1) for n, v in PARAMS.items()}


def hand(codex=8, switch=NOW + 100):
    """手計算の例。通常量 6+4+2=12pt。現状は a だけが切替前で、b の 2pt は前倒しできる。"""
    return example(switch, codex, ("a", "design", [], 6, 40, NOW), ("c", "impl", ["a"], 4, 40, NOW + 100),
                   ("b", "design", [], 2, 10, NOW + 200))


class Rate(unittest.TestCase):
    def state(self, case, advanced=(), params=PARAMS):
        return evaluate(case, "①基準構成", PLAN, list(advanced), params)["verdict"]

    def test_hand_computed_nine_eight_nine(self):
        moved = hand()
        moved["tasks"]["c"]["holder"] = "claude"  # 切替後の c で交代費 1pt
        for case, advanced, total in ((hand(), "", 9), (hand(), "b", 8), (moved, "b", 9)):
            for left, expected in ((total, "fits"), (total - 1, "short")):
                case["observed"][1] = (NOW, "codex", left)
                self.assertEqual(self.state(case, advanced, ONE_POINT), expected, (advanced, total, left))

    def test_boundary_and_unconfirmed_are_not_success(self):
        # b は 150〜170 分。ちょうど 170 は切替前、169 は内訳が無いので 1〜2pt の幅になる。
        for switch, expected in ((NOW + 71, "fits"), (NOW + 70, "fits"), (NOW + 69, "unknown")):
            self.assertEqual(self.state(hand(switch=switch), "b"), expected, switch)
        self.assertEqual(self.state(hand(codex=None), "b"), "unknown")
        changed = hand()
        changed["contracts"]["codex"]["cap"] = 200
        self.assertEqual(self.state(changed, "b"), "hold")

    def test_dependency_is_kept_when_advancing(self):
        got = evaluate(hand(), "①基準構成", PLAN, ["c"])
        self.assertNotIn("b", got["before_switch"])
        self.assertEqual(got["verdict"], "unknown")  # c は a の検収後の170分開始で切替200をまたぎ、幅になる

    def test_recommendation_changes_across_the_switch_with_same_quota(self):
        before, after = (EXAMPLES[k] for k in list(EXAMPLES)[:2])
        self.assertEqual(before["observed"], after["observed"])
        self.assertEqual([recommend(before)["crew"], recommend(after)["crew"]], ["③指揮専任型", "④マギ式"])
        self.assertEqual([r["result"]["verdict"] for r in table(after)],
                         ["short", "fits", "short", "fits", "fits"])
        self.assertEqual({r["result"]["verdict"] for r in table(before)}, {"fits"})

    def test_handoff_cost_keeps_the_current_crew(self):
        case = EXAMPLES["例2 交代費込み"]
        self.assertEqual(recommend(case)["crew"], "①基準構成")
        self.assertNotEqual(recommend(case, FREE_HANDOFF)["crew"], "①基準構成")

    def test_later_known_condition_does_not_change_the_first_forecast(self):
        case = EXAMPLES["例1 切替後(1倍)"]
        campaign = case["conditions"][0]
        later = replace(campaign, version=2, end=999 * MIN, known_at=(NOW + 1) * MIN)
        self.assertEqual(recommend(dict(case, conditions=[campaign, later])), recommend(case))

    def test_unknown_or_open_end_does_not_move_the_displayed_switch(self):
        case = EXAMPLES["例1 切替前(0.5倍が続く)"]
        campaign = case["conditions"][0]
        early = replace(campaign, version=2, end=(NOW + 50) * MIN, known_at=(NOW + 1) * MIN)  # 後で判明する早期終了
        other = replace(campaign, id="api-only", routes=("api",), end="open")  # 終了未定。この利用には掛からない
        for added in (early, other):
            self.assertEqual(table(dict(case, conditions=[campaign, added])), table(case), added.id)

    def test_irrelevant_conditions_do_not_move_the_table_or_recommendation(self):
        case = EXAMPLES["例1 切替前(0.5倍が続く)"]
        campaign = case["conditions"][0]
        other = replace(campaign, id="other", end=(NOW + 50) * MIN)
        for change in (dict(source="x"), dict(contract="x"), dict(pool="x"), dict(kind="short"),
                       dict(models=("x",)), dict(routes=("api",)),
                       dict(end=(NOW - 1) * MIN),  # 終わった条件
                       dict(source="claude", pool="claude", multiplier="1")):  # 倍率が変わらない条件（重なると保留になる）
            added = dict(case, conditions=[campaign, replace(other, **change)])
            self.assertEqual(table(added), table(case), change)
            self.assertEqual(recommend(added), recommend(case), change)

    def test_each_contract_keeps_its_own_switch_time(self):
        case = hand()
        codex = case["conditions"][0]
        claude = replace(codex, id="claude", source="claude", pool="claude", end=(NOW + 500) * MIN)
        one = evaluate(case, "①基準構成", PLAN, [])
        two = evaluate(dict(case, conditions=[codex, claude]), "①基準構成", PLAN, [])
        self.assertEqual(set(one["keep_after_switch"]), {"claude", "codex"})  # 切替の無い契約は最初の切替で区切る
        self.assertEqual(two["keep_after_switch"], {"codex": one["keep_after_switch"]["codex"]})
        self.assertEqual(two["before_switch"], one["before_switch"])  # どの切替よりも前に始まる工程

    def test_switch_is_compared_in_milliseconds_as_charge_does(self):
        campaign = hand()["conditions"][0]  # c は切替の時刻ちょうどに始まる
        after, before = (["a"], {"codex": 4, "claude": 6}), (["a", "c"], {"claude": 4})
        for shift, expected in ((-1, after), (0, after), (1, before)):
            got = evaluate(dict(hand(), conditions=[replace(campaign, end=campaign.end + shift)]),
                           "①基準構成", PLAN, [])
            self.assertEqual((got["before_switch"], got["keep_after_switch"]), expected, shift)

    def test_crews_without_a_usable_plan_are_reported_not_raised(self):
        case = copy.deepcopy(EXAMPLES["例1 切替前(0.5倍が続く)"])
        for task in case["tasks"].values():
            task["contributors"] = (("claude", "claude"), ("ag", "gemini"), ("codex", "gpt"))
        self.assertEqual(recommend(case)["result"]["verdict"], "未成立")
        self.assertEqual([(r["crew"], r["result"]["verdict"]) for r in table(case)],
                         [(crew, "未成立") for crew in CREWS])

    def test_stopped_command_is_not_recommended(self):
        case = copy.deepcopy(EXAMPLES["例1 切替前(0.5倍が続く)"])
        case["contracts"]["claude"]["stopped"] = True  # ①と可変案の指揮、④の合議が Claude を使う
        got = recommend(case)
        self.assertEqual((got["crew"], got["result"]["verdict"]), (None, "未成立"))

    def test_shared_weekly_pool_is_counted_once(self):
        # 手計算: Codex は 3+1+4=8pt。Claude の査読と指揮は切替前の b と a が各1pt、c が各2ptで 8pt。
        for pool, left, expected in ((None, 15, "fits"), ("codex", 16, "fits"), ("codex", 15, "short")):
            case = hand(codex=left)
            if pool:
                case["contracts"]["claude"]["pool"] = pool
            self.assertEqual(self.state(case, "b"), expected, (pool, left))


if __name__ == "__main__":
    unittest.main()
