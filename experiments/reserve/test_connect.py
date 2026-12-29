"""予約表と担当の選定をつなぐ connect.Link を通して、test_select_reserve.py の並びを試す。

python -B experiments/reserve/test_connect.py
期待値は同じ Rules から求め、候補の過不足も比べる。完了を報告するのは T1 だけ。
書込みの直後に完了を出す並びと、その間に相手の手順や変化が入る並びを分けて数える。
"""
from collections import Counter
from itertools import combinations
import json
import multiprocessing as mp
import shutil
import sqlite3
from time import perf_counter
import unittest
from unittest.mock import patch

import test_select_reserve as base
from connect import Link
from reserve import Desk, transaction
from test_select_reserve import MODES, NEW, OLD, ROUNDS, WORKERS, board_of, grants_of, initial
import next_work

# 書込みと完了の間に入れる変化。前の4つでは、終わった作業がまだ着手できるように見える。
REOPENING = ("expire", "stop", "regrant", "target", "withdraw", "dependency", "review", "done")


class Linked(base.Run):
    def __init__(self, path, board, mode, totals, joined):
        super().__init__(path, board, mode, totals)
        self.link, self.joined, self.results = Link(self.desk), joined, {}
        self.lost = set()  # 条件を欠く一覧が一度でも出た T1 の世代。条件が戻っても完了できない

    def publish(self):
        f = self.rules.facts
        keep = f["granted"] and f["ready"] and f["reviewed"] and not f["done"]
        self.lost |= {r["generation"] for r in self.rules.leases
                      if r["task"] == "T1" and not (keep and r["target"] == f["target"])}
        super().publish()

    def read(self, worker):
        rules = self.rules
        workers = [w for w in (WORKERS if self.mode == "together" else [worker])
                   if w in rules.facts["free"] and not rules.live(worker=w)]
        found = self.link.offer(None if self.mode == "together" else [worker])["candidates"]
        ready = [t for t in ("T1", "T2") if workers and rules.startable(
            t, workers[0], rules.facts["target"] if t == "T1" else OLD)]
        self.totals["offers"] += 1
        if sorted(c["task"] for c in found.values()) != ready[:len(workers)] or not set(found) <= set(workers):
            self.totals["wrong_offer"] += 1
            self.wrong.append((self.mode, *self.trace, "offer", ready, workers, found))
        self.seen[worker] = found.get(worker)

    def reserve(self, worker, name="first"):
        self.reason = "none"
        if self.seen.get(worker):
            c = self.seen[worker]
            self.seen[worker] = c["task"], c["target"], c["previous"]
        super().reserve(worker, name)

    def request(self, name, args):
        task, worker, target, expires, previous = args
        result = self.link.claim(name, dict(task=task, worker=worker, target=target, previous=previous), expires)
        self.reason, generation = result["reply"], result["generation"]
        actual = (self.reason if self.reason in ("reserved_once", "replay") else "refused"), generation
        self.compare("start", self.rules.reserve(name, *args), actual, "reserved_once")
        latest = max((r["generation"] for r in self.rules.leases if r["task"] == task), default=0)
        valid = bool(generation and self.rules.live(task=task, generation=generation))
        if (result["valid"], result["current"]) != (valid, latest):
            self.totals["wrong_status"] += 1
            self.wrong.append((self.mode, *self.trace, "status", valid, latest, result))
        return actual

    def write(self, worker, generation=None):
        if worker in self.held:
            _, (task, *_), own = self.held[worker]
            if self.rules.live(task=task, worker=worker, generation=own):
                self.results[worker] = own
        super().write(worker, generation)
        if self.joined:
            self.complete(worker)

    def complete(self, worker):
        rules = self.rules
        if worker not in self.results or self.held[worker][1][0] != "T1":
            return
        own = self.results.pop(worker)
        latest = max(r["generation"] for r in rules.leases if r["task"] == "T1")
        accepted = own == latest and own not in self.lost
        reply = self.link.finish("T1", own, worker, self.version + 1)
        self.totals["finish"] += 1
        self.totals["finished"] += reply == "published"
        if (reply == "published") != accepted:
            self.totals["wrong_finish"] += 1
            self.wrong.append((self.mode, *self.trace, "finish", accepted, reply))
        if accepted:
            self.version += 1
            rules.facts["done"] = True
            rules.published()
            self.board = board_of(rules.facts, rules.reserved)


