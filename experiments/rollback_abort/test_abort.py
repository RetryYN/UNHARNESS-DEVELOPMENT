"""Kill only our disposable worker, at a pipe-confirmed boundary outside git."""
import multiprocessing as mp
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from abort import POLICY, Site, prepare, transaction


def worker(path, action, stop, pipe):
    site = Site(path)

    def pause(point):
        if point == stop:
            pipe.send(point)
            if pipe.recv() != "continue":
                raise ValueError("unexpected command")

    if action == "rollback":
        pause("before-switch")
        try:
            site.rollback()
        except subprocess.CalledProcessError:
            if stop != "before-switch":
                raise
            pipe.send("switch-held")
            return
        pause("fixed")
    pipe.send(site.finish("B", pause))


class Abort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.seed = Path(root.name)
        prepare(cls.seed)

    def fresh(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name) / "site"
        shutil.copytree(self.seed, path)
        self.site = Site(path)

    def spawn(self, stop, action="merge"):
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=worker, args=(self.site.path, action, stop, child))
        proc.start()
        child.close()

        def cleanup():
            if proc.is_alive():
                proc.kill()
            proc.join(10)
            parent.close()

        self.addCleanup(cleanup)
        self.assertTrue(parent.poll(20))
        self.assertEqual(parent.recv(), stop)
        return proc, parent

    def resume(self, pair):
        proc, pipe = pair
        pipe.send("continue")
        self.assertTrue(pipe.poll(20))
        result = pipe.recv()
        proc.join(10)
        self.assertEqual(proc.exitcode, 0)
        return result

    def verify(self, task, plan, extra=()):
        site = Site(self.site.path)
        expected = site.data[plan]
        ref = "refs/heads/" + task
        self.assertEqual(site.git("rev-list", "--merges", ref), expected["merge"])
        self.assertEqual(site.git("show", "-s", "--format=%P", ref),
                         expected["base"] + " " + expected["topic"])
        names = ["base", task.lower()]
        self.assertCountEqual(site.git("ls-tree", "--name-only", ref).splitlines(), names)
        for name in names:
            self.assertEqual(site.git("show", f"{ref}:{name}"), name)
        with transaction(site.host.path) as db:
            facts = db.execute("SELECT kind FROM facts WHERE operation=? ORDER BY id", (task,))
            self.assertEqual([row[0] for row in facts], ["started", *extra, "received"])
        receipt = site.host.check(task)
        self.assertEqual(receipt.state, "received")
        self.assertEqual(site.finish(task), "received")
        self.assertEqual(site.host.check(task), receipt)

    def independent(self):
        self.assertEqual(self.site.finish("C"), "received")
        self.verify("C", "independent")

    def test_normal(self):
        self.fresh()
        self.assertEqual(self.site.finish("B"), "received")
        self.verify("B", "ahead")
        self.independent()

    def test_kill_and_reopen(self):
        for point in ("selected", "started", "merged", "received"):
            with self.subTest(point=point):
                self.fresh()
                proc, _ = self.spawn(point)
                proc.kill()
                proc.join(10)
                self.assertNotIn(proc.exitcode, (None, 0))
                self.independent()
                host = Site(self.site.path)
                state = {"selected": "unreceived", "started": "running",
                         "merged": "running", "received": "received"}[point]
                self.assertEqual(host.host.check("B").state, state)
                expected = "merge" if point in ("merged", "received") else "base"
                self.assertEqual(host.git("rev-parse", "B"), host.data["ahead"][expected])
                self.assertEqual(host.finish("B"), "received")
                self.verify("B", "ahead")

    def test_withdrawal_before_and_after_publication(self):
        for point in ("started", "merged"):
            for fault in ("revoked", "expired", "revoked-rollback"):
                with self.subTest(point=point, fault=fault):
                    self.fresh()
                    proc, _ = self.spawn(point)
                    proc.kill()
                    proc.join(10)
                    self.assertNotIn(proc.exitcode, (None, 0))
                    host = self.site.host
                    ticket = host.check("B").assignment
                    extra = ()
                    if fault == "expired":
                        with transaction(host.path) as db:
                            db.execute("UPDATE assignments SET expires=1 WHERE operation='B'")
                    else:
                        self.assertTrue(host.record(ticket, "revoked"))
                        extra = ("revoked",)
                    if fault == "revoked-rollback":
                        self.site.rollback()
                    result = Site(self.site.path).finish("B")
                    if point == "started":
                        self.assertEqual(result, "held")
                        self.assertEqual(self.site.git("rev-parse", "B"), self.site.data["ahead"]["base"])
                        self.assertIsNone(host.check("B").receipt)
                    else:
                        self.assertEqual(result, "received")
                        self.verify("B", "ahead", extra)
                    self.independent()

    def test_revoked_while_paused_before_publish(self):
        self.fresh()
        pair = self.spawn("started")
        host = self.site.host
        self.assertTrue(host.record(host.check("B").assignment, "revoked"))
        self.assertEqual(self.resume(pair), "held")
        self.assertEqual(self.site.git("rev-parse", "B"), self.site.data["ahead"]["base"])
        self.assertIsNone(host.check("B").receipt)
        self.independent()

    def test_rollback_wins_before_old_commit(self):
        self.fresh()
        stale = self.spawn("started")
        fixed = self.spawn("fixed", "rollback")
        self.independent()
        self.assertEqual(self.resume(stale), "held")
        self.assertIsNone(self.site.host.check("B").receipt)
        self.assertEqual(self.site.git("rev-parse", "B"), self.site.data["ahead"]["base"])
        self.assertEqual(self.resume(fixed), "received")
        self.verify("B", "fixed")

    def test_rollback_before_start(self):
        self.fresh()
        stale = self.spawn("selected")
        self.site.rollback()
        self.assertEqual(self.resume(stale), "held")
        self.assertEqual(self.site.host.check("B").state, "unreceived")
        with transaction(self.site.host.path) as db:
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE operation='B'").fetchone())
        self.independent()
        self.assertEqual(self.site.finish("B"), "received")
        self.verify("B", "fixed")

    def test_receipt_survives_gate_and_policy_loss(self):
        for fault in ("stop-requested", "stopped", "limited", "unavailable", "unknown", "deleted"):
            with self.subTest(fault=fault):
                self.fresh()
                proc, _ = self.spawn("merged")
                proc.kill()
                proc.join(10)
                self.assertNotIn(proc.exitcode, (None, 0))
                host = self.site.host
                ticket = host.check("B").assignment
                extra = ()
                if fault in ("stop-requested", "stopped"):
                    self.assertTrue(host.record(ticket, fault))
                    extra = (fault,)
                elif fault in ("limited", "unavailable"):
                    self.assertTrue(host.publish(ticket, fault, revision=1))
                elif fault == "unknown":
                    self.site.git("update-ref", POLICY, self.site.data["ahead"]["base"])
                else:
                    self.site.git("update-ref", "-d", POLICY)
                self.assertIsNone(host.check("B").receipt)
                self.assertEqual(Site(self.site.path).finish("B"), "received")
                self.verify("B", "ahead", extra)
                self.independent()

    def test_merge_wins_before_rollback_and_loses_reply(self):
        self.fresh()
        first = self.spawn("merged")
        fixed = self.spawn("fixed", "rollback")
        self.independent()
        self.assertEqual(self.resume(fixed), "received")
        self.assertEqual(self.resume(first), "received")
        self.verify("B", "ahead")

    def test_two_contenders_same_generation(self):
        self.fresh()
        one, two = self.spawn("started"), self.spawn("started")
        self.independent()
        for _, pipe in (one, two):
            pipe.send("continue")
        results = []
        for proc, pipe in (one, two):
            self.assertTrue(pipe.poll(20))
            results.append(pipe.recv())
            self.assertIn(results[-1], ("held", "received"))
            proc.join(10)
            self.assertEqual(proc.exitcode, 0)
        self.assertIn("received", results)
        self.verify("B", "ahead")

    def test_fixed_finishes_before_stale_resumes(self):
        self.fresh()
        stale = self.spawn("started")
        fixed = self.spawn("fixed", "rollback")
        self.assertEqual(self.resume(fixed), "received")
        self.assertEqual(self.resume(stale), "held")
        self.verify("B", "fixed")
        self.independent()

    def test_competing_switch_and_publish(self):
        self.fresh()
        pairs = self.spawn("started"), self.spawn("before-switch", "rollback")
        for _, pipe in pairs:
            pipe.send("continue")
        outcomes = []
        for proc, pipe in pairs:
            self.assertTrue(pipe.poll(20))
            outcomes.append(pipe.recv())
            self.assertIn(outcomes[-1], ("received", "held", "switch-held"))
            proc.join(10)
            self.assertEqual(proc.exitcode, 0)
        if outcomes[1] == "switch-held":
            self.site.rollback()
        self.assertEqual(self.site.git("rev-parse", POLICY), self.site.data["fixed"]["token"])
        head = self.site.git("rev-parse", "B")
        plan = "ahead" if head == self.site.data["ahead"]["merge"] else "fixed"
        self.assertEqual(self.site.finish("B"), "received")
        self.verify("B", plan)
        self.independent()

    def test_unrecognized_head_after_interruption_is_held(self):
        self.fresh()
        proc, _ = self.spawn("started")
        proc.kill()
        proc.join(10)
        self.assertNotIn(proc.exitcode, (None, 0))
        data = self.site.data["ahead"]
        self.site.git("update-ref", "refs/heads/B", data["topic"], data["base"])
        self.assertEqual(Site(self.site.path).finish("B"), "held")
        self.assertEqual(self.site.git("rev-parse", "B"), data["topic"])
        self.assertIsNone(self.site.host.check("B").receipt)
        self.independent()


if __name__ == "__main__":
    unittest.main()
