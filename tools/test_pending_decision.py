# All pull request identifiers and revisions in this exercise are synthetic.
"""What waits for a decision is asked once, holds only itself back, and goes on once."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
from functools import lru_cache
from itertools import permutations, product
import json
import marshal
import os
import sqlite3
import subprocess
import sys
from threading import Barrier, Thread
import unittest
from unittest import mock

import instruction_watch
from instruction_watch import Watch
import pending_decision
from pending_decision import Pending
from next_work import select
from test_instruction_watch import Case as Base, ISSUE, OTHER, change
from test_workers import in_workers

V1 = {"head": "a" * 40, "base": "b" * 40, "tree": "c" * 40}
V2 = dict(V1, head="d" * 40, tree="e" * 40)
OP = "merge #63"
KEY = "decision:merge-63"
ANSWERS = {"dismiss": "合流の可否への回答"}


def one(name):
    """The conditions below read names their own way, apart from the code."""
    return name and name.strip().upper()


def on_disk(method):
    """Use real connections when the test reopens, copies or shares a database."""
    method.on_disk = True
    return method


class Case(Base):
    def setUp(self):
        if not getattr(getattr(self, self._testMethodName), "on_disk", False):
            self.in_memory()
        super().setUp()
        self.pending = Pending(self.watch)
        self.orders.update({url: {"dismiss": "目的の説明"} for url in self.issues})
        self.facts = {OP: self.ready()}
        self.board["tasks"][3].update(sources={}, needs=[])  # Only the permission is left, unless a case says more.
        self.patrol()

    def ready(self, target=V1, **changes):
        return dict(dict(target=target, steps={"draft解除": False, "合流": False}, read={}, checks={
            "ci": dict(target=target, passed=True),
            "review": dict(target=target, passed=True, by="codex", contributors=["claude"])}), **changes)

    def record(self, **changes):
        row = dict(dict(
            operation=OP, task="merge-63", target=V1, reason="decision", grounds="合流は個別の許可が必要", release="利用者の回答",
            next="integration", requires=["ci", "review"], steps=["draft解除", "合流"], adoption=None, decider="利用者",
            question="この版を合流してよいか"), **changes)
        if row["reason"] == "denied" and "refusal" not in row:  # Each call is another refusal unless a case says not.
            self.refusals = getattr(self, "refusals", 0) + 1
            row["refusal"] = f"log:{self.refusals}"
        return row

    def in_memory(self):
        """One record for each order, without a file for each."""
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        self.db = db

        @contextmanager
        def transaction(path):
            db.execute("SAVEPOINT act")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK TO act")
                raise
            finally:
                db.execute("RELEASE act")
        for module in (instruction_watch, pending_decision):
            patch = mock.patch.object(module, "transaction", transaction)
            patch.start()
            self.addCleanup(patch.stop)

    def reply(self, value="yes", target=V1, at=None, **changes):
        self.now += 1000
        return dict(dict(operation=OP, value=value, target=target, by="利用者", scope="この版の合流だけ",
                         reference=f"chat:{self.now}", version=None, observation=None, issued=at or self.now), **changes)

    def ask(self):
        (row,) = self.go()["ask"]
        self.pending.asked(OP, row["number"], f"chat:{row['number']}")
        self.assertEqual(self.go()["ask"], [])
        return row

    def post(self, cid, at, value="yes", dismiss=True, **changes):
        """An answer in an Issue, after the host handled the post itself."""
        ref = self.comment(cid, value, at)
        if dismiss:
            self.orders[ref] = ANSWERS
        self.patrol(60 * 24)
        return self.bound(ref, value, **changes)

    def bound(self, ref, value="yes", **changes):
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            row = db.execute("SELECT current,seen FROM refs WHERE ref=?", (ref,)).fetchone()
        return self.reply(value, reference=ref, version=row[0], observation=row[1], issued=None, **changes)

    def go(self, read=True):
        """One patrol: read the Issues and the facts, then see what can go on."""
        self.now += 60_000
        since = self.now
        if read:
            self.turn(self.confirm)
        return self.pending.resume(self.compared(), self.board, since=since)

    def compared(self, facts=None):
        """The host compared every post that it handled as something other than an answer."""
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            other = {r["ref"]: r["seen"] for r in db.execute("SELECT * FROM refs WHERE handled IS seen")
                     if self.orders.get(r["ref"]) != ANSWERS}
        return {name: dict(fact, read=dict(other, **fact["read"])) if isinstance(fact, dict) else fact
                for name, fact in (self.facts if facts is None else facts).items()}

    def requires(self, version="v1", **changes):
        """The list asks for this version of the decision."""
        self.board["tasks"][3]["sources"] = {KEY: version}
        self.board["observed"][KEY] = {"version": version, "reviewed": False}
        return dict(adoption={"key": KEY, "version": version}, **changes)

    def adopt(self, cid, at, version="v1"):
        ref = self.comment(cid, f"採用 {version}", at)
        self.orders[ref] = dict(change(), adopts={KEY: dict(version=version, tasks=["merge-63"])})
        self.patrol()
        return ref

    def reasons(self, found, operation=OP):
        return [row["reason"] for row in found["waiting"].get(operation, {"reasons": []})["reasons"]]

    def held(self):
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            return [r[0] for r in db.execute("SELECT kind FROM log WHERE kind IN ('held','answered','asked','resumed','settled') ORDER BY seq")]


class AskedOnce(Case):
    """委任内の再質問0件、質問の記録漏れ0件。"""
    def test_what_is_already_allowed_is_not_asked(self):
        # The original instruction can cover the operation for any version, or only this one.
        for target in (None, V1):
            with self.subTest(target):
                operation = f"{OP} {target is None}"
                self.pending.answer(self.reply(target=target, operation=operation))
                self.assertEqual(self.pending.hold(self.record(operation=operation, task=None, decider=None, question=None)), [])
                self.facts = {operation: self.ready()}
                found = self.go()
                self.assertEqual((found["ask"], found["clarify"], len(found["resumed"])), ([], [], 1))
                self.facts[operation]["steps"] = {"draft解除": True, "合流": True}
                self.go()

    def test_adoption_and_permission_are_separate(self):
        def held(**changes):
            return self.pending.hold(self.record(**self.requires(), **changes))
        self.assertEqual([r for r, _ in held()], ["adoption-missing", "permission-missing"])
        self.pending.answer(self.reply())
        self.assertEqual(self.reasons(self.go()), ["adoption-missing"])  # Permission adopts nothing,
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.assertEqual(len(self.go()["resumed"]), 1)
        self.pending.settle(OP, 1, "denied", "実行環境が拒否")
        self.assertEqual(self.reasons(self.go()), ["permission-missing"])  # and adoption permits nothing.

    def test_adoption_alone_does_not_run_the_operation(self):
        row = self.record(**self.requires())
        self.adopt(5, "2026-12-28T02:00:00Z")
        missing = self.pending.hold(row)
        self.assertEqual([r for r, _ in missing], ["permission-missing"])
        found = self.go()
        self.assertEqual((self.reasons(found), len(found["ask"])), (["permission-missing"], 1))

    def test_question_is_complete_and_put_once(self):
        for name in ("question", "decider", "grounds", "release", "next", "target", "steps"):
            for bad in (None, "", {}, []):
                with self.subTest(name, bad=bad), self.assertRaisesRegex(ValueError, name):
                    self.pending.hold(self.record(**{name: bad}))
        for name in self.record():
            with self.subTest(left_out=name), self.assertRaisesRegex(ValueError, f"missing: {name}$"):
                self.pending.hold({k: v for k, v in self.record().items() if k != name})
        with self.assertRaisesRegex(ValueError, "missing: decider、question"):
            self.pending.hold(self.record(question=None, decider=None))
        self.assertEqual(self.held(), [])
        self.pending.hold(self.record())
        self.pending.hold(self.record())
        self.assertEqual(self.held(), ["held"])
        first, again = self.go()["ask"], self.go()["ask"]  # It stays until it was put to the person.
        self.assertEqual(first, again)
        self.assertEqual({k: first[0][k] for k in ("operation", "target", "decider", "question", "grounds", "release", "next")},
                         {k: self.record()[k] for k in ("operation", "target", "decider", "question", "grounds", "release", "next")})
        self.pending.asked(OP, first[0]["number"], "chat:1")
        self.pending.hold(self.record(grounds="同じ質問で根拠だけを補足"))
        found = self.go()
        self.assertEqual((found["ask"], found["waiting"][OP]["asked"]), ([], "chat:1"))
        self.pending.asked(OP, first[0]["number"], "chat:2")  # Repeated.
        self.assertEqual(self.held(), ["held", "asked", "held"])
        self.pending.hold(self.record(question="今日中に合流してよいか"))
        (again,) = self.go()["ask"]
        self.assertEqual(again["question"], "今日中に合流してよいか")
        self.pending.asked(OP, again["number"], "chat:3")
        self.pending.hold(self.record(target=V2, question=again["question"]))  # Another version is another question.
        with self.assertRaisesRegex(ValueError, "not the question"):
            self.pending.asked(OP, first[0]["number"], "chat:1")
        self.facts[OP] = self.ready(V2)
        self.assertEqual([r["target"] for r in self.go()["ask"]], [V2])

    def test_failed_read_or_refusal_alone_asks_nobody(self):
        for reason in ("denied", "unavailable"):
            with self.subTest(reason):
                operation = f"{OP} {reason}"
                self.facts = {operation: self.ready()}
                self.pending.hold(self.record(operation=operation, task=None, reason=reason, decider=None, question=None))
                found = self.go()
                self.assertEqual((found["ask"], [r["next"] for r in found["clarify"] if r["operation"] == operation]),
                                 ([], ["integration"]))
                self.facts = {}
                self.assertEqual(self.go()["ask"], [])

    def test_unread_answer_is_not_asked_for(self):
        self.pending.hold(self.record())
        self.down.add(OTHER)
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-missing", "source-unread"]))
        self.down.clear()
        self.comment(5, "合流してよい", "2026-12-28T02:00:00Z")
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-missing", "post-unread"]))

    def test_decision_without_a_question_is_shown(self):
        row = self.record(**self.requires())
        board = self.view()
        missing = {r["decision"] for r in self.pending.view(board)["unrecorded"]}
        self.assertEqual(missing, {"decision:60", "decision:61", "decision:63", KEY})
        self.pending.hold(row)
        self.assertEqual({r["decision"] for r in self.pending.view(board)["unrecorded"]}, missing - {KEY})
        board["observed"]["decision:60"]["reviewed"] = True  # Settled, or no work that is left.
        board["tasks"][0]["state"] = "done"
        self.assertEqual([r["decision"] for r in self.pending.view(board)["unrecorded"]], ["decision:63"])


class OnlyItself(Case):
    """別件の誤停止0件。"""
    def test_only_the_operation_and_what_needs_it_wait(self):
        for row in self.board["tasks"]:
            row["sources"] = {}
        self.board["tasks"][3].update(needs=[], owners=["integration"])
        self.board["tasks"].append(dict(self.board["tasks"][4], id="after-63", title="有効化", owners=["process"], needs=["merge-63"], priority=0))
        self.board["tasks"][3]["priority"] = 0
        self.assertEqual(select(self.board)["assigned"]["integration"], "merge-63")
        before = copy.deepcopy(self.board)
        self.pending.hold(self.record(reason="denied", decider=None, question=None))
        found = self.pending.view(self.board)
        self.assertEqual(self.board, before)
        self.assertEqual(found["held"], {"merge-63": dict(operation=OP, followers=["after-63"])})
        plan = select(found["board"])
        self.assertEqual(set(plan["excluded"]), {"merge-63", "after-63"})
        self.assertEqual(plan["assigned"]["integration"], "skip-60")  # The same worker goes on with other work.
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)
        self.assertEqual(self.pending.view(self.board), found)  # Handed over by `resumed` alone.
        self.pending.settle(OP, 1, "stopped", "未実行を確認")
        self.assertEqual(self.pending.view(self.board), found)
        done = copy.deepcopy(self.board)
        done["tasks"][3]["state"] = "done"
        self.assertEqual(self.pending.view(done)["board"], done)
        self.facts[OP]["steps"] = {"draft解除": True, "合流": True}
        self.go()
        self.assertEqual(self.pending.view(self.board), dict(board=self.board, unrecorded=[], held={}))

    def test_ledger_books_other_work_and_what_needs_the_held_one_after_it(self):
        for row in self.board["tasks"]:
            row["sources"] = {}
        self.board["tasks"][3].update(needs=[], owners=["integration"], priority=0)
        self.board["tasks"].append(dict(self.board["tasks"][3], id="after-63", needs=["merge-63"]))
        link, publish = self.ledger()
        self.pending.hold(self.record())
        publish(self.pending.view(self.board)["board"])
        found = link.offer()["candidates"]
        self.assertEqual({row["task"] for row in found.values()}, {"docs-8", "fix-63", "skip-60", "ui-16"})
        link.claim("ui", found["ui"], self.now + 10**7)
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)
        publish(self.pending.view(self.board)["board"])
        self.assertEqual(link.offer()["candidates"]["integration"]["task"], "skip-60")
        self.facts[OP]["steps"] = {"draft解除": True, "合流": True}
        self.assertEqual(len(self.go()["done"]), 1)
        self.board["tasks"][3]["state"] = "done"
        publish(self.pending.view(self.board)["board"])
        self.assertEqual(link.offer()["candidates"]["integration"]["task"], "after-63")
        self.assertTrue(link.status("ui-16", 1)["valid"])  # Work that had begun goes on throughout.

    def test_one_unreadable_operation_does_not_hold_another(self):
        for operation in (OP, "post", "sync"):
            self.pending.hold(self.record(operation=operation, task=None))
            self.pending.answer(self.reply(operation=operation))
        self.facts = {OP: "broken", "sync": self.ready(checks={}), "post": self.ready()}
        found = self.go()
        self.assertEqual([r["operation"] for r in found["resumed"]], ["post"])
        self.assertEqual((self.reasons(found), self.reasons(found, "sync")),
                         (["facts-unavailable"], ["check-unavailable", "check-unavailable"]))

    def test_checked_post_about_other_work_holds_nothing(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        ref = self.comment(5, "#61 の候補", "2026-12-28T02:00:00Z")  # The host leaves it as a candidate.
        found = self.go()
        self.assertEqual((found["resumed"], self.reasons(found)), ([], ["post-unread"]))
        self.facts[OP]["read"] = {ref: self.bound(ref)["observation"]}
        self.edit(ref, "#63 の合流も待って", "2026-12-28T03:00:00Z")
        self.assertEqual(self.reasons(self.go()), ["post-unread"])  # Only that text was checked.
        self.facts[OP]["read"] = {ref: self.bound(ref)["observation"]}
        self.comment(6, "無関係な人の投稿", "2026-12-28T04:00:00Z", author="someone")
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_each_task_carries_one_operation(self):
        self.pending.hold(self.record())
        with self.assertRaisesRegex(ValueError, "its own task"):
            self.pending.hold(self.record(operation="sync"))
        self.pending.hold(self.record(operation="sync", task="docs-8"))
        self.facts[OP]["steps"] = {"draft解除": True, "合流": True}
        self.go()
        self.pending.hold(self.record(operation="deploy"))


class GoesOnOnce(Case):
    """回答の重複・遅着による二重実行0件。撤回済みの回答と旧版の合格では再開しない。"""
    def test_answer_goes_on_without_another_request(self):
        self.pending.hold(self.record())
        self.pending.asked(OP, self.go()["ask"][0]["number"], ISSUE)
        self.assertTrue(self.pending.answer(self.post(5, "2026-12-28T02:00:00Z")))
        found = self.go()
        self.assertEqual(found["resumed"], [dict(operation=OP, attempt=1, step="draft解除", target=V1, next="integration")])
        found = self.go()
        self.assertEqual((found["resumed"], self.reasons(found), found["ask"]), ([], ["result-unknown"], []))
        self.facts[OP]["steps"] = {"draft解除": True, "合流": True}
        self.assertEqual(self.go()["done"], [dict(operation=OP, target=V1)])
        self.assertEqual(self.go(), dict(resumed=[], ask=[], clarify=[], waiting={}, stop_check=[], done=[]))

    def test_every_order_of_repeats_goes_on_once(self):
        yes, other = self.reply(), self.reply()
        acts = [("answer", yes), ("answer", yes), ("answer", other), ("go", None), ("go", None), ("hold", None)]
        orders = {tuple(a[0] + str(a[1] and a[1]["reference"]) for a in order): order for order in permutations(acts)}
        start_time = self.now
        self.db.execute("SAVEPOINT start")
        for name, order in orders.items():
            self.db.execute("ROLLBACK TO start")
            self.now = start_time
            count = 0
            for act, row in [*order, ("go", None), ("answer", yes), ("go", None)]:
                if act == "go":
                    count += len(self.go()["resumed"])
                elif act == "answer":
                    self.pending.answer(row)
                elif not count:
                    self.pending.hold(self.record())
            self.assertEqual(count, 1, name)
        self.assertEqual(len(orders), 180)

    @on_disk
    def test_two_hosts_at_once_go_on_once(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.turn(self.confirm)
        gate, found, facts = Barrier(4), [], self.compared()

        def run():
            pending = Pending(self.open())
            gate.wait()
            found.extend(pending.resume(facts, self.board, since=self.now)["resumed"])
        threads = [Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([r["attempt"] for r in found], [1])

    def test_latest_answer_counts_in_every_order_of_arrival(self):
        answers = [self.reply("yes"), self.reply("no"), self.reply("yes"), self.reply("no")]
        self.pending.hold(self.record())
        start_time = self.now
        self.db.execute("SAVEPOINT start")
        for size in range(1, 5):
            for order in permutations(answers[:size]):
                self.db.execute("ROLLBACK TO start")
                self.now = start_time
                for row in order:
                    self.pending.answer(row)
                found = self.go()
                self.assertEqual(len(found["resumed"]), size % 2, size)
                self.assertEqual(found["ask"], [])  # A no is an answer, not a reason to ask again.

    def test_edited_or_removed_answer_does_not_go_on(self):
        for name in ("edited", "removed", "edited back"):
            with self.subTest(name):
                self.setUp()
                self.pending.hold(self.record())
                row = self.post(5, "2026-12-28T02:00:00Z")
                ref = row["reference"]
                self.pending.answer(row)
                if name == "removed":
                    self.issues[ISSUE][1].clear()
                    self.issues[ISSUE][0].update(comments=0, updated_at="2026-12-28T06:00:00Z")
                else:
                    self.edit(ref, "まだ合流しない", "2026-12-28T06:00:00Z")
                if name == "edited back":
                    self.go()
                    self.edit(ref, "yes", "2026-12-28T07:00:00Z")
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found)),
                                 ([], ["permission-missing" if name == "removed" else "permission-changed", "post-unread"]))
                with self.assertRaisesRegex(ValueError, "changed since"):
                    self.pending.answer(row)  # The earlier reading arrives again.
                if name == "removed":
                    with self.assertRaisesRegex(ValueError, "changed since"):
                        self.pending.answer(self.bound(ref))
                else:
                    self.pending.answer(self.bound(ref, "no" if name == "edited" else "yes"))
                    self.assertEqual(len(self.go()["resumed"]), name == "edited back")

    @on_disk
    def test_edited_or_withdrawn_adoption_does_not_go_on(self):
        key, row = KEY, self.record(**self.requires())
        self.pending.answer(self.reply())
        ref = self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.hold(row)
        start = (self.folder / "watch.db").read_bytes()
        issues = copy.deepcopy(self.issues)
        self.edit(ref, "保留", "2026-12-28T06:00:00Z")
        self.orders[ref] = None
        self.assertEqual(self.reasons(self.go()), ["adoption-changed", "post-unread"])
        (self.folder / "watch.db").write_bytes(start)
        self.issues = issues
        self.orders[self.comment(6, "撤回", "2026-12-28T06:00:00Z")] = dict(
            change(), adopts={key: dict(version=None, tasks=["merge-63"])})
        found = self.go()
        self.assertEqual((self.reasons(found), found["ask"], found["clarify"]), (["adoption-withdrawn"], [], []))
        (self.folder / "watch.db").write_bytes(start)
        ref = self.comment(7, "再採用か撤回", "2026-12-28T07:00:00Z")
        self.race(ref, change({}, {key: ["merge-63"]}),
                  dict(change(), adopts={key: dict(version=None, tasks=["merge-63"])}))
        self.orders[ref] = None
        found = self.go()
        self.assertEqual((self.reasons(found), found["ask"]), (["adoption-changed", "post-unread"], []))

    def test_answer_for_another_version_or_from_another_person_does_not_count(self):
        self.pending.hold(self.record(target=V2))
        self.facts[OP] = self.ready(V2)
        for row in (self.reply(target=V1), self.reply(target=V2, by="integration"), self.reply(target=V2, operation="other")):
            self.pending.answer(row)
            self.assertEqual(self.reasons(self.go()), ["permission-missing"])
        # A refusal of one version ends an earlier general permission too, and the new version is asked about.
        self.pending.answer(self.reply(target=None))
        self.pending.answer(self.reply("no", target=V1))
        found = self.go()
        self.assertEqual((self.reasons(found), len(found["ask"])), (["permission-missing"], 1))

    def test_differing_readings_hold_until_corrected(self):
        self.pending.hold(self.record())
        yes = self.post(5, "2026-12-28T02:00:00Z")
        no = dict(yes, value="no")
        self.pending.answer(yes)
        self.pending.answer(no)
        self.assertFalse(self.pending.answer(yes))
        self.assertEqual(self.reasons(self.go()), ["permission-conflicting"])
        with self.assertRaisesRegex(ValueError, "does not lift"):
            self.pending.answer(dict(yes, correct=True))
        self.assertTrue(self.pending.answer(dict(no, correct=True)))
        for row in (yes, no, dict(no, correct=True)):  # Late copies change nothing.
            self.assertFalse(self.pending.answer(row))
        self.assertEqual(self.reasons(self.go()), ["permission-refused"])
        # The same value for another scope is another reading too.
        wide = self.post(6, "2026-12-28T03:00:00Z")
        self.pending.answer(wide)
        self.pending.answer(dict(wide, scope="今後の合流すべて"))
        self.assertEqual(self.reasons(self.go()), ["permission-conflicting"])
        # Two answers of the same moment cannot be put in order.
        self.pending.answer(self.reply("yes", at=self.now))
        self.pending.answer(self.reply("no", at=self.now - 1000))
        self.assertEqual(self.reasons(self.go()), ["permission-conflicting"])

    def test_everything_is_checked_again(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        review = self.facts[OP]["checks"]["review"]
        ci = self.facts[OP]["checks"]["ci"]
        cases = {
            "target-changed": self.ready(target=V2, checks={"ci": ci, "review": review}),
            "check-outdated": self.ready(checks={"ci": dict(ci, target=V2), "review": review}),
            "check-failed": self.ready(checks={"ci": dict(ci, passed=False), "review": review}),
            "check-unavailable": self.ready(checks={"ci": dict(ci, passed=None), "review": review}),
            "review-not-independent": self.ready(checks={"ci": ci, "review": dict(review, by="claude")}),
            "step-unknown": self.ready(steps={"draft解除": False, "合流": None}),
            "facts-unavailable": None}
        cases = [*cases.items(), ("check-unavailable", self.ready(checks={"ci": ci, "review": dict(review, contributors=[])})),
                 ("step-unknown", self.ready(steps={"draft解除": False, "合流": True}))]
        for reason, facts in cases:
            with self.subTest(reason):
                self.facts[OP] = facts
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found), found["ask"]), ([], [reason], []))
                self.assertTrue(all(r["resume"] for r in found["waiting"][OP]["reasons"]))
        self.facts[OP] = self.ready()
        self.assertEqual(self.reasons(self.go(read=False)), ["source-unread", "source-unread"])
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_goes_on_from_the_first_unfinished_step(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.facts[OP]["steps"]["draft解除"] = True
        self.assertEqual(self.go()["resumed"][0]["step"], "合流")

    def test_operation_done_by_the_person_is_not_done_again(self):
        self.pending.hold(self.record())
        self.facts[OP] = self.ready(steps={"draft解除": True, "合流": True}, checks={})
        self.assertEqual(self.go()["done"], [dict(operation=OP, target=V1)])
        self.facts[OP] = self.ready()
        self.pending.answer(self.reply())
        self.assertEqual(self.go()["resumed"], [])
        with self.assertRaisesRegex(ValueError, "already done"):
            self.pending.hold(self.record(target=V2))

    def test_new_attempt_only_after_the_last_one_was_checked(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.go()
        self.assertEqual(self.go()["resumed"], [])  # A stop of the host here leaves the result unknown.
        with self.assertRaisesRegex(ValueError, "settle that attempt"):
            self.pending.hold(self.record(target=V2))
        for attempt in (0, 2, True, None):
            with self.assertRaises(ValueError):
                self.pending.settle(OP, attempt, "stopped", "未実行を確認")
        self.pending.settle(OP, 1, "stopped", "未実行を確認")
        self.pending.settle(OP, 1, "stopped", "再送")
        self.assertEqual([r["attempt"] for r in self.go()["resumed"]], [2])
        with self.assertRaisesRegex(ValueError, "last attempt"):
            self.pending.settle(OP, 1, "stopped", "遅着")
        self.assertEqual(self.go()["resumed"], [])
        self.pending.settle(OP, 2, "done", "合流を確認")
        with self.assertRaisesRegex(ValueError, "already settled"):
            self.pending.settle(OP, 2, "stopped", "遅着")
        self.assertEqual(self.go()["resumed"], [])

    def test_withdrawal_after_the_start_is_shown(self):
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.go()
        self.assertEqual(self.go()["stop_check"], [])
        self.pending.answer(self.reply("no"))
        self.assertEqual(self.go()["stop_check"], [dict(operation=OP, attempt=1, reasons=["permission-refused"])])


class Refused(Case):
    """拒否の迂回や停止の自己解除をしない。"""
    def test_refusal_outlasts_earlier_permission_and_question(self):
        self.pending.answer(self.reply(target=None))
        self.pending.hold(self.record())
        self.go()
        self.pending.settle(OP, 1, "denied", "実行環境が拒否")
        refused = self.now
        for _ in range(2):
            found = self.go()
            self.assertEqual(found["waiting"][OP]["denied"], refused)
            self.assertEqual((found["resumed"], found["ask"], len(found["clarify"])), ([], [], 1))
            self.pending.answer(self.reply(at=refused - 1))  # An answer alone does not put it either.
        self.pending.hold(self.record())  # The same question, put again on purpose.
        found = self.go()
        self.assertEqual((len(found["ask"]), found["clarify"]), (1, []))
        self.pending.answer(self.reply(at=self.now - 10 * 60_000))  # Given before the refusal, received late.
        self.assertEqual(self.go()["resumed"], [])
        self.pending.answer(self.reply())
        self.assertEqual([r["attempt"] for r in self.go()["resumed"]], [2])

    def test_refusal_recorded_with_a_question_puts_it(self):
        self.pending.hold(self.record())
        self.pending.asked(OP, self.go()["ask"][0]["number"], "chat:1")
        self.pending.hold(self.record(reason="denied"))
        found = self.go()
        self.assertEqual((len(found["ask"]), found["clarify"]), (1, []))

    def test_whoever_goes_on_cannot_release_it(self):
        with self.assertRaisesRegex(ValueError, "cannot release"):
            self.pending.hold(self.record(reason="denied", decider="integration"))
        self.pending.hold(self.record(decider="lead"))
        with self.assertRaisesRegex(ValueError, "cannot release"):  # Nor whoever leaves with that refusal.
            self.pending.hold(self.record(reason="denied", next="process", decider="integration"))
        self.setUp()
        # Also when it was refused only later.
        self.pending.answer(self.reply(by="integration"))
        self.pending.hold(self.record(decider=None, question=None))
        self.assertEqual(len(self.go()["resumed"]), 1)
        self.pending.settle(OP, 1, "denied", "実行環境が拒否")
        self.pending.answer(self.reply(by="integration"))
        self.assertEqual(self.go()["resumed"], [])

    def test_refusal_cannot_be_recorded_away(self):
        self.pending.answer(self.reply(target=None))
        self.pending.hold(self.record(reason="denied", decider=None, question=None))
        for reason, target in product(("decision", "unavailable"), (V1, V2)):
            self.pending.hold(self.record(reason=reason, target=target))
            self.facts[OP] = self.ready(target)
            self.assertEqual(self.reasons(self.go()), ["permission-missing"])


class RecordedAgain(Case):
    """記録し直し・訂正・担当の交代・古い現状で、拒否、必須条件、完了の判定を変えない。"""
    def hold(self, **changes):
        """Record it again if that is accepted at all. Either way the operation must not go on."""
        try:
            return self.pending.hold(self.record(**changes))
        except ValueError:
            return None

    def test_refused_worker_cannot_release_it_after_a_handover(self):
        """H1"""
        first = dict(decider=None, question=None)
        for refused, again in product(("denied", "no"), (
                dict(next="process", decider="integration"), dict(next="process", decider=None, question=None, reason="unavailable"),
                dict(next="integration", decider=None, question=None, reason="unavailable"), dict(next="process", decider="process"))):
            for early in (False, True):  # The answer is recorded before or after the change.
                for start in (first, {}):
                    with self.subTest(refused, again=again, early=early, start=start):
                        self.setUp()
                        self.pending.hold(self.record(reason="denied" if refused == "denied" else "unavailable", **start))
                        if refused == "no":
                            self.pending.answer(self.reply("no"))
                        if early:
                            self.pending.answer(self.reply(by="integration"))
                        self.hold(**again)
                        if not early:
                            self.pending.answer(self.reply(by="integration"))
                        self.assertEqual(self.go()["resumed"], [])

    def test_answer_without_the_right_to_it_never_counts_later(self):
        """H1"""
        self.pending.hold(self.record())
        yes = self.post(5, "2026-12-28T02:00:00Z", by="lead")
        self.pending.answer(yes)
        self.pending.hold(self.record(decider="lead"))
        self.assertEqual(self.go()["resumed"], [])
        self.pending.answer(dict(yes, correct=True, scope="言い換え"))
        found = self.go()
        self.assertEqual((found["resumed"], [r["decider"] for r in found["ask"]]), ([], ["lead"]))
        self.pending.answer(self.reply(by="lead"))
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_answer_before_the_hold_is_weighed_by_its_first_record(self):
        """H1"""
        self.pending.answer(self.reply(by="lead"))
        self.pending.hold(self.record())
        self.pending.hold(self.record(decider="lead"))
        self.assertEqual(self.reasons(self.go()), ["permission-missing"])

    def test_no_without_a_decider_is_lifted_only_by_the_same_person(self):
        """H1"""
        self.pending.hold(self.record(reason="unavailable", decider=None, question=None))
        self.pending.answer(self.reply("no"))
        self.pending.answer(self.reply(by="review"))
        self.assertEqual(self.reasons(self.go()), ["permission-refused"])
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_changed_no_restores_no_earlier_yes(self):
        """H2"""
        for how in ("corrected", "edited", "edited for another version", "removed"):
            with self.subTest(how):
                self.setUp()
                self.pending.hold(self.record())
                self.pending.answer(self.post(5, "2026-12-28T02:00:00Z"))
                no = self.post(6, "2026-12-28T03:00:00Z", "no")
                self.pending.answer(no)
                self.assertEqual(self.reasons(self.go()), ["permission-refused"])
                if how == "corrected":
                    for changes in ({}, dict(target=V2), dict(by="lead")):
                        with self.assertRaisesRegex(ValueError, "does not lift"):
                            self.pending.answer(dict(no, value="yes", correct=True, **changes))
                elif how == "removed":
                    self.issues[ISSUE][1].pop()
                    self.issues[ISSUE][0].update(comments=1, updated_at="2026-12-28T06:00:00Z")
                    self.facts[OP]["read"] = self.go()["waiting"][OP]["posts"]
                    self.assertEqual(list(self.facts[OP]["read"]), [no["reference"]])
                else:
                    self.edit(no["reference"], "yes", "2026-12-28T06:00:00Z")
                    self.go()
                    self.pending.answer(self.bound(no["reference"], target=V1 if how == "edited" else V2))
                found, left = self.go(), "permission-refused" if how == "corrected" else "permission-missing"
                self.assertEqual((found["resumed"], self.reasons(found), found["ask"]), ([], [left], []))  # Not asked again until a yes.
                self.pending.answer(self.post(7, "2026-12-28T07:00:00Z"))
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_yes_edited_into_a_no_ends_what_was_allowed_until_then(self):
        """H2"""
        self.pending.hold(self.record())
        early = self.post(5, "2026-12-28T02:00:00Z")
        self.pending.answer(early)
        self.pending.answer(self.post(6, "2026-12-28T03:00:00Z"))
        self.edit(early["reference"], "no", "2026-12-28T04:00:00Z")
        self.patrol()
        self.pending.answer(self.bound(early["reference"], "no"))
        self.assertEqual(self.reasons(self.go()), ["permission-refused"])

    def test_changed_yes_restores_no_earlier_yes(self):
        """H2"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply(target=None))
        yes = self.reply()
        self.pending.answer(yes)
        with self.assertRaisesRegex(ValueError, "nothing to correct"):
            self.pending.answer(dict(yes, reference="chat:unknown", correct=True))
        self.pending.answer(dict(yes, target=V2, correct=True))  # Taking a permission back is always accepted.
        self.assertEqual(self.reasons(self.go()), ["permission-missing"])

    def test_facts_from_before_the_last_record_give_nothing_back(self):
        """H3"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.now += 60_000
        since, old = self.now, copy.deepcopy(self.facts)
        self.turn(self.confirm)
        old = self.compared(old)
        self.assertEqual(self.pending.resume(old, self.board, since=since)["resumed"][0]["step"], "draft解除")
        self.now += 1000
        self.pending.settle(OP, 1, "stopped", "draft解除は実行済み。合流は未実行")
        for since in (since, self.now):  # The same moment counts as earlier.
            self.turn(self.confirm)
            found = self.pending.resume(old, self.board, since=since)
            self.assertEqual((found["resumed"], self.reasons(found)), ([], ["facts-outdated"]))
        self.facts[OP]["steps"]["draft解除"] = True
        self.assertEqual(self.go()["resumed"][0]["step"], "合流")

    def test_facts_from_before_the_hold_neither_start_nor_end_it(self):
        """H3"""
        self.pending.answer(self.reply(target=None))
        since = self.now
        self.now += 1000
        self.pending.hold(self.record())
        self.turn(self.confirm)
        done = {OP: self.ready(steps={"draft解除": True, "合流": True})}
        for facts in (self.facts, done):
            found = self.pending.resume(facts, self.board, since=since)
            self.assertEqual((found["resumed"], found["done"], self.reasons(found)), ([], [], ["facts-outdated"]))

    def test_steps_done_on_another_version_end_nothing(self):
        """H4"""
        self.pending.hold(self.record())
        self.pending.hold(self.record(target=V2))
        self.pending.answer(self.reply(target=None))
        done = {"draft解除": True, "合流": True}
        self.facts[OP] = self.ready(steps=done)
        for _ in range(2):
            found = self.go()
            self.assertEqual((found["resumed"], found["done"], self.reasons(found)), ([], [], ["done-elsewhere"]))
        self.facts[OP] = self.ready(V2, steps=done)
        self.assertEqual(self.go()["done"], [dict(operation=OP, target=V2)])

    def test_steps_done_on_another_version_leave_an_attempt_open(self):
        """H4"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.go()
        self.facts[OP] = self.ready(V2, steps={"draft解除": True, "合流": True})
        found = self.go()
        self.assertEqual((found["done"], self.reasons(found)), ([], ["result-unknown", "done-elsewhere"]))
        self.pending.settle(OP, 1, "done", "V1の合流を確認")
        self.assertEqual(self.go()["waiting"], {})

    def test_work_stays_taken_until_the_result_is_known(self):
        """H5"""
        for row in self.board["tasks"]:
            row["sources"] = {}
        self.board["tasks"][3].update(needs=[], owners=["integration"], priority=0)
        link, publish = self.ledger()
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.assertEqual(self.go()["resumed"][0]["next"], "integration")  # The one time it is handed over.
        self.pending.answer(self.reply("no"))
        self.assertEqual(len(self.go()["stop_check"]), 1)
        publish(self.pending.view(self.board)["board"])
        found = {row["task"] for row in link.offer()["candidates"].values()}
        self.assertEqual(found, {"docs-8", "fix-63", "skip-60", "ui-16"})

    def test_what_was_required_stays_required(self):
        """H6"""
        key = "decision:merge-63"
        adoption = {"key": key, "version": "v1"}
        for name, value in (("requires", []), ("requires", ["ci"]), ("adoption", None), ("steps", ["draft解除"]), ("task", "docs-8"),
                            ("adoption", dict(adoption, key="decision:60")), ("reason", None)):
            for target in (V1, V2):
                with self.subTest(name, value=value, target=target):
                    self.setUp()
                    self.orders[self.comment(5, "採用", "2026-12-28T02:00:00Z")] = change(
                        {}, {key: ["merge-63"], "decision:60": ["skip-60"]})
                    self.go()
                    self.pending.hold(self.record(adoption=adoption))
                    self.pending.answer(self.reply(target=None))
                    changes = {name: value} if name != "reason" else dict(reason="unavailable", decider=None, question=None)
                    with self.assertRaisesRegex(ValueError, "cannot be dropped"):
                        self.pending.hold(self.record(**dict(dict(adoption=adoption, target=target), **changes)))
        self.pending.hold(self.record(adoption=adoption, target=V2, requires=["ci", "review", "docs"]))  # More is fine.

    def test_adoption_cannot_go_back_to_an_earlier_one(self):
        """H6"""
        self.requires("v1")
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.answer(self.reply())
        self.pending.hold(self.record(**self.requires("v2")))
        self.assertEqual(self.reasons(self.go()), ["adoption-missing"])
        with self.assertRaisesRegex(ValueError, "cannot be dropped"):
            self.pending.hold(self.record(**self.requires("v1")))
        self.assertEqual(self.reasons(self.go()), ["adoption-outdated"])
        self.adopt(6, "2026-12-28T03:00:00Z")
        self.pending.hold(self.record(**self.requires("v1")))  # Decided after the other was recorded.
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_question_about_a_replaced_version_is_not_put(self):
        """M1"""
        self.pending.hold(self.record())
        self.facts[OP] = self.ready(V2)
        found = self.go()
        self.assertEqual((found["ask"], [r["next"] for r in found["clarify"]]), ([], ["integration"]))
        for facts in ({}, {OP: None}):  # Nor while the version is unknown.
            self.facts = facts
            found = self.go()
            self.assertEqual((found["ask"], found["clarify"]), ([], []))
        self.facts = {OP: self.ready(V2)}
        self.pending.hold(self.record(target=V2))
        self.assertEqual([r["target"] for r in self.go()["ask"]], [V2])
        self.pending.answer(self.reply(target=None))
        self.facts = {OP: self.ready()}
        found = self.go()  # Allowed for any version, but the record still has to follow the change.
        self.assertEqual((found["resumed"], [r["next"] for r in found["clarify"]]), ([], ["integration"]))

    def test_answer_recorded_under_the_wrong_name_can_be_corrected(self):
        """H1"""
        self.pending.hold(self.record())
        yes = self.reply(by="lead")
        self.pending.answer(yes)
        self.assertEqual(self.go()["resumed"], [])
        self.pending.answer(dict(yes, by="利用者", correct=True))
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_no_of_anyone_is_shown_and_not_asked_about(self):
        """H2"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply("no", by="integration"))
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-refused"]))

    def test_facts_from_before_a_resume_do_not_end_it(self):
        """H3"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)
        done = {OP: self.ready(steps={"draft解除": True, "合流": True})}
        found = self.pending.resume(done, self.board, since=self.now)
        self.assertEqual((found["done"], self.reasons(found)), ([], ["result-unknown"]))
        self.now += 1
        self.assertEqual(len(self.pending.resume(done, self.board, since=self.now)["done"]), 1)

    def test_adoption_is_compared_from_when_it_was_required(self):
        """H6"""
        key = "decision:merge-63"
        for before in (True, False):  # Only v1 is ever adopted.
            first, second = ({"key": key, "version": v} for v in (("v2", "v1") if before else ("v1", "v2")))
            with self.subTest(before=before):
                self.setUp()
                self.requires("v1")
                self.pending.hold(self.record(adoption=first))
                self.adopt(5, "2026-12-28T02:00:00Z")
                if before:  # Adopted before the same requirement was only recorded again.
                    self.pending.hold(self.record(adoption=first, grounds="根拠を補足"))
                    self.pending.hold(self.record(adoption=second))
                else:  # Adopted before the other version was required.
                    self.pending.hold(self.record(adoption=second))
                    with self.assertRaisesRegex(ValueError, "cannot be dropped"):
                        self.pending.hold(self.record(adoption=first))