def compete(path, worker, gate, results):
    """各回の開始前に全員の予約が切れる。断られた担当は、読み直して別の作業へ進む。"""
    clock = [0]
    link = Link(Desk(path, next_work, lambda: clock[0]))
    for n in range(ROUNDS):
        clock[0] = 100 * (n + 1)
        first = link.offer([worker])["candidates"][worker]
        gate.wait(timeout=60)
        replies = [link.claim(f"{worker}-{n}", first, clock[0] + 50)["reply"]]
        gate.wait(timeout=60)
        again = link.offer([worker])["candidates"].get(worker)
        gate.wait(timeout=60)
        if again:
            replies += again["task"], link.claim(f"{worker}-{n}-again", again, clock[0] + 50)["reply"]
        results.put((n, first["task"], first["previous"], replies))
        gate.wait(timeout=60)


class Connected(base.SelectThenReserve):
    def split_orders(self, events):
        """書込みと完了を別の手順にした並び。完了も予約と同じく、入替えを等価とみなさない。"""
        steps = {"a": ("read", "reserve", "write", "complete", "resend"),
                 "b": ("read", "reserve", "write", "complete")}
        size = sum(map(len, steps.values()))
        for places in combinations(range(size), len(steps["a"])):
            todo = {w: iter(s) for w, s in steps.items()}
            order = [(w, next(todo[w])) for w in ("a" if i in places else "b" for i in range(size))]
            for found in [order, *([*order[:at], ("event", name), *order[at:]]
                                   for name in events for at in range(size + 1))]:
                if not any(x[0] == "b" and y[0] == "a" and not {"reserve", "complete"} & {x[1], y[1]}
                           for x, y in zip(found, found[1:])):
                    yield found

    def sweep(self, label, mode, orders, joined, template, board):
        path, wrong, totals, repeated = self.dir / "run.db", [], Counter(), Counter()
        for steps in orders:
            shutil.copyfile(template, path)
            run = Linked(path, board, mode, totals, joined)
            before = totals["repeated"]
            for who, step in steps:
                run.trace.append(who + ":" + step)
                if who == "event":
                    run.event(step)
                else:
                    getattr(run, step)(who)
                    if mode == "reflected" and step == "reserve":
                        run.publish()
            run.finish()
            totals["orders"] += 1
            wrong += run.wrong
            if totals["repeated"] > before:
                repeated[next((s for w, s in steps if w == "event"), "none")] += 1
        print(label, end=" ")
        self.report(mode, totals)
        print(f"  offers: {totals['offers']}, wrong {totals['wrong_offer']}; status wrong {totals['wrong_status']}; "
              f"finish: {totals['finish']}, published {totals['finished']}, wrong {totals['wrong_finish']}")
        print(f"  refused b found nothing while T2 was free: {totals['reread', 'none']}; T1 repeated by {dict(repeated)}")
        self.assertEqual(wrong[:3], [], f"{len(wrong)} mismatches")
        self.assertEqual(totals["double"], 0)
        # 断られたbは、別の作業が空いていれば読み直しで必ず進める。
        self.assertEqual([k for k in totals if isinstance(k, tuple) and k[0] == "reread" and totals[k]], [])
        for key in (("start", "permitted"), ("write", "permitted"), "finished", "resend_after_end", "reread"):
            self.assertGreater(totals[key], 0, key)
        return repeated

    @patch("sqlite3.connect", base.without_sync)
    def test_every_order(self):
        ready = self.prepared(WORKERS)
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assertEqual(self.sweep("joined", mode, self.orders(), True, *ready), {})
        print(f"test_every_order: {perf_counter() - self.start:.1f}s")

    @patch("sqlite3.connect", base.without_sync)
    def test_changes_before_completion(self):
        ready = self.prepared(WORKERS)
        for mode in ("alone", "together"):
            with self.subTest(mode=mode):
                # 相手が先に引き継いだ重複は残る。変化がないのに重複した並びはないことだけを求める。
                repeated = self.sweep("split", mode, self.split_orders(REOPENING), False, *ready)
                self.assertNotIn("none", repeated)
        print(f"test_changes_before_completion: {perf_counter() - self.start:.1f}s")

    def test_processes_and_old_holder(self):
        path, _ = self.prepared(["a", "b", "c"])
        ctx = mp.get_context("spawn")
        gate, results = ctx.Barrier(3), ctx.Queue()
        processes = [ctx.Process(target=compete, args=(path, w, gate, results), daemon=True) for w in "abc"]
        for p in processes:
            p.start()
        rows = [results.get(timeout=90) for _ in range(3 * ROUNDS)]
        for p in processes:
            p.join(timeout=30)
            self.assertEqual(p.exitcode, 0)
        for n in range(ROUNDS):
            now = [r[1:] for r in rows if r[0] == n]
            self.assertEqual({r[:2] for r in now}, {("T1", n)})
            self.assertEqual(sorted(r[2] for r in now), [
                ["reserved_once"], ["stale", "T2", "reserved_once"], ["stale", "T2", "stale"]])
        print(f"test_processes: {ROUNDS} rounds, {perf_counter() - self.start:.1f}s")


