"""合成の値だけを使う。実契約・実担当・ネットワークは使わない。"""
import copy
import unittest

from crew_backcast import balances
from crew_parallel import CREWS, EXAMPLES, FOUR, backcast, boundary, exhaustive, options, report, simulate, example

CASES = {crew: example(*left) for crew, (left, _) in EXAMPLES.items()}


class Parallel(unittest.TestCase):
    def test_backcast_matches_best_of_all_candidates(self):
        for name, case in CASES.items():
            with self.subTest(name):
                every = list(exhaustive(case))
                self.assertEqual(backcast(case)[0], min(x[0] for x in every))
                self.assertEqual(backcast(case, crews=FOUR)[0], min(x[0] for x in every if x[1] in FOUR))

    def test_each_crew_has_a_winning_and_losing_case_and_boundary(self):
        # 各例の最良が1編成ずつ異なるので、どの編成にも有利な例1つと不利な例3つがある。
        self.assertEqual([backcast(c, crews=FOUR)[1] for c in CASES.values()], FOUR)
        got = [boundary(CASES[crew], crew, key) for crew, (_, key) in EXAMPLES.items()]
        self.assertEqual(got, [(11, "④マギ式"), (5, "①基準構成"), (10, "①基準構成"), (12, "③指揮専任型")])
        self.assertEqual(report(CASES["②指揮交代型"])["recommended"]["crew"], "可変案")

    def test_workers_hold_one_task_and_work_in_parallel(self):
        case = example(70, 70, 40)  # 枠が足りる例で、編成ごとに確かめる
        for name in CREWS:
            _, crew, plan = backcast(case, crews=[name])
            log = simulate(case, balances(case), crew, plan)["log"]
            for a in log:
                self.assertFalse([b for b in log if b != a and b[2] == a[2] and a[0] < b[1] and b[0] < a[1]])
            self.assertTrue([1 for a in log for b in log if a[2] != b[2] and a[0] < b[1] and b[0] < a[1]], name)

    def test_shared_contract_is_counted_once_by_hand(self):
        # ③の手計算: Claude は作成 8+14+交代4=26。Codex は指揮 4×2+引継ぎ4=12 と査読 5+5=10 で 22。
        # 時刻は 割当2+作成30+交代10+査読20=62、続けて 2+50+20 で 134分。
        plan = dict(design=("claude", "codex"), impl=("claude", "codex"),
                    light=("ag", "claude"), review_prep=("ag", "claude"))
        for codex, expected in ((22, ("成立", 2, 134)), (21, ("未確認", 1, 62))):
            case = example(36, codex, 8)
            got = simulate(case, balances(case), "③指揮専任型", plan)
            self.assertEqual((got["verdict"], got["reached"], got["minutes"]), expected)

    def test_side_work_does_not_take_the_quota_kept_for_the_main_line(self):
        case = example(70, 36, 40)  # 査読の反例。交代費を残し忘れると本線の2件目が始められない
        plan = dict(design=("claude", "codex"), impl=("codex", "claude"),
                    light=("ag", "claude"), review_prep=("ag", "claude"))
        got = simulate(case, balances(case), "③指揮専任型", plan)
        self.assertEqual((got["verdict"], got["reached"]), ("成立", 2))

    def test_adding_side_work_never_changes_the_main_line(self):
        # 全候補を確かめる。短い期限(150分)は、担当をふさぐと本線が間に合わなくなる例。
        cases = [*CASES.values(), example(70, 36, 40), dict(example(20, 35, 8), deadline=150),
                 dict(example(41, 21, 30), deadline=150)]
        for case in cases:
            bal, alone = balances(case), dict(case, tasks={k: case["tasks"][k] for k in ("design", "impl")})
            for _, crew, plan in exhaustive(case):
                got, base = (simulate(c, bal, crew, plan) for c in (case, alone))
                self.assertEqual((got["reached"], got["minutes"]), (base["reached"], base["minutes"]), (crew, plan))

    def test_review_needs_another_family(self):
        case = copy.deepcopy(CASES["④マギ式"])
        case["contracts"]["ag"]["family"] = "claude"
        for crew in CREWS:
            self.assertNotIn(("claude", "ag"), options(case, crew, "design"))


if __name__ == "__main__":
    unittest.main()
