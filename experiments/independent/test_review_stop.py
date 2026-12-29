"""査読を止める二つのケースを一時的な台帳と Git で再生する。"""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "unharness")]
import development as dev
import test_development_gui as rig  # モジュールごと取り込み、元の試験は集めさせない。

gui = rig.gui
AUTHORS = (("ag", "gemini"),)


class ReviewStop(unittest.TestCase):
    def rig(self, *, third=False, build=True):
        g = rig.DevelopmentGUI("save")
        self.addCleanup(g.doCleanups)
        g.setUp()
        if third:
            g.second_reviewer()
        g.first_build({}) if build else None
        return g

    def grant(self, g, operation, remaining=None):
        g.live["grants"]["observe"].update(operation=operation, remaining=remaining or operation)
        g.save()

    def offer(self, g, operation, actor="claude", remaining=None):
        g.data["free"] = [actor]
        g.save()
        brief = replace(g.brief, remaining=remaining or operation)
        return g.g.offer(gui.task_for(operation, "review", g.head), actor, brief, contributors=AUTHORS)

    def phase(self, g, operation="observe.1"):
        return g.g.host.status(operation)["phase"]

    def test_unstarted_review_is_not_stopped_but_expires(self):
        g = self.rig()
        self.grant(g, "observe.1")
        self.offer(g, "observe.1")
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            g.release(dict(target=g.head, run="none", observed=("claude", "claude")))
        g.g.now = g.g.host.status("observe.1")["expires"]
        self.assertEqual(g.g.host.expire("observe.1", 1, unused_proof="never-started"), "expired")

    def test_confirmed_stop_releases_only_after_the_grant_is_replaced(self):
        g = self.rig()
        held = g.start_check()
        with self.assertRaisesRegex(ValueError, "unrelated stop, usable"):
            g.release(held)  # 停止の証拠が揃っていても解放しない。
        self.grant(g, "observe.2")
        self.assertEqual(g.release(held), "stopped")
        for late in (lambda: g.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "late"),
                     lambda: g.confirm_check(held)):
            with self.assertRaises(ValueError):
                late()
        self.assertEqual(self.offer(g, "observe.2")["state"], "reserved")

    def test_unknown_stop_holds_even_when_the_remainder_is_renamed(self):
        g = self.rig(third=True)
        held = g.start_check()
        for name in ("terminated", "children_terminated", "edits_saved"):
            with self.assertRaisesRegex(ValueError, "unconfirmed stop"):
                g.release(held, **{name: False})
        g.g.host.revoke(g.g.ui["claude"].peer)
        self.assertEqual(g.g.host.holds()[0]["reason"], "disconnected")
        self.grant(g, "observe.2", "observe.1")
        self.assertEqual(self.offer(g, "observe.2", "glm", "observe.1")["reason"], "same-subject")
        self.grant(g, "observe.3")
        with self.assertRaisesRegex(ValueError, "check already started by observe.1"):
            self.offer(g, "observe.3", "glm")  # 残作業名を変えても、停止不明のまま二人目は出さない。
        self.assertEqual(self.phase(g), "started")
        with self.assertRaisesRegex(ValueError, "unknown operation"):
            self.phase(g, "observe.3")  # 予約も残らない。
        self.assertEqual(g.release(held), "stopped")  # 停止を確かめて解放すれば、次を出せる。
        self.assertEqual(self.offer(g, "observe.3", "glm")["state"], "reserved")

    def test_trusted_host_can_withdraw_a_fail_that_was_not_received(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                g = self.rig()
                held = g.start_check()
                g.g.ui["claude"].report("observe.1", 1, held["run"], "fail", "seen")
                if confirmed:
                    g.g.host.confirm("observe.1", 1, evidence="seen", decision="fail", blind=True, **held,
                                     actuals={replace(gui.WEEK, source="claude"): 1}, contributors=AUTHORS)
                self.grant(g, "observe.2")
                self.assertEqual(g.release(held), "stopped")
                self.assertEqual(g.g.host.status("observe.1")["withdrawn"]["report"], "fail")
                self.offer(g, "observe.2")
                task = gui.task_for("observe.2", "review", g.head)
                g.g.complete("claude", task, "pass", AUTHORS)
                self.assertEqual(g.g.host.status("observe.2")["decision"], "pass")

    def test_receipt_survives_a_lost_clone_but_only_the_same_directory_resumes(self):
        for restore in ("move back", "clone again"):
            with self.subTest(restore):
                g = self.rig()
                for step, operation in (("test", "test.1"), ("observe", "observe.1"), ("judge", "judge.1")):
                    g.round_step(step, operation, decision="done" if step == "test" else "pass")
                clone = g.repo.root
                aside = TemporaryDirectory()  # 消えた状態を作る退避先。試験の後に消える。
                self.addCleanup(aside.cleanup)
                moved = Path(aside.name).resolve() / "clone"
                clone.rename(moved)
                self.assertEqual(g.assigned(), ([], "cannot verify worktree or rule out overlap with control file"))
                self.assertEqual(g.g.host.status("observe.1")["decision"], "pass")
                self.grant(g, "observe.2", "observe.1")
                self.assertEqual(self.offer(g, "observe.2", remaining="observe.1")["reason"], "same-subject")
                self.grant(g, "observe.1")
                if restore == "move back":
                    moved.rename(clone)
                    self.assertEqual(g.assigned(), ([("feedback", g.head)], None))
                else:
                    subprocess.run(["git", "clone", "-q", str(moved), str(clone)], check=True, env=g.repo.env)
                    self.assertEqual(g.assigned(), ([], "dedicated clone required for this lineage"))


if __name__ == "__main__":
    unittest.main()
