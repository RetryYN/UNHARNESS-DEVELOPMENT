"""Synthetic CLI, real GUI ledger. No external agents or network."""
from dataclasses import replace
import json
import os
from concurrent.futures import Future
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from trial_coordinator import Cli, Change, Rehearsal, Result

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "unharness"), *sys.path]):
    import test_gui_relay as gui


CLI = """
import hashlib, json, sys
from pathlib import Path
request = json.load(sys.stdin)
decision, head, path = sys.argv[1:4]
artifact = json.dumps([request, decision, head]).encode()
if len(sys.argv) > 4 and request["role"] == "build":
    import subprocess
    def git(*args, data=None):
        return subprocess.check_output(["git", "-C", sys.argv[4], *args], input=data).decode().strip()
    blob = git("hash-object", "-w", "--stdin", data=artifact)
    tree = git("mktree", data=f"100644 blob {blob}\\tresult\\n".encode())
    head = git("commit-tree", tree, "-p", request["target"], "-m", request["operation"])
    git("update-ref", "refs/heads/" + request["request"], head)
Path(path).write_bytes(artifact)
print(json.dumps(dict(binding=request, decision=decision, head=head,
                      proof=hashlib.sha256(artifact).hexdigest())))
"""


class Local(unittest.TestCase):
    def setup_trial(self):
        self.g = gui.Relay()
        self.addCleanup(self.g.doCleanups)
        self.g.setUp()
        self.changes = []
        self.calls = []
        self.reject = set()
        for key in "abc":
            build = gui.task_for(key+"-build", "implementation", "base")
            review = gui.task_for(key+"-review", "review")
            self.changes.append(Change(build, review, replace(gui.BRIEF, request=key),
                                       (gui.candidate("ag", build),), (gui.candidate("claude", review),)))
        self.trial = Rehearsal(self.g.path.parent / "run", self.g.source, self.g.ui,
                               lambda op, step: True, self.invoke, self.verify)

    def verify(self, request, head, decision, artifact):
        return json.loads(artifact) == [request, decision, head]

    def submit(self, id, family, cmd, limit, *, stdin, cwd, env):
        self.assertEqual(json.loads(self.trial.log.read_text().splitlines()[-1])["binding"]["run"], id)
        with stdin.open("rb") as stream:
            proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=stream, capture_output=True, timeout=limit)
        outputs = {}
        for name, data in (("out", proc.stdout), ("err", proc.stderr)):
            (cwd / name).write_bytes(data)
            outputs[name] = [len(data), sha256(data).hexdigest()]
        row = dict(id=id, family=family, state="answered", stopped=True, released=True,
                   evidence="answer", code=proc.returncode, outputs=outputs, folder=str(cwd))
        row.update(getattr(self, "fault", {}))
        future = Future()
        future.set_result(row)
        return future

    def invoke(self, who, request):
        op = request["operation"]
        self.calls.append(op)
        review = request["role"] == "review"
        head = request["target"] if review else "head-" + op
        decision = ("fail" if op in self.reject else "pass") if review else "done"
        def prepare(identity, binding, cwd):
            cmd = [sys.executable, "-B", "-c", CLI, decision, head, str(cwd / "artifact")]
            return cmd + getattr(self, "repo", []), getattr(self, "env", None)
        def observe(row, cwd):
            return who, {replace(gui.WEEK, source=who[0]): 2}, review, (), ()
        return Cli(self.trial.folder, self, prepare, observe, 10, self.trial.check)(who, request)

    def test_unconfirmed(self):
        for fault in [dict(state=s) for s in ("quota", "timeout", "unknown", "held", "stopped",
                                              "not_started", "unsettled")] + [
                dict(stopped=False), dict(released=False), dict(code=1), dict(outputs={}),
                dict(id="other"), dict(family="other"), dict(evidence=None)]:
            with self.subTest(fault=fault):
                self.setup_trial()
                self.fault = fault
                self.assertEqual(self.run_trial(), ("uncertain", {}))
                self.assertEqual(self.calls, ["a-build-1"])

    def run_trial(self):
        return self.trial.run(self.changes)

    def test_lost_response(self):
        from contextlib import closing
        import sqlite3
        self.setup_trial()
        def missing(who, request):
            with closing(sqlite3.connect(self.g.path)) as db:
                self.assertEqual(db.execute("SELECT run FROM trial_launch").fetchall(), [(request["run"],)])
            self.invoke(who, request)
            return None
        self.trial.invoke = missing
        self.trial.recovery = lambda job: dict(
            observed=(job["actor"], job["family"]), reason="stopped", evidence="saved",
            checkpoint=job["target"], remaining="held", contributors=(),
            actuals={replace(gui.WEEK, source=job["actor"]): 2},
            terminated=True, children_terminated=True, edits_saved=True)
        self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertEqual(self.calls, ["a-build-1"])
        self.assertEqual(self.g.host.status("a-build-1")["phase"], "stopped")
        with self.assertRaises(sqlite3.IntegrityError):
            self.trial.claim(self.g.host.status("a-build-1")["generation"], "again")

    def test_revoke_after_launch(self):
        self.setup_trial()
        self.trial.permit = lambda op, step: not self.calls
        self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertEqual(self.calls, ["a-build-1"])
        self.assertEqual(self.g.host.status("a-build-1")["phase"], "started")

    def test_three(self):
        self.setup_trial()
        self.assertEqual(self.run_trial(), ("local_only", {x:"head-"+x+"-build-1" for x in "abc"}))
        self.assertEqual(len(self.calls), 6)

    def test_return(self):
        self.setup_trial()
        self.reject.add("b-review-1")
        self.assertEqual(self.run_trial(), ("local_only", dict(a="head-a-build-1", b="head-b-build-2",
                                                               c="head-c-build-1")))

    def test_rejection_limit(self):
        self.setup_trial()
        self.reject.update(("a-review-1", "a-review-2"))
        self.assertEqual(self.run_trial(), ("rejected", {}))
        self.assertEqual(len(self.calls), 4)

    def test_related_reviewer(self):
        self.setup_trial()
        first = self.changes[0]
        self.changes[0] = replace(first, reviewers=(gui.candidate("ag", first.review),))
        self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertFalse(self.calls)

    def test_replay(self):
        self.setup_trial()
        self.assertEqual(self.run_trial()[0], "local_only")
        with self.assertRaises(FileExistsError):
            self.run_trial()
        self.trial.folder = self.g.path.parent / "second"
        self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertEqual(len(self.calls), 6)

    def test_wrong_generation_and_bad_proof(self):
        for field, value in (("generation", 2), ("generation", True), ("run", "former"), ("proof", "bad")):
            with self.subTest(field=field, value=value):
                self.setup_trial()
                def altered(who, request):
                    response = self.invoke(who, request)
                    data = json.loads(response.stdout)
                    (data if field == "proof" else data["binding"])[field] = value
                    return replace(response, stdout=json.dumps(data).encode())
                self.trial.invoke = altered
                self.assertEqual(self.run_trial(), ("uncertain", {}))
                self.assertEqual(len(self.calls), 1)

    def test_stage_fault_matrix(self):
        for stage in ("dispatch", "build", "review", "receive"):
            for fault in ("silent", "deadline", "reject", "duplicate", "revoked", "corrupt"):
                with self.subTest(stage=stage, fault=fault):
                    self.setup_trial()
                    trial = self.trial
                    reached = []
                    def gate(op, step):
                        if reached or step != stage or (step == "receive" and op != "a-review-1"):
                            return True
                        reached.append(op)
                        if fault == "revoked":
                            return False
                        if fault == "deadline":
                            self.g.now = trial.deadline
                        elif fault == "corrupt":
                            trial.log.write_bytes(b"broken")
                        elif fault == "duplicate":
                            other = Rehearsal(trial.folder, self.g.source, self.g.ui,
                                              lambda *args: True, self.invoke, self.verify)
                            with self.assertRaises(FileExistsError):
                                other.run(self.changes)
                        elif fault == "reject":
                            self.reject.add("a-review-1")
                        elif fault == "silent":
                            if stage == "dispatch":
                                self.g.host.schedule = lambda *args, **kw: None
                            elif stage == "receive":
                                self.g.source.receive = lambda *args: None
                            else:
                                trial.invoke = lambda *args: None
                        return True
                    trial.permit = gate
                    if stage == "receive" and fault == "reject":
                        # The reviewer already issued the return before receipt.
                        self.reject.add("a-review-1")
                    state, done = self.run_trial()
                    self.assertTrue(reached)
                    self.assertEqual(len(self.calls), len(set(self.calls)))
                    if fault in ("duplicate", "reject"):
                        self.assertEqual(state, "local_only")
                        self.assertEqual(len(done), 3)
                        self.assertEqual(len(self.calls), 8 if fault == "reject" else 6)
                        self.assertEqual(done["a"], "head-a-build-2" if fault == "reject" else "head-a-build-1")
                    else:
                        self.assertEqual((state, done), ("uncertain", {}))
                        marker = json.loads((trial.folder / "uncertain.json").read_text())
                        self.assertEqual(marker["step"], stage)
                        self.assertFalse(any(op.startswith("b-") for op in self.calls))

    def test_local_git_heads(self):
        self.setup_trial()
        root = self.g.path.parent / "repo"
        root.mkdir()
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                   GIT_AUTHOR_EMAIL="", GIT_COMMITTER_EMAIL="", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, env=env).decode().strip()
        git("init", "-q")
        git("config", "core.hooksPath", str(root / "no-hooks"))
        git("commit", "--allow-empty", "-qm", "base")
        base = git("rev-parse", "HEAD")
        self.changes = [replace(c, build=replace(c.build, target=base)) for c in self.changes]

        self.repo, self.env = [str(root)], env
        def verify(req, head, decision, artifact):
            if req["role"] == "review":
                return git("rev-parse", "refs/heads/"+req["request"]) == head and self.verify(req, head, decision, artifact)
            return git("rev-parse", head+"^") == req["target"] and git("show", head+":result") == artifact.decode()
        self.trial.verify = verify
        self.reject.add("b-review-1")
        state, accepted = self.run_trial()
        self.assertEqual(state, "local_only")
        self.assertEqual(accepted, {key:git("rev-parse", "refs/heads/"+key) for key in "abc"})
        self.assertEqual(git("rev-parse", accepted["b"]+"^^"), base)

    def test_loss_of_prior_artifact_holds_only_the_unfinished_change(self):
        self.setup_trial()
        def damage(who, request):
            response = self.invoke(who, request)
            if request["operation"] == "b-review-1":
                (self.trial.folder / request["prior_proof"]).write_bytes(b"changed")
            return response
        self.trial.invoke = damage
        self.assertEqual(self.run_trial(), ("uncertain", {"a":"head-a-build-1"}))
        self.assertEqual(len(self.calls), 4)
