"""指揮担当が2つ以上のときの予約・引継ぎ・完了を、模擬の担当で試す（#82②）。

python -B experiments/reserve/test_controllers.py
指揮担当は connect.Link と reserve.Desk だけで台帳を読み書きし、互いに記憶を共有しない。
1手を1トランザクションとして順序を数え上げ、途中に故障を1件入れる。期待値は台帳の判定を使わずに求める。
同時に動かす試験のほかは、台帳をメモリに置く。モデルの呼出し、送信、実ファイルの変更は行わない。
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from itertools import product
from pathlib import Path
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import connect
import reserve
from connect import Link
from reserve import Desk
import runtime
import next_work

TARGET = "1" * 40
LEASE = 50  # 予約の長さ。進まない状態が続いたら、この2倍だけ時計を進めて切れさせる
PATIENCE = 30  # 同時実行の合成試験で、ロックの偏りによるフレークを防ぐ試験専用の取り直し上限（秒）。本番の待機上限（3秒）は unharness/test_runtime_lock.py で直接検証する


def board_of(paths, workers, needs):
    return dict(workers=workers, observed={}, tasks=[
        dict(id=key, title=key, state="open", priority=i, owners=workers,
             registered="2026-12-01T00:00:00Z", needs=needs.get(key, [])) for i, key in enumerate(paths)])


def touching(a, b):
    return all(x == y for x, y in zip(a.split("/"), b.split("/")))


class Sub:
    """指揮担当の1つの手。step のたびに1トランザクションだけ進む。"""
    def __init__(self, world, name, choose=lambda found: found[0]):
        self.world, self.name, self.choose = world, name, choose
        self.link, self.requests, self.lost, self.ended = Link(world.desk()), 0, False, False
        self.steps = self.life()

    def step(self):
        try:
            next(self.steps)
        except StopIteration:
            self.ended = True

    def ask(self, call, *args):
        """応答が失われたら None を返す。処理は済んでいる。"""
        reply = call(*args)
        yield
        lost, self.lost = self.lost, False
        return None if lost else reply

    def life(self):
        while True:
            found = yield from self.ask(self.world.offer, self.link)
            seen = yield from self.ask(self.link.listed)
            if not found or not seen:
                continue
            rows = {row["id"]: row["state"] for row in seen["board"]["tasks"]}
            if all(rows[task] == "done" for task in seen["grants"]):
                return
            # 書込みを終えて予約だけが終わった作業は、やり直さずに完了を出す。
            ended = [(task, r) for task, r in seen["leases"].items()
                     if rows[task] == "open" and r["written"] and r["state"] in ("expired", "stopped")]
            choices = [c for c in found["candidates"].values()
                       if c["previous"] == seen["leases"].get(c["task"], {}).get("generation", 0)]
            if ended:
                task, row = ended[0]
                yield from self.finish(task, row["generation"], row["worker"])
            elif choices:
                yield from self.work(self.choose(choices))

    def work(self, candidate):
        self.requests += 1
        request, expires, reply = f"{self.name}-{self.requests}", self.world.now + LEASE, None
        while not reply:  # 同じ要求を送り直しても、予約は1件のまま
            reply = yield from self.ask(self.world.claim, self.link, request, candidate, expires)
        self.world.replies[reply["reply"]] += 1
        if not reply["valid"]:
            return
        task, worker, generation = candidate["task"], candidate["worker"], reply["generation"]
        wrote = yield from self.ask(self.world.write, self.link, task, generation, worker)
        while wrote is None:  # 応答がなければ、書き直さずに記録を読む
            seen = yield from self.ask(self.link.listed)
            if seen:
                row = seen["leases"][task]
                wrote = "written" if row["generation"] == generation and row["written"] else "unknown"
        if wrote == "written":
            yield from self.finish(task, generation, worker)

    def finish(self, task, generation, worker):
        """読んだ版の次で完了を出す。先を越されたら読み直す。"""
        reply = None
        while reply in (None, "rejected"):
            seen = yield from self.ask(self.link.listed)
            if seen:
                reply = yield from self.ask(self.link.finish, task, generation, worker, seen["version"] + 1)


class World:
    """台帳の外側。委任・時計・一覧の改訂と、結果の確認を受け持つ。"""
    def __init__(self, path, paths, workers, capacity, needs={}):
        self.path, self.paths, self.workers, self.needs, self.now = path, paths, workers, needs, 10
        self.replies, self.done, self.peak = Counter(), set(), 0
        board = board_of([*paths, "T9"], workers, needs)  # T9 は一覧にあるが、委任がない
        grants = {task: dict(target=TARGET, paths=[p], until=10**6) for task, p in paths.items()}
        self.host = Link(self.desk())
        assert self.host.desk.publish(board, grants, workers, capacity, 1) == "published"

    def desk(self):
        return Desk(self.path, next_work, lambda: self.now)

    def rows(self, query):
        with reserve.transaction(self.path) as db:
            return [tuple(r) for r in db.execute(query).fetchall()]

    def offer(self, link):
        """勧める作業の数を、着手できる作業と空いている担当の数から確かめる。"""
        found = link.offer()
        live = self.rows("SELECT task,worker FROM leases WHERE state='pending'")
        ready = {t for t, p in self.paths.items() if t not in self.done and self.done.issuperset(self.needs.get(t, []))
                 and not any(touching(p, self.paths[other]) for other, _ in live)}
        names = {c["task"] for c in found["candidates"].values()}
        assert names <= ready, ("着手できない候補", names, live)
        assert len(names) == min(len(self.workers) - len(live), len(ready)), ("誤停止", found, live)
        return found

    def claim(self, link, request, candidate, expires):
        reply = link.claim(request, candidate, expires)
        live = [self.paths[t] for t, in self.rows("SELECT task FROM leases WHERE state='pending'")]
        assert not any(touching(a, b) for i, a in enumerate(live) for b in live[:i]), ("範囲の重複", live)
        self.peak = max(self.peak, len(live))
        return reply

    def write(self, link, task, generation, worker):
        return link.desk.write(task, generation, worker, TARGET, self.paths[task], "x")

    def revise(self, seen, capacity=None):
        """読んだ一覧の優先度を逆にし、枠を変えて出し直す。"""
        tasks = [dict(t, priority=100 - t["priority"]) for t in seen["board"]["tasks"]]
        return self.host.desk.publish(dict(seen["board"], tasks=tasks), seen["grants"], seen["free"],
                                      seen["capacity"] if capacity is None else capacity, seen["version"] + 1)

    def check(self):
        """完了が消えていないことと、作業ごとの書込みが1回以下で、委任した範囲だけであること。"""
        done = {row["id"] for row in self.host.listed()["board"]["tasks"] if row["state"] == "done"}
        assert self.done <= done, ("確定成果の消失", self.done - done)
        self.done = done
        writes = Counter(self.rows("SELECT task,path FROM writes"))
        assert not writes or max(writes.values()) == 1, ("二重実行", writes)
        assert writes.keys() <= set(self.paths.items()), ("権限外", writes)
        assert done <= {task for task, _ in writes}, ("実行なしの完了", done)

    def drain(self, subs):
        """残りを交互に進める。完了が増えない状態が続けば、時計を進める。"""
        quiet = 0
        while any(not s.ended for s in subs):
            before = len(self.done)
            for sub in subs:
                if not sub.ended:
                    sub.step()
                    self.check()
            quiet = 0 if len(self.done) > before else quiet + 1
            if quiet and quiet % 10 == 0:
                self.now += 2 * LEASE
            assert quiet < 60, "進まない"

    def complete(self):
        self.check()
        assert self.done == set(self.paths), ("未完", self.done)


class Memory(unittest.TestCase):
    def setUp(self):
        self.db = None

        @contextmanager
        def transaction(path):
            self.db.execute("SAVEPOINT act")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK TO act")
                raise
            finally:
                self.db.execute("RELEASE act")
        for module in (reserve, connect):
            p = patch.object(module, "transaction", transaction)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.db and self.db.close())

    def world(self, *args, **kwargs):
        if self.db:
            self.db.close()
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        return World(":memory:", *args, **kwargs)


class Boundaries(Memory):
    PATHS = {"T1": "x", "T2": "x/sub", "T3": "y"}

    def pair(self, slots=2):
        world = self.world(self.PATHS, ["a", "b"], slots)
        return world, Link(world.desk()), Link(world.desk())

    def test_a_list_kept_by_one_controller_reopens_what_the_other_finished(self):
        """自分の控えだけで新しい版を出すと、相手の完了が消える。台帳の一覧から作れば残る。"""
        for shared in (False, True):
            with self.subTest(shared=shared):
                world, first, second = self.pair()
                own = second.listed()
                first.claim("one", first.offer(["a"])["candidates"]["a"], 60)
                world.write(first, "T1", 1, "a")
                self.assertEqual(first.finish("T1", 1, "a", 2), "published")
                self.assertEqual(world.revise(own), "rejected")
                seen = second.listed() if shared else dict(own, version=2)
                self.assertEqual(world.revise(seen), "published")
                states = {t["id"]: t["state"] for t in second.listed()["board"]["tasks"]}
                self.assertEqual(states["T1"], "done" if shared else "open")

    def test_overlap_leaves_the_unrelated_task_to_the_next_worker(self):
        world, first, second = self.pair()
        self.assertTrue(first.claim("one", first.offer(["a"])["candidates"]["a"], 60)["valid"])
        found = second.offer()
        self.assertEqual(found["candidates"]["b"]["task"], "T3")
        self.assertEqual(found["excluded"]["T2"], [{"reason": "overlap", "detail": "T1"}])
        first.desk.stop("T1", 1)
        self.assertEqual(second.offer()["excluded"].keys(), {"T9"})

    def test_what_a_controller_reads(self):
        world, link, _ = self.pair()
        self.db.execute("DELETE FROM board")
        self.assertIsNone(link.listed())
        world, link, _ = self.pair()
        seen = link.listed()
        self.assertEqual([t["id"] for t in seen.pop("board")["tasks"]], ["T1", "T2", "T3", "T9"])
        self.assertEqual(seen.pop("grants")["T1"], dict(target=TARGET, paths=["x"], until=10**6))
        self.assertEqual(seen, dict(free=["a", "b"], capacity=2, version=1, leases={}))
        link.claim("one", link.offer(["a"])["candidates"]["a"], 60)
        row = dict(generation=1, worker="a", target=TARGET, expires=60, state="pending", written=False)
        self.assertEqual(link.listed()["leases"], {"T1": row})
        world.write(link, "T1", 1, "a")
        world.now = 60
        self.assertEqual(link.listed()["leases"], {"T1": dict(row, state="expired", written=True)})
        link.claim("two", link.offer(["b"])["candidates"]["b"], 100)  # 次の世代には書込みがまだない
        self.assertEqual(link.listed()["leases"], {"T1": dict(row, generation=2, worker="b", expires=100)})

    def test_more_candidates_than_slots(self):
        """20候補・12担当を2つの指揮担当が交互に取る。9は測定点で、枠を増やせば12まで進む。"""
        for slots in (1, 9, 12):
            with self.subTest(slots=slots):
                world = self.world({f"J{i}": f"p{i}" for i in range(20)}, [f"w{i}" for i in range(12)], slots)
                links, replies, held = [Link(world.desk()) for _ in range(2)], Counter(), []
                for i in range(slots + 2):
                    for c in [*world.offer(links[i % 2])["candidates"].values()][:1]:
                        reply = world.claim(links[i % 2], str(i), c, 60)
                        replies[reply["reply"]] += 1
                        held += [c] if reply["valid"] else []
                self.assertEqual(replies, dict(reserved_once=slots, **({"capacity": 2} if slots < 12 else {})))
                # 処理中に枠を0へ下げても、進行中の全件が完了する。新しい予約は入らない。
                self.assertEqual(world.revise(links[1].listed(), 0), "published")
                for i, c in enumerate(held):
                    self.assertEqual(world.write(links[i % 2], c["task"], 1, c["worker"]), "written")
                    version = links[0].listed()["version"] + 1
                    self.assertEqual(links[i % 2].finish(c["task"], 1, c["worker"], version), "published")
                    world.check()
                left = next(iter(world.offer(links[0])["candidates"].values()))
                self.assertEqual(world.claim(links[0], "more", left, 60)["reply"], "capacity")
                self.assertEqual(world.revise(links[0].listed(), 1), "published")
                self.assertEqual(world.claim(links[0], "next", left, 60)["reply"], "reserved_once")

    def test_one_request_id_belongs_to_one_controller(self):
        """同じIDでは応答の再送と区別できず、両者が自分の予約と読む。IDに指揮担当の名前を入れる。"""
        world, *links = self.pair()
        for ids, worker, replies in ((("same", "same"), "a", ["reserved_once", "replay"]),
                                     (("c0-1", "c1-1"), "b", ["reserved_once", "stale"])):
            candidate = links[0].offer([worker])["candidates"][worker]
            self.assertEqual([k.claim(i, candidate, 60)["reply"] for k, i in zip(links, ids)], replies)


class EveryOrder(Memory):
    """2つの指揮担当の最初の数手を全順序で進め、途中に故障を1件入れてから最後まで進める。"""
    PLAIN, FAULTY = 13, 9
    ONE = ("lost", "crash", "restart")
    ALL = ("expire", "shrink0", "shrink1", "revise", "race", "stop")

    def setUp(self):
        super().setUp()
        self.replies, self.races = Counter(), Counter()

    def run_one(self, order, fault=None, at=None, who=None):
        world = self.world(Boundaries.PATHS, ["a", "b"], 2)
        subs, away, read = [Sub(world, f"c{i}") for i in range(2)], None, None
        for i, turn in enumerate(order):
            if i == at:
                if fault == "lost":
                    subs[who].lost = True
                elif fault == "crash":  # 記憶を持ったまま離れ、仕事が全部終わってから戻る
                    away = subs.pop(who)
                elif fault == "restart":  # 記憶を失い、台帳だけから始める
                    subs[who] = Sub(world, f"c{who}-again")
                elif fault == "expire":
                    world.now += 2 * LEASE
                elif fault == "stop":
                    for task, row in world.host.listed()["leases"].items():
                        world.host.desk.stop(task, row["generation"])
                elif fault == "race":
                    read = world.host.listed()
                elif fault:
                    capacity = {"shrink0": 0, "shrink1": 1}.get(fault)
                    assert world.revise(world.host.listed(), capacity) == "published"
            sub = subs[turn % len(subs)]
            if not sub.ended:
                sub.step()
                world.check()
            if read:  # 読んでから出すまでに、相手が1手進む
                self.races[world.revise(read)] += 1
                read = None
                world.check()
        if fault == "shrink0":
            assert world.revise(world.host.listed(), 2) == "published"
        world.drain(subs)
        if away:
            def kept():
                return world.rows("SELECT * FROM writes"), world.host.listed()["board"]
            before = kept()
            while not away.ended:
                away.step()
            assert kept() == before, "旧担当の遅着"
        world.complete()
        self.replies += world.replies

    def sweep(self, length, cases):
        for order in product((0, 1), repeat=length - 1):  # 2つは同じ手順なので、先に動く方を固定する
            for case in cases:
                try:
                    self.run_one((0, *order), *case)
                except AssertionError as exc:
                    raise AssertionError(f"{(0, *order)} {case}: {exc}") from None
        return 2 ** (length - 1) * len(cases)

    def test_without_faults(self):
        count = self.sweep(self.PLAIN, [()])
        print(f"故障なし {count}通り、予約の応答 {dict(self.replies)}")
        self.assertGreater(self.replies["stale"], 0)

    def test_one_fault_anywhere(self):
        for fault in (*self.ONE, *self.ALL):
            with self.subTest(fault=fault):
                self.replies.clear()
                cases = [(fault, at, who) for at in range(self.FAULTY) for who in ((0, 1) if fault in self.ONE else (0,))]
                count = self.sweep(self.FAULTY, cases)
                print(f"{fault} {count}通り、予約の応答 {dict(self.replies)}")
        print(f"一覧の同時改訂 {dict(self.races)}")
        self.assertTrue(self.races["published"] and self.races["rejected"])


class Sampled(Memory):
    """大きい組合せの抜取り。乱数の種は固定。"""
    SEEDS = 10

    def test_controllers_slots_and_faults(self):
        faults, peaks = Counter(), Counter()
        for controllers, slots, seed in product((2, 3), (1, 4, 9, 12), range(self.SEEDS)):
            with self.subTest(controllers=controllers, slots=slots, seed=seed):
                pick = random.Random(f"{controllers}/{slots}/{seed}")
                paths = {f"J{i}": f"p{i}" if i < 14 else f"p{pick.randrange(14)}/{i}" for i in range(20)}
                needs = {f"J{i}": [f"J{pick.randrange(i)}"] for i in range(16, 20)}
                world = self.world(paths, [f"w{i}" for i in range(12)], slots, needs)
                subs = [Sub(world, f"c{i % controllers}-{i}", pick.choice) for i in range(12)]
                for turn in range(200):
                    sub = pick.choice(subs)
                    if not sub.ended:
                        sub.step()
                        world.check()
                    if pick.random() >= .05:
                        continue
                    fault = pick.choice(("lost", "restart", "expire", "resize", "stop"))
                    faults[fault] += 1
                    if fault == "lost":
                        sub.lost = True
                    elif fault == "restart":  # 1つの指揮担当の手が、まとめて記憶を失う
                        gone = pick.randrange(controllers)
                        subs = [Sub(world, f"c{gone}-{i}-{turn}", pick.choice) if i % controllers == gone else s
                                for i, s in enumerate(subs)]
                    elif fault == "expire":
                        world.now += 2 * LEASE
                    elif fault == "resize":
                        self.assertEqual(world.revise(world.host.listed(), pick.choice((0, 1, slots))), "published")
                    else:
                        for task, row in [*world.host.listed()["leases"].items()][:1]:
                            world.host.desk.stop(task, row["generation"])
                world.revise(world.host.listed(), slots)
                world.drain(subs)
                world.complete()
                self.assertLessEqual(world.peak, slots)
                peaks[slots] = max(peaks[slots], world.peak)
        print(f"抜取り {2 * 4 * self.SEEDS}通り、故障 {dict(faults)}、枠ごとの同時予約の最大 {dict(peaks)}")
        self.assertGreater(peaks[12], 9)


@contextmanager
def patient(limit):
    """ロックの順番待ちだけを取り直す。BEGIN は何も実行していないので、二重にはならない。

    limit 秒以内に取れなければ失敗にする。期限を過ぎて取れた場合も失敗にする。
    key 付きの読取りと確定の失敗は取り直さない。"""
    begin, again = runtime.lock_step, []

    def wait(db, key=None, **kwargs):
        if key is not None:
            return begin(db, key, **kwargs)
        until = time.monotonic() + limit
        if kwargs.get("deadline") is not None:
            until = min(until, kwargs["deadline"])
        original = db.execute("PRAGMA busy_timeout").fetchone()[0]
        try:
            while True:
                remaining = int((until - time.monotonic()) * 1000)
                if remaining <= 0:
                    raise sqlite3.OperationalError("database is locked: wait limit reached")
                # Only BEGIN may borrow the remaining budget. Restore before the body/COMMIT.
                if remaining < original:
                    db.execute(f"PRAGMA busy_timeout={remaining}")
                try:
                    result = begin(db, **kwargs)
                except sqlite3.OperationalError as error:
                    if (not runtime._can_wait(db, error) or not original
                            or time.monotonic() >= until):
                        raise
                    again.append(1)
                    continue
                # SQLite and scheduling can still overshoot. The caller rolls back.
                if time.monotonic() >= until:
                    raise sqlite3.OperationalError("database is locked: obtained after the limit")
                return result
        finally:
            db.execute(f"PRAGMA busy_timeout={original}")

    with patch.object(runtime, "lock_step", wait):
        yield again


class Together(unittest.TestCase):
    def test_claim_checks_time_after_status_commit(self):
        for tick, valid in ((19, True), (20, False), (21, False), (None, False)):
            with self.subTest(tick=tick), tempfile.TemporaryDirectory() as tmp:
                world = World(Path(tmp) / "ledger.db", {"J1": "p"}, ["w"], 1)
                link = world.host
                candidate = link.offer()["candidates"]["w"]
                state = link._state

                def observe(db):
                    # Advance only at the final status COMMIT, after reading the live lease.
                    def trace(sql):
                        if sql == "COMMIT":
                            world.now = tick

                    db.set_trace_callback(trace)
                    return state(db)

                with patch.object(link, "_state", observe):
                    reply = link.claim("one", candidate, 20)
                self.assertEqual(world.now, tick)
                self.assertEqual(reply, dict(reply="reserved_once", generation=1, current=1, valid=valid))
                world.now = 21
                self.assertEqual(link.claim("one", candidate, 20),
                                 dict(reply="replay", generation=1, current=1, valid=False))
                self.assertEqual(link.desk.write("J1", 1, "w", TARGET, "p", "x"), "expired")
                self.assertEqual(world.rows("SELECT generation, state FROM leases"), [(1, "expired")])
                self.assertEqual(world.rows("SELECT * FROM writes"), [])

    def test_a_lock_that_is_never_released_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            holder = sqlite3.connect(path, isolation_level=None)
            try:
                holder.execute("BEGIN IMMEDIATE")
                with patient(4) as again, self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    with reserve.transaction(path):
                        pass
                self.assertTrue(again)  # 1回の待ち（3秒）で諦めず、上限で諦めた
            finally:
                holder.close()

    def retry(self, attempts, *args, code=sqlite3.SQLITE_BUSY, active=False):
        """時計と lock_step を差し替えて呼ぶ。attempts は試行ごとの（終わる時刻, 成功するか）。"""
        now, calls = [0.0], []

        def fake(db, *rest, **kwargs):
            now[0], free = attempts[len(calls)]
            calls.append(db.execute("PRAGMA busy_timeout").fetchone()[0])
            if not free:
                error = sqlite3.OperationalError("database is locked")
                error.sqlite_errorcode = code
                raise error

        with patch.object(time, "monotonic", lambda: now[0]), patch.object(runtime, "lock_step", fake):
            with closing(sqlite3.connect(":memory:", timeout=3)) as db:
                if active:
                    db.execute("BEGIN")
                with patient(30), self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    runtime.lock_step(db, *args)
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)
        return calls

    def test_a_lock_obtained_after_the_limit_fails(self):
        for end in (30, 32.45):
            self.assertEqual(self.retry([(29.5, False), (end, True)]), [3000, 500])

    def test_only_transient_entry_failures_are_retried(self):
        attempts = [(10, False)]
        self.assertEqual(self.retry(attempts, ("ns", "run", "step")), [3000])
        self.assertEqual(self.retry(attempts, active=True), [3000])
        for code in (None, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT):
            self.assertEqual(self.retry(attempts, code=code), [3000])

    def test_caller_deadline_and_original_timeout_survive_the_wrapper(self):
        with closing(sqlite3.connect(":memory:", timeout=3, isolation_level=None)) as db:
            with patch.object(time, "monotonic", return_value=10), patient(30):
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    runtime.lock_step(db, deadline=10, short=True)
                self.assertFalse(db.in_transaction)
                runtime.lock_step(db, deadline=10.5, short=True)
                self.assertTrue(db.in_transaction)
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 3000)

    def test_withdrawal_committed_between_attempts_blocks_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            world = World(path, {"J1": "p"}, ["w"], 1)
            desk = world.host.desk
            begin = runtime.lock_step
            with reserve.transaction(path) as holder:
                board = board_of(["J1", "T9"], ["w"], {})
                self.assertEqual(desk._publish(holder, board, {}, ["w"], 1, 2), "published")

                def release_on_busy(db, **kwargs):
                    db.execute("PRAGMA busy_timeout=10")
                    try:
                        return begin(db, **kwargs)
                    except sqlite3.OperationalError:
                        holder.commit()
                        raise

                with patch.object(runtime, "lock_step", release_on_busy), patient(5) as again:
                    result = desk.reserve("request", "J1", "w", TARGET, 100)
                    self.assertEqual(len(again), 1)
                    self.assertEqual(result, ("outside_grant", None))
            self.assertEqual(world.rows("SELECT request FROM leases"), [])

    @contextmanager
    def commit_busy(self, desk):
        # A reader allows BEGIN IMMEDIATE and changes, but prevents COMMIT.
        with closing(sqlite3.connect(desk.path)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM leases").fetchall()
            statements = []
            advance = desk._advance

            def observe(db):
                db.set_trace_callback(statements.append)
                db.execute("PRAGMA busy_timeout=10")
                return advance(db)

            with patient(1) as again, patch.object(desk, "_advance", observe):
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    yield
                self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertEqual(statements.count("COMMIT"), 1)
                self.assertEqual(statements.count("ROLLBACK"), 1)
                self.assertFalse(again)

    def test_commit_busy_does_not_repeat_or_leave_a_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            world = World(path, {"J1": "p"}, ["w"], 1)
            desk = world.host.desk
            args = ("request", "J1", "w", TARGET, 100)
            with self.commit_busy(desk):
                desk.reserve(*args)
            self.assertEqual(world.rows("SELECT request FROM leases"), [])
            self.assertEqual(desk.reserve(*args), ("reserved_once", 1))
            self.assertEqual(desk.reserve(*args), ("replay", 1))

    def test_recover_only_the_missing_phase_after_commit_busy(self):
        for phase in ("write", "stop"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                world = World(Path(tmp) / "ledger.db", {"J1": "p", "J2": "q"}, ["w"], 1)
                desk = world.host.desk
                args = ("request", "J1", "w", TARGET, 100)
                self.assertEqual(desk.reserve(*args), ("reserved_once", 1))
                if phase == "stop":
                    self.assertEqual(world.write(world.host, "J1", 1, "w"), "written")
                with self.commit_busy(desk):
                    if phase == "write":
                        world.write(world.host, "J1", 1, "w")
                    else:
                        desk.stop("J1", 1)

                # A refusal is not a completed cycle, even though no exception is raised.
                other = ("other", "J2", "w", TARGET, 100)
                self.assertEqual(desk.reserve(*other), ("worker_busy", None))
                restarted = Link(world.desk())
                self.assertEqual(restarted.desk.reserve(*args), ("replay", 1))
                lease = restarted.listed()["leases"]["J1"]
                self.assertEqual((lease["state"], lease["generation"]), ("pending", 1))
                self.assertEqual(lease["written"], phase == "stop")
                if not lease["written"]:
                    self.assertEqual(world.write(restarted, "J1", 1, "w"), "written")
                self.assertEqual(restarted.desk.stop("J1", 1), 1)
                self.assertEqual(world.rows("SELECT task,generation FROM writes"), [("J1", 1)])
                self.assertEqual(restarted.desk.reserve(*other), ("reserved_once", 1))
                self.assertEqual(restarted.desk.stop("J2", 1), 1)
                self.assertFalse(world.rows("SELECT task FROM leases WHERE state='pending'"))

    def test_threads_on_one_file(self):
        """2つの指揮担当の12手を、実際に同時に動かす。

        patient(PATIENCE) は12スレッド集中時の不変条件検証でロック偏りによるフレークを防ぐ試験専用の補助であり、
        本番の3秒待機上限超過時の挙動保証ではない（本番上限は unharness/test_runtime_lock.py で直接検証する）。
        """
        with tempfile.TemporaryDirectory() as tmp:
            paths = {f"J{i}": f"p{i % 15}" + "/sub" * (i // 15) for i in range(20)}
            world = World(Path(tmp) / "ledger.db", paths, [f"w{i}" for i in range(12)], 9)
            # 確認の間にも別の手が進むので、途中の確認は順序の試験で行い、ここでは結果を見る。
            world.offer, world.claim = Link.offer, Link.claim
            subs = [Sub(world, f"c{i % 2}-{i}", random.Random(i).choice) for i in range(12)]

            failed = threading.Event()

            def live(sub):
                try:
                    for _ in range(5000):
                        if failed.is_set():
                            return
                        if not sub.ended:
                            sub.step()
                except BaseException:
                    failed.set()  # 落ちた手の予約は残るので、他の手も止める
                    raise
            with patient(PATIENCE) as again, ThreadPoolExecutor(12) as pool:
                list(pool.map(live, subs))
            self.assertTrue(all(sub.ended for sub in subs))
            world.complete()
            print(f"同時実行 予約の応答 {dict(world.replies)}、ロックの取り直し {len(again)}回")


if __name__ == "__main__":
    unittest.main()
