"""合成の値だけを使う。実契約・実担当・ネットワークは使わない。"""
import unittest

from crew_backcast import EXAMPLES
from crew_forecast import TRIALS, compare, proportional

A2, B1, B2 = (EXAMPLES[k] for k in ("A2 回復200分", "B1 後続が軽い", "B2 後続が難所と査読"))


class Forecast(unittest.TestCase):
    def test_proportional_and_backcast_disagree_in_both_directions(self):
        # 手計算: 100分で使った量を残り200分へ引き伸ばすと2倍。使える量は 26-保護6=20。
        keep, switch = compare(A2, TRIALS["A2 回復200分"]), compare(B1, TRIALS["B1 後続が軽い"])
        self.assertEqual((keep["shortfall"], keep["backcast"], keep["differs"]), ({}, "可変案", True))
        self.assertEqual((switch["shortfall"], switch["backcast"], switch["differs"]),
                         ({"codex": 20}, "①基準構成", True))

    def test_proportional_does_not_see_later_stages(self):
        for used, short in ((10, {}), (11, {"codex": 2})):
            self.assertEqual([proportional(c, {"codex": used}) for c in (B1, B2)], [(short, [])] * 2)

    def test_two_contracts_with_spend_are_forecast_separately(self):
        # 手計算: Claude は 2→4 で使える 60 以内。Codex は 20→40 で使える 20 を 20 超える。
        self.assertEqual(compare(B1, {"claude": 2, "codex": 20})["shortfall"], {"codex": 20})

    def test_missing_reading_is_unconfirmed_not_filled(self):
        for observed in ([(100, "codex", None)], [(100, "codex", 26), (100, "codex", None)], []):
            case = dict(A2, observed=[row for row in A2["observed"] if row[1] != "codex"] + observed)
            got = compare(case, {"codex": 2})
            self.assertEqual((got["proportional"], got["unconfirmed"], got["differs"]), ("未確認", ["codex"], None))

    def test_result_carries_its_limits(self):
        text = " ".join(compare(A2, {})["limits"])
        for word in ("仮定", "並行版とは比べていない", "単純な規則"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
