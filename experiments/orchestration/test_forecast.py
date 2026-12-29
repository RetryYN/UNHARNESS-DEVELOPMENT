import json, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forecast as f


class Preregistration(unittest.TestCase):
    def test_rewriting_later_observations_leaves_the_sealed_forecast_unchanged(self):
        record = f.form(["w"])
        record["case"], record["inputs"], record["contracts"] = {}, {}, {}  # この試験で使わない欄
        row = dict(time=[2.0, 1.0, 3.0], count=[4.0, 3.0, 5.0], stages="欠測")
        record.update(predicted_at="2027-01-05T00:00:00+00:00", tolerance_pt=1.0, forecasts=dict.fromkeys(
            f.SCOPES, dict(deadline="2027-01-06T00:00:00+00:00", windows={"w": row})))
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "forecast.json").write_text(json.dumps(record), encoding="utf-8")
            f.seal(folder, "2027-01-05T00:01:00+00:00")
            sealed = (folder / "sealed.json").read_bytes()

            def outcome(remaining, at="2027-01-05T01:00:00+00:00"):
                lines = [dict(point=p, at=at, windows={"w": [r, None]})
                         for p, r in (("start", 9000), ("round1", remaining))]
                (folder / "observations.jsonl").write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
                return f.check(folder)

            low, high = outcome(8800), outcome(5000)
            self.assertEqual(sealed, (folder / "sealed.json").read_bytes())
            self.assertEqual(low["sha256"], high["sha256"])
            self.assertEqual([low["rows"][0]["error"]["time"], high["rows"][0]["error"]["time"]], [0.0, 38.0])
            with self.assertRaisesRegex(ValueError, "固定より前"):
                outcome(8800, at="2027-01-05T00:00:30+00:00")
            (folder / "sealed.json").write_bytes(sealed.replace(b"2.0", b"9.0", 1))
            with self.assertRaisesRegex(ValueError, "予測が変わっている"):
                outcome(8800)

    def test_recorded_rate_conditions_must_be_known_when_predicted(self):
        record = f.form([])
        record["case"], record["contracts"] = {}, {}
        record.update(predicted_at="2027-01-05T00:00:00+00:00", tolerance_pt=1.0, forecasts=dict.fromkeys(
            f.SCOPES, dict(deadline="2027-01-06T00:00:00+00:00", windows={})))
        known = int(f.when(record["predicted_at"]).timestamp() * 1000)
        rate = dict(id="c", version=1, source="s", contract="c", pool="p", kind="weekly", models=["*"],
                    routes=["plan"], multiplier="0.5", start=0, end="open", known_at=known, basis="synthetic")
        self.assertEqual(set(rate), set(record["inputs"]["rate_multiplier_and_expiry"][0]))
        record["inputs"] = dict.fromkeys(record["inputs"], "不明")

        def seal(rates):
            record["inputs"]["rate_multiplier_and_expiry"] = rates
            with TemporaryDirectory() as temp:
                (Path(temp) / "forecast.json").write_text(json.dumps(record), encoding="utf-8")
                return f.seal(Path(temp), "2027-01-05T00:01:00+00:00")

        for accepted in ([rate], [], "0.5倍、終了は未確認"):  # 最後は従来の文章での記入
            seal(accepted)
        with self.assertRaisesRegex(ValueError, "後に把握"):
            seal([dict(rate, known_at=known + 1)])
        with self.assertRaises(TypeError):
            seal([dict(basis="synthetic")])

    def test_sealing_refuses_other_types_and_reversed_deadlines(self):
        record = f.form(["w"])
        record["case"], record["inputs"], record["contracts"] = {}, {}, {}
        good = dict(time=[2.0, 1.0, 3.0], count="欠測", stages="欠測")
        record.update(predicted_at="2027-01-05T00:00:00+00:00", tolerance_pt=0, forecasts={
            name: dict(deadline=f"2027-01-0{day}T00:00:00+00:00", windows={"w": good})
            for name, day in zip(f.SCOPES, (6, 7, 8, 8))})

        def seal(**changes):
            with TemporaryDirectory() as temp:
                (Path(temp) / "forecast.json").write_text(json.dumps(record | changes), encoding="utf-8")
                return f.seal(Path(temp), "2027-01-05T00:01:00+00:00")

        def scope(name, **changes):
            return record["forecasts"] | {name: record["forecasts"][name] | changes}

        seal()
        for value in ("不明", "abc", ["a", "a", "a"], [True, False, True], [2.0, 1.0, 3.0, 4.0], {"0": 1}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "予測は"):
                seal(forecasts=scope("total", windows={"w": good | {"time": value}}))
        for tolerance in ("1", -1, True, []):
            with self.subTest(tolerance=tolerance), self.assertRaisesRegex(ValueError, "許容誤差"):
                seal(tolerance_pt=tolerance)
        for name, day in (("round1", 9), ("round3", 6), ("total", 7)):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "順序"):
                seal(forecasts=scope(name, deadline=f"2027-01-0{day}T00:00:00+00:00"))

    def test_readings_in_reverse_time_cannot_be_compared(self):
        early, late = ([9000, None], "2027-01-05T00:00:00+00:00"), ([8000, None], "2027-01-05T01:00:00+00:00")
        self.assertEqual(f.used(early, late), 10.0)
        self.assertIsNone(f.used((early[0], late[1]), (late[0], early[1])))


if __name__ == "__main__":
    unittest.main()
