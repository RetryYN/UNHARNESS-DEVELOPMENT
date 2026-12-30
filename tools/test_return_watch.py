"""Synthetic copies, and replays of three real returns by their recorded times. No worker or network is involved."""
from copy import deepcopy
from datetime import timedelta
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from design_views import DESIGN, read
from next_work import moment
from return_watch import candidates, watch

COPY, BOOK = (DESIGN / f"examples/return-watch-{name}.json" for name in ("copy", "book"))


def at(minute):
    return f"2026-12-28T{8 + minute // 60:02d}:{minute % 60:02d}:00Z"


def run(number, end=None, state=None, **more):
    return {"run": number, "state": state or ("running" if end is None else "completed"),
            "ended": None if end is None else at(end), "reply": None, "approval": None, **more}


def without(key, one):
    return {k: v for k, v in one.items() if k != key}


def worker(*runs, taken=60):
    return {"taken": at(taken), "runs": list(runs)}


def request(key="R-1", to="a", number=1, minute=0):
    return {"id": key, "to": to, "run": number, "what": "作業", "at": at(minute)}


def receipt(number, minute, *closes, who="a"):
    return {"worker": who, "run": number, "content": at(minute), "closes": list(closes)}


def look(workers, before=None, now=60, **book):
    return watch({"workers": workers}, {"since": at(0), **book}, before, moment(at(now)))


def names(items):
    return [r["worker"] for r in items]


