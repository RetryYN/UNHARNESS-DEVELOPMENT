"""合成の値だけを使う。実契約・実担当・ネットワークは使わない。"""
import copy
import unittest

from crew_backcast import balances
from crew_parallel import example, report
from crew_reviewers import actual_reviewers, forecast, simulated_reviewers

CLAUDE, GEMINI, GPT = ("claude", "claude"), ("ag", "gemini"), ("codex", "gpt")


def job(contributors=(), left=None, **contracts):
    """実装1件。left は残量の差し替え、contracts は契約ごとの属性の差し替え。"""
    case = copy.deepcopy(example(70, 70, 40))
    case["tasks"]["impl"]["contributors"] = contributors
    for name, values in contracts.items():
        case["contracts"][name].update(values)
    case["observed"] = [(at, n, (left or {}).get(n, v)) for at, n, v in case["observed"]]
    return case


# 条件: (入力, Codex が著者の時に引き受けられる査読の契約)
CASES = {
    "単著": (job(), {"claude", "ag"}),
    "共著2系列 Claude": (job((CLAUDE,)), {"ag"}),
    "共著2系列 Gemini": (job((GEMINI,)), {"claude"}),
    "共著3系列": (job((CLAUDE, GEMINI, GPT)), set()),
    "AGの実系列がClaude": (job((CLAUDE,), ag=dict(family="claude")), set()),
    "AGに2つの実行経路": (job((CLAUDE,), ag=dict(family="claude", routes=["claude", "gemini"])), {"ag"}),
    "同じ週次枠を共有": (job(left={"codex": 18}, codex=dict(review=0), claude=dict(pool="codex")), {"ag"}),
    "未知の関与者": (job(None), set()),
    "AGの系列が不明": (job(ag=dict(family=None)), {"claude"}),
    "査読担当の枯渇": (job(left={"claude": 3}), {"ag"}),
    "人がAGを停止・撤回": (job(ag=dict(stopped=True)), {"claude"}),
    "人が著者を停止・撤回": (job(codex=dict(stopped=True)), set()),
    "別の契約でも同じ担当": (job(claude=dict(actor="same"), codex=dict(actor="same")), {"ag"}),
    "査読の担当が不明": (job(claude=dict(actor=None)), {"ag"}),
    "著者の担当が不明": (job(codex=dict(actor=None)), set()),
    "関与者の一覧がlist": (job([CLAUDE]), set()),
    "関与者の一覧が空のlist": (job([]), set()),
}


class Reviewers(unittest.TestCase):
    def test_simulation_matches_actual_placement(self):
        for name, (case, expected) in CASES.items():
            with self.subTest(name):
                self.assertEqual(actual_reviewers(case, "impl", "codex")[0], expected)
                self.assertEqual(simulated_reviewers(case, "impl", "codex", balances(case)), expected)

    def test_forecast_drops_only_work_without_an_independent_reviewer(self):
        for contributors, why in (((CLAUDE, GEMINI, GPT), "reviewer"), (None, "unknown-lineage")):
            case = job()
            case["tasks"]["design"]["contributors"] = contributors
            got = forecast(case)
            self.assertEqual(got["excluded"], {"design": "独立査読者がいない: " + why, "impl": "前提の作業が査読できない"})
            self.assertEqual(got["continuing"], ["light", "review_prep"])
            self.assertEqual(set(got["plan"]), {"light", "review_prep"})
        self.assertEqual(forecast(job())["excluded"], {})

    def test_plans_never_count_an_author_family_as_reviewer(self):
        got = forecast(job((CLAUDE,)))
        self.assertEqual(got["excluded"], {})  # 固定案の査読者がいなくても、引き受けられる案で続ける
        self.assertNotEqual(got["plan"]["impl"][1], "claude")

    def test_stopped_command_or_consultation_is_not_planned(self):
        # Claude が停止: 指揮が Claude の①と可変案、合議が要る④は使えず、②③は作成か査読が組めない。
        got = forecast(job(claude=dict(stopped=True)))
        self.assertEqual((got["verdict"], got["crew"], got["plan"]), ("未成立", None, None))
        self.assertEqual(got["excluded"], {})  # 査読者はいる。使える編成が無いことと分けて示す
        got = forecast(job(ag=dict(stopped=True)))  # AG が停止: 合議の④を外し、残る案で続ける
        self.assertEqual((got["verdict"], got["crew"]), ("成立", "可変案"))
        self.assertNotIn("ag", {name for pair in got["plan"].values() for name in pair})
        self.assertEqual(report(job(claude=dict(stopped=True)))["recommended"]["result"]["verdict"], "未成立")


if __name__ == "__main__":
    unittest.main()
