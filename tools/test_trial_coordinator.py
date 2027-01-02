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
from itertools import product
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
    name = "forbidden.py" if sys.argv[5] == "outside" else "result"
    tree = git("mktree", data=f"100644 blob {blob}\\t{name}\\n".encode())
    head = git("commit-tree", tree, "-p", request["target"], "-m", request["operation"])
    if sys.argv[5] != "orphan":
        git("update-ref", "refs/heads/" + request["request"], head)
    if sys.argv[5] == "other" and request["request"] == "b":
        git("update-ref", "refs/heads/a", head)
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
        """Used subset only: id/family, argv, seconds, stdin/cwd/env -> Future of row below."""
        self.assertEqual(json.loads(self.trial.log.read_text().splitlines()[-1])["binding"]["run"], id)
        with stdin.open("rb") as stream:
            proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=stream, capture_output=True, timeout=limit)
        outputs = {}
        for name, data in (("out", proc.stdout), ("err", proc.stderr)):
            (cwd / name).write_bytes(data)
            outputs[name] = [len(data), sha256(data).hexdigest()]
        row = dict(id=id, family=family, state="answered", stopped=True, released=True,
                   evidence="answer", code=proc.returncode, outputs=outputs, folder=str(cwd))
        if getattr(self, "bad_err", False):
            (cwd / "err").write_bytes(b"changed")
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
            return cmd + ([] if review else getattr(self, "repo", [])), getattr(self, "env", None)
        def observe(row, cwd):
            return who, {replace(gui.WEEK, source=who[0]): 2}, review, getattr(self, "children", ()), getattr(self, "imported", ())
        return Cli(self.trial.folder, self, prepare, observe, 10, self.trial.check)(who, request)

    def test_unconfirmed(self):
        for fault in [dict(state=s) for s in ("quota", "timeout", "unknown", "held", "stopped",
                                              "not_started", "unsettled")] + [
                dict(stopped=False), dict(released=False), dict(code=1), dict(code=False), dict(outputs={}),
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
        self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertEqual(self.calls, ["a-build-1"])
        self.assertEqual(self.g.host.status("a-build-1")["phase"], "started")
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

    def test_guards(self):
        for fault in ("bad_err", "children", "imported", "identity", "verify", "blind",
                      "review_head", "base", "return_base", "return_head", "other_change"):
            with self.subTest(fault=fault):
                self.setup_trial()
                self.bad_err = fault == "bad_err"
                self.children = ("extra",) if fault == "children" else ()
                self.imported = ("extra",) if fault == "imported" else ()
                if fault.startswith("return"):
                    self.reject.add("a-review-1")
                checked = []
                def verify(*args):
                    checked.append(args[0]["operation"])
                    return fault != "verify"
                def altered(who, request):
                    result = self.invoke(who, request)
                    if fault == "identity":
                        return replace(result, identity=("unexpected", who[1]))
                    if fault == "blind":
                        return replace(result, blind=False)
                    op = request["operation"]
                    override = {"review_head": ("a-review-1", "different"),
                                "base": ("a-build-1", "base"),
                                "return_base": ("a-build-2", "base"),
                                "return_head": ("a-build-2", "head-a-build-1"),
                                "other_change": ("b-build-1", "head-a-build-1")}
                    if fault in override and op == override[fault][0]:
                        data = json.loads(result.stdout)
                        data["head"] = override[fault][1]
                        return replace(result, stdout=json.dumps(data).encode())
                    return result
                self.trial.verify, self.trial.invoke = verify, altered
                self.assertEqual(self.run_trial()[0], "uncertain")
                self.assertEqual(len(checked), len(self.calls) - int(fault != "verify"))

    def test_independence_before_launch(self):
        self.setup_trial()
        with patch("trial_coordinator.independent", return_value=False):
            self.assertEqual(self.run_trial(), ("uncertain", {}))
        self.assertEqual(self.calls, ["a-build-1"])

    def test_same_artifact(self):
        for reject in (False, True):
            self.setup_trial()
            if reject:
                self.reject.update(("a-review-1", "a-review-2"))
            def same(who, request):
                result = self.invoke(who, request)
                data = json.loads(result.stdout)
                data["proof"] = sha256(b"same").hexdigest()
                return replace(result, artifact=b"same", stdout=json.dumps(data).encode())
            self.trial.invoke = same
            self.trial.verify = lambda *args: args[-1] == b"same"
            self.assertEqual(self.run_trial()[0], "rejected" if reject else "local_only")

    def test_competing_dispatch(self):
        self.setup_trial()
        observed = []
        def compete(who, req):
            if not observed:
                op = req["operation"]
                before = self.g.host.status(op)
                second = Rehearsal(self.trial.folder.parent / "other", self.g.source,
                                   self.g.ui, lambda *args: True, self.invoke, self.verify)
                observed.append((second.run(self.changes), before == self.g.host.status(op)))
            return self.invoke(who, req)
        self.trial.invoke = compete
        self.assertEqual(self.run_trial()[0], "local_only")
        self.assertEqual(observed, [(("uncertain", {}), True)])
        self.assertEqual(len(self.calls), 6)

    def test_stage_fault_matrix(self):
        faults = ("silent", "deadline", "reject", "duplicate", "revoked", "corrupt")
        for stage, fault, attempt in product(("dispatch", "build", "review", "receive"), faults, (1, 2)):
            with self.subTest(stage=stage, fault=fault, attempt=attempt):
                self.setup_trial()
                if attempt == 2:
                    self.reject.add("a-review-1")
                trial = self.trial
                reached = []
                def gate(op, step):
                    if reached or step != stage or not op.endswith(f"-{attempt}") or (step == "receive" and op != f"a-review-{attempt}"):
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
                        self.reject.add(f"a-review-{attempt}")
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
                    self.reject.add(f"a-review-{attempt}")
                state, done = self.run_trial()
                self.assertTrue(reached)
                self.assertEqual(len(self.calls), len(set(self.calls)))
                if fault == "reject" and attempt == 2:
                    self.assertEqual((state, done), ("rejected", {}))
                elif fault in ("duplicate", "reject"):
                    self.assertEqual(state, "local_only")
                    self.assertEqual(len(done), 3)
                    self.assertEqual(len(self.calls), 8 if fault == "reject" or attempt == 2 else 6)
                    self.assertEqual(done["a"], "head-a-build-2" if fault == "reject" or attempt == 2 else "head-a-build-1")
                else:
                    self.assertEqual((state, done), ("uncertain", {}))
                    marker = json.loads((trial.folder / "uncertain.json").read_text())
                    self.assertEqual(marker["step"], stage)
                    self.assertFalse(any(op.startswith("b-") for op in self.calls))
    def test_local_git_heads(self):
        for fault in ("ok", "orphan", "outside", "other"):
            with self.subTest(fault=fault):
                self.git_case(fault)

    def git_case(self, fault):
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

        self.repo, self.env = [str(root), fault], env
        def refs():
            return set(git("for-each-ref", "--format=%(refname) %(objectname)").splitlines())
        expected = refs()
        def verify(req, head, decision, artifact):
            if req["base"] != base or req["scope"] != gui.BRIEF.scope:
                return False
            branch = "refs/heads/" + req["request"]
            if req["role"] == "build":
                expected.discard(branch + " " + req["target"])
                expected.add(branch + " " + head)
            if refs() != expected or git("rev-parse", "HEAD") != base:
                return False
            if req["role"] == "review":
                return git("rev-parse", "refs/heads/"+req["request"]) == head and self.verify(req, head, decision, artifact)
            if git("diff", "--name-only", base, head) != "result":
                return False
            return git("rev-parse", head+"^") == req["target"] and git("show", head+":result") == artifact.decode()
        self.trial.verify = verify
        self.reject.add("b-review-1")
        state, accepted = self.run_trial()
        if fault != "ok":
            self.assertEqual(state, "uncertain")
            self.assertEqual(len(self.calls), 3 if fault == "other" else 1)
            return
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
