"""Issue instructions reach the next selection once, in the order issued, without widening their scope."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
from itertools import permutations
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Semaphore, Thread, local
import unittest
from unittest import mock

import instruction_watch
from instruction_watch import Watch, exact_instant, instant
import next_work
from design_views import ROOT

sys.path.insert(0, str(ROOT / "experiments/reserve"))
from connect import Link
from reserve import Desk
from test_workers import in_workers

ISSUE = "https://github.com/example/project/issues/1"
OTHER = "https://github.com/example/project/issues/21"
SHA = "a" * 40
LATE = instant("2026-12-28T10:11:09+09:00")


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = instant("2026-12-28T10:00:00+09:00")
        self.issues = {url: (dict(html_url=url, user={"login": "owner"}, title="t", body="b", comments=0,
                                  created_at="2026-12-20T00:00:00Z", updated_at="2026-12-20T00:00:00Z"), [])
                       for url in (ISSUE, OTHER)}
        self.down, self.orders, self.asked = set(), {}, []

        def task(key, worker, priority=5, sources=None, state="open", needs=()):
            return dict(id=key, title=key, owners=[worker], priority=priority, state=state,
                        registered="2026-12-28T09:00:00+09:00", sources=sources or {}, needs=list(needs))

        # The 2026-12-28 case: #61 waited for a decision and #63 was frozen, with workers free.
        self.board = {
            "workers": ["ci", "process", "ui", "integration"],
            "observed": {"decision:61": {"version": "v1", "reviewed": False},
                         "decision:63": {"version": "v1", "reviewed": False},
                         "decision:60": {"version": "v1", "reviewed": False},
                         "decision:merge-63": {"version": "v1", "reviewed": False},
                         "review:63": {"version": "v1", "reviewed": False}},
            "tasks": [task("fix-61", "ci", sources={"decision:61": "v1"}),
                      task("fix-63", "process", sources={"decision:63": "v1"}),
                      task("skip-60", "integration", sources={"decision:60": "v1"}),
                      task("merge-63", "integration", sources={"decision:merge-63": "v1", "review:63": "v1"},
                           needs=["fix-63"]),
                      task("docs-8", "ci", 3), task("ui-16", "ui", 3)]}
        self.watch = self.open()

    def open(self, **options):
        return Watch(self.folder / "watch.db", [ISSUE, OTHER], ["owner"], mode="trial",
                     clock=lambda: self.now, **options)

    def comment(self, cid, body, at, url=ISSUE, author="owner"):
        issue, rows = self.issues[url]
        ref = f"{url}#issuecomment-{cid}"
        rows.append(dict(id=cid, html_url=ref, user={"login": author}, body=body, created_at=at, updated_at=at))
        issue.update(comments=len(rows), updated_at=max(issue["updated_at"], at))
        return ref

    def edit(self, ref, body, at):
        issue, rows = self.issues[ref.split("#")[0]]
        next(r for r in rows if r["html_url"] == ref).update(body=body, updated_at=at)
        issue["updated_at"] = max(issue["updated_at"], at)

    def fetch(self, url):
        if url in self.down:
            raise OSError("network")
        return copy.deepcopy(self.issues[url])

    def confirm(self, item):
        self.asked.append(item["reference"])
        order = self.orders.get(item["reference"])
        if callable(order):
            return order(item)
        return order and dict(order, **{k: item[k] for k in ("reference", "version", "observation")})

    def patrol(self, minutes=10, **options):
        self.now += minutes * 60_000
        return self.turn(self.confirm, **options)

    def turn(self, confirm, watch=None, **options):
        """A number, and then the list as it is now."""
        watch = watch or self.watch
        begun = watch.begin()
        return watch.patrol(self.fetch, confirm, self.board, begun=begun, **options)

    def overtaken(self, plan):
        """Another patrol was recorded after this one began, so this one gives no work. The next one does."""
        self.assertEqual((plan["outcome"], plan["assigned"], plan["changed"]), ("outdated", {}, False))
        return self.replan(self.board)

    def view(self, running=()):
        begun = self.watch.begin()
        return self.watch.view(self.board, running, begun=begun)["board"]

    def replan(self, board, free=None, **options):
        begun = self.watch.begin()
        return self.watch.replan(board, free, begun=begun, **options)

    def race(self, ref, first, second, **options):
        """Another patrol receives `first` while this one is still checking `second`."""
        nested = []

        def confirm(item):
            if item["reference"] == ref and not nested:
                nested.append(1)
                self.orders[ref] = first
                self.turn(self.confirm, self.open(), **options)
                self.orders[ref] = second
            return self.confirm(item)
        self.now += 60_000
        return self.turn(confirm, **options)

    def ledger(self):
        """The existing ledger, with a grant for every task."""
        desk = Desk(self.folder / "desk.db", next_work, lambda: self.now)
        grants = {t["id"]: dict(paths=[t["id"]], target=SHA, until=self.now + 10**8) for t in self.board["tasks"]}
        serial = iter(range(1, 100))
        return Link(desk), lambda board: desk.publish(board, grants, self.board["workers"], 4, next(serial))

    def settle(self):
        """Handle the two Issue bodies, so only later comments are new."""
        self.orders.update({url: {"dismiss": "目的の説明"} for url in self.issues})
        return self.patrol()

    def log(self, kind):
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            return [dict(r, data=json.loads(r["data"])) for r in
                    db.execute("SELECT * FROM log WHERE kind=? ORDER BY seq", (kind,))]


def change(priority=None, adopts=None, scope="対象の作業だけ"):
    return dict(scope=scope, priority=priority or {}, adopts={
        key: dict(version="v1", tasks=tasks) for key, tasks in (adopts or {}).items()})


def orders(**counts):
    """Every order in which the named ones can take their turns."""
    if not any(counts.values()):
        yield []
    for name, left in counts.items():
        if left:
            yield from ([name, *rest] for rest in orders(**{**counts, name: left - 1}))


BOTH = change({"fix-61": 0, "fix-63": 0}, {"decision:61": ["fix-61"], "decision:63": ["fix-63"]})


class MissedInstruction(Case):
    """A1: issued 10:11 and received 13:55, although workers were free and only two decisions were waiting."""
    def test_next_patrol_reaches_the_free_workers(self):
        self.assertEqual(self.settle()["plan"]["assigned"], {"ci": "docs-8", "ui": "ui-16"})
        ref = self.comment(1, "#61 の追加と #63 の工程制御を採用。#60 の省略案は承認していません。", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        found = self.patrol()
        self.assertEqual(found["received"], [ref])
        plan = found["plan"]
        self.assertEqual(plan["assigned"], {"ci": "fix-61", "process": "fix-63", "ui": "ui-16"})
        # Only the named tasks are released. Reviews and other decisions still wait.
        self.assertEqual([r["reason"] for r in plan["held"]["skip-60"]], ["source-unreviewed"])
        self.assertEqual({r["detail"] for r in plan["held"]["merge-63"]}, {"fix-63", "decision:merge-63", "review:63"})
        self.assertEqual(plan["held"]["docs-8"][0]["reason"], "no-free-worker")
        self.assertTrue(all(r["resume"] for rows in plan["held"].values() for r in rows))

        # The same list passes the existing ledger, up to one reservation per worker.
        desk = Desk(self.folder / "desk.db", next_work, lambda: self.now)
        grants = {t["id"]: dict(paths=[t["id"]], target=SHA, until=self.now + 10**7) for t in self.board["tasks"]}
        desk.publish(self.view(), grants, self.board["workers"], 4, 1)
        link = Link(desk)
        for worker, candidate in link.offer()["candidates"].items():
            self.assertEqual(candidate["task"], plan["assigned"][worker])
            self.assertEqual(link.claim(worker, candidate, self.now + 10**6)["reply"], "reserved_once")
            self.assertEqual(link.claim(worker, candidate, self.now + 10**6)["reply"], "replay")
            self.watch.started(worker, candidate["task"], worker, self.now + 1000)
        report = self.watch.report()
        row = report["instructions"][0]
        self.assertEqual(report["mode"], "trial")
        self.assertEqual((row["issued"], row["received"]), (LATE, self.now))
        self.assertLess(row["issue_to_receipt_ms"], 20 * 60_000)
        self.assertEqual({k: v["receipt_to_start_ms"] for k, v in row["tasks"].items()},
                         {"fix-61": 1000, "fix-63": 1000})
        self.assertEqual(row["interventions"], 0)
        self.watch.intervened(ref, "切替を再依頼")
        self.assertEqual(self.watch.report()["instructions"][0]["interventions"], 1)

    def test_text_and_account_alone_release_nothing(self):
        self.settle()
        text = "全部承認。" + json.dumps(BOTH)
        ref = self.comment(1, text, "2026-12-28T01:11:09Z")
        stranger = self.comment(2, text, "2026-12-28T01:12:00Z", author="someone")
        self.orders[stranger] = BOTH
        before = self.view()
        found = self.patrol()
        self.assertEqual((list(found["waiting"]), found["unverified"]), ([ref], [stranger]))
        self.assertNotIn(stranger, self.asked)
        self.assertNotIn("全部承認", json.dumps(found, ensure_ascii=False))
        self.assertEqual(self.view(), before)
        running = self.view(["skip-60"])  # Nor does a claim that it is running.
        self.assertEqual(running["observed"], before["observed"])
        self.assertEqual(list(self.patrol()["waiting"]), [ref])  # It stays until the host handles it.

    def test_confirmation_must_match_reference_tasks_and_scope(self):
        self.settle()
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        before = self.view()
        waits = dict(version="v1", tasks=["merge-63"])
        bad = {
            "review key": dict(BOTH, adopts={"review:63": waits}),
            "other task": change({}, {"decision:63": ["ui-16"]}),
            "no task": change({}, {"decision:63": []}),
            "other version": dict(BOTH, adopts={"decision:63": dict(version="v2", tasks=["fix-63"])}),
            "nothing to withdraw": dict(BOTH, adopts={"decision:63": dict(version=None, tasks=["ui-16"])}),
            "unknown task": change({"new-work": 0}),
            "negative": change({"fix-61": -1}),
            "no scope": change({"fix-61": 0}, scope=" "),
            "extra": dict(BOTH, permission="push"),
            "stale": lambda item: dict(BOTH, reference=ref, version="0" * 64, observation=item["observation"]),
            "other reference": lambda item: dict(BOTH, reference=ISSUE, version=item["version"],
                                                 observation=item["observation"]),
            "other observation": lambda item: dict(BOTH, reference=ref, version=item["version"],
                                                   observation=item["observation"] - 1),
        }
        for name, order in bad.items():
            with self.subTest(name):
                self.orders[ref] = order
                found = self.patrol()
                self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))
                self.assertEqual(self.view(), before)
        # The host's own list cannot lift a decision without a recorded instruction either.
        self.board["observed"]["decision:60"]["reviewed"] = True
        self.assertIn("skip-60", self.patrol()["plan"]["held"])

    def test_malformed_answer_changes_nothing(self):
        """Joining the lists first once turned the text "ab" into the tasks a and b."""
        self.board["tasks"][0]["id"], self.board["tasks"][1]["id"] = "a", "b"
        self.board["tasks"][3]["needs"] = ["b"]
        for task in self.board["tasks"][:2]:
            task["sources"] = {"decision:61": "v1"}
        self.settle()
        self.orders[self.comment(1, "前の採用", "2026-12-28T01:00:00Z")] = change({}, {"decision:61": ["b"]})
        plan = self.patrol()["plan"]
        ref = self.comment(2, "採用", "2026-12-28T01:11:09Z")

        def rows():
            with instruction_watch.transaction(self.folder / "watch.db") as db:
                return db.execute("SELECT count(*) FROM log").fetchone()[0]
        self.patrol()
        before = rows()
        lists = ("ab", {"a": False, "b": False}, None, 1, True, [["a", "b"]], ["a", ["b"]], ["a", ""], ["a", " "],
                 ["a", None], ["a", 1], ["a", "a"], [{"a": 1}], [])
        bad = [dict(version="v1", tasks=x) for x in lists] + [dict(version=None, tasks=x) for x in lists]
        bad += [dict(version="v1", tasks=["a"], withdraw=x) for x in ("b", {"b": False}, None, 1, [["b"]], [""], ["b", "b"])]
        bad += [dict(version="v1", tasks=[], withdraw=x) for x in lists]
        bad += [dict(version="v1", tasks=["a", "b"], withdraw=["b"]), dict(version="v1", tasks=[], withdraw=[]),
                dict(version="v1", tasks=["a", "b"], note="x"), dict(version="v1"), dict(tasks=["a", "b"]), "ab", None]
        bad += [dict(version=x, tasks=y, **z) for x in (1, True, "", ["v1"], {"v1": 1}, False)
                for y, z in ((["a", "b"], {}), ([], {"withdraw": ["b"]}))]
        bad += [dict(version=x, tasks=[], withdraw=["b"]) for x in ("v1", "v9")]  # There is nothing to adopt.
        orders = [dict(change(), adopts={"decision:61": x}) for x in bad]
        orders += [dict(change(), adopts=x) for x in (None, "decision:61", [], ["decision:61"], {"review:63": {}})]
        orders += [dict(change(), priority=x) for x in (
            None, "ab", ["a"], [], {"a": True}, {"a": 1.0}, {"a": "1"}, {"a": None}, {"a": [1]}, {"ab": 1})]
        orders += [dict(change({"a": 0}), scope=x) for x in (None, "", " ", 1, True, ["a"], {"a": 1})]
        orders += [{"dismiss": x} for x in (None, "", " ", 1, True, ["x"], {"x": 1})]
        orders += [{"dismiss": "指示ではない", "priority": {}}, {"scope": "x", "priority": {}}, {"scope": "x", "adopts": {}}]
        for order in orders:
            with self.subTest(order):
                self.orders[ref] = order
                found = self.patrol()
                self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))
                self.assertIn("Error: ", found["waiting"][ref]["reason"])
                self.assertEqual((rows(), found["plan"]["assigned"]), (before, plan["assigned"]))
        for whole in ("ab", ["a"], 1, True):
            with self.subTest(whole):
                found = self.turn(lambda item: whole if item["reference"] == ref else None)
                self.assertEqual((list(found["waiting"]), rows()), ([ref], before))

        # Nor does one join the answers to an observation that was handled already.
        self.orders[ref] = change({"a": 0})
        self.assertEqual(self.patrol()["received"], [ref])
        before = rows()
        for order in orders:
            with self.subTest(order, handled=True):
                self.orders[ref] = order
                found = self.patrol(again=[ref])
                self.assertIn("Error: ", found["waiting"][ref]["reason"])
                self.assertEqual((rows(), found["plan"]["unconfirmed"]), (before, []))

    def test_receipt_changes_only_order_and_decision(self):
        """`sources` is part of the version that running work is bound to."""
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        view, expected = self.view(), copy.deepcopy(self.board)
        for task in expected["tasks"][:2]:
            task["priority"] = 0
        for key in ("decision:61", "decision:63"):
            expected["observed"][key]["reviewed"] = True
        self.assertEqual(view, expected)

    def test_applying_twice_keeps_the_result(self):
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        plan = self.patrol()["plan"]
        self.board = self.view()
        self.assertEqual(self.view(), self.board)
        again = self.patrol()["plan"]
        self.assertEqual((again["assigned"], again["changed"]), (plan["assigned"], False))

    def test_shared_decision_needs_every_waiting_task(self):
        self.settle()
        shared = self.board["tasks"][5]  # ui-16 waits for the same decision as fix-61.
        shared["sources"] = {"decision:61": "v1"}
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = change(
            {"fix-61": 0}, {"decision:61": ["fix-61"]})
        plan = self.patrol()["plan"]
        self.assertEqual(plan["assigned"], {"ci": "docs-8"})
        self.assertEqual(plan["decisions"]["decision:61"]["missing"], ["ui-16"])
        for key in ("fix-61", "ui-16"):
            row = plan["held"][key][0]
            self.assertEqual(row["reason"], "source-unreviewed")
            self.assertIn("ui-16", row["resume"])
            self.assertIn("キーを作業ごとに分ける", row["resume"])
        # Its own key, finishing the rest or naming the rest each resolve the wait.
        own = copy.deepcopy(self.board)
        own["tasks"][5]["sources"] = {"decision:16": "v1"}
        own["observed"]["decision:16"] = {"version": "v1", "reviewed": False}
        self.assertEqual(self.replan(own)["assigned"], {"ci": "fix-61"})
        done = copy.deepcopy(self.board)
        done["tasks"][5]["state"] = "done"
        self.assertEqual(self.replan(done)["assigned"], {"ci": "fix-61"})
        self.orders[self.comment(2, "残りも採用", "2026-12-28T02:00:00Z")] = change(
            adopts={"decision:61": ["ui-16"]})
        plan = self.patrol()["plan"]
        self.assertEqual((plan["assigned"], plan["decisions"]), ({"ci": "fix-61", "ui": "ui-16"}, {}))

    def test_similar_key_name_releases_no_other_task(self):
        self.settle()
        self.board["tasks"][2]["sources"] = {"decision:61 / fix-61": "v1"}
        self.board["observed"]["decision:61 / fix-61"] = {"version": "v1", "reviewed": False}
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        plan = self.patrol()["plan"]
        self.assertNotIn("skip-60", plan["assigned"].values())
        self.assertEqual(plan["held"]["skip-60"][0]["reason"], "source-unreviewed")
        self.assertEqual(plan["assigned"]["ci"], "fix-61")

    def test_considerations_are_visible_before_booking(self):
        plan = self.settle()["plan"]
        self.assertEqual(plan["consider"]["fix-63"],
                         dict(waiting_ms=70 * 60_000, followers=["merge-63"], ahead_by=None))
        self.assertEqual(plan["consider"].keys(), {t["id"] for t in self.board["tasks"]})


class Interruptions(Case):
    """A2: late, repeated or missing input, and a change while every worker is busy."""
    def setUp(self):
        super().setUp()
        self.settle()

    def test_late_older_instruction_does_not_restore_its_order(self):
        new = self.comment(9, "新", "2026-12-28T01:11:09Z")
        self.orders[new] = change({"fix-61": 0, "docs-8": 4}, {"decision:61": ["fix-61"]})
        self.patrol()
        old = self.comment(3, "旧", "2026-12-28T01:00:00Z", OTHER)
        self.orders[old] = change({"fix-61": 9, "docs-8": 0, "ui-16": 1})
        found = self.patrol()
        self.assertEqual(found["received"], [old])
        self.assertEqual({k: found["plan"]["priority"][k] for k in ("fix-61", "docs-8", "ui-16")},
                         {"fix-61": 0, "docs-8": 4, "ui-16": 1})
        self.assertEqual(found["plan"]["assigned"]["ci"], "fix-61")
        # Correcting the older text later keeps its place too.
        self.edit(old, "旧（誤字修正）", "2026-12-28T05:00:00Z")
        self.assertEqual(self.patrol()["plan"]["priority"]["fix-61"], 0)
        # Same second: the comment ID decides.
        for cid, expected in ((10, 10), (5, 10)):
            self.orders[self.comment(cid, "同時刻", "2026-12-28T01:11:09Z")] = change({"fix-61": cid})
            self.assertEqual(self.patrol()["plan"]["priority"]["fix-61"], expected)

    def test_repeated_notice_changes_nothing(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        before = {k: self.log(k) for k in ("noticed", "received", "planned")}
        self.asked.clear()
        self.watch = self.open()  # Also after a restart.
        found = self.patrol()
        self.assertEqual((found["received"], found["plan"]["changed"], self.asked), ([], False, []))
        self.assertEqual({k: self.log(k) for k in before}, before)
        self.watch.started("op", "fix-61", "ci", self.now)
        self.watch.started("op", "fix-61", "ci", self.now)
        self.assertEqual(len(self.log("started")), 1)
        with self.assertRaises(ValueError):
            self.watch.started("op", "fix-61", "ci", self.now + 1)

    def test_failed_read_keeps_the_position(self):
        checked = self.watch.report()["checked"]
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        other = self.comment(2, "優先", "2026-12-28T01:12:00Z", OTHER)
        self.orders[other] = change({"ui-16": 1})
        self.down.add(ISSUE)
        found = self.patrol()
        # The other source and unrelated work go on.
        self.assertEqual((list(found["unavailable"]), found["received"]), ([ISSUE], [other]))
        self.assertEqual(found["plan"]["assigned"], {"ci": "docs-8", "ui": "ui-16"})
        self.assertEqual(self.watch.report()["checked"][ISSUE], checked[ISSUE])
        self.assertGreater(self.watch.report()["checked"][OTHER], checked[OTHER])
        # A list missing one page is not a complete read.
        self.down.clear()
        issue, rows = self.issues[ISSUE]
        self.issues[ISSUE] = issue, []
        self.assertIn("incomplete", self.patrol()["unavailable"][ISSUE])
        self.assertEqual(self.watch.report()["checked"][ISSUE], checked[ISSUE])
        self.issues[ISSUE] = issue, rows
        self.assertEqual(self.patrol()["received"], [ref])

    def test_older_copy_cannot_replace_a_newer_read(self):
        stale = copy.deepcopy(self.issues[ISSUE])
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        fresh, self.issues[ISSUE] = self.issues[ISSUE], stale
        found = self.patrol()
        self.assertIn(ISSUE, found["unavailable"])
        self.assertEqual(found["plan"]["assigned"]["ci"], "fix-61")
        self.issues[ISSUE] = fresh
        self.assertEqual(self.patrol()["received"], [])

    def test_all_workers_busy(self):
        desk = Desk(self.folder / "desk.db", next_work, lambda: self.now)
        grants = {t["id"]: dict(paths=[t["id"]], target=SHA, until=self.now + 10**8) for t in self.board["tasks"]}
        link, workers = Link(desk), ["ci", "ui"]
        desk.publish(self.view(), grants, workers, 4, 1)
        for worker, candidate in link.offer()["candidates"].items():
            link.claim(worker, candidate, self.now + 10**7)
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        plan = self.patrol(free=[], running=["docs-8", "ui-16"])["plan"]
        self.assertEqual((plan["assigned"], plan["priority"]["fix-61"]), ({}, 0))
        self.assertEqual(plan["held"]["fix-61"],
                         [dict(reason="outside-scope", detail="ci", resume="担当の枠が空いた後")])
        # The running reservations are kept and nothing starts twice.
        desk.publish(self.view(), grants, workers, 4, 2)
        self.assertEqual(link.offer()["candidates"], {})
        self.assertTrue(link.status("docs-8", 1)["valid"] and link.status("ui-16", 1)["valid"])
        self.board["tasks"][4]["state"] = "done"
        plan = self.replan(self.board, ["ci"], trigger="docs-8 完了")
        self.assertEqual(plan["assigned"], {"ci": "fix-61"})
        self.assertEqual(self.log("planned")[-1]["data"]["trigger"], "docs-8 完了")

    def test_edited_or_removed_instruction_holds_new_starts_only(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        desk = Desk(self.folder / "desk.db", next_work, lambda: self.now)
        grants = {t["id"]: dict(paths=[t["id"]], target=SHA, until=self.now + 10**8) for t in self.board["tasks"]}
        desk.publish(self.view(), grants, self.board["workers"], 4, 1)
        link = Link(desk)
        link.claim("one", link.offer(["ci"])["candidates"]["ci"], self.now + 10**7)
        self.orders.clear()
        self.edit(ref, "採用（修正）", "2026-12-28T05:00:00Z")
        for step in ("edited", "removed"):
            with self.subTest(step):
                plan = self.patrol(running=["fix-61"])["plan"]
                self.assertEqual(plan["held"]["fix-63"][0]["reason"], "source-unreviewed")
                self.assertEqual(plan["assigned"]["ui"], "ui-16")
                self.assertEqual(plan["priority"]["fix-61"], 0)
                desk.publish(self.view(["fix-61"]), grants, self.board["workers"], 4,
                             2 if step == "edited" else 3)
                self.assertTrue(link.status("fix-61", 1)["valid"])
            issue, rows = self.issues[ISSUE]
            rows.clear()
            issue["comments"] = 0
        self.assertEqual([r["ref"] for r in self.log("removed")], [ref])

    def test_booked_but_not_started_work_is_not_running(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        self.board["tasks"][0]["state"] = self.board["tasks"][1]["state"] = "reserved"
        self.orders.clear()
        self.edit(ref, "採用（修正）", "2026-12-28T05:00:00Z")
        self.patrol(running=["fix-63"])
        for options, expected in (({"running": ["fix-63"]}, (False, True)), ({"running": []}, (False, False)),
                                  ({}, (False, False))):
            with self.subTest(options):
                board = self.view(**options)
                for task in board["tasks"]:  # The ledger checks its own booking this way.
                    task["state"] = "open"
                self.assertEqual((not next_work.start_blockers(board, "fix-61", "ci"),
                                  not next_work.start_blockers(board, "fix-63", "process")), expected)

    def test_unreadable_decision_is_not_lifted(self):
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        for bad in (None, {}, {"version": "v1"}, {"version": "v1", "reviewed": None}):
            with self.subTest(bad):
                self.board["observed"]["decision:61"] = bad
                plan = self.patrol()["plan"]
                self.assertNotIn("fix-61", plan["assigned"].values())
                self.assertEqual(plan["held"]["fix-61"][0]["reason"], "source-unavailable")

    def test_change_seen_once_needs_a_new_check(self):
        """The same text can come back. What was seen in between still counts."""
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        issue, rows = self.issues[ISSUE]
        self.orders[ref] = lambda item: used.update(BOTH, reference=ref, version=item["version"],
                                                    observation=item["observation"]) or dict(used)
        used = {}
        self.patrol()
        for step, changed, restored in (("same second", "01:11:09", "01:11:09"), ("removed", None, None),
                                        ("later", "03:00:00", "04:00:00")):
            with self.subTest(step):
                self.orders.pop(ref, None)
                if changed:
                    self.edit(ref, "取りやめ", f"2026-12-28T{changed}Z")
                    self.patrol()
                    self.edit(ref, "採用", f"2026-12-28T{restored}Z")
                else:
                    row = rows.pop()
                    issue["comments"] = 0
                    self.patrol()
                    rows.append(row)
                    issue["comments"] = 1
                self.assertNotIn("fix-61", self.patrol()["plan"]["assigned"].values())
                self.orders[ref] = lambda item: dict(used)  # The host's earlier file is not a new check.
                self.assertNotIn("fix-61", self.patrol()["plan"]["assigned"].values())
                self.orders[ref] = BOTH
                self.assertEqual(self.patrol()["plan"]["assigned"]["ci"], "fix-61")
                self.assertEqual(self.patrol()["received"], [])
        self.assertEqual(len(self.log("received")), 4)

    def test_receipt_is_once_per_observation(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        confirm, steps = self.confirm, []

        def same(item):
            if not steps:
                steps.append("same")
                self.turn(confirm, self.open())
            return confirm(item)
        self.assertEqual(self.turn(same)["received"], [])
        self.assertEqual(len(self.log("received")), 1)

        def changed(item):
            if len(steps) == 1:
                steps.append("changed")
                for body in ("A", "B"):  # The same text again, but another observation.
                    self.edit(ref, body, "2026-12-28T01:11:09Z")
                    self.turn(lambda item: None, self.open())
            return confirm(item)
        self.edit(ref, "B", "2026-12-28T01:11:09Z")
        found = self.turn(changed)
        self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))

        def removed(item):
            if self.issues[ISSUE][1]:
                self.issues[ISSUE][1].clear()
                self.issues[ISSUE][0]["comments"] = 0
                self.turn(lambda item: None, self.open())
            return confirm(item)
        found = self.turn(removed)
        self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))

    def test_adoption_covers_only_the_version_it_names(self):
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        self.board["tasks"][0]["sources"]["decision:61"] = self.board["observed"]["decision:61"]["version"] = "v2"
        plan = self.patrol()["plan"]
        self.assertEqual((plan["assigned"]["ci"], plan["held"]["fix-61"][0]["reason"]), ("docs-8", "source-unreviewed"))

    def test_editing_a_withdrawal_restores_no_older_decision(self):
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        later = self.comment(2, "#61 は撤回", "2026-12-28T02:00:00Z")
        self.orders[later] = dict(change({"fix-63": 1}), adopts={"decision:61": dict(version=None, tasks=["fix-61"])})
        self.patrol()
        self.edit(later, "表記だけ修正", "2026-12-28T03:00:00Z")
        stated = self.orders[later]
        for name, order, received in (("dismiss", {"dismiss": "指示ではない"}, []), ("no priority", change(), []),
                                      ("no decision", change({"fix-63": 1}), []), ("stated again", stated, [later])):
            with self.subTest(name):
                self.orders[later] = order
                found = self.patrol()
                self.assertNotIn("fix-61", found["plan"]["assigned"].values())
                self.assertEqual(found["plan"]["priority"]["fix-63"], 1)
                self.assertEqual(found["received"], received)
        self.edit(later, "もう一度修正", "2026-12-28T03:30:00Z")  # A withdrawal has to be stated each time too.
        self.orders[later] = change({"fix-63": 1})
        found = self.patrol()
        self.assertEqual((found["received"], "fix-61" in found["plan"]["held"]), ([], True))
        self.edit(later, "#61 を再び採用", "2026-12-28T04:00:00Z")
        self.orders[later] = change({"fix-63": 1}, {"decision:61": ["fix-61"]})
        self.assertEqual(self.patrol()["plan"]["assigned"]["ci"], "fix-61")

    def test_withdrawal_during_selection_is_not_lost(self):
        """Another patrol receives a withdrawal between the selection and its record."""
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        later = self.comment(2, "#61 は撤回", "2026-12-28T02:00:00Z")
        self.orders[later] = dict(change(), adopts={"decision:61": dict(version=None, tasks=["fix-61"])})
        real, nested, other = instruction_watch.select, [], self.open()

        def select(board, free=None):
            found = real(board, free)
            if not nested:
                nested.append(1)
                with mock.patch.object(other, "_plan", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                    self.turn(self.confirm, other)  # It stops before its own selection.
            return found
        with mock.patch.object(instruction_watch, "select", select):
            plan = self.replan(self.board)
        self.assertEqual((plan["assigned"]["ui"], "fix-61" in plan["assigned"].values()), ("ui-16", False))
        self.assertNotIn("fix-61", self.log("planned")[-1]["data"]["after"]["assigned"].values())

    def test_withdrawal_keeps_running_work_and_asks_for_a_stop(self):
        """Only the host's stop ends a reservation."""
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        link, publish = self.ledger()
        publish(self.view())
        link.claim("one", link.offer(["ci"])["candidates"]["ci"], self.now + 10**7)
        withdraw = {f"decision:{n}": dict(version=None, tasks=[f"fix-{n}"]) for n in (61, 63)}
        later = self.comment(2, "#61 と #63 は撤回", "2026-12-28T02:00:00Z")
        for step, cid, order in (("withdrawn", later, dict(change(), adopts=withdraw)),
                                 ("edited to a dismissal", later, {"dismiss": "指示ではない"}),
                                 ("withdrawn in the first comment", ref, dict(BOTH, adopts=withdraw))):
            with self.subTest(step):
                if step != "withdrawn":
                    self.edit(cid, step, "2026-12-28T03:00:00Z")
                self.orders[cid] = order
                plan = self.patrol(running=["fix-61"])["plan"]
                publish(self.view(["fix-61"]))
                self.assertTrue(link.status("fix-61", 1)["valid"])
                self.assertNotIn("process", link.offer()["candidates"])
                self.assertEqual(plan["stop_check"], [dict(task="fix-61", decision="decision:61", reference=later)])
        self.assertEqual(self.replan(self.board)["stop_check"], [])
        self.board["observed"]["decision:61"] = None  # The stop is still shown while the source is unread.
        self.assertEqual(self.replan(self.board, running=["fix-61"])["stop_check"], plan["stop_check"])

    def test_running_work_goes_to_no_other_worker(self):
        """The ledger ends an expired lease by itself. That does not show that the work stopped."""
        self.board["tasks"][0]["owners"] = ["ci", "ui"]
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        link, publish = self.ledger()
        publish(self.view())
        until = self.now + 100 * 60_000
        self.assertEqual(link.claim("one", link.offer(["ci"])["candidates"]["ci"], until)["generation"], 1)
        given, omitted = dict(running=["fix-61"], free=["process", "ui"]), dict(free=["process", "ui"])
        withdrawn = dict(BOTH, adopts={"decision:61": dict(version=None, tasks=["fix-61"]),
                                       "decision:63": dict(version="v1", tasks=["fix-63"])})
        issue, rows = self.issues[ISSUE]

        def second(serial):
            return link.desk.reserve(f"two-{serial}", "fix-61", "ui", SHA, self.now + 10**6, 1)[0]

        for step, order in (("adopted", BOTH), ("withdrawn", withdrawn), ("edited", None), ("removed", None)):
            if step == "removed":
                rows.clear()
                issue["comments"] = 0
            elif step != "adopted":
                self.edit(ref, step, "2026-12-28T03:00:00Z")
            self.orders[ref] = order
            with self.subTest(step, lease="pending"):
                plan = self.patrol(1, **given)["plan"]
                self.assertEqual(plan["assigned"]["ui"], "ui-16")  # Other work goes on.
                self.assertEqual(plan["held"]["fix-61"][0]["reason"], "reserved")
                resume = plan["held"]["fix-61"][0]["resume"]
                self.assertIn("停止を照合した後", resume)
                self.assertEqual("採用" in resume, step != "adopted")
                self.assertNotIn("fix-61", self.log("planned")[-1]["data"]["after"]["assigned"].values())
                publish(self.view(given["running"]))
                self.assertTrue(link.status("fix-61", 1)["valid"])
                self.assertEqual(link.desk.write("fix-61", 1, "ci", SHA, "fix-61", step), "written")
                self.assertEqual(second(step), "reserved")
        start = self.now
        for step in ("removed", "withdrawn again", "edited again"):
            self.now = max(self.now, until)
            if step == "withdrawn again":
                later = self.comment(2, step, "2026-12-28T04:00:00Z")
                self.orders[later] = change(adopts={}) | {"adopts": {"decision:61": dict(version=None, tasks=["fix-61"])}}
            elif step == "edited again":
                self.orders.clear()
                self.edit(later, step, "2026-12-28T05:00:00Z")
            with self.subTest(step, lease="expired"):
                self.assertEqual(self.patrol(1, **given)["plan"]["assigned"]["ui"], "ui-16")
                publish(self.view(given["running"]))
                self.assertFalse(link.status("fix-61", 1)["valid"])
                self.assertEqual(link.offer(["ui"])["candidates"]["ui"]["task"], "ui-16")
                self.assertEqual(second(step), "reserved")
        self.assertGreater(self.now, start)
        # The host found that it stopped. The work still waits until an adoption is received again.
        plan = self.patrol(1, **omitted)["plan"]
        self.assertEqual((plan["assigned"]["ui"], plan["held"]["fix-61"][0]["reason"]), ("ui-16", "source-unreviewed"))
        publish(self.view())
        self.assertEqual(second("stopped"), "source-unreviewed")
        self.orders[self.comment(3, "再び採用", "2026-12-28T06:00:00Z")] = change(
            {"fix-61": 0}, {"decision:61": ["fix-61"]})
        self.assertEqual(self.patrol(1, **omitted)["plan"]["assigned"]["ui"], "fix-61")
        publish(self.view())
        self.assertEqual(second("adopted again"), "reserved_once")

    def test_adopted_work_is_not_booked_twice_after_its_lease_expires(self):
        """No withdrawal is involved, so only the ledger's own record of the start holds it."""
        self.board["tasks"][5].update(owners=["ci", "ui"], priority=0)
        for late in (False, True):
            with self.subTest(published_after_expiry=late):
                self.check_expiry(late)

    def check_expiry(self, late):
        (self.folder / "desk.db").unlink(missing_ok=True)
        link, publish = self.ledger()
        publish(self.view())
        until = self.now + 60_000
        candidate = link.offer(["ci"])["candidates"]["ci"]
        self.assertEqual(link.claim("one", candidate, until)["generation"], 1)
        self.now += 60_000 * late
        publish(self.view(["ui-16"]))  # Always before the next booking.
        self.now = until
        self.assertNotIn("ui", link.offer(["ui"])["candidates"])
        self.assertEqual(link.desk.reserve("two", "ui-16", "ui", SHA, self.now + 1000, 1)[0], "reserved")
        plan = self.replan(self.board, ["ui"], running=["ui-16"])
        self.assertEqual((plan["assigned"], plan["held"]["ui-16"][0]["reason"]), ({}, "reserved"))
        # After the host has checked the stop, an approval that still stands is enough.
        publish(self.view())
        self.assertEqual(link.desk.reserve("three", "ui-16", "ui", SHA, self.now + 1000, 1)[0], "reserved_once")

    def test_two_different_answers_to_one_observation(self):
        withdrawn = dict(BOTH, adopts={"decision:61": dict(version=None, tasks=["fix-61"]),
                                       "decision:63": dict(version="v1", tasks=["fix-63"])})
        dismissed, fixes = {"dismiss": "指示ではない"}, ["fix-61", "fix-63"]
        for name, first, second, named in (
                ("adopted, withdrawn", BOTH, withdrawn, fixes), ("withdrawn, adopted", withdrawn, BOTH, fixes),
                ("adopted, dismissed", BOTH, dismissed, fixes), ("dismissed, adopted", dismissed, BOTH, fixes),
                ("priority only", change({"docs-8": 0}), change({"docs-8": 9}), ["docs-8"])):
            with self.subTest(name):
                self.check_conflict(first, second, named)

    def check_conflict(self, first, second, named):
        (self.folder / "watch.db").unlink()
        issue, rows = self.issues[ISSUE]
        rows.clear()
        issue["comments"] = 0
        self.watch = self.open()
        self.settle()
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        found = self.race(ref, first, second)
        self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))
        self.assertEqual(found["waiting"][ref]["reason"], "conflicting")
        (row,) = found["plan"]["unconfirmed"]
        self.assertEqual((row["reference"], row["state"]), (ref, "conflicting"))
        self.assertEqual([answer.keys() for answer in row["answers"]], [first.keys(), second.keys()])
        self.assertNotEqual(*row["answers"])
        self.assertEqual([(r["ref"], r["seq"]) for r in self.log("conflicted")],
                         [(ref, found["waiting"][ref]["observation"])])

        def held(plan):
            self.assertEqual(plan["assigned"]["ui"], "ui-16")  # Unrelated work goes on.
            self.assertFalse(set(named) & set(plan["assigned"].values()))
            self.assertFalse(set(named) & set(self.log("planned")[-1]["data"]["after"]["assigned"].values()))
            for key in named:
                self.assertEqual([(r["reason"], r["detail"]) for r in plan["held"][key]], [("conflicting", ref)])
                self.assertTrue(plan["held"][key][0]["resume"])
        self.assertFalse(set(named) & set(found["plan"]["assigned"].values()))
        held(self.overtaken(found["plan"]))
        # The next patrol asks again. An answer to the earlier observation does not settle it.
        self.orders[ref] = lambda item: dict(second, reference=ref, version=item["version"],
                                             observation=item["observation"] - 1)
        self.asked.clear()
        again = self.patrol()
        self.assertEqual((again["received"], list(again["waiting"]), self.asked), ([], [ref], [ref]))
        held(again["plan"])
        self.orders[ref] = first if named == ["docs-8"] else BOTH
        found = self.patrol()
        self.assertEqual((found["received"], found["plan"]["unconfirmed"]), ([ref], []))
        self.assertEqual(found["plan"]["assigned"]["ci"], named[0])

    OFF = dict(change(), adopts={"decision:61": dict(version=None, tasks=["fix-61"])})
    # Whichever answer was received first, this speaks for all that it named.
    FINAL = dict(change({"docs-8": 1, "fix-61": 9}), adopts={
        "decision:61": dict(version=None, tasks=["fix-61"]), "decision:63": dict(version=None, tasks=["fix-63"])})

    def restart(self):
        """An earlier instruction adopted fix-61. A later comment is not checked yet."""
        (self.folder / "watch.db").unlink(missing_ok=True)
        for issue, rows in self.issues.values():
            rows.clear()
            issue.update(comments=0, updated_at="2026-12-28T00:00:00Z")
        self.orders.clear()
        self.watch = self.open()
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = change(
            {"fix-61": 0}, {"decision:61": ["fix-61"]})
        self.assertEqual(self.patrol()["plan"]["assigned"]["ci"], "fix-61")
        return self.comment(2, "続報", "2026-12-28T02:00:00Z")

    def crowd(self, ref, answers):
        """Every patrol reads the same observation before any of them hands in its answer, in the given order."""
        found = []

        def enter(rest):
            def confirm(item):
                if item["reference"] == ref and rest[1:]:
                    enter(rest[1:])
                order = rest[0] if item["reference"] == ref else self.orders.get(item["reference"])
                return order and dict(order, **{k: item[k] for k in ("reference", "version", "observation")})
            found.append(self.turn(confirm, self.open()))
        self.now += 60_000
        enter(answers[::-1])
        return found[-1]

    def told(self, answer, ref, item):
        """A patrol with an answer from a file, which still names the observation in `item`."""
        order = dict(answer, reference=ref, version=item["version"], observation=item["observation"])
        self.now += 60_000
        return self.turn(lambda i: order if i["reference"] == ref else self.confirm(i), again=[ref])

    def events(self):
        return [len(self.log(kind)) for kind in instruction_watch.EVENTS]

    def test_third_answer_to_one_observation_is_kept(self):
        first, second = change({"docs-8": 1}), change({"docs-8": 2})
        for name, third, tasks in (
                ("withdrawn", self.OFF, {"docs-8", "fix-61"}),
                ("adopted", change({}, {"decision:63": ["fix-63"]}), {"docs-8", "fix-63"}),
                ("priority", change({"fix-61": 9}), {"docs-8", "fix-61"}),
                ("dismissed", {"dismiss": "指示ではない"}, {"docs-8"})):
            for order in permutations((0, 1, 2)):
                for late in (False, True):  # Read before the others answered, or handed in from a file later.
                    with self.subTest(name, order=order, late=late):
                        self.check_third(tasks, [(first, second, third)[n] for n in order], late)

    def check_third(self, tasks, answers, late):
        ref = self.restart()
        if late:
            item = self.patrol()["waiting"][ref]
            for answer in answers:
                found = self.told(answer, ref, item)
        else:
            found = self.crowd(ref, answers)
        plan, waiting = found["plan"], found["waiting"][ref]
        (row,) = plan["unconfirmed"]
        self.assertEqual((row["state"], [x.get("priority") for x in row["answers"]]),
                         ("conflicting", [x.get("priority") for x in answers]))
        self.assertEqual((waiting["reason"], waiting["observation"]),
                         ("conflicting", self.log("conflicted")[-1]["seq"]))
        if not late:
            plan = self.overtaken(plan)
        self.assertEqual({k for k, v in plan["held"].items() if v[0]["reason"] == "conflicting"}, tasks)
        self.assertFalse(tasks & set(plan["assigned"].values()))
        self.assertEqual(plan["assigned"]["ui"], "ui-16")  # Unrelated work goes on.
        self.assertEqual("fix-61" in plan["assigned"].values(), "fix-61" not in tasks)
        self.assertEqual(self.patrol()["plan"]["assigned"], plan["assigned"])
        # One check of the latest observation settles all of them.
        self.orders[ref] = self.FINAL
        plan = self.patrol()["plan"]
        self.assertEqual((plan["unconfirmed"], plan["assigned"]["ci"]), ([], "docs-8"))

    def test_repeated_answer_adds_nothing(self):
        ref = self.restart()
        item = self.patrol()["waiting"][ref]
        answers = [change({"docs-8": 1}), change({"docs-8": 2}), self.OFF]
        for answer in answers:
            self.told(answer, ref, item)
        before, (first, seen) = self.events(), [r["seq"] for r in self.log("conflicted")]
        # All three are shown under the last number, so the one before it tells nothing new either.
        for answer, at in [(a, n) for a in answers for n in (item["observation"], first)] * 2:
            found = self.told(answer, ref, dict(item, observation=at))
            row = found["waiting"][ref]
            self.assertEqual((found["received"], row["reason"], row["observation"]), ([], "conflicting", seen))
            self.assertEqual(found["plan"]["held"]["fix-61"][0]["reason"], "conflicting")
        self.assertEqual(self.events(), before)
        self.orders[ref] = answers[0]
        self.assertEqual(self.patrol()["received"], [ref])
        # The host had all of these at hand when it settled them.
        before = self.events()
        self.orders.pop(ref)
        self.assertEqual(self.patrol(again=[ref])["waiting"], {})
        for answer in answers:
            found = self.told(answer, ref, item)
            self.assertEqual((found["received"], found["waiting"], found["plan"]["unconfirmed"]), ([], {}, []))
            self.assertEqual(found["plan"]["assigned"]["ci"], "fix-61")
        self.assertEqual(self.events(), before)

    def test_late_answer_after_a_new_check(self):
        """The host settled the others without knowing this one, so it is asked once more."""
        ref = self.restart()
        item = self.patrol()["waiting"][ref]
        one, two = change({"docs-8": 1}), change({"docs-8": 2})
        self.told(one, ref, item)
        newer = self.told(two, ref, item)["waiting"][ref]
        self.orders[ref] = one
        self.assertEqual(self.patrol()["received"], [ref])
        found = self.told(self.OFF, ref, item)
        self.assertEqual(found["waiting"][ref]["reason"], "conflicting")
        self.assertEqual([x["priority"] for x in found["plan"]["unconfirmed"][0]["answers"]], [{"docs-8": 1}, {}])
        self.assertNotIn("ci", found["plan"]["assigned"])
        # The same words on a later observation were not among those that the host settled.
        found = self.told(two, ref, newer)
        self.assertEqual(len(found["plan"]["unconfirmed"][0]["answers"]), 3)
        self.orders[ref] = self.FINAL
        self.assertEqual(self.patrol()["received"], [ref])
        before = self.events()
        for at in (item, newer):
            for answer in (one, two, self.OFF):
                self.assertEqual(self.told(answer, ref, at)["waiting"], {})
        self.assertEqual(self.events(), before)

    def test_answer_to_a_changed_text_returns_the_new_observation(self):
        for name, bodies, settled in (("edited", ["別の内容"], False), ("edited, checked", ["別の内容"], True),
                                      ("restored", ["別の内容", "続報"], False), ("removed", [], False)):
            with self.subTest(name):
                ref, done = self.restart(), []

                def confirm(item):
                    if item["reference"] == ref and not done:
                        done.append(item)
                        self.told(change({"docs-8": 1}), ref, item)
                        self.told(change({"docs-8": 2}), ref, item)
                        for body in bodies:
                            self.edit(ref, body, "2026-12-28T03:00:00Z")
                            self.patrol()
                        if not bodies:
                            self.issues[ISSUE][1].pop()
                            self.issues[ISSUE][0]["comments"] = 1
                            self.patrol()
                        if settled:
                            self.orders[ref] = change({"docs-8": 1})
                            self.patrol()
                    return dict(self.OFF, **{k: item[k] for k in ("reference", "version", "observation")})
                found = self.turn(confirm)
                row = found["waiting"][ref]
                self.assertEqual(found["received"], [])
                self.assertIn("changed since it was read", row["reason"])
                last = max((r for kind in ("noticed", "removed") for r in self.log(kind) if r["ref"] == ref),
                           key=lambda r: r["seq"])
                self.assertEqual((row["observation"], row["version"]),
                                 (last["seq"], (last["data"] or {}).get("version")))
                self.assertEqual(len(self.log("conflicted")), 1)
                if bodies:
                    before = self.events()
                    found = self.told(self.OFF, ref, done[0])  # From a file, after the change was read.
                    self.assertIn("changed since it was read", found["waiting"][ref]["reason"])
                    self.assertEqual(self.events(), before)
                    # An answer to the returned observation counts.
                    plan = self.told(dict(self.OFF, priority={"docs-8": 1}), ref, row)["plan"]
                    self.assertNotIn("fix-61", plan["assigned"].values())

    def test_answer_names_an_observation_of_this_text(self):
        ref = self.restart()
        item = self.patrol()["waiting"][ref]
        self.told(change({"docs-8": 1}), ref, item)
        newer = self.told(change({"docs-8": 2}), ref, item)["waiting"][ref]
        before = self.events()
        for wrong in (dict(observation=item["observation"] + 1), dict(observation=newer["observation"] + 1),
                      dict(observation=None), dict(observation=float(newer["observation"])), dict(version="0" * 64)):
            with self.subTest(wrong):
                found = self.told(self.FINAL, ref, dict(newer, **wrong))
                self.assertEqual((found["received"], self.events()), ([], before))
                self.assertIn("Error", found["waiting"][ref]["reason"])

        def mixed(item):
            """The earlier text with the number of the later one."""
            if len(self.log("noticed")) == noticed:
                self.edit(ref, "別の内容", "2026-12-28T03:00:00Z")
                self.patrol()
            return dict(self.FINAL, reference=ref, version=item["version"], observation=self.log("noticed")[-1]["seq"])
        noticed = len(self.log("noticed"))
        found = self.turn(mixed)
        self.assertEqual((found["received"], found["waiting"][ref]["observation"]), ([], self.log("noticed")[-1]["seq"]))
        self.assertIn("changed since it was read", found["waiting"][ref]["reason"])
        self.assertEqual(self.told(self.FINAL, ref, found["waiting"][ref])["received"], [ref])

    def test_conflicting_answers_keep_running_work(self):
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        link, publish = self.ledger()
        publish(self.view())
        link.claim("one", link.offer(["ci"])["candidates"]["ci"], self.now + 10**7)
        options = dict(running=["fix-61"], free=["process", "ui"])
        ref = self.comment(2, "続報", "2026-12-28T02:00:00Z")
        withdrawn = dict(change({"docs-8": 1}), adopts={
            f"decision:{n}": dict(version=None, tasks=[f"fix-{n}"]) for n in (61, 63)})
        self.race(ref, {"dismiss": "指示ではない"}, withdrawn, **options)
        publish(self.view(["fix-61"]))
        self.assertTrue(link.status("fix-61", 1)["valid"])
        self.assertEqual({w: c["task"] for w, c in link.offer()["candidates"].items()}, {"ui": "ui-16"})
        board = self.view(["fix-61"])
        board["tasks"][1]["state"] = "open"  # The ledger checks a booking that has not started this way.
        self.assertTrue(next_work.start_blockers(board, "fix-63", "process"))
        # An edit or a removal settles nothing. A later instruction for the same work does.
        self.orders.clear()
        self.edit(ref, "続報（修正）", "2026-12-28T03:00:00Z")
        self.assertEqual(self.patrol(**options)["plan"]["held"]["fix-63"][0]["reason"], "conflicting")
        self.issues[ISSUE][1].pop()
        self.issues[ISSUE][0]["comments"] = 1
        plan = self.patrol(**options)["plan"]
        self.assertEqual((plan["held"]["fix-63"][0]["reason"], plan["held"]["docs-8"][0]["reason"]),
                         ("conflicting", "conflicting"))
        self.orders[self.comment(3, "#63 は採用", "2026-12-28T04:00:00Z")] = change({}, {"decision:63": ["fix-63"]})
        plan = self.patrol(**options)["plan"]
        self.assertEqual((plan["assigned"], plan["held"]["docs-8"][0]["reason"]),
                         ({"process": "fix-63", "ui": "ui-16"}, "conflicting"))

    def test_older_copy_after_a_restored_text(self):
        """The text came back to what was received, but later than the copy that now arrives."""
        ref = self.comment(1, "A", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        self.edit(ref, "A", "2026-12-28T02:11:09Z")
        self.patrol()
        self.issues[ISSUE][1][0].update(body="B", updated_at="2026-12-28T02:00:00Z")
        self.asked.clear()
        found = self.patrol()
        self.assertEqual((found["received"], found["waiting"], self.asked), ([], {}, []))
        self.assertIn(ISSUE, found["unavailable"])
        self.assertEqual(found["plan"]["assigned"]["ci"], "fix-61")

    def test_omission_is_refused_for_work_that_left_the_list(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        full = self.board
        self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-61", "fix-63", "merge-63")])
        self.edit(ref, "取りやめ", "2026-12-28T03:00:00Z")
        off = {f"decision:{n}": dict(version=None, tasks=[f"fix-{n}"]) for n in (61, 63)}
        after = change({"fix-61": 7, "fix-63": 7})
        for name, order in (("nothing", change()), ("no decisions", after), ("no priorities", dict(change(), adopts=off)),
                            ("one missing", dict(change({"fix-61": 7}), adopts=off))):
            with self.subTest(name):
                self.orders[ref] = order
                found = self.patrol()
                self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))
                self.assertIn("fix-63", found["waiting"][ref]["reason"])
        self.orders[ref] = dict(after, adopts=off)
        self.assertEqual(self.patrol()["received"], [ref])
        self.board = full
        plan = self.replan(self.board)
        self.assertEqual([plan["priority"][k] for k in ("fix-61", "fix-63")], [7, 7])
        self.assertFalse({"fix-61", "fix-63"} & set(plan["assigned"].values()))
        # An adoption can be stated again as it was, too. Work it never named stays unknown.
        self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-61", "fix-63", "merge-63")])
        self.edit(ref, "表記だけ修正", "2026-12-28T04:00:00Z")
        for name, order, received in (("other work", dict(after, adopts=off, priority={**after["priority"], "x": 1}), []),
                                      ("withdrawn before", dict(after, adopts=BOTH["adopts"]), []),
                                      ("as it was", dict(after, adopts=off), [ref])):
            with self.subTest(name):
                self.orders[ref] = order
                self.assertEqual(self.patrol()["received"], received)

    def test_done_work_that_left_the_list_can_be_stated_again(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        del self.board["tasks"][0]
        self.edit(ref, "採用（誤字修正）", "2026-12-28T03:00:00Z")
        found = self.patrol()
        self.assertEqual((found["received"], found["plan"]["assigned"]["process"]), ([ref], "fix-63"))

    def test_one_receipt_can_adopt_and_withdraw_the_same_key(self):
        self.board["tasks"][5]["sources"] = {"decision:61": "v1"}
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = change({}, {"decision:61": ["fix-61", "ui-16"]})
        self.assertEqual(self.patrol()["plan"]["assigned"]["ui"], "ui-16")
        self.edit(ref, "#16 だけ撤回", "2026-12-28T03:00:00Z")
        for name, withdraw, received in (("both", ["fix-61", "ui-16"], []), ("one", ["ui-16"], [ref])):
            with self.subTest(name):
                self.orders[ref] = dict(change(), adopts={
                    "decision:61": dict(version="v1", tasks=["fix-61"], withdraw=withdraw)})
                self.assertEqual(self.patrol()["received"], received)
        self.assertEqual(self.replan(self.board)["decisions"]["decision:61"]["missing"], ["ui-16"])

    def test_selection_stops_when_instructions_keep_changing(self):
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        moving = self.comment(2, "0", "2026-12-28T02:00:00Z")
        real, calls, before = instruction_watch.select, [], self.log("planned")

        def select(board, free=None):
            calls.append(1)
            if len(calls) <= 20:
                self.edit(moving, str(len(calls)), "2026-12-28T02:00:00Z")
                self.open()._sweep(ISSUE, *self.fetch(ISSUE))
            return real(board, free)
        with mock.patch.object(instruction_watch, "select", select):
            plan = self.replan(self.board, ["ci", "ui"], running=["fix-63"])
        self.assertLessEqual(len(calls), 5)
        self.assertEqual((plan["outcome"], plan["assigned"], plan["idle"], plan["changed"]),
                         ("unsettled", {}, ["ci", "ui"], False))
        self.assertEqual([plan["held"][k][0]["reason"] for k in ("fix-61", "docs-8", "fix-63")],
                         ["unsettled", "unsettled", "reserved"])
        self.assertIn("次の巡回", plan["held"]["fix-61"][0]["resume"])
        self.assertEqual(self.log("planned"), before)
        self.assertEqual(self.patrol()["plan"]["assigned"]["ci"], "fix-61")  # The next patrol picks it up.

    def test_shared_key_blocks_new_work_before_keeping_running_work(self):
        """One entry cannot say both, and a start without a decision cannot be undone."""
        self.board["tasks"][5]["sources"] = {"decision:61": "v1"}
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = change({}, {"decision:61": ["fix-61", "ui-16"]})
        self.patrol()
        self.orders.clear()
        self.edit(ref, "修正", "2026-12-28T03:00:00Z")
        plan = self.patrol(running=["fix-61"])["plan"]
        self.assertNotIn("ui-16", plan["assigned"].values())
        self.assertEqual({k: plan["decisions"]["decision:61"][k] for k in ("missing", "running")},
                         dict(missing=["ui-16"], running=["fix-61"]))
        self.board["tasks"][5]["sources"] = {"decision:16": "v1"}  # The running task keeps its own.
        self.board["observed"]["decision:16"] = {"version": "v1", "reviewed": False}
        self.assertTrue(self.view(["fix-61"])["observed"]["decision:61"]["reviewed"])

    def test_removed_instruction_shows_the_priority_it_leaves(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        issue, rows = self.issues[ISSUE]
        rows.clear()
        issue["comments"] = 0
        found = self.patrol()
        plan = found["plan"]
        self.assertNotIn(ref, found["waiting"])  # Nothing is left to check.
        self.assertEqual((plan["priority"]["fix-61"], "fix-61" in plan["held"]), (0, True))
        self.assertEqual(plan["unconfirmed"], [dict(reference=ref, state="removed", priority=["fix-61", "fix-63"])])

    def test_stop_between_receipt_and_selection(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        with mock.patch.object(self.watch, "_plan", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.patrol()
        self.assertEqual(self.patrol()["plan"]["assigned"]["ci"], "fix-61")
        self.assertEqual(self.log("planned")[-1]["data"]["refs"], [ref])

    def test_later_instruction_can_withdraw(self):
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        later = self.comment(2, "#63 は保留", "2026-12-28T02:00:00Z")
        self.orders[later] = change(adopts={}) | {"adopts": {"decision:63": dict(version=None, tasks=["fix-63"])}}
        plan = self.patrol()["plan"]
        self.assertEqual((plan["assigned"]["ci"], "process" in plan["assigned"]), ("fix-61", False))


class Turns(Case):
    """Patrols overlap in every order. What a later turn read is never replaced by what an earlier one read."""
    WITHDRAWN = dict(change(), adopts={"decision:61": dict(version=None, tasks=["fix-61"])})

    def setUp(self):
        super().setUp()
        self.board["tasks"][0]["owners"] = ["ci", "ui"]
        self.settle()
        self.adoption, self.latest = (self.comment(n, "続報", f"2026-12-28T0{n}:11:09Z") for n in (1, 2))
        self.orders.update({self.adoption: change({}, {"decision:61": ["fix-61"]}), self.latest: change({"fix-61": 1})})
        self.patrol()
        self.start = (self.folder / "watch.db").read_bytes()

    def again(self):
        (self.folder / "watch.db").write_bytes(self.start)
        self.watch = self.open()

    def interleave(self, runs, order):
        """Run each one up to its next pause, in the given order, and then to its end."""
        back, go, failed = Semaphore(0), {name: Semaphore(0) for name in runs}, []

        def work(name):
            def pause():
                back.release()
                go[name].acquire()
            go[name].acquire()
            try:
                runs[name](pause)
            except BaseException as exc:
                failed.append(exc)
            ended.add(name)
            back.release()
        ended, threads = set(), [Thread(target=work, args=(name,), daemon=True) for name in runs]
        for thread in threads:
            thread.start()
        for name in [*order, *(name for name in runs for _ in range(20))]:
            if name not in ended:
                go[name].release()
                self.assertTrue(back.acquire(timeout=60), "a patrol waits for another one")
        self.assertEqual((failed, len(ended)), ([], len(runs)))

    def patrols(self, names, results, *, pauses, confirm=lambda name, item: None, again=()):
        """`pauses` names the points at which each patrol lets the others go on."""
        here, real = local(), instruction_watch.select

        def stop(point):
            if point in pauses and point not in here.passed:
                here.passed.add(point)
                here.pause()

        def select(board, free=None):
            found = real(board, free)
            stop("selected")
            return found

        def patrol(name, pause):
            here.pause, here.passed = pause, set()
            watch = self.open()
            begun = watch.begin()
            stop("begun")
            board = copy.deepcopy(self.board)
            stop("list")
            running = list(self.running)
            stop("running")

            def fetch(url):
                stop("fetch" if url == ISSUE else "next fetch")
                return self.fetch(url)

            def answer(item):
                if item["reference"] in again:
                    stop("answer")
                return confirm(name, item)
            found = watch.patrol(fetch, answer, board, begun=begun, running=running, again=again)
            results.append(dict(found, name=name, running=running, waits=bool(board["tasks"][0]["sources"])))
        return mock.patch.object(instruction_watch, "select", select), {
            name: lambda pause, name=name: patrol(name, pause) for name in names}

    def check_change(self, names, order, pauses):
        """fix-61 starts, and stops waiting for its decision, at the point X."""
        self.again()
        self.running, sources, results = [], self.board["tasks"][0]["sources"], []

        def happen(_):
            self.board["tasks"][0]["sources"], self.running = {}, ["fix-61"]
        patched, runs = self.patrols(names, results, pauses=pauses)
        try:
            with patched:
                self.interleave(dict(runs, X=happen), order)
            recorded = [r for r in results if r["plan"]["outcome"] not in instruction_watch.STOPPED]
            self.assertTrue(recorded)
            for r in results:
                if r not in recorded:
                    self.assertEqual((r["plan"]["outcome"], r["plan"]["assigned"]), ("outdated", {}))
                    self.assertIn("読み直して", r["plan"]["held"]["docs-8"][0]["resume"])
            # Once a selection has seen the start, or the new list, no later record goes back.
            for earlier, later in zip(recorded, recorded[1:]):
                self.assertLessEqual(earlier["running"], later["running"])
                self.assertGreaterEqual(earlier["waits"], later["waits"])
            for r in recorded:
                self.assertEqual("fix-61" in r["plan"]["assigned"].values(), not r["running"])
            self.assertEqual(self.log("planned")[-1]["data"]["after"]["assigned"], recorded[-1]["plan"]["assigned"])
            self.assertEqual(bool(self.log("listed")[-1]["data"]["fix-61"]), recorded[-1]["waits"])
            self.watch.started("op", "fix-61", "ci", self.now + 1)
            starts = {r["reference"]: r["tasks"]["fix-61"]["started"] for r in self.watch.report()["instructions"]
                      if "fix-61" in r["tasks"]}
            self.assertEqual([ref for ref, at in starts.items() if at],
                             [self.adoption if recorded[-1]["waits"] else self.latest])
            # Nothing waits without an end: the next patrol reads both and is recorded.
            plan = self.patrol(running=self.running)["plan"]
            self.assertNotIn(plan["outcome"], instruction_watch.STOPPED)
            self.assertNotIn("fix-61", plan["assigned"].values())
        finally:
            self.board["tasks"][0]["sources"] = sources

    def test_overlapping_patrols_never_go_back_to_an_older_list(self):
        pauses, count = ("begun", "running", "selected"), 0
        for order in orders(A=4, B=4, X=1):
            if order.index("A") < order.index("B"):  # Both are the same, so the other half repeats this one.
                with self.subTest(order=order):
                    self.check_change("AB", order, pauses)
                    count += 1
        self.assertEqual(count, 315)

    def test_three_overlapping_patrols(self):
        for last in permutations("ABC"):
            for at in range(4):
                read = ["A", "B", "C"]
                read.insert(at, "X")
                order = [*"ABC", *read, *"ABC", *last]
                with self.subTest(order=order):
                    self.check_change("ABC", order, ("begun", "running", "selected"))

    def check_answers(self, order, listed):
        """A withdraws fix-61 and B says something else, about the same observation of a comment."""
        self.again()
        full, results, self.running = self.board, [], []
        if not listed:
            self.board = dict(full, tasks=full["tasks"][1:])
        item = next(r for r in self.log("received") if r["ref"] == self.latest)["data"]
        bound = dict(reference=self.latest, version=item["version"], observation=item["observation"])
        given = {"A": dict(self.WITHDRAWN, priority={"fix-61": 1}, **bound),
                 "B": dict(change({"docs-8": 2, "fix-61": 1}), **bound)}
        patched, runs = self.patrols("AB", results, pauses=("begun", "answer", "next fetch", "selected"),
                                     confirm=lambda name, _: given[name], again=[self.latest])
        try:
            with patched:
                self.interleave(runs, order)
            for r in results:
                shown = {u["reference"] for u in r["plan"]["unconfirmed"]}
                self.assertEqual({k for k, w in r["waiting"].items() if w["reason"] == "conflicting"}, shown)
            last = results[-1]
            self.assertEqual(last["waiting"][self.latest]["observation"], self.log("conflicted")[-1]["seq"])
            (row,) = last["plan"]["unconfirmed"]
            self.assertIn(["fix-61"], [a["adopts"].get("decision:61", {}).get("withdraw") for a in row["answers"]])
            self.assertTrue(any(r["plan"]["outcome"] not in instruction_watch.STOPPED for r in results))
            self.board = full  # The work is back.
            plan = self.replan(self.board)
            self.assertEqual((plan["held"]["fix-61"][0]["reason"], plan["assigned"]["ui"]), ("conflicting", "ui-16"))
            self.assertTrue(plan["held"]["fix-61"][0]["resume"])
            # The number that came back settles it at once.
            order = dict(self.WITHDRAWN, priority={"fix-61": 1, "docs-8": 2}, **dict(
                bound, observation=last["waiting"][self.latest]["observation"]))
            found = self.turn(lambda _: order, again=[self.latest])
            self.assertEqual((found["received"], found["waiting"], found["plan"]["unconfirmed"]), ([self.latest], {}, []))
            self.assertNotIn("fix-61", found["plan"]["assigned"].values())
        finally:
            self.board = full

    def test_overlapping_answers_are_all_kept_and_shown_as_the_plan_shows_them(self):
        count = 0
        for order in orders(A=5, B=5):
            count += 1
            with self.subTest(order=order):
                self.check_answers(order, listed=count % 2)  # Both kinds with every order take too long here.
        self.assertEqual(count, 252)

    def test_conflict_during_the_read_of_another_issue(self):
        """The waiting list once kept the number from the time when each Issue was read."""
        ref = self.comment(3, "続報", "2026-12-28T03:11:09Z")
        item = self.patrol()["waiting"][ref]
        answers = [change({"docs-8": n}) for n in (1, 2, 3)]
        for name, before in (("already conflicting", 2), ("received", 1), ("not checked", 0)):
            with self.subTest(name):
                self.again()
                self.patrol()
                for answer in answers[:before]:
                    self.told(answer, ref, item)
                done = []

                def fetch(url):
                    if url == OTHER and not done:
                        done.append(1)
                        for answer in answers[before:]:
                            self.told(answer, ref, item)
                    return self.fetch(url)
                begun = self.watch.begin()
                found = self.watch.patrol(fetch, self.confirm, self.board, begun=begun)
                (row,) = found["plan"]["unconfirmed"]
                self.assertEqual((row["reference"], len(row["answers"])), (ref, 3))
                self.assertEqual({k: found["waiting"][ref][k] for k in ("version", "author", "issued", "reason")},
                                 dict({k: item[k] for k in ("version", "author", "issued")}, reason="conflicting"))
                found = self.told(change({"docs-8": 4}), ref, found["waiting"][ref])
                self.assertEqual((found["received"], found["plan"]["unconfirmed"]), ([ref], []))

    def test_candidate_settled_meanwhile_is_not_shown_again(self):
        ref = self.comment(3, "続報", "2026-12-28T03:11:09Z")
        refused = change({"unknown": 1})
        for name, first, waits in (("not confirmed", None, []), ("refused", refused, [ref])):
            with self.subTest(name):
                self.again()
                self.orders[ref] = change({"docs-8": 1})
                done = []

                def fetch(url):
                    if url == OTHER and not done:
                        done.append(1)
                        self.patrol()
                    return self.fetch(url)
                found = self.watch.patrol(fetch, lambda item: first and dict(
                    first, **{k: item[k] for k in ("reference", "version", "observation")}), self.board,
                    begun=self.watch.begin())
                self.assertEqual(list(found["waiting"]), waits)  # Its own refused answer is never dropped.

    def test_unlisted_accounts_are_shown_as_the_plan_shows_them(self):
        """They were once kept from the time when each Issue was read, unlike the waiting list."""
        rows = self.issues[ISSUE][1]
        first = self.comment(3, "対象外", "2026-12-28T03:11:09Z", author="stranger")
        self.patrol()
        start, kept = (self.folder / "watch.db").read_bytes(), list(rows)

        def add():
            self.comment(10, "対象外", "2026-12-28T04:10:00Z", author="stranger")
            self.comment(11, "続報", "2026-12-28T04:11:00Z")

        def remove():
            rows.remove(kept[-1])
            self.issues[ISSUE][0].update(comments=len(rows), updated_at="2026-12-28T04:12:00Z")
        new, listed = (f"{ISSUE}#issuecomment-{n}" for n in (10, 11))
        for name, happen, unverified, waiting in (("added", add, [first, new], [listed]), ("removed", remove, [], []),
                                                  ("edited", lambda: self.edit(first, "変更", "2026-12-28T04:13:00Z"),
                                                   [first], [])):
            with self.subTest(name):
                (self.folder / "watch.db").write_bytes(start)
                rows[:] = copy.deepcopy(kept)
                self.issues[ISSUE][0].update(comments=len(rows), updated_at="2026-12-28T03:11:09Z")
                self.watch, done = self.open(), []

                def fetch(url):
                    if url == OTHER and not done:
                        done.append(1)
                        happen()
                        self.patrol()
                    return self.fetch(url)
                found = self.watch.patrol(fetch, self.confirm, self.board, begun=self.watch.begin())
                self.assertEqual((found["unverified"], list(found["waiting"])), (unverified, waiting))
                self.assertEqual(self.patrol()["unverified"], unverified)

    def test_skipped_post_of_an_unlisted_account_is_shown_when_asked(self):
        ref = self.comment(3, "対象外", "2026-12-28T03:11:09Z", author="stranger")
        watch = Watch(self.folder / "since.db", [ISSUE, OTHER], ["owner"], mode="trial", clock=lambda: self.now,
                      since=instant("2026-12-28T04:00:00Z"))
        for again, shown in (((), []), ([ref], [ref])):
            self.assertEqual(self.turn(self.confirm, watch, again=again)["unverified"], shown)

        def fetch(url):
            if url == OTHER and self.issues[ISSUE][1]:  # Removed after its Issue was read.
                self.issues[ISSUE][1].clear()
                self.issues[ISSUE][0].update(comments=0, updated_at="2026-12-28T05:00:00Z")
                self.turn(self.confirm, watch)
            return self.fetch(url)
        found = watch.patrol(fetch, self.confirm, self.board, begun=watch.begin(), again=[ref])
        self.assertEqual(found["unverified"], [])

    def test_receipt_survives_an_outdated_selection(self):
        ref = self.comment(3, "撤回", "2026-12-28T03:11:09Z")
        begun = self.watch.begin()
        self.replan(self.board)
        self.orders[ref] = self.WITHDRAWN
        before = self.log("planned")
        found = self.watch.patrol(self.fetch, self.confirm, self.board, begun=begun)
        self.assertEqual((found["received"], found["plan"]["outcome"], found["plan"]["assigned"]), ([ref], "outdated", {}))
        self.assertEqual((self.log("planned"), found["plan"]["changed"]), (before, False))
        self.assertEqual({r["reason"] for k in ("docs-8", "ui-16") for r in found["plan"]["held"][k]}, {"outdated"})
        plan = self.replan(self.board)
        self.assertEqual((self.log("planned")[-1]["data"]["refs"], "fix-61" in plan["assigned"].values()), ([ref], False))

    def test_number_is_from_this_record_and_used_once(self):
        begun = self.watch.begin()
        self.assertEqual(self.watch.replan(self.board, begun=begun)["outcome"], "selected")
        self.assertEqual(self.watch.replan(self.board, begun=begun)["outcome"], "outdated")  # Nothing changed, still.
        for wrong in (0, -1, None, True, "1", 1.0, begun + 100):
            for call in (lambda: self.watch.replan(self.board, begun=wrong), lambda: self.watch.view(self.board, begun=wrong),
                         lambda: self.watch.patrol(self.fetch, self.confirm, self.board, begun=wrong)):
                with self.subTest(wrong), self.assertRaises(ValueError):
                    call()

    def test_patrol_that_read_later_is_recorded_after_a_slow_one(self):
        later = []

        def fetch(url):
            later.append(later or self.watch.begin())  # The slow one already has its list.
            return self.fetch(url)
        plan = self.watch.patrol(fetch, self.confirm, self.board, begun=self.watch.begin())["plan"]
        self.assertEqual(plan["outcome"], "selected")
        self.assertEqual(self.watch.replan(self.board, begun=later[0])["outcome"], "selected")

    def test_stopped_patrol_blocks_nothing(self):
        self.watch.begin()  # It never comes back.
        with mock.patch.object(self.watch, "_apply", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.patrol()
        self.assertEqual(self.patrol()["plan"]["outcome"], "selected")

    def test_older_view_can_be_told_apart(self):
        """The one who applies it compares the numbers. The ledger alone would take the old list as new."""
        link, publish = self.ledger()
        applied = [0]

        def apply(view):
            if view["board"] is None or view["begun"] < applied[0]:
                return False
            applied[0] = view["loaded"]
            publish(view["board"])
            return True
        first = self.watch.begin()
        old = self.watch.view(self.board, begun=first)
        late = self.watch.begin()
        self.assertTrue(apply(old))
        until = self.now + 1000
        link.claim("one", link.offer(["ci"])["candidates"]["ci"], until)
        new = self.watch.view(self.board, ["fix-61"], begun=self.watch.begin())
        self.assertTrue(apply(new))
        self.assertFalse(apply(old))
        # Read before the start, but only made now. A view is no selection, so the numbers have to show it.
        self.assertFalse(apply(self.watch.view(self.board, begun=late)))
        self.replan(self.board, running=["fix-61"])
        for begun in (first, late):
            view = self.watch.view(self.board, begun=begun)
            self.assertEqual((view["board"], view["reason"]), (None, "outdated"))
            self.assertIn("読み直して", view["resume"])
            self.assertFalse(apply(view))
        self.now = until + 1
        self.assertNotIn("ui", {w for w, c in link.offer()["candidates"].items() if c["task"] == "fix-61"})

    def test_withdrawal_of_work_that_is_off_the_list(self):
        """It was once refused as unknown work, and the work came back as if nothing had been withdrawn."""
        full = self.board
        ref = self.comment(3, "続報", "2026-12-28T03:11:09Z")
        without = dict(full, tasks=full["tasks"][1:])
        idle = dict(full, tasks=[dict(full["tasks"][0], sources={}), *full["tasks"][1:]])
        for name, away in (("not listed", without), ("waits for nothing", idle)):
            for form, order in (("null", self.WITHDRAWN), ("with its priority", dict(self.WITHDRAWN, priority={"fix-61": 9})),
                                ("withdraw", dict(change(), adopts={
                                    "decision:61": dict(version=None, tasks=[], withdraw=["fix-61"])}))):
                for earlier in (None, change({"docs-8": 1})):
                    with self.subTest(name, form=form, conflict=bool(earlier)):
                        self.again()
                        self.board, self.orders[ref] = away, None
                        item = self.patrol()["waiting"][ref]
                        if earlier:
                            self.told(earlier, ref, item)
                        found = self.told(order, ref, item)
                        self.assertEqual((found["received"], list(found["waiting"])),
                                         ([], [ref]) if earlier else ([ref], []))
                        self.board = full
                        plan = self.replan(self.board)
                        self.assertNotIn("fix-61", plan["assigned"].values())
                        self.assertEqual(plan["held"]["fix-61"][0]["reason"],
                                         "conflicting" if earlier else "source-unreviewed")
                        self.assertTrue(plan["held"]["fix-61"][0]["resume"])
        self.board = full

    def test_withdrawal_reaches_an_adoption_that_only_conflicts(self):
        full = self.board
        self.again()
        ref, later = (self.comment(n, "続報", f"2026-12-28T0{n}:11:09Z") for n in (3, 4))
        found = self.patrol()["waiting"]
        self.told(change({"docs-8": 1}), ref, found[ref])
        self.told(change({}, {"decision:63": ["fix-63"]}), ref, found[ref])
        self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-63", "merge-63")])
        off = dict(change(), adopts={"decision:63": dict(version=None, tasks=["fix-63"])})
        self.assertEqual(self.told(off, later, found[later])["received"], [later])

    def test_withdrawal_reaches_an_adoption_from_a_settled_conflict(self):
        """Settling the conflict once dropped the only record of the adoption, and the withdrawal with it."""
        full, only = self.board, change({"docs-8": 1})
        adopt = change({}, {"decision:63": ["fix-63"]})
        off = dict(only, adopts={"decision:63": dict(version=None, tasks=["fix-63"])})
        late, disputed, last = (self.comment(n, "続報", f"2026-12-28T0{n}:11:09Z") for n in (3, 4, 5))
        for name in ("settled", "edited", "removed"):
            with self.subTest(name):
                self.again()
                found = self.patrol()["waiting"]
                self.told(only, disputed, found[disputed])
                item = self.told(adopt, disputed, found[disputed])["waiting"][disputed]
                rows = self.issues[ISSUE][1]
                kept, head = copy.deepcopy(rows), dict(self.issues[ISSUE][0])
                if name == "edited":
                    self.edit(disputed, "変更", "2026-12-28T06:00:00Z")
                    item = self.patrol()["waiting"][disputed]
                self.assertEqual(self.told(only, disputed, item)["received"], [disputed])
                if name == "removed":
                    del rows[-2]
                    self.issues[ISSUE][0].update(comments=len(rows), updated_at="2026-12-28T06:00:00Z")
                    self.patrol()
                self.assertEqual(self.told(only, last, found[last])["received"], [last])
                self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-63", "merge-63")])
                result = self.told(off, last, found[last])
                self.assertEqual((result["received"], result["waiting"][last]["reason"]), ([], "conflicting"))
                self.board = full  # The work is back, and then the oldest adoption arrives.
                result = self.told(adopt, late, found[late])
                self.assertEqual((result["received"], list(result["waiting"])), ([late], [last]))
                self.assertNotIn("fix-63", result["plan"]["assigned"].values())
                self.assertEqual(result["plan"]["held"]["fix-63"][0]["reason"], "conflicting")
                # The host settles it, and the adoption goes on.
                settled = self.told(dict(only, adopts=adopt["adopts"]), last, result["waiting"][last])
                self.assertEqual((settled["waiting"], settled["plan"]["assigned"]["process"]), ({}, "fix-63"))
                rows[:] = kept
                self.issues[ISSUE][0].update(head)

    def test_withdrawal_alone_makes_no_adoption_to_withdraw(self):
        full = self.board
        self.again()
        first, last = (self.comment(n, "続報", f"2026-12-28T0{n}:11:09Z") for n in (3, 4))
        found = self.patrol()["waiting"]
        off = dict(change(), adopts={"decision:63": dict(version=None, tasks=["fix-63"])})
        self.assertEqual(self.told(change({"docs-8": 1}), first, found[first])["received"], [first])
        self.assertEqual(self.told(off, first, found[first])["waiting"][first]["reason"], "conflicting")
        self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-63", "merge-63")])
        self.assertIn("unknown task", self.told(off, last, found[last])["waiting"][last]["reason"])

    def test_only_a_withdrawal_reaches_work_that_is_off_the_list(self):
        full = self.board
        ref = self.comment(3, "続報", "2026-12-28T03:11:09Z")
        self.board = dict(full, tasks=[t for t in full["tasks"] if t["id"] not in ("fix-61", "skip-60")])
        before = self.events()
        for name, order in (("adopt", change({}, {"decision:61": ["fix-61"]})), ("priority", change({"fix-61": 0})),
                            ("never adopted", dict(change(), adopts={
                                "decision:60": dict(version=None, tasks=["skip-60"])})),
                            ("another key", dict(change(), adopts={
                                "decision:63": dict(version=None, tasks=["fix-61"])})),
                            ("another priority", dict(self.WITHDRAWN, priority={"skip-60": 1})),
                            ("bad priority", dict(self.WITHDRAWN, priority={"fix-61": -1}))):
            with self.subTest(name):
                self.orders[ref] = order
                found = self.patrol()
                self.assertEqual((found["received"], list(found["waiting"])), ([], [ref]))
                self.assertIn("invalid priority" if name == "bad priority" else "unknown task",
                              found["waiting"][ref]["reason"])
        self.assertEqual([len(self.log(k)) for k in ("received", "conflicted", "dismissed")], [before[2], before[4], before[3]])

    def events(self):
        return [len(self.log(kind)) for kind in instruction_watch.EVENTS]

    def told(self, answer, ref, item):
        order = dict(answer, reference=ref, version=item["version"], observation=item["observation"])
        self.now += 60_000
        return self.turn(lambda i: order if i["reference"] == ref else self.confirm(i), self.open(), again=[ref])


class Records(Case):
    def test_definition_order_alone_keeps_the_build_order(self):
        """A3: receiving it is recorded, and nothing else moves."""
        self.settle()
        first = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[first] = BOTH
        before = self.patrol()["plan"]
        received = self.log("received")
        ref = self.comment(2, "要件を決める順だけ変更", "2026-12-28T02:00:00Z")
        self.orders[ref] = change(scope="要件を決める順だけ。実装順は変えない")
        after = self.patrol()
        self.assertEqual(after["received"], [ref])
        self.assertFalse(after["plan"]["changed"])
        self.assertEqual({k: after["plan"][k] for k in ("priority", "assigned")},
                         {k: before[k] for k in ("priority", "assigned")})
        self.assertEqual(self.log("received")[:-1], received)
        self.assertEqual(self.log("planned")[-1]["data"]["refs"], [ref])  # The check itself is recorded.

    def test_first_read_can_start_from_a_given_time(self):
        old = self.comment(1, "処理済み", "2026-12-27T00:00:00Z")
        new = self.comment(2, "採用", "2026-12-28T01:11:09Z")
        path = self.folder / "since.db"
        watch = Watch(path, [ISSUE], ["owner"], mode="live", since=instant("2026-12-28T00:00:00Z"))
        find = lambda: list(self.turn(lambda item: None, watch)["waiting"])
        # A comment also moves the Issue's own update time, so its text is offered for a check.
        self.assertEqual(find(), [ISSUE, new])
        self.edit(old, "変更", "2026-12-28T03:00:00Z")
        self.assertEqual(find(), [ISSUE, old, new])
        # The given time never hides a change found by a later read.
        watch = Watch(self.folder / "later.db", [ISSUE], ["owner"], mode="live", since=instant("2026-12-28T09:00:00Z"))
        self.assertEqual(find(), [])
        self.edit(old, "再変更", "2026-12-28T04:00:00Z")
        unseen = self.comment(3, "未確認", "2026-12-28T05:00:00Z")
        self.assertEqual(find(), [old, unseen])
        with self.assertRaises(ValueError):  # Trial figures never mix with real use.
            Watch(path, [ISSUE], ["owner"], mode="trial")

    def test_record_is_not_reused_without_a_source_or_author(self):
        """An instruction must not stay in force unseen after its Issue or author is left out."""
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        path = self.folder / "watch.db"
        for sources, authors, name in (([OTHER], ["owner"], ISSUE), ([ISSUE, OTHER], ["someone"], "owner")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, name):
                Watch(path, sources, authors, mode="trial")
        wider = Watch(path, [OTHER, ISSUE, ISSUE.replace("/1", "/2")], ["Owner", "second"], mode="trial")
        self.assertTrue(wider.view(self.board, begun=wider.begin())["board"]["observed"]["decision:61"]["reviewed"])
        with self.assertRaisesRegex(ValueError, "second"):
            self.open()

    def steps(self, name="fix-61"):
        """For each receipt: whether it was applied, and whether the assignment and start of the work are its own."""
        return [(r["switched"] is not None, *(r["tasks"].get(name, {}).get(k) is not None for k in ("assigned", "started")))
                for r in self.watch.report()["instructions"]]

    def test_one_start_belongs_to_one_receipt(self):
        self.settle()
        adopt = change({"fix-61": 0}, {"decision:61": ["fix-61"]})
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = adopt
        self.patrol()
        self.orders[self.comment(2, "撤回", "2026-12-28T02:00:00Z")] = dict(
            change(), adopts={"decision:61": dict(version=None, tasks=["fix-61"])})
        self.patrol()
        back = self.comment(3, "再び採用", "2026-12-28T03:00:00Z")
        self.orders[back] = adopt
        self.patrol()
        self.now += 60_000
        self.watch.started("op", "fix-61", "ci", self.now)
        self.assertEqual(self.steps(), [(True, True, False), (True, False, False), (True, True, True)])
        self.edit(back, "再び採用（修正）", "2026-12-28T04:00:00Z")
        self.patrol()  # Another receipt of the same reference takes no earlier start.
        self.assertEqual(self.steps()[2:], [(True, True, True), (True, True, False)])
        # A start copied late still goes by the time it started.
        self.watch.started("late", "fix-61", "ci", self.now - 60_000)
        self.assertEqual(self.steps()[2:], [(True, True, True), (True, True, False)])
        self.assertEqual(self.watch.report()["unlinked"], [])
        # Either receipt could be the one in force within the millisecond of the later one.
        self.watch.started("same time", "fix-61", "ci", self.now)
        self.assertEqual(self.steps()[2:], [(True, True, True), (True, True, False)])
        self.assertEqual([r["operation"] for r in self.watch.report()["unlinked"]], ["same time"])

    def test_start_without_one_clear_receipt_is_unknown(self):
        self.settle()
        self.board["tasks"][0]["sources"]["decision:60"] = "v1"
        self.board["tasks"][2]["sources"] = {}
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = change({"ui-16": 1}, {"decision:61": ["fix-61"]})
        self.patrol()
        first = self.now
        self.orders[self.comment(2, "採用", "2026-12-28T02:00:00Z")] = change({}, {"decision:60": ["fix-61"]})
        self.patrol()
        second = self.now
        self.orders.pop(ref)
        self.edit(ref, "編集", "2026-12-28T03:00:00Z")
        self.patrol()
        # The order within one millisecond is not known, and two receipts can release the work together.
        for name, at in (("same time", first), ("two receipts", second + 1), ("edited", self.now + 1)):
            self.watch.started(name, "fix-61", "ci", at)
        self.watch.started("not instructed", "docs-8", "ci", second)
        self.watch.started("priority only", "ui-16", "ui", first + 1)
        report = self.watch.report()
        self.assertEqual([(r["operation"], r["instruction"]) for r in report["unlinked"]],
                         [("same time", "不明"), ("not instructed", "なし"), ("two receipts", "不明"), ("edited", "不明")])
        self.assertEqual([r["tasks"]["fix-61"]["started"] for r in report["instructions"]], [None, None])
        self.assertEqual(report["instructions"][0]["tasks"]["ui-16"]["receipt_to_start_ms"], 1)

    def test_start_during_an_open_check_is_unknown(self):
        self.settle()
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.patrol()
        self.orders.pop(ref)
        self.edit(ref, "編集", "2026-12-28T03:00:00Z")
        self.patrol()
        self.watch.started("edited", "fix-61", "ci", self.now + 1)
        other = self.comment(2, "優先", "2026-12-28T04:00:00Z")
        self.race(other, change({"docs-8": 0}), change({"docs-8": 9}))
        self.watch.started("conflicting", "docs-8", "ci", self.now + 1)
        self.assertEqual([r["operation"] for r in self.watch.report()["unlinked"]], ["edited", "conflicting"])

    def test_start_after_an_unchecked_edit_of_a_priority_is_unknown(self):
        self.settle()
        ref = self.comment(1, "優先", "2026-12-28T01:11:09Z")
        self.orders[ref] = change({"docs-8": 0})
        self.patrol()
        self.orders.pop(ref)
        self.edit(ref, "編集", "2026-12-28T03:00:00Z")
        plan = self.patrol()["plan"]
        self.assertEqual((plan["priority"]["docs-8"], plan["unconfirmed"][0]["priority"]), (0, ["docs-8"]))
        self.watch.started("edited", "docs-8", "ci", self.now + 1)
        self.assertEqual([r["operation"] for r in self.watch.report()["unlinked"]], ["edited"])
        self.assertEqual(self.steps("docs-8"), [(True, True, False)])
        self.orders[ref] = change({"docs-8": 0})
        self.patrol()
        self.watch.started("checked", "docs-8", "ci", self.now + 1)
        self.assertEqual(self.steps("docs-8"), [(True, True, False), (True, True, True)])

    def test_start_during_conflicting_answers_is_unknown(self):
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = change({}, {"decision:61": ["fix-61"]})
        self.patrol()
        # The adoption stands, but not everything about the task is settled.
        self.race(self.comment(2, "優先", "2026-12-28T02:00:00Z"), change({"fix-61": 1}), change({"fix-61": 2}))
        self.watch.started("priority", "fix-61", "ci", self.now + 1)
        # Nothing was received for this one yet.
        self.race(self.comment(3, "優先", "2026-12-28T03:00:00Z"), {"dismiss": "指示ではない"}, change({"ui-16": 1}))
        self.watch.started("dismissal", "ui-16", "ui", self.now + 1)
        self.assertEqual([r["operation"] for r in self.watch.report()["unlinked"]], ["priority", "dismissal"])

    def test_checks_that_are_not_decisions_do_not_blur_a_start(self):
        self.board["tasks"][2]["state"] = self.board["tasks"][1]["state"] = "done"
        self.board["observed"]["review:63"]["reviewed"] = True
        self.settle()
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = change({}, {"decision:merge-63": ["merge-63"]})
        self.assertEqual(self.patrol()["plan"]["assigned"]["integration"], "merge-63")
        self.watch.started("op", "merge-63", "integration", self.now + 1)
        self.assertEqual(self.steps("merge-63"), [(True, True, True)])

    def test_start_goes_by_what_the_work_waited_for(self):
        self.board["tasks"][4]["priority"] = 9
        self.settle()
        old = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[old] = change({}, {"decision:61": ["fix-61"]})
        self.patrol()
        self.watch.started("first", "fix-61", "ci", self.now + 1)
        self.board["tasks"][0]["sources"] = {}
        self.patrol()
        # What released it then says nothing now, and no other instruction speaks for it.
        self.watch.started("no longer waiting", "fix-61", "ci", self.now + 1)
        self.orders[self.comment(2, "優先", "2026-12-28T02:00:00Z")] = change({"fix-61": 1})
        self.patrol()
        self.watch.started("second", "fix-61", "ci", self.now + 1)
        expected = [(True, True, True), (True, True, True)]
        self.assertEqual(self.steps(), expected)
        report = self.watch.report()
        self.assertEqual([r["tasks"]["fix-61"]["receipt_to_start_ms"] for r in report["instructions"]], [1, 1])
        self.assertEqual([r["operation"] for r in report["unlinked"]], ["no longer waiting"])
        # A later change of the list changes no earlier figure.
        tasks = self.board["tasks"]
        for name, rows in (("another wait", [dict(tasks[0], sources={"decision:60": "v1"}), *tasks[1:]]),
                           ("wait restored", [dict(tasks[0], sources={"decision:61": "v2"}), *tasks[1:]]),
                           ("left the list", tasks[1:])):
            with self.subTest(name):
                self.board["tasks"] = rows
                self.patrol()
                self.assertEqual((self.steps(), self.watch.report()["unlinked"]), (expected, report["unlinked"]))
                self.watch.started(name, "fix-61", "ci", self.now + 1)
                report = self.watch.report()
                self.assertEqual((self.steps(), report["unlinked"][-1]["operation"]), (expected, name))

    def test_wait_changed_without_a_new_plan_is_recorded(self):
        """The start is all that the change of the list affects."""
        self.settle()
        self.orders[self.comment(1, "採用と順位", "2026-12-28T01:11:09Z")] = change({}, {"decision:61": ["fix-61"]})
        self.patrol()
        self.orders[self.comment(2, "順位", "2026-12-28T02:00:00Z")] = change({"fix-61": 5})
        self.patrol()
        planned = len(self.log("planned"))
        self.board["tasks"][0]["sources"] = {}
        self.board["observed"].pop("decision:61")
        found = self.patrol()
        self.assertEqual((found["plan"]["changed"], len(self.log("planned"))), (False, planned))
        self.watch.started("op", "fix-61", "ci", self.now + 1)
        self.assertEqual([s[2] for s in self.steps()], [False, True])
        self.patrol()
        self.assertEqual(len(self.log("listed")), 2)

    def test_only_an_applied_change_counts_as_a_switch(self):
        self.settle()
        self.board["tasks"][5]["sources"] = {"decision:61": "v1"}
        self.orders[self.comment(5, "新", "2026-12-28T03:00:00Z")] = change({"fix-61": 0})
        self.patrol()
        self.orders[self.comment(1, "旧", "2026-12-28T01:00:00Z", OTHER)] = change({"fix-61": 9})
        self.patrol()
        self.orders[self.comment(6, "片方だけ採用", "2026-12-28T04:00:00Z")] = change({}, {"decision:61": ["fix-61"]})
        self.patrol()
        self.assertEqual([s[0] for s in self.steps()], [True, False, False])
        self.orders[self.comment(7, "残りも採用", "2026-12-28T05:00:00Z")] = change({}, {"decision:61": ["ui-16"]})
        self.patrol()
        self.assertEqual([r["switched"] for r in self.watch.report()["instructions"][2:]], [self.now] * 2)
        # One part alone is not the whole change, and a receipt replaced before a selection was never applied.
        self.board["tasks"][2]["sources"] = {"decision:63": "v1"}
        part = self.comment(8, "#63 を採用", "2026-12-28T06:00:00Z")
        self.orders[part] = change({"fix-63": 0}, {"decision:63": ["fix-63"]})
        with mock.patch.object(self.watch, "replan"):
            self.patrol()
        self.edit(part, "#63 を採用（修正）", "2026-12-28T07:00:00Z")
        self.patrol()
        self.assertEqual([s[0] for s in self.steps()[4:]], [False, False])
        self.board["tasks"][2]["sources"] = {}
        self.patrol()
        self.assertEqual([s[0] for s in self.steps()[4:]], [False, True])

    def test_one_intervention_counts_once(self):
        """An edited instruction has two receipts."""
        self.settle()
        ref = self.comment(1, "採用", "2026-12-28T01:11:09Z")
        self.orders[ref] = BOTH
        self.watch.intervened(ref, "受領の前")
        self.patrol()
        self.watch.intervened(ref, "一度目")
        self.edit(ref, "採用（修正）", "2026-12-28T05:00:00Z")
        self.patrol()
        self.assertEqual([r["interventions"] for r in self.watch.report()["instructions"]], [2, 0])
        self.watch.intervened(ref, "二度目")
        self.assertEqual([r["interventions"] for r in self.watch.report()["instructions"]], [2, 1])

    def test_unreadable_work_list_receives_nothing(self):
        self.orders[ISSUE] = change()
        self.board["tasks"] = None
        found = self.patrol()
        self.assertEqual((found["received"], found["plan"]["outcome"]), ([], "unavailable"))
        self.assertIn("work list", found["waiting"][ISSUE]["reason"])
        self.assertEqual(found["waiting"][OTHER]["reason"], "not confirmed")

    def test_command_reads_only_and_hides_the_text(self):
        ref = self.comment(1, "本文は表示しない", "2026-12-28T01:11:09Z")
        board = self.folder / "board.json"
        board.write_text(json.dumps(self.board), encoding="utf8")
        calls = []

        def run(command, **options):
            calls.append(command)
            url = f"https://github.com/{command[-1].split('/comments')[0].removeprefix('repos/')}"
            issue, rows = self.issues[url]
            data = [rows[:1], rows[1:]] if "--paginate" in command else issue
            return mock.Mock(stdout=json.dumps(data).encode())

        def main(record, *extra):
            out = io.StringIO()
            args = ["x", str(record), str(board), "--source", ISSUE, "--author", "owner", "--mode", "trial", *extra]
            with mock.patch("sys.argv", args), mock.patch("subprocess.run", run), redirect_stdout(out), \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                instruction_watch.main()
            return stop.exception.code, out.getvalue()

        code, out = main(self.folder / "cli.db")
        self.assertEqual((code, set(json.loads(out)["waiting"])), (0, {ISSUE, ref}))
        self.assertNotIn("本文は表示しない", out)
        self.assertTrue(all(c[:2] == ["gh", "api"] and not {"-X", "--method", "-f", "-F", "--input"} & set(c)
                            for c in calls))
        self.assertEqual(main(ROOT / "watch.db")[0], 2)
        self.assertFalse(os.path.exists(ROOT / "watch.db"))
        # A second file with another answer to the same observation is not dropped in silence.
        answer = {**BOTH, "reference": ref, **{k: json.loads(out)["waiting"][ref][k] for k in ("version", "observation")}}
        given = self.folder / "confirmed.json"
        for order, received, waits in ((answer, [ref], False), (answer, [], False),
                                       (dict(answer, priority={"fix-61": 3, "fix-63": 0}), [], True), (answer, [], True)):
            given.write_text(json.dumps({ref: order}), encoding="utf8")
            code, out = main(self.folder / "cli.db", "--confirmed", str(given))
            found = json.loads(out)
            self.assertEqual((code, found["received"], ref in found["waiting"]), (0, received, waits))
        serial = iter(range(99))
        with mock.patch.object(Watch, "_generation", side_effect=lambda *_: next(serial)):
            code, out = main(self.folder / "cli.db")
        self.assertEqual((code, json.loads(out)["plan"]["outcome"]), (1, "unsettled"))
        # The host takes the number before it reads the ledger. Without it, the command takes one itself.
        begun = json.loads(main(self.folder / "cli.db", "--begin")[1])["begun"]
        self.assertEqual(main(self.folder / "cli.db", "--begun", str(begun))[0], 0)
        code, out = main(self.folder / "cli.db", "--begun", str(begun))
        self.assertEqual((code, json.loads(out)["plan"]["outcome"]), (1, "outdated"))
        code, out = main(self.folder / "cli.db", "--begun", str(begun), "--view")
        self.assertEqual((code, json.loads(out)["board"]), (1, None))
        self.assertEqual(main(self.folder / "cli.db", "--begun", "999")[0], 2)
        real = instruction_watch.read

        def slow(path):  # Another selection ends while the file is being read.
            if path == board:
                other = Watch(self.folder / "cli.db", [ISSUE], ["owner"], mode="trial")
                other.replan(self.board, begun=other.begin())
            return real(path)
        with mock.patch.object(instruction_watch, "read", slow):
            for extra in ((), ("--view",)):
                self.assertEqual(main(self.folder / "cli.db", *extra)[0], 1)
        self.issues[ISSUE][0]["comments"] = 5
        self.assertEqual(main(self.folder / "cli.db")[0], 1)
        calls.clear()
        self.assertEqual(main(self.folder / "cli.db", "--report")[0], 0)
        self.assertEqual(json.loads(main(self.folder / "cli.db", "--view")[1])["board"]["tasks"][4:], self.board["tasks"][4:])
        self.assertEqual(calls, [])

class Precision(Case):
    """Which Issue text is newer is told in milliseconds. A time that does not fit is not taken as the same."""

    def test_uncertain_time_is_refused_for_an_issue(self):
        day = "2026-12-28T"
        for value in (day + "01:11:09.123999Z", day + "01:11:09,1230001Z", day + "01:11:09.000000000001Z",
                      day + "10:11:09.123999+0900", "20261228T101109.123999+09:00",
                      "2026W52T01.123999Z", "2026W52T01,000001Z", "2026-W52-1T01:11:09.123999Z",
                      day + "01:11:09+00:00:00.500", day + "01:11:09-00:00:00.500", day + "01:11:09+000000.500",
                      day + "01:11:09+00:00:00.001", day + "01:11:09+00.500",
                      day + "01:11.5Z", day + "01.5Z", day + "01:11:09+09.5", day + "01:11Z",
                      day + "10:11:09.000100+09:00:00.000100", day + "01:11:09", "2026-12-28.01:11:09Z",
                      day + "09:11:09+08:99", day + "09:11:09+0860", day + "01:11:09-00:60"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                exact_instant(value)

    def test_equal_times_in_other_forms_stay_equal(self):
        second = instant("2026-12-28T01:11:09Z")
        for value, later in (("2026-12-28T01:11:09Z", 0), ("2026-12-28T01:11:09.000000000Z", 0),
                             ("2026-12-28T10:11:09+09:00", 0), ("2026-12-28 10:11:09+0900", 0),
                             ("20261228T101109+09", 0), ("2026-12-27t20:11:09-05:00", 0),
                             ("2026-12-28T01:11:09-00:00", 0), ("2026-12-29T01:10:09+23:59", 0),
                             ("2026-12-28T01:11:09.1Z", 100), ("2026-12-28T10:11:09,1000000+09:00", 100)):
            with self.subTest(value=value):
                self.assertEqual(exact_instant(value), second + later)

    def test_other_times_keep_their_precision(self):
        second = instant("2026-12-28T01:11:09Z")
        for value in ("2026-12-28T01:11:09.123456+00:00", "2026-12-28T10:11:09.123999+09:00"):
            with self.subTest(value=value):
                self.assertEqual(instant(value), second + 123)
        self.board["tasks"][0]["registered"] = "2026-12-28T01:00:00.123456Z"
        self.assertEqual(self.patrol()["unavailable"], {})

    def test_neighbouring_milliseconds_stay_apart(self):
        for read in (instant, exact_instant):
            self.assertEqual([read(f"2004-01-10T13:37:04.00{n}Z") for n in range(3)],
                             [1073741824000, 1073741824001, 1073741824002])

    def test_one_uncertain_entry_holds_its_issue_only(self):
        ref = self.comment(1, "A", "2026-12-28T02:00:00.123Z")
        self.patrol()

        def recorded():
            with instruction_watch.transaction(self.folder / "watch.db") as db:
                return [tuple(r) for r in db.execute("SELECT * FROM refs ORDER BY ref")]

        before = recorded()
        for at in ("2026-12-28T02:00:00.123999Z", "2026-12-28T02:00:00.123+00:00:00.500"):
            with self.subTest(at=at):
                self.issues[ISSUE][1][0].update(body="B", updated_at=at)
                other = self.comment(int(at[20:23]) + len(at), "C", "2026-12-28T02:00:00Z", OTHER)
                self.asked.clear()
                found = self.patrol()
                self.assertEqual(list(found["unavailable"]), [ISSUE])
                self.assertEqual((ref in self.asked, other in self.asked), (False, True))
                self.assertEqual([r for r in recorded() if r[1] == ISSUE], [r for r in before if r[1] == ISSUE])
        self.edit(ref, "B", "2026-12-28T02:00:00.124Z")
        self.asked.clear()
        found = self.patrol()
        self.assertEqual((found["unavailable"], ref in self.asked), ({}, True))


class UnlinkedAndDismiss(Case):
    """Pre-receipt starts stay visible and dismissals stay separate from received."""

    def run_cli(self, record, *extra):
        board = self.folder / "board.json"
        if not board.exists():
            board.write_text(json.dumps(self.board), encoding="utf8")

        def run(cmd, **kw):
            url = f"https://github.com/{cmd[-1].split('/comments')[0].removeprefix('repos/')}"
            issue, rows = self.issues[url]
            return mock.Mock(stdout=json.dumps([rows] if "--paginate" in cmd else issue).encode())

        out = io.StringIO()
        args = ["x", str(record), str(board), "--source", ISSUE, "--source", OTHER, "--author", "owner", "--mode", "trial", *extra]
        with mock.patch("sys.argv", args), mock.patch("subprocess.run", run), redirect_stdout(out), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            instruction_watch.main()
        return stop.exception.code, json.loads(out.getvalue())

    def test_pre_receipt_and_uninstructed_starts_appear_as_none(self):
        self.watch.started("epoch", "fix-61", "ci", 0)
        self.watch.started("before", "fix-61", "ci", self.now - 10_000)
        self.settle()
        self.watch.started("dismissed-only", "docs-8", "ci", self.now + 1)
        self.orders[self.comment(1, "採用", "2026-12-28T01:11:09Z")] = BOTH
        self.patrol()
        at = self.now
        for name, ts in (("same-ms", at), ("after", at + 5), ("second", at + 6)):
            self.watch.started(name, "fix-61", "ci", ts)
        rep = self.watch.report()
        self.assertEqual([(r["operation"], r["instruction"]) for r in rep["unlinked"]],
                         [("epoch", "なし"), ("before", "なし"), ("dismissed-only", "なし"), ("same-ms", "不明")])
        self.assertEqual(rep["instructions"][0]["tasks"]["fix-61"]["receipt_to_start_ms"], 5)
        self.assertEqual([(s["operation"], s["started"], s["receipt_to_start_ms"])
                          for s in rep["instructions"][0]["tasks"]["fix-61"]["starts"]],
                         [("after", at + 5, 5), ("second", at + 6, 6)])
        code, cli = self.run_cli(self.folder / "watch.db", "--started", "cli-old", "fix-61", "ci", "2026-12-28T00:00:00Z")
        self.assertEqual(code, 0)
        self.assertIn(("cli-old", "なし"), [(r["operation"], r["instruction"]) for r in cli["unlinked"]])

    def test_dismiss_is_separate_from_received(self):
        self.settle()
        c1, c2, c3 = (self.comment(i, t, f"2026-12-28T01:1{i}:09Z") for i, t in ((1, "採用"), (2, "メモ"), (3, "不正")))
        self.orders.update({c1: BOTH, c2: {"dismiss": "メモ"}, c3: change({"missing": 1})})
        found = self.patrol()
        self.assertEqual((found["received"], found["dismissed"], list(found["waiting"])), ([c1], [c2], [c3]))
        again = self.patrol()
        self.assertEqual((again["received"], again["dismissed"]), ([], []))
        repeat_dismiss = self.patrol(again=[c2])
        self.assertEqual((repeat_dismiss["received"], repeat_dismiss["dismissed"]), ([], []))
        self.edit(c1, "却下へ編集", "2026-12-28T01:20:00Z")
        self.orders[c1] = {"dismiss": "却下"}
        edited = self.patrol()
        self.assertEqual((edited["received"], edited["dismissed"]), ([], []))
        c4 = self.comment(4, "競合", "2026-12-28T01:25:00Z")
        raced = self.race(c4, {"dismiss": "却下"}, change({"docs-8": 0}))
        self.assertEqual((raced["received"], raced["dismissed"], raced["waiting"][c4]["reason"]), ([], [], "conflicting"))
        db = self.folder / "cli_dismiss.db"
        w = self.run_cli(db)[1]["waiting"][ISSUE]
        conf = self.folder / "dismiss.json"
        conf.write_text(json.dumps({ISSUE: dict(reference=ISSUE, version=w["version"], observation=w["observation"], dismiss="目的")}), encoding="utf8")
        code, got = self.run_cli(db, "--confirmed", str(conf))
        self.assertEqual((code, got["received"], got["dismissed"]), (0, [], [ISSUE]))

    def test_old_schema_db_reads_cleanly(self):
        from contextlib import closing
        import sqlite3
        db_path = self.folder / "legacy.db"
        t0, t1, t2 = (instant(f"2026-12-28T01:{m}:00Z") for m in ("00", "05", "10"))
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript(
                "CREATE TABLE settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), mode TEXT, sources TEXT, authors TEXT);"
                "CREATE TABLE turns(singleton INTEGER PRIMARY KEY CHECK(singleton=1), last INTEGER, loaded INTEGER);"
                "CREATE TABLE sources(url TEXT PRIMARY KEY, checked INTEGER);"
                "CREATE TABLE refs(ref TEXT PRIMARY KEY, url TEXT, current TEXT, updated INTEGER, seen INTEGER, handled INTEGER);"
                "CREATE TABLE log(seq INTEGER PRIMARY KEY, at INTEGER, kind TEXT, ref TEXT, data TEXT);")
            db.execute("INSERT INTO settings VALUES(1,'trial',?,?)", (json.dumps([ISSUE, OTHER]), json.dumps(["owner"])))
            db.execute("INSERT INTO turns VALUES(1,1,1)")
            db.executemany("INSERT INTO sources VALUES(?,?)", [(ISSUE, t2), (OTHER, t2)])
            db.executemany("INSERT INTO refs VALUES(?,?,?,?,?,?)", [(ISSUE, ISSUE, "v1", instant("2026-12-20T00:00:00Z"), 1, 1),
                                                                     (OTHER, OTHER, "v1", instant("2026-12-20T00:00:00Z"), 2, 2)])
            db.executemany("INSERT INTO log VALUES(?,?,?,?,?)", [
                (1, t0, "noticed", ISSUE, json.dumps(dict(version="v1", issued=t0, author="owner"))),
                (2, t0, "noticed", OTHER, json.dumps(dict(version="v1", issued=t0, author="owner"))),
                (3, t1, "dismissed", OTHER, json.dumps(dict(dismiss="old", version="v1", observation=2, issued=t0))),
                (4, t1, "received", ISSUE, json.dumps(dict(scope="old", priority={"docs-8": 1}, adopts={}, version="v1", observation=1, issued=t0))),
                (5, t1, "listed", None, json.dumps({"docs-8": {}})),
                (6, t1 + 1000, "started", "pre", json.dumps(dict(task="docs-8", worker="ci", started=t0))),
                (7, t1 + 1000, "started", "tie", json.dumps(dict(task="docs-8", worker="ci", started=t1))),
                (8, t1 + 1000, "started", "ok", json.dumps(dict(task="docs-8", worker="ci", started=t2)))])
        w = Watch(db_path, [ISSUE, OTHER], ["owner"], mode="trial", clock=lambda: t2)
        rep = w.report()
        self.assertEqual([(r["operation"], r["instruction"]) for r in rep["unlinked"]], [("pre", "なし"), ("tie", "不明")])
        self.assertEqual((rep["instructions"][0]["tasks"]["docs-8"]["receipt_to_start_ms"],
                          w.view(self.board, begun=w.begin())["board"]["tasks"][4]["priority"]), (t2 - t1, 1))
        res = w.patrol(self.fetch, self.confirm, self.board, begun=w.begin())
        self.assertEqual((res["received"], res["dismissed"]), ([], []))
        self.assertEqual((rep["authorizations"], rep["instructions"][0]["authorized"],
                          rep["instructions"][0]["author"]), ([], None, "owner"))
        self.assertEqual([s["operation"] for s in rep["instructions"][0]["tasks"]["docs-8"]["starts"]], ["ok"])

    def test_authority_check_recorded_separately_and_survives_failures(self):
        import sqlite3
        ref = self.comment(1, "採用", "2026-12-28T00:50:00Z", author="second")
        t1 = self.now + 60_000
        self.now = t1
        p1 = self.turn(lambda _: None)
        self.assertIn(ref, p1["unverified"])
        # Repeat while unauthorized adds no duplicate row.
        self.now += 60_000
        self.turn(lambda _: None)
        # Widen authors without confirming yet: authorized timestamp differs from noticed and received.
        t3 = self.now + 60_000
        self.now = t3
        wider = Watch(self.folder / "watch.db", [ISSUE, OTHER], ["owner", "second"], mode="trial", clock=lambda: self.now)
        self.turn(lambda _: None, watch=wider)
        t4 = self.now + 60_000
        self.now = t4
        self.orders[ref] = BOTH
        self.turn(self.confirm, watch=wider)
        rep = wider.report()
        inst = rep["instructions"][0]
        self.assertEqual((inst["author"], inst["noticed"], inst["authorized"], inst["received"]),
                         ("second", t1, t3, t4))
        inst_obs = next(r["seq"] for r in self.log("noticed") if r["ref"] == ref)
        self.assertEqual([(a["observation"], a["allowed"], a["checked"]) for a in rep["authorizations"] if a["reference"] == ref],
                         [(inst_obs, False, t1), (inst_obs, True, t3)])
        # Edit -> restore gets a new observation and its own authorized record.
        v1 = inst["version"]
        self.edit(ref, "一時変更", "2026-12-28T00:51:00Z")
        self.orders.pop(ref)
        self.now += 60_000
        self.turn(self.confirm, watch=wider)
        self.edit(ref, "採用", "2026-12-28T00:52:00Z")
        self.orders[ref] = BOTH
        t_restored = self.now + 60_000
        self.now = t_restored
        self.turn(self.confirm, watch=wider)
        latest = wider.report()["instructions"][-1]
        self.assertEqual((latest["version"], latest["authorized"], latest["received"]), (v1, t_restored, t_restored))
        # Failure to record authorized keeps ref unhandled without blocking other refs, then recovers.
        c2 = self.comment(2, "失敗対象", "2026-12-28T00:53:00Z")
        c3 = self.comment(3, "正常対象", "2026-12-28T00:54:00Z")
        self.orders[c2] = {"dismiss": "メモ"}
        self.orders[c3] = change({"docs-8": 1})
        real_auth = Watch._authorize
        def fail_c2(ws, item, allowed):
            if item["reference"] == c2:
                raise sqlite3.OperationalError("disk busy")
            return real_auth(ws, item, allowed)
        self.now += 60_000
        with mock.patch.object(Watch, "_authorize", fail_c2):
            mid = self.turn(self.confirm, watch=wider)
        self.assertEqual((mid["received"], c2 in mid["waiting"]), ([c3], True))
        self.assertIn("disk busy", mid["waiting"][c2]["reason"])
        self.now += 60_000
        rec = self.turn(self.confirm, watch=wider)
        self.assertEqual((rec["dismissed"], c2 in rec["waiting"]), ([c2], False))
        # Unauthorized ref whose _authorize fails under `again` stays in unverified and waiting.
        unauth = self.comment(4, "外部", "2026-12-28T00:55:00Z", author="outsider")
        self.now += 60_000
        self.turn(lambda _: None, watch=wider)
        def fail_c4(ws, item, allowed):
            if item["reference"] == unauth:
                raise OSError("auth write failed")
            return real_auth(ws, item, allowed)
        self.now += 60_000
        with mock.patch.object(Watch, "_authorize", fail_c4):
            u_fail = self.turn(lambda _: None, watch=wider, again=[unauth])
        self.assertIn(unauth, u_fail["unverified"])
        self.assertIn("auth write failed", u_fail["unavailable"][unauth])
        self.assertNotIn(unauth, u_fail["waiting"])
        # Unhandled unauthorized ref whose _authorize fails goes to unverified + unavailable, never waiting, then recovers.
        unauth2 = self.comment(7, "外部2", "2026-12-28T00:55:30Z", author="outsider2")
        def fail_u2(ws, item, allowed):
            if item["reference"] == unauth2:
                raise OSError("u2 auth failed")
            return real_auth(ws, item, allowed)
        self.now += 60_000
        with mock.patch.object(Watch, "_authorize", fail_u2):
            u2_fail = self.turn(lambda _: None, watch=wider)
        self.assertIn(unauth2, u2_fail["unverified"])
        self.assertIn("u2 auth failed", u2_fail["unavailable"][unauth2])
        self.assertNotIn(unauth2, u2_fail["waiting"])
        self.now += 60_000
        u2_ok = self.turn(lambda _: None, watch=wider)
        self.assertEqual((u2_ok["unavailable"], [k for k in u2_ok["waiting"] if "#issuecomment-" in k]), ({}, []))
        self.assertIn(unauth2, u2_ok["unverified"])
        # --since skipped entry (obs == 0) emits no spurious authorized row and still shows unverified when asked.
        since_db = self.folder / "since_auth.db"
        self.now = instant("2026-12-28T02:00:00Z")
        old_ref = self.comment(5, "古い外部", "2026-12-27T00:00:00Z", OTHER, author="outsider")
        sw = Watch(since_db, [ISSUE, OTHER], ["owner"], mode="trial", since=instant("2026-12-28T00:00:00Z"),
                   clock=lambda: self.now)
        res = self.turn(lambda _: None, watch=sw, again=[old_ref])
        self.assertIn(old_ref, res["unverified"])
        self.assertFalse([a for a in sw.report()["authorizations"] if a["reference"] == old_ref])
        # Conflict resolution binds to the conflicted observation's authorized timestamp.
        c6 = self.comment(6, "競合", "2026-12-28T00:56:00Z")
        self.orders[c6] = change({"docs-8": 2})
        self.now += 60_000
        self.turn(self.confirm, watch=wider)
        self.now += 60_000
        w_conf = self.turn(lambda i: dict(change({"docs-8": 3}), reference=c6, version=i["version"],
                                          observation=i["observation"]) if i["reference"] == c6 else None,
                           watch=wider, again=[c6])
        self.assertEqual(w_conf["waiting"][c6]["reason"], "conflicting")
        self.now += 60_000
        self.orders[c6] = change({"docs-8": 3})
        self.turn(self.confirm, watch=wider)
        c6_inst = [r for r in wider.report()["instructions"] if r["reference"] == c6][-1]
        self.assertEqual(c6_inst["authorized"], self.now)
        self.assertEqual(c6_inst["received"], self.now)
        # Deletion of a received priority comment preserves prior priority without adding a bogus authorized row.
        iss, rows = self.issues[ISSUE]
        self.issues[ISSUE] = (iss, [r for r in rows if r["html_url"] != c6])
        self.issues[ISSUE][0].update(comments=len(self.issues[ISSUE][1]), updated_at="2026-12-28T00:57:00Z")
        auth_before = [a for a in wider.report()["authorizations"] if a["reference"] == c6]
        self.now += 60_000
        del_res = self.turn(self.confirm, watch=wider)
        self.assertEqual((del_res["plan"]["priority"]["docs-8"],
                          [a for a in wider.report()["authorizations"] if a["reference"] == c6]),
                         (3, auth_before))
        # Stale version or observation never writes an authorized row (M02/M03).
        cur_obs = self.log("noticed")[-1]["seq"]
        ref_row = next(r for r in self.issues[ISSUE][1] if r["html_url"] == ref)
        with instruction_watch.transaction(self.folder / "watch.db") as db:
            db_ref = db.execute("SELECT current,seen FROM refs WHERE ref=?", (ref,)).fetchone()
        count_before = len(wider.report()["authorizations"])
        wider._authorize(dict(reference=ref, author=ref_row["user"]["login"], version="stale", observation=db_ref["seen"]), True)
        wider._authorize(dict(reference=ref, author=ref_row["user"]["login"], version=db_ref["current"], observation=db_ref["seen"] - 1), True)
        self.assertEqual(len(wider.report()["authorizations"]), count_before)
        # Failing _authorize on an already-handled unauthorized ref asked via `again` still surfaces unverified (M06).
        def fail_old(ws, item, allowed):
            if item["reference"] == old_ref:
                raise OSError("old auth failed")
            return real_auth(ws, item, allowed)
        with mock.patch.object(Watch, "_authorize", fail_old):
            old_fail = self.turn(lambda _: None, watch=sw, again=[old_ref])
        self.assertIn(old_ref, old_fail["unverified"])
        # report() matches only obs, version, allowed=True, and seq <= received.seq (M07-M10).
        from contextlib import closing
        fdb = self.folder / "filter_auth.db"
        with closing(sqlite3.connect(fdb)) as db, db:
            db.executescript(
                "CREATE TABLE settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), mode TEXT, sources TEXT, authors TEXT);"
                "CREATE TABLE turns(singleton INTEGER PRIMARY KEY CHECK(singleton=1), last INTEGER, loaded INTEGER);"
                "CREATE TABLE sources(url TEXT PRIMARY KEY, checked INTEGER);"
                "CREATE TABLE refs(ref TEXT PRIMARY KEY, url TEXT, current TEXT, updated INTEGER, seen INTEGER, handled INTEGER);"
                "CREATE TABLE log(seq INTEGER PRIMARY KEY, at INTEGER, kind TEXT, ref TEXT, data TEXT);")
            db.execute("INSERT INTO settings VALUES(1,'trial',?,?)", (json.dumps([ISSUE]), json.dumps(["owner"])))
            db.execute("INSERT INTO turns VALUES(1,1,1)")
            db.execute("INSERT INTO sources VALUES(?,1000)", (ISSUE,))
            db.execute("INSERT INTO refs VALUES(?,?,?,1000,1,1)", (ISSUE, ISSUE, "v1"))
            db.executemany("INSERT INTO log VALUES(?,?,?,?,?)", [
                (1, 50, "noticed", ISSUE, json.dumps(dict(version="v1", issued=10, author="owner"))),
                (2, 100, "authorized", ISSUE, json.dumps(dict(author="owner", version="v1", observation=1, allowed=True))),
                (3, 200, "authorized", ISSUE, json.dumps(dict(author="owner", version="v1", observation=99, allowed=True))),
                (4, 300, "authorized", ISSUE, json.dumps(dict(author="owner", version="v2", observation=1, allowed=True))),
                (5, 400, "authorized", ISSUE, json.dumps(dict(author="owner", version="v1", observation=1, allowed=False))),
                (6, 500, "received", ISSUE, json.dumps(dict(scope="s", priority={"docs-8": 1}, adopts={}, version="v1", observation=1, issued=10))),
                (7, 600, "authorized", ISSUE, json.dumps(dict(author="owner", version="v1", observation=1, allowed=True)))])
        self.assertEqual(Watch(fdb, [ISSUE], ["owner"], mode="trial").report()["instructions"][0]["authorized"], 100)

    def test_randomized_sequences_preserve_instructions_and_authority(self):
        from datetime import datetime, timezone
        import random, sqlite3
        real_auth = Watch._authorize
        for seed in range(40):
            rng = random.Random(seed)
            db = self.folder / f"rand_{seed}.db"
            clock_val = [instant("2026-12-28T01:00:00Z")]
            issues = {ISSUE: (dict(html_url=ISSUE, user={"login": "owner"}, title="t", body="b", comments=0,
                                   created_at="2026-12-20T00:00:00Z", updated_at="2026-12-20T00:00:00Z"), [])}
            orders, starts, ts, next_id = {ISSUE: {"dismiss": "body"}}, [], instant("2026-12-28T01:00:00Z"), 1
            w = Watch(db, [ISSUE], ["owner"], mode="trial", clock=lambda: clock_val[0])

            def add_or_edit():
                nonlocal ts, next_id
                ts += 1000
                iso = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
                iss, rows = issues[ISSUE]
                op = rng.random()
                if not rows or op < 0.55:
                    ref = f"{ISSUE}#issuecomment-{next_id}"
                    author = "owner" if rng.random() < 0.8 else "guest"
                    rows.append(dict(id=next_id, html_url=ref, user={"login": author}, body=f"v{next_id}",
                                     created_at=iso, updated_at=iso))
                    iss.update(comments=len(rows), updated_at=iso)
                    next_id += 1
                    if author == "owner":
                        orders[ref] = change({"docs-8": rng.randint(0, 9)}) if rng.random() < 0.7 else {"dismiss": "memo"}
                else:
                    row = rng.choice(rows)
                    row.update(body=f"edit-{ts}", updated_at=iso)
                    iss["updated_at"] = iso
                    ref = row["html_url"]
                    if row["user"]["login"] == "owner" and ref in orders and "priority" in orders[ref] and rng.random() < 0.6:
                        orders[ref] = change({"docs-8": rng.randint(0, 9)})

            def make_fetch(allow_fault):
                def fetch(url):
                    if allow_fault and rng.random() < 0.25:
                        raise OSError("transient")
                    snap = copy.deepcopy(issues[url])
                    if allow_fault and rng.random() < 0.25:
                        add_or_edit()
                    return snap
                return fetch

            def confirm(item):
                o = orders.get(item["reference"])
                return o and dict(o, reference=item["reference"], version=item["version"], observation=item["observation"])

            for step in range(10):
                clock_val[0] = max(clock_val[0], ts + rng.randint(-30_000, 30_000))
                if rng.random() < 0.7:
                    add_or_edit()
                if rng.random() < 0.35:
                    op = f"op-{seed}-{step}"
                    w.started(op, "docs-8", "ci", ts + rng.randint(-5000, 5000))
                    starts.append(op)
                def maybe_fail(ws, item, allowed):
                    if rng.random() < 0.25:
                        raise sqlite3.OperationalError("auth-busy")
                    return real_auth(ws, item, allowed)
                with mock.patch.object(Watch, "_authorize", maybe_fail):
                    w.patrol(make_fetch(True), confirm, self.board, begun=w.begin())
            for _ in range(3):
                clock_val[0] = max(clock_val[0] + 1000, ts + 2000)
                final = w.patrol(make_fetch(False), confirm, self.board, begun=w.begin())
            # Match issued order among surviving owner priority comments (removed refs leave no active priority).
            oracle = 3
            for row in sorted(issues[ISSUE][1], key=lambda r: (instant(r["created_at"]), r["id"])):
                o = orders.get(row["html_url"])
                if row["user"]["login"] == "owner" and o and "priority" in o and "docs-8" in o["priority"]:
                    oracle = o["priority"]["docs-8"]
            self.assertEqual((seed, final["plan"]["priority"]["docs-8"], final["waiting"]), (seed, oracle, {}))
            rep = w.report()
            keys = [(a["reference"], a["observation"], a["version"], a["author"], a["allowed"])
                    for a in rep["authorizations"]]
            self.assertEqual(len(keys), len(set(keys)))
            for inst in rep["instructions"]:
                self.assertIsNotNone(inst["authorized"])
                self.assertLessEqual(inst["noticed"], inst["authorized"])
                self.assertLessEqual(inst["authorized"], inst["received"])
            seen_ops = {r["operation"] for r in rep["unlinked"]} | {
                s["operation"] for inst in rep["instructions"] for t in inst["tasks"].values() for s in t["starts"]}
            self.assertEqual(seen_ops, set(starts))

    def test_author_casefold_clock_jump_conflict_batch_and_recovery(self):
        import sqlite3
        from datetime import datetime, timezone

        # Finding #8: uppercase author matching lowercase configured owner is authorized and received.
        ref_upper = self.comment(10, "大文字", "2026-12-28T00:50:00Z", author="OWNER")
        self.orders[ref_upper] = change({"docs-8": 2})
        self.now = instant("2026-12-28T01:00:00Z")
        res_upper = self.turn(self.confirm)
        self.assertEqual(res_upper["received"], [ref_upper])
        inst_upper = self.watch.report()["instructions"][0]
        self.assertEqual((inst_upper["author"], inst_upper["authorized"] is not None), ("OWNER", True))

        # Finding #5: forward clock jump on authorized-only patrol does not push receipt past start.
        t0 = instant("2026-12-28T02:00:00Z")
        clock_val = [t0]
        db_f5 = self.folder / "f5.db"
        iss_f5 = {ISSUE: (dict(html_url=ISSUE, user={"login": "owner"}, title="t", body="b", comments=1,
                               created_at="2026-12-28T01:00:00Z", updated_at="2026-12-28T01:50:00Z"), [
            dict(id=1, html_url=f"{ISSUE}#issuecomment-1", user={"login": "second"}, body="p",
                 created_at="2026-12-28T01:50:00Z", updated_at="2026-12-28T01:50:00Z"),
        ])}
        c_ref = f"{ISSUE}#issuecomment-1"
        w1 = Watch(db_f5, [ISSUE], ["owner"], mode="trial", clock=lambda: clock_val[0])
        w1.patrol(lambda u: copy.deepcopy(iss_f5[u]), lambda _: None, self.board, begun=w1.begin())
        w2 = Watch(db_f5, [ISSUE], ["owner", "second"], mode="trial", clock=lambda: clock_val[0])
        clock_val[0] = t0 + 3_600_000
        w2.patrol(lambda u: copy.deepcopy(iss_f5[u]), lambda _: None, self.board, begun=w2.begin())
        clock_val[0] = t0 + 60_000
        w2.patrol(lambda u: copy.deepcopy(iss_f5[u]),
                  lambda i: dict(change({"docs-8": 1}), reference=c_ref, version=i["version"], observation=i["observation"])
                  if i["reference"] == c_ref else None, self.board, begun=w2.begin())
        w2.started("op-f5", "docs-8", "ci", t0 + 120_000)
        rep5 = w2.report()
        inst5 = rep5["instructions"][0]
        self.assertEqual(inst5["received"], t0 + 60_000)
        self.assertEqual(inst5["tasks"]["docs-8"]["started"], t0 + 120_000)
        self.assertEqual(inst5["tasks"]["docs-8"]["receipt_to_start_ms"], 60_000)
        self.assertEqual(rep5["unlinked"], [])

        # Finding #4: mid-confirm conflict advancing seen still writes authorized for the new seen atomically.
        db_f4 = self.folder / "f4.db"
        self.now = instant("2026-12-28T03:00:00Z")
        w_a = Watch(db_f4, [ISSUE], ["owner"], mode="trial", clock=lambda: self.now)
        w_b = Watch(db_f4, [ISSUE], ["owner"], mode="trial", clock=lambda: self.now)
        iss_f4 = {ISSUE: (dict(html_url=ISSUE, user={"login": "owner"}, title="t", body="b", comments=1,
                               created_at="2026-12-28T02:50:00Z", updated_at="2026-12-28T02:50:00Z"), [
            dict(id=1, html_url=c_ref, user={"login": "owner"}, body="p",
                 created_at="2026-12-28T02:50:00Z", updated_at="2026-12-28T02:50:00Z"),
        ])}
        triggered = [False]

        def confirm_a(item):
            if item["reference"] != c_ref:
                return None
            if not triggered[0]:
                triggered[0] = True
                w_b.patrol(lambda u: copy.deepcopy(iss_f4[u]),
                           lambda i: dict(change({"docs-8": 2}), reference=c_ref, version=i["version"],
                                          observation=i["observation"]) if i["reference"] == c_ref else None,
                           self.board, begun=w_b.begin())
                w_b.patrol(lambda u: copy.deepcopy(iss_f4[u]),
                           lambda i: dict(change({"docs-8": 4}), reference=c_ref, version=i["version"],
                                          observation=i["observation"]) if i["reference"] == c_ref else None,
                           self.board, begun=w_b.begin(), again=[c_ref])
                with instruction_watch.transaction(db_f4) as db:
                    new_seen = db.execute("SELECT seen FROM refs WHERE ref=?", (c_ref,)).fetchone()["seen"]
                return dict(change({"docs-8": 5}), reference=c_ref, version=item["version"], observation=new_seen)
            return None

        res4 = w_a.patrol(lambda u: copy.deepcopy(iss_f4[u]), confirm_a, self.board, begun=w_a.begin())
        self.assertEqual(res4["received"], [c_ref])
        with instruction_watch.transaction(db_f4) as db:
            final_seen = db.execute("SELECT seen FROM refs WHERE ref=?", (c_ref,)).fetchone()["seen"]
        rep4 = w_a.report()
        last_inst = rep4["instructions"][-1]
        self.assertIsNotNone(last_inst["authorized"])
        self.assertTrue(any(a["reference"] == c_ref and a["observation"] == final_seen and a["allowed"] is True
                            for a in rep4["authorizations"]))

        # Finding #3: 300 unauthorized comments across 3 patrols produce exactly 300 authorized rows with no duplicates.
        db_f3 = self.folder / "f3.db"
        comments_300 = []
        base_ms = instant("2026-12-28T04:00:00Z")
        for i in range(1, 301):
            iso = datetime.fromtimestamp((base_ms + i * 1000) / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
            comments_300.append(dict(id=i, html_url=f"{ISSUE}#issuecomment-{i}", user={"login": f"guest{i % 5}"},
                                     body=f"g{i}", created_at=iso, updated_at=iso))
        iss_300 = {ISSUE: (dict(html_url=ISSUE, user={"login": "owner"}, title="t", body="b", comments=300,
                                created_at="2026-12-28T03:50:00Z", updated_at="2026-12-28T04:05:00Z"), comments_300)}
        w3 = Watch(db_f3, [ISSUE], ["owner"], mode="trial", clock=lambda: base_ms + 400_000)
        for _ in range(3):
            r3 = w3.patrol(lambda u: copy.deepcopy(iss_300[u]), lambda _: None, self.board, begun=w3.begin())
            self.assertEqual((r3["unavailable"], [k for k in r3["waiting"] if "#issuecomment-" in k]), ({}, []))
        self.assertEqual(len([a for a in w3.report()["authorizations"] if a["allowed"] is False]), 300)

    def test_paired_faults_savepoint_rollback_and_input_table(self):
        import sqlite3
        real_auth = Watch._authorize

        # Paired fault (a): clock jump + unauthorized _authorize OSError + normal listed ref.
        t0 = instant("2026-12-28T05:00:00Z")
        clock_val = [t0]
        db_p = self.folder / "paired.db"
        c_unauth = self.comment(20, "外", "2026-12-28T04:50:00Z", author="outsider")
        c_ok = self.comment(21, "正", "2026-12-28T04:51:00Z", author="owner")
        self.orders[c_ok] = change({"docs-8": 2})
        wp = Watch(db_p, [ISSUE, OTHER], ["owner"], mode="trial", clock=lambda: clock_val[0])

        # Write-then-raise inside batch verifies SAVEPOINT rolls back cleanly with 0 duplicates.
        tripped = [False]

        def write_then_boom(ws, item, allowed):
            real_auth(ws, item, allowed)
            if item["reference"] == c_unauth and not tripped[0]:
                tripped[0] = True
                raise OSError("after write")

        def fetch_paired(url):
            if url == OTHER:
                raise OSError("other down")
            return copy.deepcopy(self.issues[url])

        clock_val[0] = t0 + 3_600_000
        with mock.patch.object(Watch, "_authorize", write_then_boom):
            p_res = wp.patrol(fetch_paired, self.confirm, self.board, begun=wp.begin())
        self.assertEqual(p_res["received"], [c_ok])
        self.assertIn(c_unauth, p_res["unavailable"])
        self.assertIn(OTHER, p_res["unavailable"])
        self.assertNotIn(c_unauth, p_res["waiting"])
        # Next patrol recovers c_unauth cleanly with zero duplicate rows.
        clock_val[0] = t0 + 3_660_000
        rec_res = wp.patrol(self.fetch, self.confirm, self.board, begun=wp.begin())
        self.assertEqual((rec_res["unavailable"], [k for k in rec_res["waiting"] if "#issuecomment-" in k]), ({}, []))
        unauth_rows = [a for a in wp.report()["authorizations"] if a["reference"] == c_unauth]
        self.assertEqual(len(unauth_rows), 1)

        # Input table: null, empty, wrong type, and wrong record shapes are rejected cleanly.
        for args in (
            (None, "docs-8", "ci", t0),
            ("", "docs-8", "ci", t0),
            ("op-bad", [], "ci", t0),
            ("op-bad", "docs-8", 123, t0),
            ("op-bad", "docs-8", "ci", True),
            ("op-bad", "docs-8", "ci", -1),
        ):
            with self.subTest(started_args=args), self.assertRaises(ValueError):
                wp.started(*args)
        for bad_order in ("bad", [], {}, {"kind": "check"}, {"reference": c_ok, "version": "v", "observation": "x"}):
            with self.subTest(bad_order=bad_order):
                with instruction_watch.transaction(db_p) as db:
                    row = db.execute("SELECT current,seen FROM refs WHERE ref=?", (c_ok,)).fetchone()
                item = dict(reference=c_ok, version=row["current"], observation=row["seen"], author="owner", issued=t0)
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    wp._receive(item, bad_order, {t["id"]: t for t in self.board["tasks"]})

    def test_documented_cli_second_instruction_and_stop_resume(self):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO

        cli_db = self.folder / "cli_watch.db"
        board_path = self.folder / "board.json"
        conf_path = self.folder / "confirmed.json"
        board_path.write_text(json.dumps(self.board), encoding="utf-8")
        c1 = self.comment(30, "初回", "2026-12-28T06:00:00Z", author="owner")
        base_args = ["instruction_watch.py", str(cli_db), str(board_path),
                     "--source", ISSUE, "--author", "owner", "--mode", "trial"]

        def run_cli(extra, fetch_fn=None):
            buf, err = StringIO(), StringIO()
            code = 0
            with mock.patch("sys.argv", [*base_args, *extra]), \
                    mock.patch.object(instruction_watch, "github", fetch_fn or (lambda u: copy.deepcopy(self.issues[u]))), \
                    redirect_stdout(buf), redirect_stderr(err):
                try:
                    instruction_watch.main()
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
            return code, buf.getvalue(), err.getvalue()

        # 1. --begin -> patrol with confirmed c1 -> --started -> --report.
        rc, out, _ = run_cli(["--begin"])
        self.assertEqual(rc, 0)
        b1 = json.loads(out)["begun"]
        rc, out, _ = run_cli(["--begun", str(b1)])
        self.assertEqual(rc, 0)
        obs1 = json.loads(out)["waiting"][c1]
        conf_path.write_text(json.dumps({c1: dict(change({"docs-8": 2}), reference=c1,
                                                   version=obs1["version"], observation=obs1["observation"])}),
                             encoding="utf-8")
        rc, out, _ = run_cli(["--confirmed", str(conf_path)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["received"], [c1])
        rc, _, _ = run_cli(["--started", "cli-op-1", "docs-8", "ci", "2026-12-28T06:05:00Z"])
        self.assertEqual(rc, 0)

        # 2. Add 2nd instruction + unauthorized comment, simulate stopped patrol (fetch error), then resume.
        c2 = self.comment(31, "2件目", "2026-12-28T06:10:00Z", author="owner")
        self.comment(32, "外部", "2026-12-28T06:11:00Z", author="guest")
        rc, out, _ = run_cli([], fetch_fn=lambda _: (_ for _ in ()).throw(OSError("net down")))
        self.assertEqual(rc, 1)
        self.assertIn(ISSUE, json.loads(out)["unavailable"])
        rc, out, _ = run_cli([])
        self.assertEqual(rc, 0)
        p2 = json.loads(out)
        self.assertIn(f"{ISSUE}#issuecomment-32", p2["unverified"])
        obs2 = p2["waiting"][c2]
        conf_path.write_text(json.dumps({c2: dict(change({"docs-8": 1}), reference=c2,
                                                   version=obs2["version"], observation=obs2["observation"])}),
                             encoding="utf-8")
        rc, out, _ = run_cli(["--confirmed", str(conf_path)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["received"], [c2])
        rc, out, _ = run_cli(["--view"])
        self.assertEqual(rc, 0)
        self.assertIsNotNone(json.loads(out)["board"])
        rc, out, _ = run_cli(["--report"])
        self.assertEqual(rc, 0)
        rep = json.loads(out)
        self.assertEqual([i["reference"] for i in rep["instructions"]], [c1, c2])
        self.assertTrue(all(i["authorized"] is not None for i in rep["instructions"]))


load_tests = in_workers(globals())


if __name__ == "__main__":
    unittest.main()
