import unittest

from replay import CONDITIONS, judge, load, replay

CASES = load()
ONE, TWO, THREE = "1 未割当", "2 片方だけ回答", "3 収束担当なし"
TARGET = {ONE: ("未割当", "J"), TWO: ("未回答", "B"), THREE: ("収束担当なし", "P")}


def told(rows, condition=None):
    """Notices under a condition. Without one, what holds at the end: an earlier notice cannot show a closing."""
    seen = replay(rows, condition) if condition else judge(rows, 30)
    return [(f["status"], f["sign"], f["key"][1]) for f in seen]


def row(name, kind, at=1, **extra):
    base = dict(id=f"t-{kind}-{at}", at=at, kind=kind, goal="g1", request=TARGET[name][1], version="v1", generation=2)
    return {**base, **extra}


class ReplayTest(unittest.TestCase):
    def test_each_condition_with_and_without_patrol(self):
        expected = {ONE: ((1, 0), (1, 0), (1, 1)), TWO: ((1, 0), (1, 1), (1, 1)), THREE: ((0, 0), (1, 1), (1, 1))}
        for name, counts in expected.items():
            stopped = [r for r in CASES[name] if r["kind"] != "patrol"]
            for condition, pair in zip(CONDITIONS, counts):
                for rows, count in zip((CASES[name], stopped), pair):
                    self.assertEqual(told(rows, condition), [("検出", *TARGET[name])] * count, (name, condition))
        for name in CASES.keys() - TARGET:
            self.assertEqual([told(CASES[name], c) for c in CONDITIONS], [[], [], []], name)

    def test_what_holds_and_what_does_not(self):
        for name in TARGET:
            for kind, extra in (("handling", {}), ("hold", dict(by="人", generation=1)),
                                ("hold", dict(reason="依存", resume="完了"))):
                self.assertEqual(told(CASES[name] + [row(name, kind, **extra)]), [], (name, extra))
            for kind, extra in (("handling", dict(generation=1)), ("handling", dict(version="v0")),
                                ("handling", dict(goal="g0")), ("hold", dict(reason="CI", resume="完了", generation=1))):
                self.assertIn(("検出", *TARGET[name]), told(CASES[name] + [row(name, kind, **extra)]), (name, extra))
            released, human = row(name, "hold", reason="CI", resume="完了"), row(name, "hold", by="人")
            lift = row(name, "release", 2, releases="t-hold-1")
            self.assertIn(("検出", *TARGET[name]), told(CASES[name] + [released, lift]), name)
            self.assertEqual(told(CASES[name] + [human, lift]), [("不明", "記録", TARGET[name][1])], name)

    def test_late_old_records_do_not_resolve(self):
        for name, kind, extra in ((ONE, "assigned", dict(role="実装A")), (TWO, "reply", dict(to="実装B", closes=["B"])),
                                  (THREE, "owner", {}), (THREE, "verdict", dict(result="合格"))):
            late = row(name, kind, 15, generation=1, **extra)
            self.assertIn(("検出", *TARGET[name]), told(CASES[name] + [late]), kind)
            self.assertNotIn(("検出", *TARGET[name]), told(CASES[name] + [dict(late, generation=2)]), kind)
        stale = [row(THREE, "verdict", 15, version="v0", result="合格")]  # Current generation, older version.
        self.assertIn(("検出", *TARGET[THREE]), told(CASES[THREE] + stale))
        again, old = row(TWO, "request", 15, generation=3, to="実装B"), row(TWO, "reply", 20, to="実装B", closes=["B"])
        self.assertEqual([f["key"][3] for f in judge(CASES[TWO] + [again, old], 30)], [3])

    def test_missing_records_are_unknown(self):
        status = lambda rows: {f["status"] for f in judge(rows, 30)}
        unseen = [r for r in CASES[ONE] if r["kind"] != "begin"] + [row(ONE, "assigned", role="実装A")]
        self.assertEqual(told(unseen), [])  # A recorded assignment needs no observed period.
        for name, kind in ((ONE, "begin"), (THREE, "request")):
            self.assertEqual(status([r for r in CASES[name] if r["kind"] != kind]), {"不明"}, kind)
        partial = row(TWO, "reply", to="実装B", closes=["B"], generation=None, request="A")
        for name, broken in ((ONE, row(ONE, "hold")), (TWO, row(TWO, "reply", to="実装B")), (TWO, partial),
                             (THREE, row(THREE, "owner", generation=None)), (THREE, dict(CASES[THREE][-1], result="合格"))):
            self.assertEqual(status(CASES[name] + [broken]), {"不明"}, broken)

    def test_duplicates_order_and_one_notice(self):
        for name, rows in CASES.items():
            again = rows[::-1] + [r for r in rows if r["kind"] != "patrol"]
            for condition in CONDITIONS:
                self.assertEqual(replay(again, condition), replay(rows, condition), name)
        self.assertEqual(told([r for r in CASES[THREE] if r["id"] != "c4"] + [CASES[THREE][-2]]), [])
        notice = replay(CASES[THREE], CONDITIONS[-1])[0]
        shown = notice["key"], notice["evidence"], bool(notice["next"] and notice["recheck"])
        self.assertEqual(shown, (["g1", "P", "v1", 2], ["c3", "c4"], True))

    def test_review_release_and_reply_must_be_valid(self):
        state = lambda rows: {(f["status"], f["key"][1]) for f in judge(rows, 30)}
        stop, lift = row(ONE, "hold", by="人"), row(ONE, "release", 2, by="人", releases="t-hold-1")
        for wrong in (dict(generation=1), dict(goal="g0")):
            unpointed = {k: v for k, v in lift.items() if k != "releases"} | wrong
            for release in (unpointed, lift | wrong, lift | dict(releases="other"), lift | dict(by="進行")):
                self.assertEqual(state(CASES[ONE] + [stop, release]), {("不明", "J")}, release)
        self.assertEqual(state(CASES[ONE] + [stop, lift]), {("検出", "J")})
        self.assertEqual(state(CASES[ONE] + [stop, lift | dict(at=0)]), {("不明", "J")})  # Recorded before the stop.
        wait = row(ONE, "hold", reason="CI", resume="完了")
        self.assertEqual(state(CASES[ONE] + [wait, lift | dict(version="v0")]), {("不明", "J")})  # Another version.
        for broken in (dict(request=None, closes=["B"]), dict(closes="B")):
            self.assertEqual(state(CASES[TWO] + [row(TWO, "reply", to="実装B", **broken)]), {("不明", "B")}, broken)
        early = row(TWO, "reply", -1, to="実装B", closes=["B"])
        self.assertEqual(state(CASES[TWO] + [early]), {("検出", "B")})

    def test_review_same_time_is_unknown_without_sequence(self):
        state = lambda rows: {(f["status"], f["key"][1]) for f in judge(rows, 30)}
        stop, lift = row(ONE, "hold", reason="CI", resume="完了"), row(ONE, "release", releases="t-hold-1")
        for first in ("0", "z"):  # The result must not follow the order of record IDs.
            taken, passed = row(ONE, "assigned", 0, role="実装A", id=first), row(THREE, "verdict", 12, result="合格", id=first)
            self.assertEqual(state(CASES[ONE] + [taken]), {("不明", "J")}, first)
            self.assertEqual(state(CASES[ONE] + [stop | dict(id=first), lift | dict(releases=first)]), {("不明", "J")})
            self.assertEqual(state(CASES[THREE] + [passed]), {("不明", "P")}, first)
        ready = [r | dict(seq=1) if r["kind"] == "ready" else r for r in CASES[ONE]]
        taken = row(ONE, "assigned", 0, role="実装A")
        self.assertEqual(state(ready + [taken | dict(seq=2)]), set())
        self.assertEqual(state(ready + [taken | dict(seq=0)]), {("検出", "J")})
        self.assertEqual(state(ready + [taken | dict(seq=1)]), {("不明", "J")})  # The same number orders nothing.
        self.assertEqual(state(CASES[ONE] + [stop | dict(seq=1), lift | dict(seq=2)]), {("検出", "J")})
        backs = [r | dict(seq=1) if r["kind"] == "verdict" else r for r in CASES[THREE]]
        self.assertEqual(state(backs + [row(THREE, "verdict", 12, result="合格", seq=2)]), set())

    def test_review_unknown_is_not_hidden(self):
        state = lambda rows: {(f["status"], f["key"][1]) for f in judge(rows, 30)}
        partial = row(TWO, "reply", to="実装B", closes=["B"], generation=None)
        for cover in (row(TWO, "hold", by="人"), row(TWO, "handling")):
            self.assertEqual(state(CASES[TWO] + [cover, partial]), {("不明", "B")}, cover["kind"])
            self.assertEqual(state(CASES[TWO] + [cover, cover | dict(at=2)]), {("不明", "B")}, "clash")
        for twice in (dict(version="v2"), dict(to="別")):  # Two definitions at the same time.
            again = [r | twice | dict(id="again") for r in CASES[TWO] if r["id"] == "b2"]
            self.assertEqual({status for status, name in state(CASES[TWO] + again) if name == "B"}, {"不明"}, twice)
        other = CASES[THREE][-1] | dict(request="Q")  # The same record ID for another request.
        for rows in (CASES[THREE] + [other], [other] + CASES[THREE]):
            self.assertEqual(state(rows), {("不明", "P"), ("不明", "Q")})

    def test_order_matters_only_where_it_changes_the_outcome(self):
        state = lambda rows: {(f["status"], f["key"][1]) for f in judge(rows, 30)}
        old = [row(THREE, "hold", reason="CI", resume="完了", version="v0"),
               row(THREE, "release", 2, releases="t-hold-1", version="v0")]
        self.assertEqual(state(CASES[THREE] + old), {("検出", "P")})  # A closed stop of an older version.
        passed = row(THREE, "verdict", 12, version="v0", result="合格")
        self.assertEqual(state(CASES[THREE] + [passed]), {("検出", "P")})
        resent = row(TWO, "request", 9, request="A", to="実装B", id="resent")  # Sent again after its reply.
        self.assertEqual(state(CASES[TWO] + [resent]), {("検出", "B")})
        for first in ("0", "z"):  # Another job's order decides whether its worker is free.
            held = [row(ONE, kind, 3, request="K", role="実装A", id=f"{first}-{kind}") for kind in ("assigned", "returned")]
            self.assertEqual({s for s, name in state(CASES[ONE] + held) if name == "J"}, {"不明"}, first)
        same = [row(ONE, kind, 3, role="実装A") for kind in ("assigned", "started")]
        self.assertEqual(state(CASES[ONE] + same), set())  # Either order leaves the worker bound.