class Returns(unittest.TestCase):
    def test_finished_run_is_listed_until_received(self):
        one = {"a": worker(run(1, 40))}
        r = look(one, requests=[request()])
        self.assertEqual([(x["run"], x["waited"], x["news"]) for x in r["returns"]], [(1, 20, "新規")])
        self.assertEqual((r["free"], r["awaiting"][0]["state"]), ([], "返却あり・未受領"))
        r = look(one, requests=[request()], receipts=[receipt(1, 40, "R-1")])
        self.assertEqual((r["returns"], r["awaiting"], names(r["free"])), ([], [], ["a"]))

    def test_same_return_is_new_only_once_but_stays_visible(self):
        one = {"a": worker(run(1, 40))}
        second = look(one, look(one))
        self.assertEqual([x["news"] for x in second["returns"]], ["既出"])
        self.assertEqual([x["news"] for x in look(one, second)["returns"]], ["既出"])

    def test_work_that_continued_after_a_receipt_comes_back(self):
        one = {"a": worker(run(1, 50))}
        self.assertEqual(look(one, receipts=[receipt(1, 40)])["returns"][0]["content"], at(50))

    def test_run_stopped_at_an_approval_is_a_return(self):
        stopped = {"a": worker(run(1, approval=at(20)))}
        first = look(stopped)
        self.assertEqual((first["returns"][0]["kind"], first["returns"][0]["waited"]), ("approval", 40))
        self.assertEqual(look({"a": worker(run(1))}, first)["returns"], [])
        cut = look({"a": worker(run(1, 55, "interrupted"))}, first)["returns"][0]
        self.assertEqual((cut["news"], cut["at"], cut["content"]), ("変化", at(20), at(55)))

    def test_every_missed_run_is_listed_and_not_only_the_last(self):
        r = look({"a": worker(run(1, 10), run(2, 20), run(3))})
        self.assertEqual([x["run"] for x in r["returns"]], [1, 2])

    def test_return_before_the_record_began_is_left_out(self):
        self.assertEqual(look({"a": worker(run(1, 10))}, since=at(11))["returns"], [])

    def test_return_survives_a_failed_read_and_a_moved_window(self):
        first = look({"a": worker(run(1, 40))})
        for later in ({"a": None}, {"a": worker(run(2))}, {"b": worker(run(1))}):
            with self.subTest(later):
                r = look(later, first)
                self.assertEqual([(x["run"], x["news"]) for x in r["returns"]], [(1, "既出")])
                self.assertEqual([x["run"] for x in look(later, r)["returns"]], [1])

    def test_older_copy_arriving_late_changes_nothing(self):
        first = look({"a": worker(run(1, 40), run(2, 58))})
        r = look({"a": worker(run(1), taken=55)}, first)
        self.assertEqual([x["run"] for x in r["returns"]], [1, 2])
        self.assertEqual((r["unknown"], r["seen"]), ([{"worker": "a", "reason": "前回より古い写し"}], first["seen"]))

    def test_unusable_copy_changes_nothing_and_the_next_good_one_recovers(self):
        first = look({"a": worker(run(4, 30), run(5, 40))}, receipts=[receipt(4, 30)])
        for reason, bad in (("写しの時刻が今より後", worker(run(5), taken=180)),
                            ("前回より古い写し", worker(run(5), taken=59)),
                            ("実行番号が前回より戻った", worker(run(4, 30), taken=62)),
                            ("実行番号が前回より戻った", worker(taken=62)),
                            ("終わった実行が動作中に戻った", worker(run(5), taken=62)),
                            ("終わった実行が動作中に戻った", worker(run(4), run(5, 40), taken=62)),
                            ("写しの時刻より後の記録がある", worker(run(5, 63), taken=62)),
                            ("写しの時刻より後の記録がある", worker(run(5, 40, reply=at(63)), taken=62)),
                            ("写しの時刻より後の記録がある", worker(run(5, 40), run(6, approval=at(63)), taken=62)),
                            ("読めない", None)):
            with self.subTest(reason, bad=bad):
                r = look({"a": bad}, first, 65)
                self.assertEqual([(x["run"], x["news"]) for x in r["returns"]], [(5, "既出")])
                self.assertEqual((r["unknown"], r["free"], r["seen"]),
                                 ([{"worker": "a", "reason": reason}], [], first["seen"]))
                good = {"a": worker(run(5, 40), taken=70)}
                r = look(good, r, 70)
                self.assertEqual(([x["run"] for x in r["returns"]], r["unknown"]), ([5], []))
                self.assertEqual(names(look(good, r, 70, receipts=[receipt(5, 40)])["free"]), ["a"])

    def test_approval_that_was_not_read_keeps_the_stop(self):
        stopped = {"a": worker(run(1, approval=at(20)))}
        first = look(stopped)
        r = look({"a": worker(without("approval", run(1)))}, first)
        self.assertEqual(([(x["run"], x["news"]) for x in r["returns"]], names(r["unknown"])), ([(1, "既出")], ["a"]))
        self.assertEqual([x["news"] for x in look(stopped, r)["returns"]], ["既出"])

    def test_reply_that_was_not_read_does_not_change_the_return(self):
        one, got = run(1, 40, reply=at(38)), [receipt(1, 38)]
        for receipts, left in (([], [(at(38), "既出")]), (got, [])):
            r = look({"a": worker(without("reply", one))}, look({"a": worker(one)}, receipts=receipts), receipts=receipts)
            self.assertEqual(([(x["content"], x["news"]) for x in r["returns"]], names(r["unknown"])), (left, ["a"]))
        # Never read as a return, so it must not be taken as ended once it leaves the window.
        first = look({"a": worker(without("reply", one))})
        r = look({"a": worker(run(2, 50))}, first, receipts=[receipt(2, 50)])
        self.assertEqual((r["free"], r["unknown"]), ([], [{"worker": "a", "reason": "写しにない実行がある（1）"}]))

    def test_approval_that_came_back_is_not_new(self):
        first = look({"a": worker(run(1, approval=at(30)))})
        r = look({"a": worker(run(1))}, first)
        self.assertEqual([x["news"] for x in look({"a": worker(run(1, approval=at(30)))}, r)["returns"]], ["既出"])
        self.assertEqual([x["news"] for x in look({"a": worker(run(1, approval=at(50)))}, r)["returns"]], ["新規"])
        r = look({"a": worker(run(1, approval=at(20)))}, r)
        self.assertEqual((r["returns"], r["unknown"]), ([], [{"worker": "a", "reason": "承認待ちが前回より戻った"}]))

    def test_ended_run_above_a_running_one_cannot_run_again(self):
        """Received, older than the record or held back: none of these is in the list of returns."""
        held = [dict(worker="a", kind="background", reason="全試験", run=2)]
        for book in (dict(receipts=[receipt(2, 40)]), dict(since=at(41)), dict(holds=held)):
            for back in (run(2), run(2, approval=at(30))):
                with self.subTest(book=book, back=back):
                    first = look({"a": worker(run(1), run(2, 40))}, **book)
                    self.assertEqual((first["returns"], first["seen"]["a"]["ended"]), ([], [2]))
                    r = look({"a": worker(run(1), back)}, first, **book)
                    self.assertEqual((r["returns"], r["unknown"], r["seen"]),
                                     ([], [{"worker": "a", "reason": "終わった実行が動作中に戻った"}], first["seen"]))

    def test_held_return_appears_when_the_hold_ends(self):
        held, one = [dict(worker="a", kind="background", reason="全試験", run=1)], {"a": worker(run(1, 40))}
        for first, news in ((None, "新規"), (look(one), "既出")):
            for later in (one, {"a": None}, {"a": worker(run(2))}):
                with self.subTest(news=news, later=later):
                    r = look(one, first, holds=held)
                    self.assertEqual(r["returns"], [])
                    r = look(later, r)
                    self.assertEqual([(x["run"], x["news"]) for x in r["returns"]], [(1, news)])
                    self.assertEqual([x["news"] for x in look(later, r)["returns"]], ["既出"])


