"""合成の値だけを使う。実契約・実担当・ネットワークは使わない。"""
import copy
import unittest

from crew_backcast import (EXAMPLES, START, answer, backcast, balances, candidates, choices, example,
                           fixed, rank, replay, step)

A1, A2, B1, B2 = EXAMPLES.values()


class Backcast(unittest.TestCase):
    def test_matches_best_of_all_candidates(self):
        for name, case in EXAMPLES.items():
            with self.subTest(name):
                bal, current = balances(case), fixed(case)["①基準構成"]
                every = {(lead, tuple(p)): rank(replay(case, bal, lead, p), (lead, p) == current)
                         for lead, p in candidates(case)}
                lead, picks, _ = backcast(case, bal)
                self.assertEqual(every[lead, tuple(picks)], min(every.values()))

    def test_hand_computed_small_example(self):
        # ①の手計算（仮定値）: 時刻 (30+10)+(40+10)=90分。Codex は作成 8+5=13 で残り 26-13=13、
        # Claude は指揮 2+2=4 と査読 5+5=10 で残り 70-14=56。保護6を除くため Codex は19が下限。
        lead, picks, got = backcast(B1, balances(B1))
        self.assertEqual((lead, picks), ("claude", [("codex", "claude")] * 2))
        self.assertEqual((got["verdict"], got["reached"], got["minutes"]), ("成立", 2, 90))
        state = START
        for stage in ("design", "impl1"):
            state = step(B1, balances(B1), state, stage, "claude", ("codex", "claude"))
        self.assertEqual((state[0], dict(state[2])), (90, {"claude": (0, 4, 10), "codex": (0, 13, 0)}))
        for left, verdict in ((19, "成立"), (18, "不成立")):
            case = copy.deepcopy(B1)
            case["observed"][1] = (100, "codex", left)
            self.assertEqual(replay(case, balances(case), *fixed(case)["①基準構成"])["verdict"], verdict)

    def test_one_input_changes_per_pair(self):
        self.assertEqual(dict(A1, contracts=None), dict(A2, contracts=None))
        self.assertEqual(A1["contracts"]["codex"] | dict(reset=200), A2["contracts"]["codex"])
        self.assertEqual(dict(B1, stages=None), dict(B2, stages=None))
        self.assertEqual([answer(c)["recommended"] for c in (A1, A2, B1, B2)],
                         ["①基準構成", "可変案", "①基準構成", "可変案"])

    def test_switching_conditions_are_boundaries(self):
        current, limit = fixed(A2)["①基準構成"], answer(A2)["switch_if"]
        for later, stays in ((0, True), (1, False)):
            case = example(limit["stay_if_reset_within"] + later, (12, True), (9, False))
            self.assertEqual(backcast(case, balances(case))[:2] == current, stays)
        for short, verdict in ((1, "不成立"), (0, "成立")):
            case = copy.deepcopy(A2)
            case["observed"][1] = (100, "codex", 26 + limit["extra_points"] - short)
            self.assertEqual(replay(case, balances(case), *current)["verdict"], verdict)

    def test_protected_review_is_counted_once_and_percentages_are_not_added(self):
        bal = balances(A2)
        self.assertEqual(bal["codex"][0], (20, 26))  # 残り26のうち査読の保護6
        state = (*START[:2], (("codex", (0, 12, 0)),), *START[3:])
        spec = A2["stages"]["design"]
        fits = step(A2, bal, state, "design", "claude", ("codex", "claude"))  # 12+8=20
        self.assertIsNone(fits[6])
        review = step(A2, bal, fits, "design", "claude", ("claude", "codex"))  # 査読5は保護分内
        self.assertEqual((review[3], dict(review[2])["codex"]), (False, (0, 20, spec["review"])))
        rich = copy.deepcopy(A2)
        rich["observed"] = [(100, "claude", 900), (100, "codex", 26), (100, "ag", 900)]
        self.assertEqual(replay(rich, balances(rich), *fixed(rich)["①基準構成"])["short"], ("codex", "impl2"))

    def test_shared_contract_sums_lead_and_workers(self):
        state = step(B1, balances(B1), START, "design", "codex", ("codex", "claude"))
        self.assertEqual(dict(state[2])["codex"], (0, 8 + 6, 0))  # 作成8と指揮(引継ぎ込み)6を同じ枠へ

    def test_review_needs_another_family(self):
        case = copy.deepcopy(A2)
        case["contracts"]["ag"]["family"] = "claude"
        self.assertNotIn(("claude", "ag"), choices(case, "design"))
        self.assertNotIn(("claude", "ag"), [p for _, picks in candidates(case) for p in picks])
        self.assertEqual(replay(case, balances(case), *fixed(case)["④マギ式"])["reached"], 0)

    def test_scheduled_recovery_is_not_full_quota(self):
        for after, verdict in ((None, "未確認"), (3, "不成立")):
            case = copy.deepcopy(A1)
            case["contracts"]["codex"]["after"] = after
            self.assertEqual(replay(case, balances(case), *fixed(case)["①基準構成"])["verdict"], verdict)
            self.assertEqual(answer(case)["result"]["verdict"], "成立")

    def test_old_week_usage_is_not_carried_over(self):
        case = copy.deepcopy(A1)  # 回復後は作業22。旧週の8を持ち越すと 8+12+9 で足りなくなる
        case["contracts"]["codex"]["after"] = 28
        self.assertEqual(replay(case, balances(case), *fixed(case)["①基準構成"])["verdict"], "条件付き成立")

    def test_future_observations_do_not_change_the_answer(self):
        case = copy.deepcopy(A2)
        case["observed"] += [(101, "codex", 100), (400, "claude", 0)]
        self.assertEqual(answer(case), answer(A2))

    def test_missing_future_observation_is_not_read(self):
        case = copy.deepcopy(A2)
        case["observed"].append((150, "codex", None))
        self.assertEqual(answer(case), answer(A2))

    def test_missing_current_observation_is_unconfirmed(self):
        for observed in ([(100, "codex", None)], [(100, "codex", 26), (100, "codex", None)]):
            case = copy.deepcopy(A2)
            case["observed"][1:2] = observed
            got = answer(case)
            self.assertEqual(got["fixed"]["①基準構成"]["verdict"], "未確認")
            self.assertIsNone(got["switch_if"]["extra_points"])

    def test_answer_carries_its_limits(self):
        text = " ".join(answer(B1)["limits"])
        for word in ("直列", "指揮", "仮定"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
