"""Disposable bare Git fixture. A plan change fences only the affected branch."""
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from experiments.rollback_drill.drill import Assignment, Ledger, evidence, fallback, fixtures, transaction

from experiments.recover.recover import current

POLICY = "refs/drill/plan"


def git(path, *args, data=None):
    # Explicit repository, no inherited credentials, configuration, hooks or network.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    env.update(HOME=str(path), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.run(["git", "--git-dir=" + str(path / "local.git"),
                           "-c", "user.name=Fixture", "-c", "user.email=",
                           *args], cwd=path, env=env, input=None if data is None else data.encode(),
                          capture_output=True, check=True, timeout=15).stdout.decode().strip()


def prepare(path):
    """Pin both eligible plans and the separate C trial before injecting faults."""
    def run(*args, data=None):
        return git(path, *args, data=data)

    run("init", "--bare", "--template=", "--object-format=sha256", "-b", "B")
    root = run("commit-tree", run("mktree", data=""), "-m", "root")

    def branch(name):
        blob = run("hash-object", "-w", "--stdin", data=name)
        tree = run("mktree", data=f"100644 blob {blob}\t{name}\n")
        return run("commit-tree", tree, "-p", root, "-m", name)

    base = branch("base")
    trials = fixtures()
    restored = fallback(trials["ahead"], 6)
    if restored["lookahead"] or restored["fixed"] != trials["fixed"]["layout"]:
        raise ValueError("not the fixed plan")
    entries = {}
    for task, plans in (("B", ("ahead", "fixed")), ("C", ("independent",))):
        topic = branch(task.lower())
        tree = run("merge-tree", "--write-tree", base, topic)
        run("update-ref", "refs/heads/" + task, base, "")
        run("update-ref", "refs/topics/" + task, topic, "")
        for plan in plans:
            trial = trials[plan]
            if trial["verdict"] != "pass" or evidence(trial)["status"] != "observed":
                raise ValueError("unverified trial")
            # Checks and reviewer identities are synthetic. Bind the issuer to real local objects.
            result = subprocess.run(["node", str(HERE.parent / "rollback_drill/review.ts"),
                                     str(path / (plan + ".db"))], text=True, capture_output=True,
                                    input=json.dumps(dict(trial, base=base, head=topic, tree=tree)),
                                    check=True, timeout=30)
            decision = result.stdout.strip()
            if not decision:
                raise ValueError("no review")
            token = run("hash-object", "-w", "--stdin", data=trial["runId"] + decision)
            # Unpublished objects are not merges on the target branch. Only the ref CAS publishes.
            merge = run("commit-tree", tree, "-p", base, "-p", topic, "-m", f"{task} {plan} {token}")
            entries[plan] = dict(base=base, topic=topic, token=token, merge=merge)
        Ledger(path / "ledger.db").register(order(task, entries[plans[0]]), expires=2**62)
    run("update-ref", POLICY, entries["ahead"]["token"], "")
    (path / "fixture.json").write_text(json.dumps(entries), encoding="utf8")


def order(task, entry):
    # Same owner and operation across the allocation switch. The CI run is fenced separately.
    return Assignment(task, entry["base"] + "/" + entry["topic"], "local", 1)


class Site:
    def __init__(self, path):
        self.path = path
        self.data = json.loads((path / "fixture.json").read_text(encoding="utf8"))
        self.host = Ledger(path / "ledger.db")

    def git(self, *args, data=None):
        return git(self.path, *args, data=data)

    def rollback(self):
        with transaction(self.path / "selection.db"):
            self.git("update-ref", POLICY, self.data["fixed"]["token"], self.data["ahead"]["token"])

    def finish(self, task, pause=lambda point: None):
        try:
            return self._finish(task, pause)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # Unknown outcome or lock conflict: next poll must reread the branch.
            return "held"

    def _finish(self, task, pause):
        ref = "refs/heads/" + task
        choices = [self.data[p] for p in (("ahead", "fixed") if task == "B" else ("independent",))]
        head = self.git("rev-parse", ref)
        for published in choices:
            if head == published["merge"]:
                return self._receive(order(task, published), pause)
        token = self.git("rev-parse", POLICY) if task == "B" else choices[0]["token"]
        entry = next((e for e in choices if e["token"] == token), None)
        if not entry:
            return "held"
        ticket = order(task, entry)
        pause("selected")
        state = self.host.check(task)
        if state.assignment != ticket:
            return "held"
        head = self.git("rev-parse", ref)
        if head == entry["base"] and state.state in ("unreceived", "running"):
            if state.state == "unreceived":
                if task == "B":
                    # Serialize only selection/start with the local rollback writer.
                    with transaction(self.path / "selection.db"):
                        if self.git("rev-parse", POLICY) != token:
                            return "held"
                        self.host.record(ticket, "started")
                else:
                    self.host.record(ticket, "started")
            if self.host.check(task).state != "running":
                return "held"
            pause("started")
            # Check the plan and publish in the same Git transaction, even after a long pause.
            guard = f"verify {POLICY} {token}\n" if task == "B" else ""
            # Running describes an earlier start, not permission to publish now.
            # Serialize the final grant read and Git CAS against ledger withdrawals.
            with transaction(self.host.path) as db:
                live, grant, facts = current(db, task)
                now = self.host._time(db)
                if (live != ticket or now is None or now >= grant["expires"]
                        or grant["gate"] != "ready" or grant["rejected"]
                        or set(facts) != {"started"}):
                    return "held"
                self.git("update-ref", "--stdin", data=guard +
                         f"verify refs/topics/{task} {entry['topic']}\n"
                         f"update {ref} {entry['merge']} {entry['base']}\n")
            pause("merged")
            head = self.git("rev-parse", ref)
        for published in choices:
            if head == published["merge"]:
                return self._receive(order(task, published), pause)
        return "held"

    def _receive(self, ticket, pause):
        task = ticket.operation
        state = self.host.check(task)
        if state.assignment != ticket:
            return "held"
        if state.state != "received":
            self.host.record(ticket, "received")
        state = self.host.check(task)
        if state.assignment != ticket or state.state != "received":
            return "held"
        pause("received")
        return "received"
