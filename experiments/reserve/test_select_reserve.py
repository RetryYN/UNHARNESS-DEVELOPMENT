"""#15 で読んだ候補を予約へ渡す間の割込みと、旧担当の再送を試す。

python -B experiments/reserve/test_select_reserve.py
2担当の手順の並びと、途中の変化1件を数え上げる。次の作業は next_work.select、予約と
書込みは reserve.Desk をそのまま呼ぶ。期待値は README の規則を書いた Rules から求め、
Desk の表や関数を使わない。世代の確認だけは、ホストの役として予約の表を読む。
同じ範囲を持つ別の作業、枠数、時計の逆行と欠測は test_reserve.py で扱う。
"""
from collections import Counter
from itertools import combinations
import multiprocessing as mp
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch

from reserve import Desk, ROOT, transaction
sys.path.insert(0, str(ROOT / "tools"))
import next_work

OLD, NEW = "1" * 40, "2" * 40
WORKERS = ["a", "b"]
STEPS = {"a": ("read", "reserve", "write", "resend"), "b": ("read", "reserve", "write")}
EVENTS = ("expire", "expire_unnoticed", "stop", "withdraw", "regrant", "target",
          "dependency", "review", "done", "not_free")
# 読み方: 自分だけを空きとして読む、予約を一覧へ反映してから読む、2担当を一緒に割り当てる
MODES = ("alone", "reflected", "together")
ROUNDS = 30


CONNECT = sqlite3.connect


def without_sync(*args, **kwargs):
    db = CONNECT(*args, **kwargs)
    db.execute("PRAGMA synchronous=OFF")
    return db


def initial(workers=WORKERS):
    return dict(granted=True, target=OLD, ready=True, reviewed=True, done=False, workers=workers, free=workers)


def board_of(facts, reserved=()):
    def task(key, priority, done=False, **extra):
        state = "done" if done else "reserved" if key in reserved else "open"
        return dict(id=key, title=key, state=state, priority=priority, owners=facts["workers"],
                    registered="2026-12-01T00:00:00Z", **extra)
    tasks = [task("T1", 1, facts["done"], needs=["T0"], sources={"S": "v1"}),
             task("T2", 2), task("T0", 3, facts["ready"])]
    return dict(workers=facts["workers"], tasks=tasks,
                observed={"S": {"version": "v1", "reviewed": facts["reviewed"]}})


def grants_of(facts):
    grants = {"T2": dict(target=OLD, paths=["T2"], until=10**6)}
    if facts["granted"]:
        grants["T1"] = dict(target=facts["target"], paths=["T1"], until=10**6)
    return grants


class Rules:
    """README の規則だけで、着手と書込みの可否を決める。"""
    def __init__(self):
        self.now = 10
        self.facts = initial()
        self.reserved = set()  # 一覧が予約済みと示す作業
        self.leases, self.requests = [], {}

    def live(self, **wanted):
        return [r for r in self.leases if not r["ended"] and r["expires"] > self.now
                and all(r[k] == v for k, v in wanted.items())]

    def startable(self, task, worker, target):
        f = self.facts
        ready = f["ready"] if task == "T0" else (
            task != "T1" or f["granted"] and f["ready"] and f["reviewed"] and not f["done"])
        return (task in ("T1", "T2") and ready and task not in self.reserved and worker in f["free"]
                and target == (f["target"] if task == "T1" else OLD)
                and not self.live(task=task) and not self.live(worker=worker))

    def published(self):
        f = self.facts
        keep = f["granted"] and f["ready"] and f["reviewed"] and not f["done"]
        for r in self.live(task="T1"):
            if not keep or r["target"] != f["target"]:
                r["ended"] = True

    def reserve(self, request, task, worker, target, expires, previous):
        if request in self.requests:
            return "replay", self.requests[request]
        latest = max((r["generation"] for r in self.leases if r["task"] == task), default=0)
        if previous != latest or not self.startable(task, worker, target):
            return "refused", None
        self.leases.append(dict(task=task, worker=worker, target=target, expires=expires,
                                generation=latest + 1, ended=False))
        self.requests[request] = latest + 1
        return "reserved_once", latest + 1