class Sequences(unittest.TestCase):
    """Every order of three looks at two runs, checked against a plain list of what was shown and is still owed."""
    RUNS = [[None, run(n), without("approval", run(n)), run(n, approval=at(20 + n)), run(n, 40 + n, reply=at(30 + n)),
             without("reply", run(n, 40 + n)), run(n, 40 + n, "odd")] for n in (1, 2)]
    COPIES = [None] + [worker(*(deepcopy(r) for r in pair if r)) for pair in product(*RUNS)]
    HOLD = [dict(worker="a", kind="background", reason="全試験", run=1)]
    BOOKS = [(got, dict(receipts=[receipt(n, m) for n in got for m in (20 + n, 30 + n)], holds=hold))
             for got, hold in (((), []), ((1,), []), ((2,), []), ((1, 2), []), ((), HOLD))]  # A receipt is never taken back.

    def step(self, copy, book, got, before, ended, last, owed, told):
        r = look({"a": copy}, before, **book)
        runs = {x["run"]: x for x in copy["runs"]} if copy else {}
        back = any(n in ended and x["state"] == "running" for n, x in runs.items())
        if back:
            self.assertEqual((names(r["unknown"]), r["free"]), (["a"], []))
        if copy and not back and max(runs, default=0) >= last:
            last, owed = max(runs, default=0), dict(owed)
            ended = ended | {n for n, x in runs.items() if x["state"] == "completed"}
            for n, x in runs.items():
                if x["state"] == "completed" and "reply" in x:
                    owed[n] = x["reply"]
                elif x["state"] == "running" and "approval" in x:
                    owed[n] = x["approval"]
        due = {(n, c) for n, c in owed.items() if c and n not in got
               and not (n == 1 and book["holds"] and c == at(31))}
        self.assertEqual({(x["run"], x["content"]) for x in r["returns"]}, due)
        new = {(x["run"], x["content"]) for x in r["returns"] if x["news"] == "新規"}
        self.assertFalse(new & told)
        self.assertFalse(r["free"] and (due or r["unknown"]))
        return r, ended, last, owed, told | {(x["run"], x["content"]) for x in r["returns"]}

    def test_nothing_is_lost_repeated_or_believed_after_going_back(self):
        states = [(None, frozenset(), 0, {}, frozenset(), ())]
        for depth in range(3):
            found = {}
            for before, ended, last, owed, told, had in states:
                for got, book in self.BOOKS:
                    if not set(had) <= set(got):
                        continue
                    for copy in self.COPIES:
                        try:
                            new = self.step(copy, book, got, before, ended, last, owed, told)
                        except Exception as exc:
                            raise AssertionError(f"look {depth + 1}: {copy} {book} after {before and before['seen']}") from exc
                        # Looks that left the same record behind have the same future.
                        key = json.dumps(new[0]["seen"]), new[1], new[2], json.dumps(new[3], sort_keys=True), new[4], got
                        found.setdefault(key, (*new, got))
            states = list(found.values())


