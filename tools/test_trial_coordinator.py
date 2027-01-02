"""Synthetic CLI, real GUI ledger. No external agents or network."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from trial_coordinator import Change, Rehearsal, Result

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "unharness"), *sys.path]):
    import test_gui_relay as gui


CLI = """
import hashlib, json, sys
from pathlib import Path
request = json.load(sys.stdin)
decision, head, path = sys.argv[1:]
artifact = json.dumps([request, decision, head]).encode()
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

    def invoke(self, who, request):
        op = request["operation"]
        self.calls.append(op)
        review = request["role"] == "review"
        head = request["target"] if review else "head-" + op
        decision = ("fail" if op in self.reject else "pass") if review else "done"
        path = self.g.path.parent / op
        stdout = subprocess.check_output([sys.executable, "-B", "-c", CLI, decision, head, str(path)],
                                         input=json.dumps(request).encode(), timeout=10)
        return Result(who, {replace(gui.WEEK, source=who[0]): 2}, stdout, path.read_bytes(), review)

    def run_trial(self):
        return self.trial.run(self.changes)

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

        def invoke(who, request):
            response = self.invoke(who, request)
            branch = "refs/heads/" + request["request"]
            if request["role"] == "build":
                blob = subprocess.check_output(["git","hash-object","-w","--stdin"], cwd=root,
                                               env=env, input=response.artifact).decode().strip()
                tree = subprocess.check_output(["git","mktree"], cwd=root, env=env,
                                               input=f"100644 blob {blob}\tresult\n".encode()).decode().strip()
                head = git("commit-tree", tree, "-p", request["target"], "-m", request["operation"])
                git("update-ref", branch, head)
                answer = json.loads(response.stdout)
                answer["head"] = head
                return replace(response, stdout=json.dumps(answer).encode())
            self.assertEqual(git("rev-parse", branch), request["target"])
            return response

        def verify(req, head, decision, artifact):
            if req["role"] == "review":
                return self.verify(req, head, decision, artifact)
            return git("rev-parse", head+"^") == req["target"] and git("show", head+":result") == artifact.decode()
        self.trial.invoke = invoke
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