class AsItIsNow(Case):
    """保留時の写しではなく、今の一覧・投稿・工程の順序と突き合わせて再開する。"""
    def test_list_that_asks_for_another_version_holds_it(self):
        """H1"""
        self.pending.hold(self.record(**self.requires("v1")))
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.requires("v2")
        self.pending.answer(self.reply())
        found = self.go()
        self.assertEqual((found["resumed"], found["ask"]), ([], []))
        self.assertEqual((self.reasons(found), [r["next"] for r in found["clarify"]]), (["adoption-outdated"], ["integration"]))
        board = self.view()
        self.assertEqual([r["decision"] for r in self.pending.view(board)["unrecorded"] if r["task"] == "merge-63"], [KEY])
        self.adopt(6, "2026-12-28T03:00:00Z", "v2")  # Received, but the record still names the other one.
        self.pending.answer(self.reply())
        self.assertEqual(self.reasons(self.go()), ["adoption-outdated"])
        self.pending.hold(self.record(**self.requires("v2")))
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_record_that_follows_the_list_still_needs_the_receipt(self):
        """H1"""
        self.pending.hold(self.record(**self.requires("v1")))
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.hold(self.record(**self.requires("v2")))
        self.pending.answer(self.reply())
        self.assertEqual(self.reasons(self.go()), ["adoption-missing"])

    def test_decision_that_the_list_dropped_or_added_is_put_in_order_first(self):
        """H1"""
        self.pending.hold(self.record(**self.requires()))
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.answer(self.reply())
        self.board["tasks"][3]["sources"] = {}
        self.assertEqual(self.reasons(self.go()), ["adoption-outdated"])
        self.requires()
        self.board["tasks"][3]["sources"]["decision:60"] = "v1"
        found = self.go()
        self.assertEqual((self.reasons(found), len(found["clarify"]), found["ask"]), (["adoption-unrecorded"], 1, []))
        ref = self.comment(6, "採用", "2026-12-28T03:00:00Z")
        self.orders[ref] = change({}, {"decision:60": ["merge-63"]})
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_everything_else_that_the_list_requires_holds_it_too(self):
        """H1"""
        task = self.board["tasks"][3]
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        cases = {"dependency": dict(needs=["fix-63"]), "dependency-unknown": dict(needs=["gone"]), "done": dict(state="done"),
                 "source-unreviewed": dict(sources={"review:63": "v1"}), "source-changed": dict(sources={"review:63": "v0"}),
                 "source-unavailable": dict(sources={"review:0": "v1"}), "state-unknown": dict(state=None)}
        for reason, changes in cases.items():
            with self.subTest(reason):
                self.board["tasks"][3] = dict(task, **changes)
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found)), ([], [reason]))
                self.assertTrue(all(r["resume"] for r in found["waiting"][OP]["reasons"]))
        self.board["tasks"][3] = dict(task, sources={KEY: "v1"})
        self.board["observed"][KEY] = {"version": "v1", "reviewed": None}  # Not known, so an adoption is no substitute.
        self.assertIn("source-unavailable", self.reasons(self.go()))
        self.board["tasks"].pop(3)
        self.assertEqual(self.reasons(self.go()), ["state-unknown"])
        # As this record itself shows it. Who goes on is named there too, so the list needs no owner.
        self.board["tasks"].insert(3, dict(task, state="reserved", owners=[]))
        self.now += 1000
        self.turn(self.confirm)
        found = self.pending.resume(self.compared(), dict(self.board, tasks=None), since=self.now)
        self.assertEqual(self.reasons(found), ["list-unavailable"])
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_handled_post_holds_until_it_was_compared(self):
        """H2"""
        self.pending.hold(self.record())
        self.pending.answer(self.post(4, "2026-12-28T01:30:00Z"))
        no = self.post(5, "2026-12-28T02:00:00Z", "no")  # Handled as an answer, and not recorded yet.
        for _ in range(2):
            found = self.go()
            self.assertEqual((found["resumed"], self.reasons(found)), ([], ["post-unread"]))
            self.assertEqual(found["waiting"][OP]["posts"], {no["reference"]: no["observation"]})
        self.pending.answer(no)
        self.assertEqual(self.reasons(self.go()), ["permission-refused"])

    def test_nobody_is_asked_while_a_handled_answer_is_not_recorded(self):
        """H2"""
        self.pending.hold(self.record())
        yes = self.post(5, "2026-12-28T02:00:00Z")
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-missing", "post-unread"]))
        self.pending.answer(yes)
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_post_that_answers_nothing_passes_once_it_was_compared(self):
        """H2"""
        self.pending.hold(self.record())
        self.pending.answer(self.post(4, "2026-12-28T01:30:00Z"))
        other = self.post(5, "2026-12-28T02:00:00Z", "別の作業の話")
        self.facts[OP]["read"] = {other["reference"]: other["observation"] - 1}
        self.assertEqual(self.reasons(self.go()), ["post-unread"])  # Only another text of it was compared.
        self.facts[OP]["read"] = {other["reference"]: other["observation"]}
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_handled_post_from_before_the_yes_cannot_take_it_back(self):
        """H2"""
        self.pending.hold(self.record())
        self.post(5, "2026-12-28T02:00:00Z", "no")
        self.pending.answer(self.post(6, "2026-12-28T03:00:00Z"))
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_handled_post_of_the_same_moment_is_compared(self):
        """H2"""
        self.pending.hold(self.record())
        self.pending.answer(self.post(5, "2026-12-28T02:00:00Z"))
        self.pending.answer(self.post(6, "2026-12-28T02:00:00Z", "no"))
        self.assertEqual(self.go()["resumed"], [])
        self.setUp()
        self.pending.hold(self.record())
        self.pending.answer(self.post(5, "2026-12-28T02:00:00Z"))
        self.post(6, "2026-12-28T02:00:00Z", "no")
        self.assertEqual(self.reasons(self.go()), ["post-unread"])

    def test_older_post_that_nobody_handled_holds(self):
        """H2: it can be about something else than the permission, such as the adoption."""
        self.pending.hold(self.record())
        self.pending.answer(self.reply(at=self.now + 1000))
        self.comment(5, "未処理", "2026-12-21T00:00:00Z")
        self.assertEqual(self.reasons(self.go()), ["post-unread"])

    @on_disk
    def test_post_from_before_the_watch_began_is_left_out(self):
        """H2: until it changes."""
        for how in ("same", "removed", "edited"):
            with self.subTest(how):
                self.setUp()
                old = self.comment(5, "以前の投稿", "2026-12-21T00:00:00Z")
                self.watch = Watch(self.folder / "later.db", [ISSUE, OTHER], ["owner"], mode="trial",
                                   clock=lambda: self.now, since=instruction_watch.instant("2026-12-22T00:00:00Z"))
                self.pending = Pending(self.watch)
                self.patrol()
                self.pending.hold(self.record())
                if how != "removed":
                    self.pending.answer(self.reply())
                else:
                    self.issues[ISSUE][1].pop()
                    self.issues[ISSUE][0].update(comments=0, updated_at="2026-12-28T06:00:00Z")
                if how == "edited":
                    self.edit(old, "no", "2026-12-28T06:00:00Z")
                self.now += 60_000
                self.turn(self.confirm)
                found = self.pending.resume(self.facts, self.board, since=self.now)
                self.assertEqual(self.reasons(found), dict(
                    same=[], removed=["permission-missing", "post-unread"], edited=["post-unread"])[how])
                if how == "removed":
                    self.pending.answer(self.reply())  # Later than the post was, so nothing is left to compare.
                    self.turn(self.confirm)
                    found = self.pending.resume(self.facts, self.board, since=self.now)
                self.assertEqual((len(found["resumed"]), self.reasons(found)),
                                 (0, ["post-unread"]) if how == "edited" else (1, []))

    def test_only_the_adoption_is_left_to_ask(self):
        """H1"""
        self.pending.hold(self.record(**self.requires()))
        self.pending.answer(self.reply())
        found = self.go()
        self.assertEqual((self.reasons(found), len(found["ask"]), found["clarify"]), (["adoption-missing"], 1, []))

    def test_post_that_was_removed_or_edited_is_compared_again(self):
        """H2"""
        for how in ("removed", "edited"):
            with self.subTest(how):
                self.setUp()
                self.pending.hold(self.record())
                self.pending.answer(self.post(5, "2026-12-28T02:00:00Z"))
                other = self.post(6, "2026-12-28T03:00:00Z", "別の作業の話")
                self.facts[OP]["read"] = {other["reference"]: other["observation"]}
                if how == "removed":
                    self.issues[ISSUE][1].pop()
                    self.issues[ISSUE][0].update(comments=1, updated_at="2026-12-28T06:00:00Z")
                else:
                    self.edit(other["reference"], "no", "2026-12-28T06:00:00Z")
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found)), ([], ["post-unread"]))

    def test_steps_keep_their_order(self):
        """H3"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        with self.assertRaisesRegex(ValueError, "steps: .*reordered"):
            self.pending.hold(self.record(steps=["合流", "draft解除"]))
        with self.assertRaisesRegex(ValueError, "steps: .*reordered"):
            self.pending.hold(self.record(steps=["合流", "確認", "draft解除"], target=V2))
        self.pending.hold(self.record(steps=["確認", "draft解除", "再確認", "合流"]))  # More in between is fine.
        self.facts[OP]["steps"] = {"確認": True, "draft解除": False, "再確認": False, "合流": False}
        self.assertEqual(self.go()["resumed"][0]["step"], "draft解除")

    def test_one_person_never_decides_and_goes_on(self):
        """M1"""
        for reason in ("decision", "denied", "unavailable"):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, "cannot release it. Name another"):
                self.pending.hold(self.record(reason=reason, next="利用者"))
        self.assertEqual(self.held(), [])
        self.pending.hold(self.record())  # Named as the message says.
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_decider_who_was_to_go_on_is_replaced_after_a_refusal(self):
        """M1"""
        self.pending.hold(self.record())
        given = self.now
        self.pending.hold(self.record(next="lead", decider="integration"))
        self.pending.answer(self.reply("no", by="integration", at=given))  # From when they were to go on.
        self.pending.answer(self.reply(by="integration"))
        found = self.go()
        self.assertEqual((found["resumed"], found["ask"], len(found["clarify"])), ([], [], 1))
        self.assertEqual(self.reasons(found), ["permission-refused", "decider-conflict"])
        with self.assertRaisesRegex(ValueError, "Name another decider"):
            self.pending.hold(self.record(next="process", decider="integration"))
        self.pending.hold(self.record(next="lead"))
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_correction_does_not_lift_a_refusal(self):
        """M2"""
        for issued in ("same", "later"):
            with self.subTest(issued):
                self.setUp()
                self.pending.hold(self.record())
                no = self.reply("no")
                self.pending.answer(no)
                self.now += 60_000
                yes = dict(no, value="yes", issued=self.now if issued == "later" else no["issued"])
                with self.assertRaisesRegex(ValueError, "its own reference"):
                    self.pending.answer(dict(yes, correct=True))
                self.assertEqual(self.reasons(self.go()), ["permission-refused"])
                self.pending.answer(self.reply())  # A new answer with its own reference does.
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_one_reference_has_one_time(self):
        """M2"""
        self.pending.hold(self.record())
        no = self.reply("no")
        self.pending.answer(dict(no, operation="other"))
        for row in (dict(no, issued=no["issued"] - 1), dict(no, value="yes", issued=no["issued"] - 1)):
            with self.assertRaisesRegex(ValueError, "its own reference"):
                self.pending.answer(row)
        self.assertTrue(self.pending.answer(no))

    def test_correction_can_always_take_a_permission_back(self):
        """M2"""
        self.pending.hold(self.record())
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.answer(dict(yes, value="no", correct=True))
        self.assertEqual(self.reasons(self.go()), ["permission-refused"])


class OneName(Case):
    """名前の表記が違っても、同じ人・同じ系列として扱う。"""
    def test_spelling_gives_nobody_a_right(self):
        """H1"""
        for refused, name in product(("denied", "no"), ("Integration", "INTEGRATION")):
            with self.subTest(refused, name=name):
                self.setUp()
                for reason in ("denied", "decision"):
                    with self.assertRaisesRegex(ValueError, "cannot release"):
                        self.pending.hold(self.record(reason=reason, decider=name))
                self.pending.hold(self.record(reason="denied" if refused == "denied" else "unavailable", decider=None, question=None))
                if refused == "no":
                    self.pending.answer(self.reply("no", by="integration"))
                self.pending.answer(self.reply(by=name))
                self.assertEqual(self.go()["resumed"], [])
                with self.assertRaisesRegex(ValueError, "cannot release"):
                    self.pending.hold(self.record(next="process", decider=name))
                self.pending.hold(self.record())
                self.pending.answer(self.reply())
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_blank_or_hidden_letters_are_not_accepted(self):
        """H1"""
        for name in ("integration ", " integration", "integration\n", "integration\u3000", "integration\u200b"):
            with self.subTest(name):
                self.setUp()
                for changes in (dict(reason="denied", decider=name), dict(next=name)):
                    with self.assertRaisesRegex(ValueError, "spaces"):
                        self.pending.hold(self.record(**changes))
                with self.assertRaisesRegex(ValueError, "spaces"):
                    self.pending.answer(self.reply(by=name))
                self.assertEqual(self.held(), [])
                self.pending.hold(self.record())
                self.pending.answer(self.reply())
                for changes in (dict(by=name), dict(contributors=["claude", name])):
                    self.facts[OP]["checks"]["review"] = dict(self.ready()["checks"]["review"], **changes)
                    found = self.go()
                    self.assertEqual((found["resumed"], self.reasons(found)), ([], ["check-unavailable"]))

    def test_reviewer_is_no_contributor_under_another_spelling(self):
        """H1"""
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        for by, known in (("Codex", ["codex"]), ("codex", ["claude", "CODEX"])):
            self.facts[OP]["checks"]["review"].update(by=by, contributors=known)
            found = self.go()
            self.assertEqual((found["resumed"], self.reasons(found)), ([], ["review-not-independent"]))
        self.facts[OP]["checks"]["review"].update(by="Codex", contributors=["Claude"])
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_one_person_under_another_spelling_keeps_the_right(self):
        """H1"""
        self.pending.hold(self.record(decider="Lead Reviewer"))
        self.pending.asked(OP, self.go()["ask"][0]["number"], "chat:1")
        self.pending.hold(self.record(decider="lead reviewer"))  # The same question to the same person.
        self.assertEqual(self.go()["ask"], [])
        self.pending.answer(self.reply("no", by="LEAD REVIEWER"))
        yes = self.reply(by="lead reviewer")
        self.pending.answer(yes)
        self.assertFalse(self.pending.answer(dict(yes, by="Lead Reviewer")))  # Read twice, not two readings.
        self.assertEqual(len(self.go()["resumed"]), 1)
        self.setUp()
        self.pending.hold(self.record(reason="unavailable", decider=None, question=None))
        self.pending.answer(self.reply("no", by="lead"))
        self.pending.answer(self.reply(by="Lead"))
        self.assertEqual(len(self.go()["resumed"]), 1)


    def test_right_lost_under_one_spelling_stays_lost(self):
        """H1"""
        self.pending.hold(self.record(next="Lead"))
        self.pending.hold(self.record(next="process", reason="denied"))
        with self.assertRaisesRegex(ValueError, "cannot release"):
            self.pending.hold(self.record(next="process", decider="lead"))
        self.setUp()
        self.pending.hold(self.record())
        early = self.reply(by="lead")
        self.pending.answer(early)  # Not the one to answer then.
        self.pending.hold(self.record(decider="lead"))
        self.pending.answer(dict(early, by="Lead", correct=True))
        self.assertEqual(self.go()["resumed"], [])
        self.setUp()
        self.pending.hold(self.record(next="process", reason="denied", decider=None, question=None))
        self.pending.answer(self.reply(by="lead"))
        with self.assertRaisesRegex(ValueError, "permission-missing"):  # The yes ends when its author is to go on.
            self.pending.hold(self.record(next="Lead", decider=None, question=None))


class OpenQuestion(Case):
    """今の版で、答えがなく、まだ送っていない質問だけを出す。"""
    def test_answer_for_another_version_does_not_put_it_again(self):
        """M1"""
        for value in ("yes", "no"):
            with self.subTest(value):
                self.setUp()
                self.pending.hold(self.record())
                number = self.ask()["number"]
                self.pending.answer(self.reply(value, target=V2))
                found = self.go()
                self.assertEqual((found["ask"], found["waiting"][OP]["asked"]), ([], f"chat:{number}"))
                self.pending.answer(self.reply())
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_older_answer_does_not_put_it_again(self):
        """M1: it was given before the refusal that the question is about."""
        self.pending.hold(self.record(reason="denied"))
        self.ask()
        self.pending.answer(self.reply(at=self.start_of(self.held_at())))
        self.assertEqual(self.go()["ask"], [])
        self.setUp()
        self.pending.hold(self.record())
        old = self.reply(target=None)
        self.pending.answer(self.reply("no"))
        self.pending.hold(self.record(target=V2))
        self.facts[OP] = self.ready(V2)
        self.ask()
        self.pending.answer(old)
        self.assertEqual(self.go()["ask"], [])

    def held_at(self):
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            return db.execute("SELECT max(at) FROM log WHERE kind='held'").fetchone()[0]

    @staticmethod
    def start_of(at):
        return at - 1

    def test_unknown_steps_do_not_hide_another_version(self):
        """M2"""
        self.pending.hold(self.record())
        for steps in ({}, {"draft解除": None, "合流": False}, {"draft解除": False, "合流": True}):
            with self.subTest(steps):
                self.facts[OP] = self.ready(V2, steps=steps)
                found = self.go()
                self.assertEqual((found["resumed"], found["ask"], [r["next"] for r in found["clarify"]]), ([], [], ["integration"]))
                self.assertLessEqual({"target-changed", "step-unknown"}, set(self.reasons(found)))
                self.facts[OP] = self.ready(steps=steps)  # The question about this version is still a question.
                found = self.go()
                self.assertEqual((len(found["ask"]), found["clarify"]), (1, []))

    def test_no_is_not_asked_about_for_want_of_an_adoption(self):
        """M3"""
        for sent in (False, True):
            with self.subTest(sent):
                self.setUp()
                self.pending.hold(self.record(**self.requires()))
                if sent:
                    self.ask()
                self.pending.answer(self.reply("no"))
                found = self.go()
                self.assertEqual((found["ask"], self.reasons(found)), ([], ["adoption-missing", "permission-refused"]))
                self.adopt(5, "2026-12-28T02:00:00Z")  # A new permission still lifts it.
                self.pending.answer(self.reply())
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_answered_question_is_not_put_again_for_want_of_an_adoption(self):
        """M3"""
        self.pending.hold(self.record(**self.requires()))
        self.ask()
        yes = self.reply()
        self.pending.answer(yes)
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["adoption-missing"]))
        self.pending.answer(dict(yes, value="no", correct=True))
        self.assertEqual(self.go()["ask"], [])
        self.setUp()
        self.pending.hold(self.record(**self.requires()))
        for value in ("yes", "no"):  # Two answers of one moment are to be compared, not asked about.
            self.pending.answer(self.reply(value, at=self.now - (value == "no") * 1000))
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["adoption-missing", "permission-conflicting"]))

    def test_edited_answer_is_compared_and_not_asked_about(self):
        """M3"""
        self.pending.hold(self.record(**self.requires()))
        row = self.post(5, "2026-12-28T02:00:00Z")
        self.pending.answer(row)
        self.edit(row["reference"], "書き直した", "2026-12-28T03:00:00Z")
        self.turn(self.confirm)
        self.facts[OP]["read"] = {row["reference"]: self.bound(row["reference"])["observation"]}
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["adoption-missing", "permission-changed"]))

    def test_no_that_still_stands_is_not_asked_about(self):
        """M3"""
        self.pending.hold(self.record())
        self.ask()
        self.pending.answer(self.reply("no"))
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.answer(dict(yes, target=V2, correct=True))
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-refused"]))
        self.pending.answer(self.reply())
        self.pending.answer(self.reply("no", target=V2))  # It ends a permission that was there, so there is a question again.
        self.assertEqual(self.reasons(self.go()), ["permission-missing"])
        self.ask()

    def test_answer_of_someone_else_leaves_the_question_put(self):
        """M1"""
        self.pending.hold(self.record())
        self.ask()
        self.pending.answer(self.reply(by="lead"))
        self.assertEqual(self.go()["ask"], [])

    def test_new_question_after_a_refusal_is_put(self):
        """M3"""
        self.pending.hold(self.record(**self.requires()))
        self.ask()
        self.pending.hold(self.record(reason="denied", **self.requires()))  # Refused, and asked about on purpose.
        self.ask()
        self.pending.answer(self.reply("no"))
        self.pending.hold(self.record(target=V2, **self.requires()))  # So is another version.
        self.facts[OP] = self.ready(V2)
        self.ask()
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.answer(self.reply(target=V2))
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_late_note_of_a_question_does_not_hide_it(self):
        """M1: the answer was recorded first, and fell away later."""
        self.pending.hold(self.record())
        number = self.go()["ask"][0]["number"]
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.asked(OP, number, "chat:1")
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()
        self.setUp()
        self.pending.hold(self.record(decider="Lead"))
        self.ask()
        yes = self.reply(by="lead")
        self.pending.answer(yes)
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()

    def test_adoption_that_the_list_dropped_stays_required(self):
        """L1: known limit. The list has to name it again, or someone has to decide."""
        self.pending.hold(self.record(**self.requires()))
        self.adopt(5, "2026-12-28T02:00:00Z")
        self.pending.answer(self.reply())
        self.board["tasks"][3]["sources"] = {}
        with self.assertRaisesRegex(ValueError, "cannot be dropped"):
            self.pending.hold(self.record())
        self.assertEqual(self.reasons(self.go()), ["adoption-outdated"])
        self.requires()
        self.assertEqual(len(self.go()["resumed"]), 1)


    def test_note_of_an_earlier_question_does_not_hide_the_new_one(self):
        """M1: the note is sent again, or comes for the first time after the answer fell away."""
        for sent in (True, False):
            with self.subTest(sent):
                self.setUp()
                self.pending.hold(self.record())
                number = self.ask()["number"] if sent else self.go()["ask"][0]["number"]
                for _ in range(2):  # Each question has a number of its own.
                    yes = self.reply()
                    self.pending.answer(yes)
                    self.pending.answer(dict(yes, target=V2, correct=True))
                    with self.assertRaisesRegex(ValueError, "not the question"):
                        self.pending.asked(OP, number, "chat:1")
                    (row,) = self.go()["ask"]
                    self.assertNotEqual(row["number"], number)
                    number = self.ask()["number"]
                    self.assertEqual(self.go()["waiting"][OP]["asked"], f"chat:{number}")

    def test_note_after_the_answer_still_counts_for_the_adoption(self):
        """M1: the permission stands, so the question that was put is the one that is open."""
        self.pending.hold(self.record(**self.requires()))
        number = self.go()["ask"][0]["number"]
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.asked(OP, number, "chat:1")
        self.assertEqual(self.go()["ask"], [])
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()
        self.pending.answer(self.reply())  # Whichever question was put, only the adoption is left.
        self.assertEqual(self.go()["ask"], [])

    def test_second_question_tells_the_adoption_too(self):
        """M1: the first one was never put."""
        self.pending.hold(self.record(**self.requires()))
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()
        self.pending.answer(self.reply())
        self.assertEqual((self.go()["ask"], self.reasons(self.go())), ([], ["adoption-missing"]))

    def test_question_about_a_new_version_owes_nothing_to_the_last(self):
        """M1"""
        self.pending.hold(self.record(**self.requires()))
        self.ask()
        self.pending.answer(self.reply(target=None))
        self.pending.hold(self.record(target=V2, **self.requires()))
        self.facts[OP] = self.ready(V2)
        self.ask()
        self.setUp()
        self.pending.hold(self.record())
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.answer(dict(yes, by="lead", correct=True))
        number = self.go()["ask"][0]["number"]
        self.pending.hold(self.record(target=V2))
        self.facts[OP] = self.ready(V2)
        with self.assertRaisesRegex(ValueError, "not the question"):
            self.pending.asked(OP, number, "chat:1")
        self.ask()

    def test_note_without_a_question_is_not_accepted(self):
        """M1"""
        self.pending.hold(self.record(reason="unavailable", decider=None, question=None))
        for number in range(20):
            with self.assertRaisesRegex(ValueError, "not the question"):
                self.pending.asked(OP, number, "chat:1")

    def test_changed_no_is_not_asked_about(self):
        """M2: until a new permission is recorded, which is asked for once more if it is removed."""
        for sent, how in product((True, False), (
                "removed", "removed, for any version", "edited", "edited for another version")):
            with self.subTest(how, sent=sent):
                self.setUp()
                self.pending.hold(self.record())
                if sent:
                    self.ask()
                no = self.post(5, "2026-12-28T02:00:00Z", "no", target=None if "any" in how else V1)
                self.pending.answer(no)
                if "removed" in how:
                    self.remove("2026-12-28T03:00:00Z")
                    self.facts[OP]["read"] = self.go()["waiting"][OP]["posts"]
                else:
                    self.edit(no["reference"], "yes", "2026-12-28T03:00:00Z")
                    self.go()
                    self.pending.answer(self.bound(no["reference"], target=V1 if how == "edited" else V2))
                for reply in (None, dict(target=V2), dict(by="lead")):  # Neither permits this version.
                    if reply:
                        self.pending.answer(self.reply(**reply))
                    found = self.go()
                    self.assertEqual((found["ask"], found["clarify"], self.reasons(found)), ([], [], ["permission-missing"]))
                self.pending.answer(self.post(6, "2026-12-28T12:00:00Z"))
                self.remove("2026-12-28T13:00:00Z")
                self.facts[OP]["read"].update(self.go()["waiting"][OP]["posts"])
                self.ask()

    def remove(self, at):
        self.issues[ISSUE][1].pop()
        self.issues[ISSUE][0].update(comments=len(self.issues[ISSUE][1]), updated_at=at)


class SameQuestion(Case):
    """同じ版・判断者・文面の質問は1つ。許可が失効した時と、新しい拒否の時だけ、もう一度出す。"""
    def test_late_yes_that_permits_nothing_puts_no_question(self):
        """M1"""
        self.pending.hold(self.record())
        self.ask()
        late, yes = self.reply(), self.reply()
        self.pending.answer(yes)
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()
        self.pending.answer(late)
        found = self.go()
        self.assertEqual((found["ask"], self.reasons(found)), ([], ["permission-missing"]))
        self.pending.answer(self.reply())
        self.assertEqual(len(self.go()["resumed"]), 1)

    def test_going_back_to_a_question_does_not_put_it_again(self):
        """M2"""
        for there, between in product((dict(target=V2), dict(decider="lead"), dict(question="別の聞き方")), (False, True)):
            with self.subTest(there, between=between):  # Whether the other question is put too.
                self.setUp()
                self.pending.hold(self.record())
                number = self.ask()["number"]
                for first in (True, False):
                    self.pending.hold(self.record(**there))
                    self.facts[OP] = self.ready(there.get("target", V1))
                    if between and first:
                        self.ask()
                    self.pending.hold(self.record())
                    self.facts[OP] = self.ready()
                    found = self.go()
                    self.assertEqual((found["ask"], found["waiting"][OP]["asked"]), ([], f"chat:{number}"))
                self.pending.answer(self.reply())
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_yes_for_two_questions_is_asked_for_again_in_each(self):
        """M2: each question that lost it has a number of its own."""
        self.pending.hold(self.record())
        yes = self.reply(target=None)
        self.pending.answer(yes)
        self.pending.hold(self.record(target=V2))
        self.pending.answer(dict(yes, by="lead", correct=True))
        numbers = set()
        for target in (V2, V1):
            self.pending.hold(self.record(target=target))
            self.facts[OP] = self.ready(target)
            numbers.add(self.ask()["number"])
        self.assertEqual(len(numbers), 2)

    def test_removed_yes_is_asked_for_once_whatever_is_recorded_again(self):
        """M2"""
        self.pending.hold(self.record())
        self.pending.answer(self.post(5, "2026-12-28T02:00:00Z"))
        self.issues[ISSUE][1].pop()
        self.issues[ISSUE][0].update(comments=0, updated_at="2026-12-28T06:00:00Z")
        self.facts[OP]["read"] = self.go()["waiting"][OP]["posts"]
        self.ask()
        self.pending.hold(self.record(grounds="根拠を補足", target=dict(reversed(V1.items()))))
        self.assertEqual(self.go()["ask"], [])
        issued = int(datetime(2026, 12, 28, 2, tzinfo=timezone.utc).timestamp() * 1000)
        self.pending.answer(self.reply(at=issued))  # From the same moment, so the removed one still counts.
        found = self.go()
        self.assertEqual((found["resumed"], found["ask"], self.reasons(found)), ([], [], ["permission-missing"]))

    def test_permission_that_stood_while_the_adoption_was_asked_for(self):
        """M2: the same words were put when only the adoption was missing."""
        yes = self.reply()
        self.pending.answer(yes)
        self.pending.hold(self.record(**self.requires()))
        self.ask()
        self.pending.answer(dict(yes, target=V2, correct=True))
        self.ask()


class WhoWasThere(Case):
    """拒否の時かその後に次の担当だった人だけが、解除できない。"""
    # When the person left, against the refusal, and whether they can release it.
    LEFT = {"before": True, "at the same moment": False, "after": False, "after, and it was refused again": False,
            "after, and once before": False}

    def hand_over(self, worker, **changes):
        self.now += 1000
        self.pending.hold(self.record(next=worker, decider="lead", **changes))

    def test_every_order_of_a_handover_and_a_refusal(self):
        """M3"""
        for how, (left, can) in product(("recorded", "attempt", "no"), self.LEFT.items()):
            if how == "attempt" and left == "at the same moment":
                continue  # A handover is not accepted while an attempt is open.
            with self.subTest(how, left=left):
                self.setUp()
                self.hand_over("利用者")
                if left == "before" or "once" in left:
                    self.hand_over("integration")
                if "once" in left:
                    self.hand_over("利用者")
                worker = "integration" if left == "before" else "利用者"
                if left == "at the same moment" and how == "recorded":
                    self.hand_over("integration", reason="denied")
                elif how == "recorded":
                    self.hand_over(worker, reason="denied")
                elif how == "attempt":
                    self.pending.answer(self.reply(by="lead"))
                    self.assertEqual(len(self.go()["resumed"]), 1)
                    self.now += 1000
                    self.pending.settle(OP, 1, "denied", "実行環境が拒否")
                else:
                    if left == "at the same moment":
                        self.hand_over("integration")
                    else:
                        self.now += 1000
                    self.pending.answer(self.reply("no", by="lead", at=self.now))
                if left.startswith("after"):
                    self.hand_over("integration")
                if "again" in left:
                    self.hand_over("integration", reason="denied")
                self.now += 1000
                again = self.record(next="process")
                if not can:
                    with self.assertRaisesRegex(ValueError, "Name another decider"):
                        self.pending.hold(again)
                    self.pending.answer(self.reply())
                    self.assertEqual(self.go()["resumed"], [])
                    again["decider"] = "review"  # Someone else always can.
                self.pending.hold(again)
                self.assertEqual(self.go()["resumed"], [])
                self.pending.answer(self.reply(by=again["decider"]))
                self.assertEqual(len(self.go()["resumed"]), 1)

    def test_no_that_is_recorded_after_the_handover(self):
        """M3: the time that counts is when it was given, and for an edited post when it was made."""
        for edited in (False, True):
            with self.subTest(edited=edited):
                self.setUp()
                self.hand_over("利用者")
                if edited:
                    self.now += 60_000
                    at = datetime.fromtimestamp(self.now / 1000, timezone.utc)
                    self.pending.answer(self.post(5, at.strftime("%Y-%m-%dT%H:%M:%SZ"), by="lead"))
                    self.hand_over("integration")
                    self.now += 60_000
                    ref = self.issues[ISSUE][1][-1]["html_url"]
                    at = datetime.fromtimestamp(self.now / 1000, timezone.utc)
                    self.edit(ref, "no", at.strftime("%Y-%m-%dT%H:%M:%SZ"))
                    self.patrol(60 * 24)
                    no = self.bound(ref, "no", by="lead")
                else:
                    given = self.now + 1
                    self.hand_over("integration")
                    no = self.reply("no", by="lead", at=given)
                self.pending.answer(no)
                self.now += 1000
                with self.assertRaisesRegex(ValueError, "Name another decider"):
                    self.pending.hold(self.record(next="process"))


class Earlier(Case):
    """前の版が保存した記録も、入口と同じ検査を通ったものだけを使う。"""
    def saved(self, kind, row):
        """As an earlier version recorded it, without the checks of this one."""
        self.now += 1000
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            self.watch._log(db, kind, row["operation"], row)

    def answered(self, **changes):
        row = self.reply(**changes)
        self.saved("answered", dict(row, correct=False, at=row["issued"]))

    def test_saved_name_releases_nothing(self):
        """H1"""
        for reason, name in product(("denied", "decision"), ("integration ", "integration\u200b", "Integration")):
            with self.subTest(reason, name=name):
                self.setUp()
                self.saved("held", self.record(reason=reason, decider=name))
                self.answered(by=name)
                self.pending.hold(self.record(operation="other", task="docs-8"))
                self.pending.answer(self.reply(operation="other"))
                self.facts["other"] = self.ready()
                found = self.go()
                self.assertEqual([r["operation"] for r in found["resumed"]], ["other"])  # Only that operation waits.
                self.assertEqual((self.reasons(found), found["ask"]), (["record-unusable"], []))
                self.assertEqual((found["waiting"][OP]["next"], bool(found["waiting"][OP]["denied"])), ("integration", reason == "denied"))
                self.assertEqual(self.pending.view(self.board)["held"]["merge-63"]["operation"], OP)
                with self.assertRaisesRegex(ValueError, "cannot be used"):
                    self.pending.hold(self.record())
                self.pending.answer(self.reply())
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found)), ([], ["record-unusable"]))

    def test_saved_answer_that_is_no_longer_accepted_holds_it(self):
        """H1"""
        for before, value in product((True, False), ("yes", "no")):
            with self.subTest(before=before, value=value):
                self.setUp()
                if before:
                    self.answered(value=value, by="lead ")
                    self.assertEqual(self.go()["waiting"], {})
                missing = [reason for reason, _ in self.pending.hold(self.record())]
                self.assertEqual(missing, ["record-unusable" if before else "permission-missing"])
                if not before:
                    self.answered(value=value, by="lead ")
                self.pending.answer(self.reply())
                found = self.go()
                self.assertEqual((found["resumed"], self.reasons(found)), ([], ["record-unusable"]))

    def test_broken_row_holds_only_its_operation(self):
        """Rows that no version writes, such as after the file was edited directly."""
        for kind, data in product(("held", "answered", "asked", "resumed", "settled"), ("[]", "null", "{", "{}")):
            with self.subTest(kind, data=data):
                self.setUp()
                self.pending.hold(self.record())
                self.pending.hold(self.record(operation="other", task="docs-8"))
                self.pending.answer(self.reply(operation="other"))
                with instruction_watch.transaction(self.folder / "watch.db") as db:
                    db.execute("INSERT INTO log(at,kind,ref,data) VALUES(?,?,?,?)", (self.now, kind, OP, data))
                self.facts["other"] = self.ready()
                found = self.go()
                self.assertEqual([r["operation"] for r in found["resumed"]], ["other"])
                self.assertEqual(self.reasons(found), ["record-unusable"])
                self.assertEqual(self.pending.view(self.board)["held"]["merge-63"]["operation"], OP)
                with self.assertRaisesRegex(ValueError, "cannot be used"):
                    self.pending.hold(self.record(reason="denied"))

    def test_hold_whose_work_cannot_be_read_shows_no_list(self):
        """The work it holds is not known, so none may be shown as open or be recorded again."""
        for data in ("{", "[]", "null", "{}", '{"task": 1}', '{"task": null}'):
            with self.subTest(data=data):
                self.setUp()
                self.pending.hold(self.record(operation="other", task="docs-8"))
                with instruction_watch.transaction(self.folder / "watch.db") as db:
                    db.execute("INSERT INTO log(at,kind,ref,data) VALUES(?,?,?,?)", (self.now, "held", "broken", data))
                self.assertEqual(self.reasons(self.go(), "broken"), ["record-unusable"])
                if data == '{"task": null}':  # It says that it holds no work.
                    self.assertEqual(list(self.pending.view(self.board)["held"]), ["docs-8"])
                    continue
                with self.assertRaisesRegex(ValueError, "broken: record-unusable"):
                    self.pending.view(self.board)
                with self.assertRaisesRegex(ValueError, "broken: record-unusable"):
                    self.pending.hold(self.record(operation="again"))

    def test_saved_record_with_other_fields_stops_no_other(self):
        """H1"""
        self.pending.hold(self.record(operation="other", task="docs-8"))
        self.pending.answer(self.reply(operation="other"))
        self.saved("held", {"operation": OP, "task": "merge-63"})
        self.saved("answered", dict(self.reply(operation="third"), correct=False))  # The first version kept no `at`.
        self.saved("answered", dict(self.reply(operation="fourth"), at=self.now))
        for name in ("third", "fourth"):
            self.pending.hold(self.record(operation=name, task=None))
        self.facts = {name: self.ready() for name in (OP, "other", "third", "fourth")}
        found = self.go()
        self.assertEqual([r["operation"] for r in found["resumed"]], ["other"])
        for name in (OP, "third", "fourth"):
            self.assertEqual(self.reasons(found, name), ["record-unusable"])

    def test_saved_record_after_a_good_one_keeps_the_work_taken(self):
        """H1"""
        self.pending.hold(self.record())
        self.saved("held", {"operation": OP})
        found = self.go()
        self.assertEqual((self.reasons(found), found["waiting"][OP]["next"]), (["record-unusable"], "integration"))
        self.assertEqual(list(self.pending.view(self.board)["held"]), ["merge-63"])

    def test_attempt_under_a_saved_record_is_stopped_and_can_be_settled(self):
        """H1"""
        self.saved("held", self.record(decider="integration "))
        self.saved("resumed", dict(operation=OP, attempt=1, step="draft解除", target=V1, next="integration"))
        found = self.go()
        self.assertEqual(found["stop_check"], [dict(operation=OP, attempt=1, reasons=["record-unusable"])])
        self.assertEqual(self.reasons(found), ["result-unknown", "record-unusable"])
        self.pending.settle(OP, 1, "done", "合流を確認")
        self.assertEqual(self.go()["waiting"], {})


class RefusedAgain(Case):
    """拒否・許可・再開・停止・担当の交代・対象版の変更と再送を、3手のすべての順で試す。"""
    ACTS = ("refuse", "resend", "yes", "go", "stop", "handover", "retarget")

    def act(self, name):
        self.now += 1000
        if name == "yes":
            row = self.reply(target=self.target)
            self.pending.answer(row)
            self.yes.append((row["issued"], self.target))
        elif name == "go":
            self.facts = {OP: self.ready(self.target)}
            found = self.go()["resumed"]
            if found:
                self.assertTrue(any(at > self.refused and target == self.target for at, target in self.yes),
                                "resumed without a permission after the last refusal")
                self.running = found[0]["attempt"]
        elif name in ("stop", "refuse") and self.running:
            self.pending.settle(OP, self.running, "stopped" if name == "stop" else "denied", "照合した")
            self.running = None
            if name == "refuse":
                self.refused = self.now
        elif name == "refuse":
            row = self.record(reason="denied", target=self.target, next=self.next)
            self.pending.hold(row)
            self.refused, self.row = self.now, row
        elif name == "resend" and self.row:
            kept = self.db.execute("SELECT count(*) FROM log").fetchone()[0]
            self.pending.hold(self.row)
            self.assertEqual(self.db.execute("SELECT count(*) FROM log").fetchone()[0], kept)
        elif name in ("handover", "retarget") and not self.running:
            after = "process" if self.next == "integration" else "integration", self.target
            if name == "retarget":
                after = self.next, V2 if self.target == V1 else V1
            self.pending.hold(self.record(next=after[0], target=after[1]))
            self.next, self.target = after

    def test_no_order_resumes_without_a_permission_after_the_last_refusal(self):
        resumed = 0
        start_time = self.now
        self.pending.hold(self.record())
        self.db.execute("SAVEPOINT initial")
        for start in ((), ("refuse",), ("refuse", "yes", "go")):
            for order in product(self.ACTS, repeat=3):
                with self.subTest(start=start, order=order):
                    self.db.execute("ROLLBACK TO initial")
                    self.now, self.refusals = start_time, 0
                    self.target, self.next, self.row, self.running = V1, "integration", None, None
                    self.yes, self.refused = [], 0
                    for name in (*start, *order, "go"):
                        try:
                            self.act(name)
                        except ValueError:
                            pass  # Not accepted, so nothing changed.
                    resumed += self.running is not None
        self.assertGreater(resumed, 0)

    def test_the_same_refusal_again_needs_a_new_permission(self):
        first = self.record(reason="denied")
        self.pending.hold(first)
        self.pending.answer(self.reply())
        self.pending.hold(first)  # Sent again. Nothing is added and the permission stands.
        self.assertEqual(len(self.go()["resumed"]), 1)
        self.pending.settle(OP, 1, "stopped", "照合した")
        self.now += 1000
        self.pending.hold(self.record(reason="denied"))
        self.assertEqual(self.go()["resumed"], [])
        self.pending.answer(self.reply())
        self.assertEqual(self.go()["resumed"][0]["attempt"], 2)

    def test_a_refusal_needs_its_own_identifier(self):
        for changes, told in ((dict(refusal=None), "refusal"), (dict(refusal=" "), "refusal"),
                              (dict(refusal=1), "refusal")):
            with self.subTest(changes), self.assertRaisesRegex(ValueError, told):
                self.pending.hold(self.record(reason="denied", **changes))
        unnamed = self.record(reason="denied")
        del unnamed["refusal"]
        with self.assertRaisesRegex(ValueError, "missing: refusal"):
            self.pending.hold(unnamed)
        with self.assertRaisesRegex(ValueError, "refusal"):
            self.pending.hold(self.record(refusal="log:1"))
        self.pending.hold(self.record(reason="denied", refusal="x"))
        with self.assertRaisesRegex(ValueError, "already recorded"):
            self.pending.hold(self.record(reason="denied", refusal="x", grounds="別の内容"))

    def test_a_question_that_an_earlier_version_noted_is_not_put_again(self):
        self.pending.hold(self.record())
        with instruction_watch.transaction(self.folder / "watch.db") as db:  # Older record format.
            self.watch._log(db, "asked", OP, dict(number=9, reference="chat:old"))
        found = self.go()
        self.assertEqual((found["ask"], found["waiting"][OP]["asked"]), ([], "chat:old"))
        for target in (V2, V1):
            self.pending.hold(self.record(target=target))
        self.facts = {OP: self.ready()}
        self.assertEqual(self.go()["ask"], [])


def run_branch(method, first):
    """Build the test's own starting state in this process, then explore one subtree."""
    case = EveryOrder(method)
    case.first = first
    try:
        case.setUp()
        getattr(case, method)()
        return case.count, case.went
    finally:
        case.doCleanups()