class Workers(unittest.TestCase):
    done = dict(receipts=[receipt(1, 40)])

    def test_freshness_boundary_preserves_only_fresh_assignment_candidates(self):
        now = moment(at(60))
        book = dict(since=at(0), receipts=[receipt(1, 40, who=name) for name in ("a", "b")])
        task = {"id": "T-1", "title": "作業", "state": "open", "priority": 1, "registered": at(0),
                "owners": ["a", "b"]}
        board = {"workers": ["a", "b"], "tasks": [task], "observed": {}}
        for elapsed in (timedelta(seconds=601), timedelta(seconds=600, microseconds=1)):
            with self.subTest(elapsed=elapsed):
                workers = {
                    "a": dict(worker(run(1, 40)), taken=(now - elapsed).isoformat()),
                    "b": dict(worker(run(1, 40)), taken=(now - timedelta(seconds=600)).isoformat()),
                }
                result = watch({"workers": workers}, book, now=now)
                self.assertEqual((names(result["free"]), names(result["unknown"])), (["b"], ["a"]))
                self.assertEqual(candidates(result, board)["assigned"], {"b": "T-1"})

    def test_unread_old_or_partial_copies_are_unknown_and_never_free(self):
        for one in (None, worker(), worker(run(1, 40), taken=49), worker(run(1, 40), taken=61),
                    worker(run(1, 40, "odd")), worker(without("approval", run(1))),
                    worker(without("reply", run(1, 40))), worker(run(1, 40), run(3, 45))):
            with self.subTest(one):
                r = look({"a": one}, **self.done)
                self.assertEqual((r["free"], set(names(r["unknown"]))), ([], {"a"}))
        self.assertEqual(names(look({"a": worker(run(1, 40), taken=50)}, **self.done)["free"]), ["a"])

    def test_run_missing_since_the_last_look_is_unknown(self):
        first = look({"a": worker(run(1, 40))}, **self.done)
        r = look({"a": worker(run(3, 50))}, first, receipts=[receipt(1, 40), receipt(3, 50)])
        self.assertEqual(r["unknown"], [{"worker": "a", "reason": "写しにない実行がある（2）"}])
        # Nothing filled the hole, so the next look must not forget it.
        again = look({"a": worker(run(3, 50))}, r, receipts=[receipt(1, 40), receipt(3, 50)])
        self.assertEqual((again["unknown"], again["free"]), (r["unknown"], []))

    def test_running_work_that_left_the_window_is_not_forgotten(self):
        first = look({"a": worker(run(1))})
        r = look({"a": worker(run(2, 50))}, first, receipts=[receipt(2, 50)])
        self.assertEqual((r["free"], r["unknown"]), ([], [{"worker": "a", "reason": "写しにない実行がある（1）"}]))
        r = look({"a": worker(run(1, 40), run(2, 50))}, r, receipts=[receipt(2, 50)])
        self.assertEqual(([x["run"] for x in r["returns"]], r["unknown"]), ([1], []))

    def test_run_before_the_first_one_seen_is_not_taken_as_ended(self):
        got = [receipt(5, 40), receipt(6, 45)]
        first = look({"a": worker(run(5, 40), run(6, 45))}, receipts=got)
        self.assertEqual(names(first["free"]), ["a"])  # The runs before 5 are not missing.
        r = look({"a": worker(run(4, approval=at(20)), run(5, 40), run(6, 45))}, first, receipts=got)
        self.assertEqual(([(x["run"], x["news"]) for x in r["returns"]], r["unknown"]), ([(4, "新規")], []))
        r = look({"a": worker(run(4), run(5, 40), run(6))}, r, receipts=got)
        self.assertEqual(r["unknown"], [{"worker": "a", "reason": "終わった実行が動作中に戻った"}])
        r = look({"a": worker(run(3, 10), run(6, 45))}, first, receipts=got)
        self.assertEqual(r["unknown"], [{"worker": "a", "reason": "写しにない実行がある（4）"}])

    def test_run_numbers_that_went_back_are_unknown(self):
        got = [receipt(n, m) for n, m in ((1, 51), (2, 40), (3, 52), (5, 50))]
        for before, later in ((worker(run(5, 50)), worker(run(1, 51), run(3, 52))),
                              (worker(run(1), run(2, 40)), worker(run(1, 51)))):
            with self.subTest(later):
                r = look({"a": later}, look({"a": before}, receipts=got), receipts=got)
                self.assertEqual((r["free"], r["unknown"]), ([], [{"worker": "a", "reason": "実行番号が前回より戻った"}]))

    def test_return_above_a_running_one_survives_a_copy_that_went_back(self):
        first = look({"a": worker(run(1), run(2, 40))})
        r = look({"a": worker(run(1), run(2), taken=62)}, first, 65)
        self.assertEqual(([x["run"] for x in r["returns"]], r["seen"]), ([2], first["seen"]))

    def test_older_run_still_going_is_not_free(self):
        for older, reason in ((run(1), "稼働中"), (run(1, approval=at(20)), "承認待ち（受領済み）")):
            r = look({"a": worker(older, run(2, 50))}, receipts=[receipt(1, 20), receipt(2, 50)], requests=[request()])
            self.assertEqual((r["free"], r["busy"]), ([], [{"worker": "a", "reason": reason}]))
            self.assertEqual(r["awaiting"][0]["state"], "実行中")

    def test_names_missing_from_the_copy_are_shown_and_do_not_stop_the_rest(self):
        one = {"a": worker(run(1, 40))}
        for book in (dict(holds=[dict(worker="A", kind="hold", reason="理由")]), dict(requests=[request(to="A")])):
            with self.subTest(book):
                r = look(one, **book, **self.done)
                self.assertEqual((r["unknown"], names(r["free"])), ([{"worker": "A", "reason": "写しに担当がない"}], ["a"]))
                # A corrected name must not come back from the earlier result.
                self.assertEqual(look(one, r, **self.done)["unknown"], [])

    def test_reasons_to_wait_are_not_free_time(self):
        one = {"a": worker(run(1, 40))}
        for kind in ("repair", "hold"):
            r = look(one, holds=[dict(worker="a", kind=kind, reason="理由")], **self.done)
            self.assertEqual((r["free"], names(r["busy"])), ([], ["a"]))
        for number, state in ((1, "実行は終了・未完"), (2, "未着手")):
            r = look(one, requests=[request(number=number)], **self.done)
            self.assertEqual((r["free"], r["awaiting"][0]["state"]), ([], state))

    def test_background_wait_covers_its_own_run_only(self):
        holds = [dict(worker="a", kind="background", reason="全試験", run=1)]
        r = look({"a": worker(run(1, 40))}, holds=holds)
        self.assertEqual((r["returns"], r["free"], names(r["busy"])), ([], [], ["a"]))
        two = {"a": worker(run(1, 40), run(2, 50))}
        self.assertEqual([x["run"] for x in look(two, holds=holds)["returns"]], [2])
        self.assertEqual(names(look(two, holds=holds, receipts=[receipt(2, 50)])["free"]), ["a"])

    def test_only_free_workers_reach_the_existing_selection(self):
        r = look({"a": worker(run(1, 40)), "b": worker(run(1, 40)), "c": None}, **self.done)
        task = {"id": "T-1", "title": "作業", "state": "open", "priority": 1, "registered": at(0),
                "owners": ["a", "b"]}
        board = {"workers": ["a", "b", "c"], "tasks": [task], "observed": {}}
        self.assertEqual(candidates(r, board)["assigned"], {"a": "T-1"})
        self.assertEqual(candidates(r, dict(board, workers=["b", "c"], tasks=[dict(task, owners=["b"])]))["assigned"], {})
        nobody = candidates(look({"a": None}), board)
        self.assertEqual((nobody["assigned"], nobody["idle"]), ({}, []))

    def test_ambiguous_input_is_rejected(self):
        one = {"a": worker(run(1, 1))}
        for workers, book in (({}, {}), ({"a": worker(run(1, 1), run(1, 2))}, {}),
                              ({"a": worker(run(1, state="completed"))}, {}),
                              (one, dict(receipts=[receipt(1, 1, "R-9")])),
                              (one, dict(requests=[request(), request()])),
                              (one, dict(holds=[dict(worker="a", kind="background", reason="x")])),
                              ({"": None}, {}),
                              *((one, dict(holds=[dict(worker=w, kind="hold", reason="x")])) for w in ("", None, 1)),
                              *((one, dict(receipts=[receipt(1, 1, who=w)])) for w in (" ", None, 1)),
                              *((one, dict(requests=[request(to=w)])) for w in ("", None, 1)),
                              *((one, dict(requests=[dict(request(), what=w)])) for w in ("", None, 1)),
                              (one, dict(requests=[dict(request(), at=None)], receipts=[receipt(1, 1, "R-1")])),
                              (one, dict(requests=[request()], receipts=[receipt(1, 1, "R-1", who="b")]))):
            with self.subTest(workers=workers, book=book), self.assertRaises(ValueError):
                look(workers, **book)

    def test_broken_earlier_result_is_rejected(self):
        one = {"a": worker(run(2, 50))}
        good = look(one)
        entry, shown = good["seen"]["a"], good["seen"]["a"]["open"][0]
        self.assertEqual(names(look(one, good)["returns"]), ["a"])
        seen = [{}, {"": entry}, {"a": None}, {"a": {}}]
        seen += [{"a": dict(entry, **bad)} for bad in (
            dict(taken=1), dict(taken=None), dict(taken=at(61)), dict(through=True), dict(through=-1), dict(through=3),
            dict(through=None), dict(first=None), dict(first=True), dict(first=3), dict(last=True), dict(last=None),
            dict(open=None), dict(open=[1]), dict(open=[shown, shown]),
            dict(through=1), dict(ended=None), dict(ended=[True]), dict(ended=[2]), dict(through=1, ended=[2, 2]),
            dict(through=1, ended=[2, 3]), dict(through=1, ended=[2], asked=[dict(run=2, at=at(20))]), dict(asked=[1]),
            dict(asked=[dict(run=2, at=at(20))]), dict(through=1, open=[], asked=[dict(run=2, at=at(61))]),
            dict(extra=1))]
        seen += [{"a": dict(entry, open=[dict(shown, **bad)])} for bad in (
            dict(run=True), dict(run=3), dict(kind="odd"), dict(kind=[]), dict(content=None), dict(at=1), dict(extra=1),
            dict(content=at(61)), dict(at=at(61)), dict(shown=1))]
        for before in [{}, {"seen": good["seen"]}, *(dict(good, seen=x) for x in seen)]:
            for workers in (one, {"a": None}):
                with self.subTest(before=before, workers=workers), self.assertRaises(ValueError):
                    look(workers, before)


