"""Isolated Linux execution. No production DB or network."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

import reconcile as r


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring"), "Linux CPython 3.12+")
class Reconcile(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.host = self.folder / "host.db"
        self.manager = self.folder / "manager.db"

    def test_held_before_spawn_and_observed_exit(self):
        for mode, state, count in (("claim", "unused", 0), ("exit", "finished", 1)):
            folder = self.folder / mode
            folder.mkdir()
            result = r.trial(folder, mode)
            self.assertEqual(result["state"], state)
            self.assertEqual(result["code"], 0 if count else None)
            self.assertEqual(result["starts"], count)
            self.assertEqual(result["charges"], count)
            self.assertEqual(result["settled"], count)
            self.assertEqual(result["released"], 1)
            self.assertEqual(result["recipients"], 2 * count)
            self.assertEqual(result["extra"], 0)

    def test_old_unwitnessed_runs_cannot_be_backfilled(self):
        for stage, expected in (("before", "claimed"), ("finish", "running")):
            t = r.tr.issue(self.host, "legacy-" + stage)
            r.tr.dispatch(self.host, t, stage)
            self.assertEqual(r.resolve(self.folder, t), "pending")
            self.assertEqual(r.replay(self.folder, t)["state"], expected)
            self.assertEqual(r.charges(self.folder, t), 1)

    def test_explicit_new_grant_only_after_confirmed_non_start(self):
        t = r.interrupt(self.folder, "claim")
        end = r.rt.now_ms() + 60000
        next_t = replace(t, operation="new", reservation="other", assignment="generation-2")
        owner = r.Supervisor(self.manager)
        self.assertEqual(owner.reserve(next_t, end, t), "unconfirmed")
        self.assertEqual(r.resolve(self.folder, t), "unused")
        self.assertEqual(owner.report(t, t.actor, "child", 0), "conflict")
        ctrl = r.rt.Control(self.host)
        ctrl.grant(t, enabled=True, expires=end)
        self.assertEqual(r.replay(self.folder, t)["state"], "unused")
        self.assertEqual(r.tr.journal(self.host, t)[0], 0)
        self.assertEqual(owner.reserve(next_t, end, t), "reserved")
        ctrl.register(next_t)
        ctrl.grant(next_t, enabled=True, expires=end)
        result = owner.launch(next_t, t.actor, lambda *_: lambda: r.replay(self.folder, next_t))
        self.assertEqual(result["code"], 0)
        self.assertEqual(r.replay(self.folder, next_t), result)
        self.assertEqual(r.tr.journal(self.host, next_t)[0], 1)
        self.assertEqual(r.charges(self.folder, t), 1)

    def test_unanswered_permit_is_not_an_unused_claim(self):
        t = r.interrupt(self.folder, "lost")
        self.assertEqual(r.resolve(self.folder, t), "pending")
        self.assertEqual(r.replay(self.folder, t)["state"], "claimed")
        self.assertEqual(r.charges(self.folder, t), 1)

    def test_missing_or_conflicting_observation(self):
        t = r.interrupt(self.folder, "exit")
        log = self.folder / (t.operation + ".jsonl")
        body = log.read_text()
        for bad in ("", body.splitlines()[0], body + body, body.replace('"code": 0', '"code": 1'),
                    body.replace('"code": 0', '"code": 1, "code": 0'),
                    body.replace(t.operation, "wrong"), "incomplete"):
            log.write_text(bad)
            self.assertEqual(r.resolve(self.folder, t), "pending")
            self.assertEqual(r.charges(self.folder, t), 1)
        log.write_text(body)
        with r.rt.transaction(self.manager) as db:
            db.execute("DELETE FROM event WHERE kind='parent'")
        self.assertEqual(r.resolve(self.folder, t), "pending")
        self.assertEqual(r.replay(self.folder, t)["state"], "running")

    def test_foreign_stale_or_restored_input_cannot_authorize(self):
        t = r.interrupt(self.folder, "claim")
        for k in ("reservation", "actor", "operation", "assignment", "target", "contract"):
            self.assertEqual(r.resolve(self.folder, replace(t, **{k: "wrong"})), "pending")
        with r.rt.transaction(self.manager) as db:
            db.execute("UPDATE attempt SET generation='older'")
        self.assertEqual(r.resolve(self.folder, t), "pending")
        with r.rt.transaction(self.manager) as db:
            db.execute("UPDATE attempt SET generation=?", (t.assignment,))
        shutil.copyfile(self.host, self.folder / "before.db")
        self.assertEqual(r.resolve(self.folder, t), "unused")
        shutil.copyfile(self.folder / "before.db", self.host)
        self.assertEqual(r.resolve(self.folder, t), "pending")
        self.assertEqual(r.replay(self.folder, t)["state"], "claimed")
        self.assertEqual(r.charges(self.folder, t), 1)

    def test_revoked_or_expired_must_not_recover_success(self):
        t = r.interrupt(self.folder, "exit")
        ctrl = r.rt.Control(self.host)
        ctrl.revoke(t)
        self.assertEqual(r.resolve(self.folder, t), "pending")
        ctrl.grant(t, enabled=True, expires=r.rt.now_ms() - 1)
        self.assertEqual(r.resolve(self.folder, t), "pending")
        self.assertEqual(r.replay(self.folder, t)["state"], "running")
        self.assertEqual(r.charges(self.folder, t), 1)

    def test_one_resolution_even_after_receipt_loss(self):
        t = r.interrupt(self.folder, "exit")
        with ThreadPoolExecutor(4) as pool:
            states = list(pool.map(lambda _: r.resolve(self.folder, t), range(4)))
        self.assertCountEqual(states, ["finished", "recorded", "recorded", "recorded"])
        self.assertEqual(r.charges(self.folder, t), 1)
        self.assertEqual(r.replay(self.folder, t)["code"], 0)
        self.assertEqual(r.tr.journal(self.host, t)[0], 1)
