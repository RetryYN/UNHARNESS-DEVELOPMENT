"""合成例の動作確認だけ。精度の実績ではない。"""
import json, sys, unittest
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forecast as f
from rate_periods import Condition
import score as s

T = s.ms("2027-01-04T00:00:00+00:00")
HALF = Condition("c", 1, "s", "c", "p", "weekly", ("*",), ("plan",), "0.5", 0, T, 0, "synthetic")
EXTRA = dict(
    windows={"w": dict(source="s", contract="c", pool="p", kind="weekly", metric="公式表示")},
    uses={"total": {"w": [dict(op=o, amount=6, at=at, source="s", contract="c", pool="p", model="m", route="plan")
                          for o, at in (("a", T - 1), ("b", T))]}},
    exhaust={"w": dict(time="なし", known=T)}, reach=dict(w=dict(known=3)), handover=dict(w=dict(known="欠測")))


def at(clock, day=3):
    return f"2027-01-0{day}T{clock}:00+00:00"


class Scoring(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        record = f.form(["w"])
        record["case"], record["contracts"] = {}, {}
        record["inputs"] = dict.fromkeys(record["inputs"], "不明") | {s.RATES: [asdict(HALF)]}
        row = dict(time=[12, 11, 13], count="欠測", stages="欠測")
        record.update(predicted_at=at("22:00"), tolerance_pt=1, forecasts=dict.fromkeys(
            f.SCOPES, dict(deadline=at("02:00", 4), windows={"w": row})))
        (self.folder / "forecast.json").write_text(json.dumps(record), encoding="utf-8")
        f.seal(self.folder, at("22:01"))
        s.freeze(self.folder, EXTRA, at("22:02"))

    def run_score(self, end=1100, later=(), **options):
        reads = (("start", 2000, at("22:00")), ("round1", 1700, at("23:00")), ("round2", 1400, at("01:00", 4)),
                 ("round3", end, at("02:00", 4)), ("end", end, at("02:00", 4)))
        text = "\n".join(json.dumps(dict(point=p, at=when, windows={"w": [r, None]}))
                         for p, r, when in reads if r is not None)
        (self.folder / "observations.jsonl").write_text(text, encoding="utf-8")
        rows = s.score(self.folder, "初回", later, **options)
        return rows, {(r["measure"], r["method"], r["scope"]): r for r in rows}

    def reseal(self, rates, extra=EXTRA):
        record = json.loads((self.folder / "forecast.json").read_text(encoding="utf-8"))
        record["inputs"][s.RATES] = rates
        for name in ("sealed.json", "contrasts.json"):
            (self.folder / name).unlink()
        (self.folder / "forecast.json").write_text(json.dumps(record), encoding="utf-8")
        f.seal(self.folder, at("22:01"))
        s.freeze(self.folder, extra, at("22:02"))

    def contrast(self, rates, **use):
        uses = [EXTRA["uses"]["total"]["w"][0] | use]
        self.reseal(rates, EXTRA | dict(uses={"total": {"w": uses}}))
        return s.load(self.folder / "contrasts.json")["record"]["values"]["total"]["w"]

    def test_range_hold_and_unknown_are_not_turned_into_a_point(self):
        self.assertEqual([None, 3, 6], self.contrast([asdict(HALF)], until=T + 1)["known"])
        overlap = [asdict(HALF), asdict(HALF) | dict(id="d")]
        self.assertEqual(dict(fixed="保留", known="保留"), self.contrast(overlap))
        self.assertEqual(dict(fixed="欠測", known="欠測"), self.contrast("不明"))

    def test_four_contrasts_and_outcomes_with_denominators(self):
        rows, got = self.run_score(outcome=dict(reach=dict(w=2)))
        self.assertEqual([-3, None, 3, 0], [got["used", m, "total"]["error"] for m in ("time", "count", "fixed", "known")])
        self.assertEqual(["前", "跨ぎ", "後", "全期間"], [got["used", "known", x]["phase"] for x in f.SCOPES])
        self.assertEqual("予定どおりの変更", got["used", "known", "total"]["change"])
        self.assertTrue(got["exhaust", "known", "total"]["false_alarm"])
        self.assertEqual((-1, True), (got["reach", "known", "total"]["error"], got["handover", "known", "total"]["missing"]))
        total = s.summarize(rows)["used", "初回", "予定どおりの変更", "全期間", "w", "公式表示", "count"]
        self.assertEqual((1, 1, 0, None), tuple(total[k] for k in ("total", "missing", "errors", "mean_abs_error")))
        self.assertTrue(self.run_score(end=0)[1]["exhaust", "time", "total"]["miss"])

    def test_declared_limit_change_is_left_out_and_the_limit_is_always_stated(self):
        rows, got = self.run_score()
        self.assertEqual((-3, False, 0), (got["used", "time", "total"]["error"], got["used", "time", "total"]["incomparable"],
                                          sum(r["incomparable"] for r in rows)))
        self.assertTrue(all("検知していない" in x["limit"] for x in [*rows, *s.summarize(rows).values()]))
        rows, got = self.run_score(cap_changes={("c", "w"): [(T, "synthetic notice")]})
        for key in (("used", "time", "total"), ("used", "known", "round2"), ("exhaust", "known", "total")):
            self.assertEqual((True, None, None, False, ("synthetic notice",)), tuple(
                got[key][k] for k in ("incomparable", "error", "actual", "false_alarm", "cap_change")))
        self.assertFalse(got["used", "known", "round1"]["incomparable"] or got["used", "known", "round3"]["incomparable"])
        total = s.summarize(rows)["used", "初回", "予定どおりの変更", "全期間", "w", "公式表示", "known"]
        self.assertEqual((1, 1, 0, 0), tuple(total[k] for k in ("total", "incomparable", "missing", "errors")))
        got = self.run_score(cap_changes={("c", "w"): [(T - 3_600_000, "at the round1 reading")]})[1]
        self.assertEqual([True, False], [got["used", "known", x]["incomparable"] for x in ("round1", "round2")])
        for wrong in ({("x", "w"): [(T, "n")]}, {("c", "w"): [(T, "")]}):
            with self.assertRaisesRegex(ValueError, "上限変更の申告"):
                self.run_score(cap_changes=wrong)

    def test_first_zero_reading_is_chosen_by_time_not_by_line_order(self):
        path = self.folder / "observations.jsonl"
        reads = [("start", 2000, at("22:00")), ("round2", 0, at("01:00", 4)), ("end", 0, at("03:00", 4))]
        lines = [json.dumps(dict(point=p, at=when, windows={"w": [r, None]})) for p, r, when in reads]
        results = []
        for order in (lines, lines[::-1]):
            path.write_text("\n".join(order), encoding="utf-8")
            results.append(s.score(self.folder, "初回"))
        self.assertEqual(results[0], results[1])
        self.assertEqual({s.ms(at("01:00", 4))}, {r["actual"] for r in results[1] if r["measure"] == "exhaust"})

    def kinds(self, **options):
        return [(r["change"], r["phase"]) for r in self.run_score(**options)[0]]

    def test_conditions_that_do_not_apply_to_the_uses_change_neither_kind_nor_phase(self):
        base, switch = self.kinds(), T - 5_400_000  # 当てはまれば round1 が切替をまたぐ時刻
        for change in (dict(routes=("api",)), dict(models=("x",))):
            other = replace(HALF, id="other", end=switch, **change)
            self.assertEqual(base, self.kinds(later=(other,)), change)
            self.reseal([asdict(HALF), asdict(other)])
            self.assertEqual(base, self.kinds(), change)
            self.reseal([asdict(HALF)])
        # 版が変わっても、この利用への掛かり方が同じなら予測後の変更にしない。外れたら変更にする
        later = replace(HALF, version=2, known_at=T - 1)
        self.assertEqual(base, self.kinds(later=(replace(later, models=("m",)),)))
        self.assertEqual({"予測後の変更"}, {k for k, _ in self.kinds(later=(replace(later, routes=("api",)),))})

    def test_a_same_content_condition_under_another_id_is_a_change(self):
        uses, window = [s.Use(**u) for u in EXTRA["uses"]["total"]["w"]], EXTRA["windows"]["w"]
        second = replace(HALF, id="second", known_at=T)  # 併用が不明になり、計上は保留に変わる
        self.assertEqual("予測後の変更", s.change_kind(window, uses, [HALF], [second], T - 100, T + 100)[0])
        self.assertEqual("予定どおりの変更", s.change_kind(window, uses, [HALF, replace(second, known_at=0)], [], T - 100, T + 100)[0])
        self.assertEqual({"予測後の変更"}, {k for k, _ in self.kinds(later=(second,))})

    def test_missing_reading_stays_missing(self):
        rows, got = self.run_score(end=None)
        for key in (("used", "known", "total"), ("exhaust", "known", "total")):
            self.assertEqual((True, None, False), tuple(got[key][k] for k in ("missing", "error", "false_alarm")))

    def test_later_results_and_conditions_do_not_change_what_was_fixed(self):
        files = [self.folder / n for n in ("sealed.json", "contrasts.json")]
        before = [p.read_bytes() for p in files]
        first = self.run_score()[0]
        later = (Condition(**asdict(HALF) | dict(version=2, end=T + 1, known_at=T - 1)),)
        second = self.run_score(end=200, later=later)[0]
        self.assertEqual([r["predicted"] for r in first], [r["predicted"] for r in second])
        self.assertEqual({"予測後の変更"}, {r["change"] for r in second})
        self.assertEqual(before, [p.read_bytes() for p in files])
        window = EXTRA["windows"]["w"]
        uses = [s.Use(**u) for u in EXTRA["uses"]["total"]["w"]]
        self.assertEqual(("変更なし", []), s.change_kind(window, uses, [], [], T - 1, T + 1))
        self.assertEqual(("条件不明", []), s.change_kind(window, [], [HALF], [], T - 1, T + 1))
        with self.assertRaises(FileExistsError):
            s.freeze(self.folder, EXTRA, at("22:03"))
        files[1].write_bytes(before[1].replace(b"9.0", b"8.0"))
        with self.assertRaisesRegex(ValueError, "変わっている"):
            self.run_score()

    def test_contrasts_fixed_after_an_observation_are_rejected(self):
        (self.folder / "contrasts.json").unlink()
        s.freeze(self.folder, EXTRA, at("23:30"))
        with self.assertRaisesRegex(ValueError, "対照の固定より前"):
            self.run_score()


if __name__ == "__main__":
    unittest.main()