class Replay(unittest.TestCase):
    """Copies rebuilt from recorded times: what a look would have listed, not proof that time was saved."""
    def setUp(self):
        self.copy, self.book = read(COPY), read(BOOK)
        self.runs = self.copy["workers"]["査読B"]["runs"]

    def look(self, clock, before=None):
        now = f"2026-12-28T{clock}Z"
        self.copy["workers"]["査読B"]["taken"] = now
        self.last = watch(deepcopy(self.copy), self.book, before, moment(now))
        return [(r["run"], r["waited"], r["news"]) for r in self.last["returns"]]

    def test_approval_stop_of_80(self):
        self.assertEqual(self.look("07:15:00"), [(62, 3.1, "新規")])
        self.assertEqual(self.look("07:55:02", self.last), [(62, 43.2, "既出")])

    def test_final_reply_only_of_81_and_85(self):
        # The lead noticed #85 about ten minutes after its end; that time is known to the minute only.
        for number, ended, noticed, waited in ((63, "08:09:24", "08:36:10", 26.8), (64, "09:25:34", "09:35:00", 9.4)):
            with self.subTest(number):
                self.runs[:] = [dict(run=number, state="completed", ended=f"2026-12-28T{ended}Z", reply=None, approval=None)]
                self.assertEqual(self.look(noticed), [(number, waited, "新規")])