class Boundaries(unittest.TestCase):
    # 予約の終わり方。期限切れは、時刻を読む処理が次に走るまで台帳へ記録されない。
    ENDINGS = {"live": lambda self: None, "expired": lambda self: self.clock.__setitem__(0, 60),
               "stopped": lambda self: self.assertEqual(self.desk.stop("T1", 1), 1)}
    setUp, prepared = base.SelectThenReserve.setUp, base.SelectThenReserve.prepared

    def linked(self):
        path, board = self.prepared(WORKERS)
        self.clock = [10]
        self.desk = Desk(path, next_work, lambda: self.clock[0])
        return Link(self.desk), board

    def publish(self, version, grant=None, drop=None, **facts):
        """grant は T1 の委任の一部を変え、drop の作業は一覧から除く。"""
        facts = dict(initial(), **facts)
        board, grants = board_of(facts), grants_of(facts)
        board["tasks"] = [row for row in board["tasks"] if row["id"] != drop]
        if grant:
            grants["T1"].update(grant)
        self.assertEqual(self.desk.publish(board, grants, facts["free"], 2, version), "published")

    def written(self):
        """新しい台帳で、a が T1 を世代1で予約し、書込みまで終える。"""
        (self.dir / "template.db").unlink(missing_ok=True)
        link, _ = self.linked()
        self.assertTrue(link.claim("a1", link.offer(["a"])["candidates"]["a"], 60)["valid"])
        self.assertEqual(self.desk.write("T1", 1, "a", OLD, "T1", "x"), "written")
        return link

    def listed(self):
        with transaction(self.desk.path) as db:
            return tuple(db.execute("SELECT snapshot,version FROM board").fetchone())

    def test_no_list_or_clock(self):
        link = Link(Desk(self.dir / "empty.db", next_work, lambda: 10))
        self.assertEqual(link.offer(), {"outcome": "unavailable", "excluded": {}, "candidates": {}})
        self.assertEqual(link.finish("T1", 1, "a", 1), "stale")
        link, _ = self.linked()
        candidate = link.offer(["a"])["candidates"]["a"]
        self.assertTrue(link.claim("r", candidate, 60)["valid"])
        self.clock[0] = None
        self.assertEqual(link.offer()["outcome"], "unavailable")
        self.assertFalse(link.status("T1", 1)["valid"])

    def test_listed_without_a_clock(self):
        """時刻を読めない間は、予約中だけを None（確認できない）と示す。終わった予約は変わらない。"""
        endings = dict(self.ENDINGS, revoked=lambda self: self.publish(2, granted=False))
        for ending, end in endings.items():
            with self.subTest(ending=ending):
                link = self.written()
                end(self)
                seen, state = link.listed(), "pending" if ending == "live" else ending
                row = dict(generation=1, worker="a", target=OLD, expires=60, state=state, written=True)
                self.assertEqual(seen["leases"], {"T1": row})
                tick, self.clock[0] = self.clock[0], None
                self.assertEqual(link.listed(), dict(seen, leases={
                    "T1": dict(row, state=None if ending == "live" else ending)}))
                self.clock[0] = tick  # 台帳は変えていないので、時刻が戻れば元の表示に戻る
                self.assertEqual(link.listed(), seen)
                self.clock[0] = 60
                self.assertEqual(link.listed()["leases"]["T1"]["state"], "expired" if ending == "live" else ending)

    def test_unreadable_list_offers_nothing(self):
        link, board = self.linked()
        link.claim("a1", link.offer(["a"])["candidates"]["a"], 60)
        self.desk.write("T1", 1, "a", OLD, "T1", "x")
        self.desk.publish(dict(board, tasks=None), grants_of(initial()), WORKERS, 2, 2)
        self.assertEqual(link.finish("T1", 1, "a", 3), "revoked")
        found = link.offer()
        self.assertEqual((found["outcome"], found["candidates"]), ("unavailable", {}))

    def test_grant_past_its_deadline(self):
        link, _ = self.linked()
        self.clock[0] = 10**6 - 1
        self.assertEqual(link.offer(["a"])["candidates"]["a"]["task"], "T1")
        self.clock[0] = 10**6
        self.assertEqual(link.offer(["a"])["candidates"], {})

    def test_completed_prerequisite_needs_no_grant(self):
        link, _ = self.linked()  # T0 は完了済みで、委任はない
        self.assertEqual(link.offer(["a"])["candidates"]["a"]["task"], "T1")
        self.publish(2, ready=False)
        found = link.offer(["a"])
        self.assertEqual(found["candidates"]["a"]["task"], "T2")
        self.assertEqual(found["excluded"]["T1"], [{"reason": "dependency", "detail": "T0"}])
        self.assertEqual([r["reason"] for r in found["excluded"]["T0"]], ["outside-scope"])

    def test_receipt_and_stale_report_the_present(self):
        link, _ = self.linked()
        first, other = link.offer(["a"])["candidates"]["a"], link.offer(["b"])["candidates"]["b"]
        self.assertEqual(link.claim("a1", first, 60), dict(reply="reserved_once", generation=1, current=1, valid=True))
        self.assertEqual(link.claim("a1", first, 60), dict(reply="replay", generation=1, current=1, valid=True))
        self.assertEqual(link.claim("b1", other, 60), dict(reply="stale", generation=None, current=1, valid=False))
        self.clock[0] = 60
        self.assertEqual(link.claim("a1", first, 60), dict(reply="replay", generation=1, current=1, valid=False))
        link.claim("b2", link.offer(["b"])["candidates"]["b"], 100)
        self.assertEqual(link.claim("a1", first, 60), dict(reply="replay", generation=1, current=2, valid=False))

    def test_finish(self):
        link, _ = self.linked()
        link.claim("a1", link.offer(["a"])["candidates"]["a"], 60)
        self.assertEqual(link.finish("T1", 1, "a", 2), "unwritten")
        self.desk.write("T1", 1, "a", OLD, "T1", "x")
        self.assertEqual(link.finish("T1", 1, "b", 2), "stale")
        self.assertEqual(link.finish("T1", 1, "a", 1), "rejected")
        self.assertTrue(link.status("T1", 1)["valid"])  # 完了を出せなければ、予約も終えない
        self.assertEqual(link.finish("T1", 1, "a", 2), "published")
        self.assertFalse(link.status("T1", 1)["valid"])
        self.assertEqual(link.offer(["b"])["candidates"]["b"]["task"], "T2")

    def test_finish_after_only_the_lease_ended(self):
        for ending, end in self.ENDINGS.items():
            # 空き担当は新しい着手にだけ使う。reserved は予約の占有を示すだけ。
            for change in (None, dict(free=["b"]), "reserved"):
                with self.subTest(ending=ending, change=change):
                    link = self.written()
                    end(self)
                    if change == "reserved":
                        self.desk.publish(board_of(initial(), {"T1"}), grants_of(initial()), WORKERS, 2, 2)
                    elif change:
                        self.publish(2, **change)
                    self.assertEqual(link.finish("T1", 1, "a", 3), "published")
                    states = {row["id"]: row["state"] for row in json.loads(self.listed()[0])[0]["tasks"]}
                    self.assertEqual(states, {"T1": "done", "T2": "open", "T0": "done"})
                    done = self.listed()
                    self.assertNotEqual(link.finish("T1", 1, "a", 4), "published")  # 完了は1回だけ
                    self.assertEqual(self.listed(), done)

    def test_finish_needs_every_condition(self):
        changes = {
            "withdrawn": dict(granted=False), "target": dict(target=NEW), "prerequisite": dict(ready=False),
            "review": dict(reviewed=False), "worker": dict(workers=["b"], free=["b"]), "done": dict(done=True),
            "paths": dict(grant=dict(paths=["T1", "T3"])), "deadline": dict(grant=dict(until=10**6 + 1)),
            "no task": dict(drop="T1"), "no prerequisite": dict(drop="T0")}
        for name, change in changes.items():
            for ending, end in self.ENDINGS.items():
                for restored in (False, True):  # 元の条件へ戻しても、前の世代は復活しない
                    with self.subTest(change=name, ending=ending, restored=restored):
                        link = self.written()
                        end(self)
                        self.publish(2, **change)
                        if restored:
                            self.publish(3)
                        before = self.listed()
                        self.assertNotEqual(link.finish("T1", 1, "a", 4), "published")
                        self.assertEqual(self.listed(), before)

    def test_finish_needs_a_clock_within_the_grant(self):
        for ending, end in self.ENDINGS.items():
            for tick, reply in ((None, "unavailable"), (10**6 - 1, "published"), (10**6, "outside_grant")):
                with self.subTest(ending=ending, tick=tick):
                    link = self.written()
                    end(self)
                    self.clock[0], before = tick, self.listed()
                    self.assertEqual(link.finish("T1", 1, "a", 2), reply)
                    self.assertEqual(self.listed() != before, reply == "published")

    def test_finish_is_not_interleaved(self):
        link = self.written()
        self.clock[0] = 60
        candidate, validate, tries = link.offer(["b"])["candidates"]["b"], next_work.validate, []
        other = Link(Desk(self.desk.path, next_work, lambda: 60))

        def interrupted(board):
            if not tries:  # 完了の一覧を確認している間に、別の接続から次の世代を予約する
                tries.append("locked")
                try:
                    tries[0] = other.claim("b1", candidate, 100)["reply"]
                except sqlite3.OperationalError:
                    pass
            return validate(board)

        with patch.object(next_work, "validate", interrupted):
            self.assertEqual(link.finish("T1", 1, "a", 2), "published")
        self.assertEqual(tries, ["locked"])
        self.assertFalse(other.claim("b1", candidate, 100)["valid"])
        self.assertEqual(link.status("T1", 1)["current"], 1)

    def test_overlap_names_the_other_task(self):
        link, _ = self.linked()
        self.publish(2, grant=dict(paths=["T2/sub"]))
        found = link.offer()["candidates"]
        first, second = found["a"], found["b"]
        self.assertEqual({first["task"], second["task"]}, {"T1", "T2"})
        self.assertTrue(link.claim("a1", first, 60)["valid"])
        self.assertEqual(link.claim("b1", second, 60), dict(
            reply="overlap", overlaps=first["task"], generation=None, current=0, valid=False))

    def test_overlap_keeps_the_missing_owner(self):
        """T1 は a が予約中で、T2 と範囲が重なる。担当の不足は、重なりがない時と同じ表示で残す。"""
        overlap = {"reason": "overlap", "detail": "T1"}
        for owners, workers, detail in (
                ([], None, "担当の指定なし"), (["c"], None, "c"), (["a"], None, "a"), (["a", "c"], None, "a、c"),
                (["b"], ["a"], "b"), (["b"], None, None), (["b", "c"], None, None)):
            with self.subTest(owners=owners, workers=workers):
                (self.dir / "template.db").unlink(missing_ok=True)
                link, _ = self.linked()
                facts = initial(["a", "b", "c"])
                board, grants = board_of(facts), grants_of(facts)
                next(row for row in board["tasks"] if row["id"] == "T2")["owners"] = owners
                self.assertEqual(self.desk.publish(board, grants, WORKERS, 2, 2), "published")
                self.assertTrue(link.claim("a1", link.offer(["a"])["candidates"]["a"], 60)["valid"])
                missing = [{"reason": "outside-scope", "detail": detail}] if detail else []
                self.assertEqual(link.offer(workers)["excluded"].get("T2", []), missing)
                grants["T2"]["paths"] = ["T1/sub"]
                self.assertEqual(self.desk.publish(board, grants, WORKERS, 2, 3), "published")
                found = link.offer(workers)
                self.assertEqual((found["excluded"]["T2"], found["candidates"]), ([*missing, overlap], {}))

    def test_finish_after_a_successor(self):
        link, _ = self.linked()
        link.claim("a1", link.offer(["a"])["candidates"]["a"], 60)
        self.desk.write("T1", 1, "a", OLD, "T1", "x")
        self.clock[0] = 60
        link.claim("b1", link.offer(["b"])["candidates"]["b"], 100)
        self.assertEqual(link.finish("T1", 1, "a", 2), "stale")
        self.assertTrue(link.status("T1", 2)["valid"])
        self.clock[0] = 100  # 同じ担当が予約し直した後も、前の世代の完了では今の予約を終えない
        link.claim("a2", link.offer(["a"])["candidates"]["a"], 150)
        self.assertEqual(link.finish("T1", 1, "a", 2), "stale")
        self.assertTrue(link.status("T1", 3)["valid"])


if __name__ == "__main__":
    unittest.main()
