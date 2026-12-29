import unittest

from real import convert, summary

AT = "2026-01-01T00:{:02}:00+09:00".format
RECORDS = dict(window=dict(begin=AT(0), end=AT(30)), lead="L", runs={"L": [[AT(20), AT(21), "", None, "L"]], "w": []})
JOBS = [dict(at=AT(0), event="begin"), dict(at=AT(0), event="ready", job="J", role=None, reason="不明")]
TIMER = "+独立した定期照合"


class RealRecordsTest(unittest.TestCase):
    def test_missing_fields_are_counted_not_filled(self):
        rows, missing = convert(RECORDS, JOBS)
        self.assertEqual(dict(missing), {("ready", k): 1 for k in ("goal", "version", "generation")})
        self.assertEqual([sorted(r) for r in rows], [["at", "id", "kind", "request"]])  # No key, reason or period.
        found = summary(rows, 30)[TIMER]
        self.assertEqual((found["不明"], found.get("検出")), (1, None))

    def test_fields_the_rules_read_are_kept(self):
        event = dict(at=AT(1), event="hold", request="J", by="人", releases="x", seq=2, reason="不明")
        row = convert(RECORDS, [event])[0][0]
        self.assertEqual((row["request"], row["by"], row["releases"], row["seq"], "reason" in row), ("J", "人", "x", 2, False))

    def test_closed_period_and_running_workers(self):
        closed = JOBS + [dict(at=AT(30), event="end")]
        self.assertIn("begin", [r["kind"] for r in convert(RECORDS, closed)[0]])
        self.assertEqual(summary(convert(RECORDS, JOBS, True)[0], 30)[TIMER]["検出"], 1)
        busy = dict(RECORDS, runs={"L": [], "w": [[AT(0), None, "", None, "L"]]})
        self.assertEqual(summary(convert(busy, JOBS, True)[0], 30)[TIMER], {"通知なし": 1, "最初の通知分": None})