class Command(unittest.TestCase):
    def tool(self, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("return_watch.py")),
                               *map(str, args)], capture_output=True, encoding="utf-8")

    def test_example_lists_the_stop_the_free_worker_and_the_unknown(self):
        r = self.tool(COPY, BOOK, "--now", "2026-12-28T07:15:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        for line in ("未受領  [新規] 査読B 実行62  承認待ちで停止  3.1分", "返却待ち  R-80", "空き  実装C  10.0分",
                     "不明  合流1  読めない", "未測定"):
            self.assertIn(line, r.stdout)
        r = self.tool(COPY, BOOK, "--now", "2026-12-28T07:15:00Z", "--json")
        self.assertEqual(json.loads(r.stdout)["effect"], "未測定")

    def test_bad_input_is_not_shown_as_nothing_to_do(self):
        for args in ((BOOK, COPY), (COPY, BOOK, "--before", BOOK), (COPY, BOOK, "--board", BOOK),
                     *((COPY, BOOK, "--stale", value) for value in ("nan", "inf", "-1"))):
            with self.subTest(args):
                r = self.tool(*args)
                self.assertEqual((r.returncode, r.stdout), (2, ""))
        with TemporaryDirectory() as tmp:
            empty = Path(tmp) / "null.json"
            empty.write_text("null", encoding="utf-8")
            for name in ("--before", "--board"):
                with self.subTest(name):
                    r = self.tool(COPY, BOOK, name, empty)
                    self.assertEqual((r.returncode, r.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