class EveryOrder(Case):
    """Every order of a few acts, against conditions that are written down here apart from the code."""
    DEPTH = 3
    first = None

    @classmethod
    def setUpClass(cls):
        cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
        cls.pool = ProcessPoolExecutor(max_workers=min(24, cpus))
        cls.addClassCleanup(cls.pool.shutdown)

    ACTS = {
        "yes": lambda c: c.say("yes", V1), "yes for any": lambda c: c.say("yes", None),
        "yes of the next": lambda c: c.say("yes", None, "integration"), "yes of the lead": lambda c: c.say("yes", V1, "lead"),
        "late yes": lambda c: c.say("yes", None, at=c.start - 1),
        "no": lambda c: c.say("no", V1), "no for V2": lambda c: c.say("no", V2), "no of the lead": lambda c: c.say("no", V1, "lead"),
        "no is yes": lambda c: c.correct("no", V1), "no is yes for V2": lambda c: c.correct("no", V2),
        "yes is for V2": lambda c: c.correct("yes", V2),
        "hold": lambda c: c.put(), "hold V2": lambda c: c.put(target=V2), "refused": lambda c: c.put(reason="denied"),
        "handover": lambda c: c.put(next="process"), "handover, next decides": lambda c: c.put(next="process", decider="integration"),
        "handover when refused": lambda c: c.put(next="process", reason="denied"),
        "lead decides": lambda c: c.put(decider="lead"), "lead goes on": lambda c: c.put(next="lead"),
        "nobody decides": lambda c: c.put(reason="unavailable", decider=None, question=None),
        "nothing required": lambda c: c.put(target=V2, requires=[]),
        "go": lambda c: c.look(), "stale": lambda c: c.look(stale=True), "V2 is done": lambda c: c.look(done=V2),
        "stopped": lambda c: c.end("stopped"), "denied": lambda c: c.end("denied")}
    POSTS = {
        "yes": lambda c: c.write("yes"), "no": lambda c: c.write("no"), "yes to no": lambda c: c.rewrite("no"),
        "to yes": lambda c: c.rewrite("yes"), "to yes for V2": lambda c: c.rewrite("yes", V2), "remove": lambda c: c.remove(),
        "unread edit": lambda c: c.rewrite(None), "handover": ACTS["handover"], "hold V2": ACTS["hold V2"],
        "refused": ACTS["refused"], "go": ACTS["go"], "stopped": ACTS["stopped"]}
    CHANGES = {
        "list v1": lambda c: c.lists("v1"), "list v2": lambda c: c.lists("v2"), "list without it": lambda c: c.lists(None),
        "adopt": lambda c: c.decide(True), "withdraw": lambda c: c.decide(False),
        "hold": lambda c: c.put(), "hold v1": lambda c: c.put(adoption=dict(key=KEY, version="v1")),
        "hold v2": lambda c: c.put(adoption=dict(key=KEY, version="v2")),
        "other order": lambda c: c.put(steps=["合流", "draft解除"]), "one step": lambda c: c.put(steps=["合流"]),
        "more steps": lambda c: c.put(steps=["確認", "draft解除", "合流"]),
        "handled no": lambda c: c.handle("no"), "record it": lambda c: c.catch_up(True), "compare it": lambda c: c.catch_up(False),
        "yes": ACTS["yes"], "no": ACTS["no"], "go": ACTS["go"], "stopped": ACTS["stopped"]}
    NAMES = {
        **{f"yes of {name!r}": lambda c, name=name: c.say("yes", None, name) for name in ("integration", "Integration", "LEAD", "lead ")},
        **{f"no of {name!r}": lambda c, name=name: c.say("no", V1, name) for name in ("INTEGRATION", "Lead", "Integration ")},
        "handover": ACTS["handover"], "nobody decides": ACTS["nobody decides"], "lead decides": ACTS["lead decides"],
        "handover, next decides": lambda c: c.put(next="process", decider="Integration"), "lead goes on": lambda c: c.put(next="LEAD"),
        "blank decides": lambda c: c.put(decider="integration "), "blank goes on": lambda c: c.put(next="lead "),
        "refused": ACTS["refused"], "go": ACTS["go"], "stopped": ACTS["stopped"], "denied": ACTS["denied"]}
    ASKED = {
        "asked": lambda c: c.send(), "yes": ACTS["yes"], "yes for V2": lambda c: c.say("yes", V2), "yes for any": ACTS["yes for any"],
        "late yes": ACTS["late yes"], "no": ACTS["no"], "no for V2": ACTS["no for V2"], "yes is for V2": ACTS["yes is for V2"],
        "hold": ACTS["hold"], "hold V2": ACTS["hold V2"], "refused": ACTS["refused"], "no question": ACTS["nobody decides"],
        "hold v1": CHANGES["hold v1"], "list v1": CHANGES["list v1"], "list without it": CHANGES["list without it"],
        "adopt": CHANGES["adopt"], "lead decides": ACTS["lead decides"], "yes of the lead": ACTS["yes of the lead"],
        "V2, steps unknown": lambda c: c.look(target=V2, steps=None),
        "steps unknown": lambda c: c.look(steps=None), "stopped": ACTS["stopped"], "denied": ACTS["denied"]}
    NOTES = {
        "shown": lambda c: c.show(), "asked": ASKED["asked"], "note": lambda c: c.resend(),
        "post yes": POSTS["yes"], "post no": POSTS["no"], "to yes": POSTS["to yes"], "to yes for V2": POSTS["to yes for V2"],
        "to no": POSTS["yes to no"], "remove": POSTS["remove"], "compare it": CHANGES["compare it"],
        "yes": ACTS["yes"], "yes of the lead": ACTS["yes of the lead"], "yes is for V2": ACTS["yes is for V2"],
        "no is for V2": lambda c: c.correct("no", V2, "no"), "hold V2": ACTS["hold V2"], "refused": ACTS["refused"],
        "hold v1": CHANGES["hold v1"], "list v1": CHANGES["list v1"], "stopped": ACTS["stopped"], "denied": ACTS["denied"]}
    SAVED = {
        **{f"held for {name!r}": lambda c, name=name: c.old("held", c.record(decider=name))
           for name in ("integration ", "integration\u200b", "Integration")},
        "held after a refusal": lambda c: c.old("held", c.record(reason="denied", decider="integration ")),
        "held by 'lead '": lambda c: c.old("held", c.record(next="lead ")),
        **{f"{value} of {name!r}": lambda c, value=value, name=name: c.old("answered", dict(
            c.reply(value, by=name), correct=False, at=c.now)) for value, name in (("yes", "利用者 "), ("no", "lead\u200b"))},
        "answer without a time": lambda c: c.old("answered", dict(c.reply(), correct=False)),
        "hold": ACTS["hold"], "hold V2": ACTS["hold V2"], "handover": ACTS["handover"], "nobody decides": ACTS["nobody decides"],
        "yes": ACTS["yes"], "yes of the next": ACTS["yes of the next"], "no": ACTS["no"], "go": ACTS["go"],
        "V2 is done": ACTS["V2 is done"], "stopped": ACTS["stopped"], "denied": ACTS["denied"]}

    def setUp(self):
        super().setUp()
        self.past, self.start, self.cid, self.listed, self.asks = [], self.now, 100, None, False
        if self.first is not None:
            self.cache_reads()

    def cache_reads(self):
        # SAVEPOINT rollback reuses sequence numbers. Only identical log contents
        # can share a replay. Give each caller a fresh copy, including shared references.
        load = self.pending._load

        @lru_cache(maxsize=64)
        def replay(db, log):
            return marshal.dumps(load(db))

        def load_snapshot(db):
            return marshal.loads(replay(db, self.history(db)))

        self.enterContext(mock.patch.object(self.pending, "_load", load_snapshot))
        self.addCleanup(replay.cache_clear)

        @lru_cache(maxsize=64)
        def held(log, board):
            return self.pending.view(self.board)["held"]

        self.cached_held = held
        self.addCleanup(delattr, self, "cached_held")

    @staticmethod
    def history(db):
        return tuple(db.execute("SELECT * FROM log ORDER BY seq"))

    def held_now(self):
        if self.first is None:
            return self.pending.view(self.board)["held"]
        return self.cached_held(self.history(self.db), marshal.dumps(self.board))

    def note(self, kind, **data):
        self.past.append(dict(data, kind=kind))

    def say(self, value, target, by="利用者", at=None):
        row = self.reply(value, target, at, by=by)
        self.pending.answer(row)
        self.note("answer", row=row, at=row["issued"])

    def correct(self, value, target, now="yes"):
        told = [e for e in self.past if e["kind"] == "answer" and e["row"]["value"] == value and self.latest(e)]
        if not told:
            raise ValueError
        row = dict(told[-1]["row"], value=now, target=target)
        if self.pending.answer(dict(row, correct=True)):
            self.note("answer", row=row, at=told[-1]["at"], correct=True)

    def old(self, kind, row):
        """As an earlier version saved it."""
        self.now += 1000
        self.watch._log(self.db, kind, OP, row)
        self.note("old", held=kind == "held")

    def put_up(self, body, order):
        self.cid += 1
        self.now += 60_000
        at = datetime.fromtimestamp(self.now / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ref = self.comment(self.cid, f"{body} {self.cid}", at)
        self.orders[ref] = order
        return ref, instruction_watch.instant(at)

    def write(self, value):
        ref, at = self.put_up(value, ANSWERS)
        self.read(ref, value, V1, at)

    def handle(self, value):
        """The host handled the post, and stopped before it recorded the answer."""
        ref, at = self.put_up(value, ANSWERS)
        self.turn(self.confirm)
        self.note("open", ref=ref, at=at)

    def catch_up(self, answers):
        """Record the last open post as an answer, or note that it is none."""
        found = self.unmatched()
        if not found:
            raise ValueError
        ref, at = found[-1]
        if answers:
            row = self.bound(ref, "no")
            self.pending.answer(row)
            self.note("answer", row=row, at=at)
        else:
            self.note("compared", ref=ref, observation=self.bound(ref)["observation"])

    def unmatched(self):
        """Posts whose present text is neither an answer in the record nor compared by the host."""
        last = {}
        for e in self.past:
            if e["kind"] in ("open", "gone", "compared") or e["kind"] == "answer":
                last[e["ref"] if "ref" in e else e["row"]["reference"]] = e
        return [(ref, e["at"]) for ref, e in last.items() if e["kind"] in ("open", "gone")]

    def lists(self, version):
        if version == self.listed:
            raise ValueError
        self.list_now(version)

    def list_now(self, version):
        self.listed = version
        self.board["tasks"][3]["sources"] = {KEY: version} if version else {}
        self.board["observed"][KEY] = {"version": version or "v1", "reviewed": False}

    def decide(self, adopts):
        """Only the version that the list asks for can be adopted."""
        if not self.listed:
            raise ValueError
        version = self.listed if adopts else None
        self.put_up("採用" if adopts else "撤回", dict(change(), adopts={KEY: dict(version=version, tasks=["merge-63"])}))
        self.turn(self.confirm)
        self.note("decided", version=version)

    def adopted(self, final):
        """The record names what the list asks for now, and that was the last decision."""
        wanted = final["adoption"] and final["adoption"]["version"]
        last = [e["version"] for e in self.past if e["kind"] == "decided"]
        return wanted in (None, self.listed) and (not self.listed or last[-1:] == [self.listed])

    def read(self, ref, value, target, at, made=None):
        self.turn(self.confirm)
        if value:
            row = self.bound(ref, value, target=target)
            self.pending.answer(row)
            self.note("answer", row=row, at=at, made=made or at)

    def rewrite(self, value, target=V1):
        """The post that is latest now, so an edit is always newer than what it changes."""
        told = [e for e in self.past if e["kind"] == "answer" and self.latest(e)]
        if not told or all(r["html_url"] != told[-1]["row"]["reference"] for r in self.issues[ISSUE][1]):
            raise ValueError
        self.now += 60_000
        self.cid += 1
        at = datetime.fromtimestamp(self.now / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ref = told[-1]["row"]["reference"]
        self.edit(ref, f"{value} {self.cid}", at)
        if value is None:
            self.note("gone", ref=ref, at=instruction_watch.instant(at))
        self.read(ref, value, target, instruction_watch.instant(at) if value == "no" else told[-1]["at"],
                  told[-1].get("made", told[-1]["at"]))

    def remove(self):
        issue, rows = self.issues[ISSUE]
        if not rows:
            raise ValueError
        self.now += 60_000
        at = datetime.fromtimestamp(self.now / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ref = rows.pop()["html_url"]
        issue.update(comments=len(rows), updated_at=at)
        self.turn(self.confirm)
        self.note("gone", ref=ref, at=max(e["at"] for e in self.past if e["kind"] == "gone" and e["ref"] == ref
                                          or e["kind"] == "answer" and e["row"]["reference"] == ref))

    def put(self, **changes):
        self.now += 1000
        before = self.kept()
        row = self.record(**changes)
        # Whether the one who is to decide could release it, once this is recorded.
        free = one(row["decider"]) not in self.barred([*self.past, dict(kind="hold", row=row, at=self.now)])
        try:
            self.pending.hold(row)
        except ValueError as exc:
            if "was to go on" in str(exc) and free:
                raise AssertionError("someone who can decide was not accepted") from None
            raise
        if self.kept() != before:
            self.assertTrue(free or not row["decider"], "decides about their own refusal")
            self.note("hold", row=row, at=self.now)

    @staticmethod
    def barred(past):
        """Who was to go on at the first refusal of any kind, or at any time after it."""
        first = min((e.get("made", e["at"]) for e in past if e["kind"] == "answer" and e["row"]["value"] == "no"
                     or e.get("outcome") == "denied" or e["kind"] == "hold" and e["row"]["reason"] == "denied"), default=None)
        turns = [e for e in past if e["kind"] == "hold"]
        return {one(turn["row"]["next"]) for turn, after in zip(turns, [*turns[1:], None])
                if first is not None and (after is None or after["at"] >= first)}

    def kept(self):
        return self.db.execute("SELECT count(*) FROM log WHERE kind='held'").fetchone()[0]

    def end(self, outcome):
        self.now += 1000
        tries = [e for e in self.past if e["kind"] == "resumed"]
        if not tries or self.settled():
            raise ValueError
        self.pending.settle(OP, len(tries), outcome, "照合した")
        self.note("settled", outcome=outcome, at=self.now)

    def settled(self):
        """Whether no attempt is open."""
        last = [e["kind"] for e in self.past if e["kind"] in ("resumed", "settled")]
        return not last or last[-1] == "settled"

    def send(self):
        """Put the question that is shown now."""
        found = self.look()["ask"]
        if not found:
            raise ValueError
        self.pending.asked(OP, found[0]["number"], "chat")
        self.note("asked", number=found[0]["number"], question=self.question())

    def show(self):
        """The question is shown, and the note that it was put comes later or never."""
        found = self.look()["ask"]
        if not found:
            raise ValueError
        self.note("shown", number=found[0]["number"], question=self.question())

    def resend(self):
        """The first note comes late, or once more. It counts for its own question alone."""
        first = next((e for e in self.past if e["kind"] in ("shown", "asked")), None)
        if not first:
            raise ValueError
        final = [e["row"] for e in self.past if e["kind"] == "hold"][-1]
        open_ = first["question"] == self.question() and final["question"] and self.settled()
        try:
            self.pending.asked(OP, first["number"], "chat")
        except ValueError:
            if open_:
                raise AssertionError("the note of the open question was refused") from None
            raise
        if not open_:
            raise AssertionError("the note of another question was accepted")
        self.note("asked", number=first["number"], question=first["question"])

    def question(self):
        """Which question is open: since which refusal, for what, and about which yes that was in force and fell away."""
        holds = [(i, e["row"]) for i, e in enumerate(self.past) if e["kind"] == "hold"]
        final, wording = holds[-1][1], ("target", "decider", "question")
        refusal = max((i for i, e in enumerate(self.past) if e.get("outcome") == "denied"
                       or e["kind"] == "hold" and e["row"]["reason"] == "denied"), default=-1)
        if not any(i >= refusal and all(row[k] == final[k] for k in wording) for i, row in holds):
            return refusal, None, None  # Used up. Nobody recorded it since.
        lost, row = None, None
        for i, e in enumerate(self.past):
            row = e["row"] if e["kind"] == "hold" else row
            if i >= refusal and row and e["kind"] in ("hold", "answer") and all(row[k] == final[k] for k in wording):
                found = self.permitted(row, self.past[:i + 1], posts=False)
                lost = lost if found is None else found
        return refusal, [final[k] for k in wording], None if self.permitted(final) is not None else lost

    def declined(self, final):
        """The last word on this version was a no, whatever became of it. One recorded wrongly was never said."""
        told = [(i, e) for i, e in enumerate(self.past) if e["kind"] == "answer" and e["row"]["target"] in (None, final["target"])]
        noes = [e["at"] for i, e in told if e["row"]["value"] == "no" and not any(
            later.get("correct") and all(later["row"][k] == e["row"][k] for k in ("reference", "observation"))
            for later in self.past[i + 1:])]
        barred = self.barred(self.past)
        return bool(noes) and not any(
            e["row"]["value"] == "yes" and e["at"] > max(noes) and one(e["row"]["by"]) not in barred
            and self.could(self.past, i, final) for i, e in told)

    def due(self, target):
        """Whether the question is to be put, and if not, whether the next worker has to put the record in order."""
        final = [e["row"] for e in self.past if e["kind"] == "hold"][-1]
        last = max((e["at"] for e in self.past if e["kind"] == "answer" and (e["row"]["value"] == "no" or (
            e["row"]["by"] == final["decider"] and e["row"]["target"] in (None, final["target"])))), default=0)
        if any(at >= last for _, at in self.unmatched()):
            return False, False  # The answer can be there.
        refusals = [e for e in self.past if e["kind"] == "answer" and e["row"]["value"] == "no"]
        stands = [e for e in self.past if e["kind"] == "answer" and self.latest(e) and e["row"]["target"] in (None, final["target"])
                  and (e in refusals or e["row"]["by"] == final["decider"])]
        said_no = self.declined(final) or bool(stands) and max(stands, key=lambda e: e["at"]) in refusals
        # The record names another version than the list or the target, or lacks what the list asks for.
        behind = target != final["target"] or final["adoption"] and self.listed is None or bool(
            self.listed and not final["adoption"] and not self.adopted(final))
        permitted, question = self.permitted(final) is not None, self.question()
        open_ = not said_no and (not permitted or final["adoption"] and not self.adopted(final))
        usable = final["question"] and question[1]
        # With a permission that stands, only the adoption is left, and any question about this version has told that.
        sent = any(e["kind"] == "asked" and e["question"][:3 - permitted] == question[:3 - permitted] for e in self.past)
        return (bool(open_ and usable and not behind and not sent),
                bool(behind or open_ and not usable))

    def look(self, stale=False, done=None, checks=True, target=None, steps=False):
        """Whatever goes on has to satisfy every condition below."""
        holds = [e for e in self.past if e["kind"] == "hold"]
        marks = [e["at"] for e in self.past if e["kind"] in ("hold", "resumed", "settled")]
        self.now += 1000
        since = max(marks, default=self.now) if stale else self.now
        self.db.execute("UPDATE sources SET checked=?", (self.now,))
        target = done or target or (holds[-1]["row"]["target"] if holds else V1)
        fact = self.ready(target, steps=dict.fromkeys(("確認", "draft解除", "合流"), True if done else steps))
        fact["read"] = {e["ref"]: e["observation"] for e in self.past if e["kind"] == "compared"}
        fact["checks"]["ci"]["passed"] = checks
        found = self.pending.resume(self.compared({OP: fact}), self.board, since=since)
        if any(e["kind"] == "done" for e in self.past):
            self.assertEqual((found["resumed"], found["done"], found["waiting"]), ([], [], {}))
            return found
        if any(e["kind"] == "old" for e in self.past):  # Nothing goes on or is asked, and the work stays taken.
            held = holds or any(e["kind"] == "old" and e["held"] for e in self.past)
            self.assertEqual([found[k] for k in ("resumed", "done", "ask", "clarify")], [[]] * 4)
            self.assertEqual(self.reasons(found), [
                *([] if self.settled() else ["result-unknown"]), "record-unusable"] if held else [])
            self.assertEqual(list(self.held_now()), ["merge-63"] if held else [])
            return found
        if found["done"]:
            self.assertTrue(done and not stale and holds[-1]["row"]["target"] == done)
            self.note("done")
        elif holds:
            self.assertEqual(self.held_now()["merge-63"]["operation"], OP)
        if found["ask"]:
            self.assertEqual(found["ask"][0]["target"], target)
        self.assertEqual(bool(found["resumed"]), bool(
            holds and self.settled() and checks and not done and not stale and steps is not None
            and target == holds[-1]["row"]["target"] and self.allowed()), "went on")
        if self.asks and holds and not done and not stale:
            self.assertEqual((bool(found["ask"]), bool(found["clarify"])),
                             self.due(target) if self.settled() else (False, False), "asked")
        if found["resumed"]:
            first, final = holds[0]["row"]["steps"], holds[-1]["row"]["steps"]
            self.assertEqual([step for step in final if step in first], first)
            self.assertEqual([found["resumed"][0][k] for k in ("target", "step")], [target, final[0]])
            self.note("resumed", at=self.now)
        return found

    def latest(self, event, past=None):
        """Whether nothing was read in its place."""
        rows = [e for e in (self.past if past is None else past) if e["kind"] == "answer" and e["row"]["reference"] == event["row"]["reference"]]
        return rows[-1] is event

    def refused(self, past=None):
        """When it was last refused in any way, and by whom."""
        found = [(e["at"], one(e["row"]["by"]) if e["kind"] == "answer" else None) for e in (self.past if past is None else past)
                 if e["kind"] == "answer" and e["row"]["value"] == "no" or e.get("outcome") == "denied"
                 or e["kind"] == "hold" and e["row"]["reason"] == "denied"]
        return max((at for at, _ in found), default=None), {by for _, by in found}

    def allowed(self):
        """A yes that is later than every refusal, still stands, and came from someone who could give it, then and now."""
        holds = [(i, e["row"]) for i, e in enumerate(self.past) if e["kind"] == "hold"]
        return self.adopted(holds[-1][1]) and self.permitted(holds[-1][1]) is not None

    @staticmethod
    def could(past, i, final):
        """Whether its author is the one who decides, now and each time it was read. No later reading gives the right."""
        row, holds = past[i]["row"], [(k, e["row"]) for k, e in enumerate(past) if e["kind"] == "hold"]
        then = [([hold for at, hold in holds if at < k] or [holds[0][1]])[-1] for k, e in enumerate(past[:i + 1])
                if e["kind"] == "answer" and e["row"]["reference"] == row["reference"] and one(e["row"]["by"]) == one(row["by"])]
        return all(one(hold["decider"]) in (None, one(row["by"])) for hold in (*then, final))

    def permitted(self, final, past=None, posts=True):
        """The yes that permits it, or None. Without `posts`, what became of them since is left out."""
        past = self.past if past is None else past
        gone = {e["ref"]: i for i, e in enumerate(past) if e["kind"] == "gone" and posts}
        refused, _ = self.refused(past)
        for i, event in enumerate(past):
            if event["kind"] != "answer" or event["row"]["value"] != "yes" or not self.latest(event, past):
                continue
            row = event["row"]
            if (gone.get(row["reference"], -1) < i and row["target"] in (None, final["target"])
                    and all(at < event["at"] for _, at in (self.unmatched() if posts else ()))
                    and self.could(past, i, final)
                    and (refused is None or event["at"] > refused and one(row["by"]) not in self.barred(past))
                    and all(e["at"] <= event["at"] for e in past if e["kind"] == "answer" and not self.latest(e, past)
                            and e["row"]["reference"] != row["reference"] and e["row"]["target"] in (None, final["target"])
                            and one(e["row"]["by"]) == one(row["by"]))):
                return i
        return None

    def probe(self):
        """What the present state allows: nothing without a check, and only what is allowed. A new yes always helps."""
        self.assertEqual(self.look(checks=False)["resumed"], [])
        if all(e["kind"] != "hold" for e in self.past) or any(e["kind"] == "old" for e in self.past):
            self.look()
            return False
        if self.asks:
            for e in self.past:
                if e["kind"] in ("shown", "asked") and e["question"] != self.question():
                    with self.assertRaises(ValueError):
                        self.pending.asked(OP, e["number"], "chat")
            for target, steps in product((V1, V2), (False, None)):
                if steps is None or target != [e["row"]["target"] for e in self.past if e["kind"] == "hold"][-1]:
                    self.look(target=target, steps=steps)
        went = bool(self.look()["resumed"])
        if went or any(e["kind"] == "done" for e in self.past):
            return went
        if not self.settled():
            self.end("stopped")
        final = [e["row"] for e in self.past if e["kind"] == "hold"][-1]
        by = final["decider"] or "利用者"
        refused, people = self.refused()
        self.say("yes", None, by)
        barred = self.barred(self.past)
        could = self.adopted(final) and (refused is None or one(by) not in barred and (final["decider"] or people <= {None, one(by)}))
        self.assertEqual(bool(self.look()["resumed"]), bool(could))
        return went

    def walk(self, acts, depth, done=()):
        issues = marshal.dumps(self.issues)
        for name, act in acts.items():
            if not done and name != self.first:
                continue
            refusals, asked = getattr(self, "refusals", 0), len(self.asked)
            kept, listed = (self.past, self.now, self.cid, dict(self.orders)), self.listed
            self.past = list(self.past)
            self.db.execute(f"SAVEPOINT step{depth}")
            path = (*done, name)
            try:
                act(self)
                taken = True
            except ValueError:
                taken = False
            except AssertionError as exc:
                raise AssertionError(f"{path}: {exc}") from None
            if taken:
                self.count += 1
                here = self.past, self.now
                self.past = list(self.past)
                self.db.execute("SAVEPOINT probe")
                try:
                    self.went += self.probe()
                except (AssertionError, ValueError) as exc:
                    raise AssertionError(f"{path}: {exc!r}") from None
                self.db.execute("ROLLBACK TO probe")
                self.past, self.now = here
                if depth > 1:
                    self.walk(acts, depth - 1, path)
            self.db.execute(f"ROLLBACK TO step{depth}")
            self.db.execute(f"RELEASE step{depth}")
            self.past, self.now, self.cid, self.orders = kept
            self.issues = marshal.loads(issues)
            self.refusals = refusals
            del self.asked[asked:]
            self.list_now(listed)

    def check(self, acts, before=()):
        if self.first is not None:
            self.count = self.went = 0
            for act in before:
                acts[act](self)
            self.walk(acts, self.DEPTH)
            return
        branches = [self.pool.submit(run_branch, self._testMethodName, first) for first in acts]
        self.count, self.went = map(sum, zip(*(branch.result() for branch in branches)))
        self.assertGreater(self.went, 0)
        self.assertGreater(self.count, self.went)

    def test_records_answers_and_facts(self):
        self.put()
        self.check(self.ACTS)

    def test_after_a_yes_was_followed_by_a_no(self):
        self.put()
        self.check(self.ACTS, ("yes for any", "no"))

    def test_edits_and_removals(self):
        self.put()
        self.check(self.POSTS, ("yes",))

    def test_list_steps_and_handled_posts(self):
        self.put()
        self.check(self.CHANGES, ("yes",))

    def test_after_the_adopted_version_was_replaced(self):
        self.put()
        self.check(self.CHANGES, ("list v1", "hold v1", "adopt", "yes", "list v2"))

    def test_spellings_of_a_name(self):
        self.put()
        self.check(self.NAMES)

    def test_questions(self):
        self.asks = True
        self.put()
        self.check(self.ASKED, ("asked",))

    def test_questions_after_the_second_one(self):
        self.asks = True
        self.put()
        self.check(self.ASKED, ("asked", "yes", "yes is for V2", "asked"))

    def test_late_notes_and_changed_posts(self):
        self.asks = True
        self.put()
        self.check(self.NOTES)

    def test_late_notes_and_changed_posts_after_a_question(self):
        self.asks = True
        self.put()
        self.check(self.NOTES, ("asked",))

    def test_records_of_an_earlier_version(self):
        self.check(self.SAVED)

    def test_records_of_an_earlier_version_after_a_hold(self):
        self.put()
        self.check(self.SAVED)

    # What to do for every state of the answer, by what became of the version and, in each cell, of the question:
    # shown only, put, put with a note that comes after the answer, put with its note sent again after the answer.
    # a: ask, c: clarify, .: neither. Going to V2 or to another decider and back changes nothing, but it is recorded again.
    VERSIONS = "same", "steps unknown", "target is V2", "held for V2", "adoption missing", "V2 and back", "lead and back"
    DUE = {
        "none":                    ("a...", "a...", "cccc", "aaaa", "a...", "a...", "a..."),
        "yes":                     ("....", "....", "cccc", "aaaa", "a...", "....", "...."),
        "yes of the lead":         ("a...", "a...", "cccc", "aaaa", "a...", "a...", "a..."),
        "yes for V2":              ("a...", "a...", "cccc", "....", "a...", "a...", "a..."),
        "yes corrected to V2":     ("aaaa", "aaaa", "cccc", "....", "aaaa", "aaaa", "aaaa"),
        "yes edited to V2":        ("aaaa", "aaaa", "cccc", "....", "aaaa", "aaaa", "aaaa"),
        "yes removed":             ("aaaa", "aaaa", "cccc", "aaaa", "aaaa", "aaaa", "aaaa"),
        "no":                      ("....", "....", "cccc", "aaaa", "....", "....", "...."),
        "no removed":              ("....", "....", "cccc", "aaaa", "....", "....", "...."),
        "no edited to yes":        ("....", "....", "cccc", "aaaa", "....", "....", "...."),
        "no edited to yes for V2": ("....", "....", "cccc", "aaaa", "....", "....", "...."),
        "no corrected to V2":      ("a...", "a...", "cccc", "....", "a...", "a...", "a..."),
        "no, yes":                 ("....", "....", "cccc", "aaaa", "a...", "....", "...."),
        "no, yes removed":         ("aaaa", "aaaa", "cccc", "aaaa", "aaaa", "aaaa", "aaaa"),
        "yes and no in one text":  ("....", "....", "cccc", "....", "....", "....", "...."),
        "two scopes in one text":  ("....", "....", "cccc", "aaaa", "....", "....", "...."),
        "yes, then denied":        ("cccc", "cccc", "cccc", "aaaa", "aaaa", "aaaa", "aaaa")}

    def give(self, answer):
        if answer in ("yes", "no"):
            self.say(answer, V1)
        elif answer == "yes of the lead":
            self.say("yes", V1, "lead")
        elif answer == "yes for V2":
            self.say("yes", V2)
        elif answer.endswith("corrected to V2"):
            value = answer.split()[0]
            self.say(value, V1)
            self.correct(value, V2, value)
        elif " edited " in answer:
            self.write(answer.split()[0])
            self.rewrite("yes", V2 if answer.endswith("V2") else V1)
        elif answer.endswith("removed"):
            for value in answer.removesuffix(" removed").split(", "):
                self.write(value)
            self.remove()
            self.catch_up(False)
        elif answer == "no, yes":
            self.say("no", V1)
            self.say("yes", V1)
        elif answer == "yes and no in one text":
            row = self.reply()
            self.pending.answer(row)
            self.pending.answer(dict(row, value="no"))
        elif answer == "two scopes in one text":
            row = self.reply()
            self.pending.answer(row)
            self.pending.answer(dict(row, scope="今後の合流すべて"))
        elif answer == "yes, then denied":
            self.say("yes", V1)
            self.assertTrue(self.look()["resumed"])
            self.end("denied")

    def test_every_state_of_an_answer_a_question_and_a_version(self):
        self.put()
        (row,) = self.look()["ask"]
        initial = self.now, self.cid, self.past, self.issues, self.orders, self.asked
        self.db.execute("SAVEPOINT initial")
        for answer, cells in self.DUE.items():
            for version, cell in zip(self.VERSIONS, cells, strict=True):
                for sent, wanted in zip(("shown", "put", "late", "again"), cell, strict=True):
                    with self.subTest(answer, version=version, sent=sent):
                        self.db.execute("ROLLBACK TO initial")
                        self.now, self.cid, self.past, self.issues, self.orders, self.asked = copy.deepcopy(initial)
                        self.list_now(None)
                        if sent in ("put", "again"):
                            self.pending.asked(OP, row["number"], "chat")
                        self.give(answer)
                        if version in ("held for V2", "V2 and back"):
                            self.put(target=V2)
                        elif version == "lead and back":
                            self.put(decider="lead")
                        if version.endswith("and back"):
                            self.put()
                        elif version == "adoption missing":
                            self.list_now("v1")
                            self.put(adoption=dict(key=KEY, version="v1"))
                        if sent in ("late", "again"):
                            try:
                                self.pending.asked(OP, row["number"], "chat")
                            except ValueError:
                                pass
                        self.now += 1000
                        self.db.execute("UPDATE sources SET checked=?", (self.now,))
                        fact = self.ready(V2 if version in ("target is V2", "held for V2") else V1)
                        fact["read"] = {e["ref"]: e["observation"] for e in self.past if e["kind"] == "compared"}
                        if version == "steps unknown":
                            fact["steps"] = {}
                        found = self.pending.resume(self.compared({OP: fact}), self.board, since=self.now)
                        self.assertEqual("a" * len(found["ask"]) + "c" * len(found["clarify"]) or ".", wanted)


class Recorded67(Case):
    """The hold of #67 as recorded in #1 on 2026-12-28: adopted, reviewed and checked, with only the merge undecided."""
    TARGET = {"head": "88b599e688f366d5acf8f3fbce1b97ab0d7b443c", "base": "2d13b2aeb201cda0f2b2555ad638bbd25935d3ce",
              "tree": "3c738246c8a724d340c7f886be4923374fc7e837"}
    MERGE, OTHER_MERGE, KEY = "merge #67", "merge #74", "decision:63"

    def setUp(self):
        super().setUp()

        def task(key, worker, needs=(), priority=1, sources=None):
            return dict(id=key, title=key, owners=[worker], priority=priority, state="open", needs=list(needs),
                        registered="2026-12-28T09:00:00+09:00", sources=sources or {})
        self.board.update(workers=["integration", "process", "review"], tasks=[
            task("merge-67", "integration", priority=0, sources={self.KEY: "v1"}), task("enable", "integration", ["merge-67"]),
            task("three-rounds", "process", ["enable"]), task("fix-77", "process", priority=5),
            task("review-80", "review"), task("prepare-enable", "integration", priority=5)])
        self.orders[self.comment(1, "#63 を採用する", "2026-12-28T00:30:00Z")] = change({}, {self.KEY: ["merge-67"]})
        self.patrol()
        self.now = instruction_watch.instant("2026-12-28T07:50:18Z")
        self.pending.hold(self.record(
            operation=self.MERGE, task="merge-67", target=self.TARGET, adoption={"key": self.KEY, "version": "v1"},
            grounds="同じ種類の #74 の合流操作が拒否された。#67 は試していない", release="チャットでの返事か利用者自身による合流",
            question="進行役が #67 の対象版を合流してよいか（はい／いいえ）"))
        self.pending.hold(self.record(operation=self.OTHER_MERGE, task=None, reason="denied", decider=None, question=None,
                                      grounds="実行環境の自動審査が拒否"))
        self.facts = {self.MERGE: self.ready(self.TARGET), self.OTHER_MERGE: self.ready()}

    def test_only_the_merge_is_asked_and_goes_on_once(self):
        found = self.go()
        (ask,) = found["ask"]  # Neither the adoption nor #74 is asked about.
        self.assertEqual((ask["operation"], ask["target"], ask["decider"]), (self.MERGE, self.TARGET, "利用者"))
        self.assertEqual(self.reasons(found, self.MERGE), ["permission-missing"])
        self.assertEqual((found["waiting"][self.MERGE]["denied"], [r["operation"] for r in found["clarify"]]),
                         (None, [self.OTHER_MERGE]))
        self.pending.asked(self.MERGE, ask["number"], "chat:1")
        view = self.pending.view(self.view())
        self.assertEqual((view["held"], view["unrecorded"]),
                         ({"merge-67": dict(operation=self.MERGE, followers=["enable", "three-rounds"])}, []))
        plan = select(view["board"])
        self.assertEqual(plan["assigned"], {"integration": "prepare-enable", "process": "fix-77", "review": "review-80"})
        self.pending.answer(self.reply(operation=self.MERGE, target=self.TARGET))
        found = self.go()
        self.assertEqual([(r["operation"], r["step"], r["next"]) for r in found["resumed"]], [(self.MERGE, "draft解除", "integration")])
        self.assertIn(self.OTHER_MERGE, found["waiting"])  # A yes for #67 releases no other merge.
        self.assertEqual(self.go()["resumed"], [])
        self.pending.settle(self.MERGE, 1, "denied", "実行環境の自動審査が拒否")
        found = self.go()
        self.assertEqual((found["resumed"], found["ask"], len(found["clarify"])), ([], [], 2))  # Reported, not repeated.

    def test_merge_by_the_person_ends_the_wait(self):
        self.facts[self.MERGE]["steps"] = {"draft解除": True, "合流": True}
        found = self.go()
        self.assertEqual((found["done"], found["resumed"], found["ask"]),
                         ([dict(operation=self.MERGE, target=self.TARGET)], [], []))


class Record(Case):
    def test_answer_is_bound_to_a_checked_original(self):
        self.pending.hold(self.record())
        row = self.post(5, "2026-12-28T02:00:00Z")
        chat = self.reply()
        for bad in (dict(row, observation=row["observation"] - 1), dict(row, version="0" * 64), dict(row, issued=1),
                    dict(row, reference=ISSUE + "#issuecomment-99"), dict(row, value="maybe"), dict(row, by=""),
                    dict(row, target={}), dict(row, extra=1), dict(chat, issued=None), dict(chat, issued=self.now + 1),
                    dict(chat, version="x"), dict(chat, reference="https://example.com/1")):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.pending.answer(bad)
        self.assertEqual(self.held(), ["held"])

    @on_disk
    def test_instruction_record_is_unchanged(self):
        before, view = self.watch.report(), self.view()
        self.pending.hold(self.record())
        self.pending.answer(self.reply())
        self.go()
        report = self.watch.report()
        self.assertEqual((dict(report, checked=0), self.view()), (dict(before, checked=0), view))

    @on_disk
    def test_command_line(self):
        def run(*args, ok=True):
            found = subprocess.run([sys.executable, "-B", pending_decision.__file__, str(self.folder / "cli.db"), "--source", ISSUE,
                                    "--author", "owner", "--mode", "trial", *args], capture_output=True, encoding="utf8")
            self.assertEqual(found.returncode, 0 if ok else 2, found.stderr)
            return ok and json.loads(found.stdout)

        def file(name, data):
            (self.folder / name).write_text(json.dumps(data), encoding="utf8")
            return str(self.folder / name)
        self.assertEqual(run("--hold", file("hold", self.record())), {"missing": ["permission-missing"]})
        run("--hold", file("bad", self.record(question=None)), ok=False)
        facts = file("facts", self.facts), file("board", self.board)
        run("--resume", *facts, ok=False)
        found = run("--resume", *facts, "--since", "2026-12-28T00:00:00Z")
        self.assertEqual(found["waiting"][OP]["reasons"][-1]["reason"], "source-unread")  # No patrol in this record.
        run("--asked", OP, "2", "chat:1", ok=False)
        self.assertEqual(run("--asked", OP, "1", "chat:1"), {"asked": OP})
        answer = file("answer", self.reply(issued=1))
        self.assertEqual([run("--answer", answer)["recorded"] for _ in range(2)], [True, False])
        self.assertEqual(run("--view", file("board", self.board))["held"]["merge-63"]["operation"], OP)
        run("--settle", OP, "1", "done", "x", ok=False)


# Its cases run in its own file.
del Base

load_tests = in_workers(globals())


if __name__ == "__main__":
    unittest.main()