class Run:
    def __init__(self, path, board, mode, totals):
        self.rules, self.board, self.mode, self.totals = Rules(), board, mode, totals
        self.desk = Desk(path, next_work, lambda: self.rules.now)
        self.version, self.seen, self.held, self.refused = 1, {}, {}, set()
        self.wrote, self.trace, self.wrong = set(), [], []

    def publish(self):
        rules = self.rules
        rules.published()
        rules.reserved = {r["task"] for r in rules.live()} if self.mode == "reflected" else set()
        self.version += 1
        self.board = board_of(rules.facts, rules.reserved)
        reply = self.desk.publish(self.board, grants_of(rules.facts), rules.facts["free"], 2, self.version)
        assert reply == "published", reply

    def event(self, name):
        rules = self.rules
        if name in ("expire", "expire_unnoticed"):
            rules.now += 100
        elif name == "stop":
            for r in rules.live(task="T1"):
                assert self.desk.stop("T1", r["generation"]) == 1
                r["ended"] = True
        elif name == "regrant":
            rules.facts["granted"] = False
            self.publish()
            rules.facts["granted"] = True
        else:
            change = dict(withdraw=("granted", False), target=("target", NEW), dependency=("ready", False),
                          review=("reviewed", False), done=("done", True), not_free=("free", ["a"]))
            rules.facts.update([change[name]])
        # 期限切れと停止は台帳だけで起きる。予約を反映する読み方のときだけ、一覧も出し直す。
        if name != "expire_unnoticed" and (name not in ("expire", "stop") or self.mode == "reflected"):
            self.publish()

    def read(self, worker):
        free = self.rules.facts["free"]
        self.seen[worker] = None
        if worker not in free:
            return
        task = next_work.select(self.board, free if self.mode == "together" else [worker])["assigned"].get(worker)
        if task:
            target = grants_of(self.rules.facts).get(task, {"target": OLD})["target"]
            with transaction(self.desk.path) as db:
                previous = db.execute("SELECT max(generation) FROM leases WHERE task=?", (task,)).fetchone()[0]
            self.seen[worker] = task, target, previous or 0

    def request(self, name, args):
        reply, generation = self.desk.reserve(name, *args)
        self.reason = reply
        actual = (reply if reply in ("reserved_once", "replay") else "refused"), generation
        self.compare("start", self.rules.reserve(name, *args), actual, "reserved_once")
        return actual

    def compare(self, kind, expected, actual, permitted):
        self.totals[kind, "total"] += 1
        self.totals[kind, "permitted"] += actual[0] == permitted
        if expected != actual:
            sort = ("false_permit" if actual[0] == permitted else
                    "false_stop" if expected[0] == permitted else "wrong_reply")
            self.totals[kind, sort] += 1
            self.wrong.append((self.mode, *self.trace, kind, sort, expected, actual))

    def reserve(self, worker, name="first"):
        if not self.seen.get(worker):
            return
        task, target, previous = self.seen[worker]
        args = task, worker, target, self.rules.now + 50, previous
        reply, generation = self.request(f"{worker}-{name}", args)
        if reply == "reserved_once":
            self.held[worker] = f"{worker}-{name}", args, generation
            self.refused.discard(worker)
        else:
            self.refused.add(worker)

    def write(self, worker, generation=None):
        if worker not in self.held:
            return
        _, (task, _, target, _, _), own = self.held[worker]
        allowed = self.rules.live(task=task, worker=worker, generation=own)
        reply = self.desk.write(task, generation or own, worker, target, task, worker)
        self.compare("write", ("written" if allowed else "refused",),
                     ("written" if reply == "written" else "refused",), "written")
        if reply == "written":
            self.wrote.add((task, worker))
            # 相手が返答で得た予約が、まだ終わっていないのに書けたら二重着手とする。
            for other, (_, args, theirs) in self.held.items():
                self.totals["double"] += other != worker and args[0] == task and bool(
                    self.rules.live(task=task, worker=other, generation=theirs))

    def resend(self, worker):
        if worker not in self.held:
            return
        name, args, own = self.held[worker]
        _, generation = self.request(name, args)
        self.totals["resend"] += 1
        self.totals["resend_after_end"] += not self.rules.live(task=args[0], worker=worker, generation=own)
        self.write(worker, generation)

    def finish(self):
        """予約中の担当と断られたbが、出し直した一覧をもう一度読む。
        担当の枠は1つ。断られたbは、別の作業が残るのに断られ続けるかを数える。"""
        self.publish()
        self.totals["repeated"] += {("T1", "a"), ("T1", "b")} <= self.wrote
        for worker in WORKERS:
            if self.rules.live(worker=worker) and worker in self.rules.facts["free"]:
                self.trace.append(worker + ":more")
                self.read(worker)
                self.reserve(worker, "more")
                self.totals["more"] += 1
                self.totals["more_busy"] += self.reason == "worker_busy"
                self.refused.discard(worker)
        if "b" not in self.refused or "b" not in self.rules.facts["free"]:
            return
        self.totals["reread"] += 1
        self.trace.append("b:again")
        self.read("b")
        other = self.rules.startable("T2", "b", OLD)
        self.reserve("b", "again")
        self.totals["reread", self.reason] += "b" in self.refused and other


