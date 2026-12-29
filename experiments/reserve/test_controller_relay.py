"""指揮担当が2つのときの利用枠・引継ぎ・査読の独立を、模擬の担当で試す（#82②）。

python -B experiments/reserve/test_controller_relay.py
2つの指揮担当は、別々に開いた gui_relay.Supervisor で同じ台帳を使う。モデルの呼出しと送信は行わない。
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import product
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from allowance import Reading
from gui_relay import Peer, Transfer
from runtime import transaction
import test_gui_relay as relay
from test_gui_relay import BRIEF, candidate, task_for
from test_placement import TASK, WEEK

# 4人目は、同じ形式の道具を使う別の系列。作成者2人と依頼元を除いても、独立した査読者が残る。
ACTORS = {**relay.ACTORS, "other": ("openai", "other")}


class Two(unittest.TestCase):
    reopen, take = relay.Relay.reopen, relay.Relay.take

    def setUp(self):
        p = patch.dict(relay.ACTORS, ACTORS)
        p.start()
        self.addCleanup(p.stop)
        relay.Relay.setUp(self)
        self.hosts = self.host, self.reopen()

    def offer(self, host, source, actor, task, brief=BRIEF, **kw):
        return host.schedule(self.ui[source].peer, brief, task, [candidate(actor, task)], **kw)

    def state(self, *args, **kw):
        try:
            return self.offer(*args, **kw)["state"]
        except ValueError as exc:
            return str(exc)

    def close(self, host, actor, source, op, kind, contributors=None):
        """担当の提出から、指揮担当の確認と受領まで。"""
        run = self.take(actor, op)
        self.ui[actor].report(op.operation, 1, run, kind, "proof")
        host.confirm(op.operation, 1, run=run, evidence="proof", observed=(actor, ACTORS[actor][1]), target=op.target,
                     actuals={replace(WEEK, source=actor): 2}, decision=kind, blind=True, contributors=contributors)
        self.assertEqual(self.ui[source].receive(op.operation, 1, run, "proof"), kind)


class Allowance(Two):
    def test_one_allowance_for_both(self):
        """枠60・見積3に、25件ずつを順番または同時に頼む。どちらから頼んでも合計20件で止まる。"""
        for threads in (1, 8):
            with self.subTest(threads=threads):
                self.setUp()

                def ask(i):
                    task = task_for(f"t{i}", target=f"v{i}")
                    return self.offer(self.hosts[i % 2], ("codex", "claude")[i % 2], "ag", task)["state"]
                with ThreadPoolExecutor(threads) as pool:
                    states = Counter(pool.map(ask, range(50)))
                self.assertEqual(states, dict(reserved=20, waiting=30))
                # 使い切っていない担当への仕事は止まらない。
                self.assertEqual(self.state(self.hosts[1], "claude", "other", task_for("elsewhere", target="v99")), "reserved")

    def test_limit_stops_only_that_worker_until_it_recovers(self):
        first, second = self.hosts
        limited, free = task_for("limited"), task_for("free", target="v2")
        self.offer(first, "codex", "ag", limited)
        self.offer(second, "claude", "other", free)
        self.ui["ag"].ack(self.ui["ag"].listen()[0]["seq"])
        window = replace(WEEK, source="ag")
        first.ledger.observe(window, Reading(11, 650, 0, blocked=True))
        for host in self.hosts:
            self.assertEqual(self.state(host, "codex", "ag", task_for("more", target="v3")), "waiting")
            with self.assertRaisesRegex(ValueError, "not ready"):
                self.ui["ag"].start("limited", 1, limited.target, BRIEF.question)
        self.close(second, "other", "claude", free, "done")
        self.now = 12
        second.ledger.observe(window, Reading(12, 650, 60))
        runs = [self.ui["ag"].start("limited", 1, limited.target, BRIEF.question) for _ in range(2)]
        self.assertEqual([r["start"] for r in runs], [True, False])
        self.assertEqual(self.state(first, "codex", "ag", task_for("more", target="v3")), "reserved")


class Chain(Two):
    def stopped(self, x="ag", source="codex", children=()):
        """第1の指揮担当が頼んだ作業を、途中で止めて残りを保存する。"""
        edit = task_for("edit")
        self.offer(self.hosts[0], source, x, edit)
        run = self.take(x, edit)
        self.hosts[0].record_stop("edit", 1, target=edit.target, run=run, observed=(x, ACTORS[x][1]), reason="limit",
                                  evidence="stop", checkpoint="v2", remaining="rest", contributors=children,
                                  actuals={replace(WEEK, source=x): 1},
                                  terminated=True, children_terminated=True, edits_saved=True)
        return run


class Handover(Chain):
    def test_what_one_stopped_goes_on_once(self):
        """残りを両方の指揮担当が同時に頼んでも、引継ぎは1件。前の担当の遅れた報告は受け付けない。"""
        tally, rounds = Counter(), 20
        for i in range(rounds):
            self.setUp()
            run = self.stopped()
            brief = replace(BRIEF, previous="edit", remaining="rest")

            def go(k):
                return self.state(self.hosts[k], ("codex", "claude")[k], "other", task_for(f"next{k}", target="v2"), brief)
            with ThreadPoolExecutor(2) as pool:
                states = list(pool.map(go, (i % 2, 1 - i % 2)))
            tally.update(states)
            self.assertEqual(states.count("reserved"), 1, states)
            with self.assertRaises(ValueError):
                self.ui["ag"].report("edit", 1, run, "done", "late")
            with transaction(self.path) as db:
                rows = db.execute("SELECT operation FROM gui_jobs WHERE operation<>'edit'").fetchall()
            self.assertEqual([self.hosts[0].status("edit")["successor"]], [r[0] for r in rows])
        print(f"引継ぎの競争 {rounds}回 {dict(tally)}")

    def test_unstarted_work_moves_once(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                self.setUp()
                self.offer(self.hosts[0], "codex", "ag", self.job)
                move = Transfer(1, "limit", "no-start", "rest")
                states = [self.state(self.hosts[k], "codex", ("claude", "other")[k], self.job, switch=move) for k in order]
                self.assertEqual(states, ["reserved", "reconcile first"])

    def test_a_controller_cannot_touch_the_work_of_the_other(self):
        """権限外の操作。つなぎ直した後は、前の接続の遅れた操作も受け付けない。"""
        self.offer(self.hosts[0], "codex", "ag", self.job)
        run = self.take("ag", self.job)
        self.ui["ag"].report("one", 1, run, "done", "proof")
        old = self.ui["codex"]
        new = self.hosts[1].bind(Peer("codex", 2), candidate("codex", TASK).route, "gpt", 610)
        self.hosts[1].confirm("one", 1, run=run, evidence="proof", observed=("ag", "gemini"), target="tree1", decision="done",
                              actuals={replace(WEEK, source="ag"): 2})
        for session in (self.ui["claude"], self.ui["other"], old):
            for call in (lambda: session.view("one", 1), lambda: session.receive("one", 1, run, "proof"),
                         lambda: session.report("one", 1, run, "done", "proof")):
                with self.assertRaises(ValueError):
                    call()
        self.assertEqual(self.state(self.hosts[1], "claude", "other", self.job), "changed request")
        self.assertEqual([new.receive("one", 1, run, "proof") for _ in range(2)], ["done"] * 2)


class Independence(Chain):
    """実装Xの中断、別の指揮担当による引継ぎY、子作業Cの全組合せで、査読Zの可否を作成者の全員から求める。"""
    CHILDREN = [None, *product(("stop", "finish"), sorted(f for _, f in ACTORS.values()))]

    def chain(self, x, y, child):
        self.setUp()
        pair = (("child", child[1]),) if child else ()
        saved = pair if child and child[0] == "stop" else ()
        self.stopped(x, next(a for a in ACTORS if a != x), saved)
        rest, source = task_for("rest", target="v2"), next(a for a in reversed(ACTORS) if a != y)
        self.offer(self.hosts[1], source, y, rest, replace(BRIEF, previous="edit", remaining="rest"))
        self.close(self.hosts[1], y, source, rest, "done")
        known = {(x, ACTORS[x][1]), (y, ACTORS[y][1]), *saved}
        return known, known | set(pair)

    def review(self, z, writers, name, previous="rest"):
        task = task_for(name, "review", "v3")
        source = next(a for a in ACTORS if a != z)
        state = self.state(self.hosts[0], source, z, task, replace(BRIEF, previous=previous, remaining=name),
                           contributors=tuple(sorted(writers)))
        return task, source, state

    def approve(self, z, task, source, writers):
        try:
            self.close(self.hosts[1], z, source, task, "pass", tuple(sorted(writers)))
        except ValueError as exc:
            return str(exc)
        return "approved"

    def test_no_author_approves(self):
        tally = Counter()
        for x, y, child in product(ACTORS, ACTORS, self.CHILDREN):
            for z in ACTORS:
                known, authors = self.chain(x, y, child)
                own = any(z == a or ACTORS[z][1] == f for a, f in authors)
                with self.subTest(x=x, y=y, child=child, z=z):
                    # 中継の記録にある作成者を1人でも省くと、査読を頼めない。
                    for gone in known:
                        self.assertIn(self.review(z, authors - {gone}, f"less-{gone[0]}")[2],
                                      ("missing authors", "incomplete handoff lineage"))
                        tally["作成者を省いた依頼を拒否"] += 1
                    task, source, state = self.review(z, authors, "full")
                    self.assertEqual(state, "waiting" if own else "reserved")
                    if not own:
                        self.assertEqual(self.approve(z, task, source, authors), "approved")
                    tally["作成者の査読を拒否" if own else "独立した査読を承認"] += 1
                    # 引継ぎ先の子作業は中継の記録にない。頼む時に漏れても、確認の時に渡せば承認しない。
                    if own and not any(z == a or ACTORS[z][1] == f for a, f in known):
                        task, source, state = self.review(z, known, "late")
                        self.assertEqual((state, self.approve(z, task, source, authors)),
                                         ("reserved", "reviewer not independent"))
                        tally["漏れた子作業を確認で拒否"] += 1
        print(f"作成と査読の組合せ {len(ACTORS) ** 3 * len(self.CHILDREN)}通り {dict(tally)}")

    def test_review_without_its_origin_is_still_refused(self):
        """前の作業を示さず作成者も省いても、記録にある作成者には査読を頼めない。ホストの `verify` の有無によらない。"""
        for checked in (False, True):
            with self.subTest(checked=checked):
                known, _ = self.chain("ag", "claude", None)
                if checked:
                    for host in self.hosts:
                        host._verify = lambda job: job["purpose"] != "review" or job["brief"]["previous"] is not None
                left = known - {("ag", "gemini")}
                self.assertEqual(self.review("ag", left, "linked")[2], "incomplete handoff lineage")
                task, source, state = self.review("ag", left, "loose", None)
                self.assertEqual(state, "waiting")
                self.assertEqual(self.review("other", known, "right")[2], "reserved")


if __name__ == "__main__":
    unittest.main()