def compete(path, worker, gate, results):
    """各回の開始前に全員の予約が切れる。前回の担当は、再送と新しい予約の順番を回ごとに変える。"""
    clock = [0]
    desk = Desk(path, next_work, lambda: clock[0])
    board = board_of(initial(["a", "b", "c"]))
    held = None

    def again():
        args, generation = held
        return desk.reserve(*args)[0], desk.write("T1", generation, worker, OLD, "T1", "late")

    for n in range(ROUNDS):
        clock[0] = 100 * (n + 1)
        task = next_work.select(board, [worker])["assigned"][worker]
        with transaction(path) as db:
            previous = db.execute("SELECT max(generation) FROM leases WHERE task=?", (task,)).fetchone()[0] or 0
        gate.wait(timeout=60)
        late = again() if held and n % 2 else None
        args = f"{worker}-{n}", task, worker, OLD, clock[0] + 50, previous
        reply, generation = desk.reserve(*args)
        if held and not n % 2:
            late = again()
        wrote = desk.write(task, generation, worker, OLD, task, str(n)) if generation else None
        held = (args, generation) if generation else None
        results.put((n, task, reply, generation, wrote, late))
        gate.wait(timeout=60)


class SelectThenReserve(unittest.TestCase):
    def setUp(self):
        self.start = perf_counter()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def prepared(self, workers):
        path, facts = self.dir / "template.db", initial(workers)
        desk = Desk(path, next_work, lambda: 10)
        self.assertEqual(desk.publish(board_of(facts), grants_of(facts), workers, 2, 1), "published")
        return path, board_of(facts)

    def orders(self):
        size = sum(map(len, STEPS.values()))
        for places in combinations(range(size), len(STEPS["a"])):
            todo = {w: iter(s) for w, s in STEPS.items()}
            steps = [(w, next(todo[w])) for w in ("a" if i in places else "b" for i in range(size))]
            for found in [steps, *([*steps[:at], ("event", name), *steps[at:]]
                                   for name in EVENTS for at in range(size + 1))]:
                # 予約以外の手順は予約の状態を変えない。隣り合う2つは a、b の順だけを試す。
                if not any(x[0] == "b" and y[0] == "a" and "reserve" not in (x[1], y[1])
                           for x, y in zip(found, found[1:])):
                    yield found

    # 1接続ずつの並びなので、電源断に備えるディスク同期だけを省く。競争の試験では省かない。
    @patch("sqlite3.connect", without_sync)
    def test_every_order(self):
        template, board = self.prepared(WORKERS)
        path, wrong = self.dir / "run.db", []
        for mode in MODES:
            totals = Counter()
            for steps in self.orders():
                shutil.copyfile(template, path)
                run = Run(path, board, mode, totals)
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
            self.report(mode, totals)
            with self.subTest(mode=mode):
                self.assertEqual(totals["double"], 0)
                # 着手・書込みの成功と、終わった予約の再送が実際に起きていなければ根拠にしない。
                for key in (("start", "permitted"), ("write", "permitted"), "resend_after_end"):
                    self.assertGreater(totals[key], 0)
        print(f"test_every_order: {perf_counter() - self.start:.1f}s")
        self.assertEqual(wrong[:5], [], f"{len(wrong)} mismatches")

    def report(self, mode, n):
        print(f"{mode}: {n['orders']} orders, double {n['double']}")
        for kind in ("start", "write"):
            print(f"  {kind}: {n[kind, 'total']} requests, {n[kind, 'permitted']} permitted, "
                  + ", ".join(f"{k} {n[kind, k]}" for k in ("false_permit", "false_stop", "wrong_reply")))
        print(f"  resend: {n['resend']}, after the lease ended {n['resend_after_end']}")
        print(f"  holder read again: {n['more']}, refused as worker_busy {n['more_busy']}")
        print(f"  refused b read again: {n['reread']}, refused again while T2 was free: "
              f"T1 reserved {n['reread', 'reserved']}, T1 withdrawn {n['reread', 'outside_grant']}")
        print(f"  T1 written by both, one after the other: {n['repeated']}")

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
            now = [r[1:5] for r in rows if r[0] == n]
            self.assertEqual({r[0] for r in now}, {"T1"})  # 3担当とも同じ候補を読んだ
            self.assertEqual(sorted(r[1:] for r in now if r[2]), [("reserved_once", n + 1, "written")])
            self.assertEqual([r[1] for r in now if not r[2]], ["stale"] * 2)
        late = [r[5] for r in rows if r[5]]
        self.assertEqual(late, [("replay", "expired")] * (ROUNDS - 1))
        with transaction(path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT value FROM writes ORDER BY rowid")],
                             [str(n) for n in range(ROUNDS)])
        print(f"test_processes_and_old_holder: {ROUNDS} rounds, {len(rows)} requests, "
              f"{len(late)} late resends, {perf_counter() - self.start:.1f}s")


if __name__ == "__main__":
    unittest.main()
