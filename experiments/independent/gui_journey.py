"""Exercise three local MCP sessions. The assistants and their usage reports are synthetic."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "unharness"))
from allowance import Ledger, Policy, Reading
from gui_relay import Peer, Supervisor, Transfer
from gui_stdio import binding
from placement import ReviewPlan
from runtime import now_ms, transaction
from test_gui_relay import ACTORS, BRIEF as TEMPLATE, TASK, candidate as synthetic, task_for

START = now_ms()
END = START + 300_000
BRIEF = replace(TEMPLATE, deadline=END)


def candidate(actor, task):
    proposal = synthetic(actor, task)
    need, = proposal.needs
    return replace(proposal, approved_until=END,
                   needs=(replace(need, window=replace(need.window, start=START, end=END)),),
                   proof=replace(proposal.proof, judged_at=START, expires_at=END))


def host_for(folder):
    def verify(job):
        if "stop" in job:
            preserved = folder / "preserved.json"
            if sha256(preserved.read_bytes()).hexdigest() != job["stop"]["checkpoint"]:
                return False
        return job["target"] == (folder / (job["operation"] + ".target")).read_text(encoding="ascii")
    return Supervisor(Ledger(folder / "local.db"), TASK.tenant, TASK.contract, TASK.project,
                      verify=verify)


def audit(job, reports):
    """Compare independently collected run IDs, actors, machine and review evidence in review.ts."""
    current = reports["current"]
    run = dict(revision=job["target"], runId=job["run"], workerId=job["actor"],
               controlEpoch=job["epoch"], assignmentEpoch=job["generation"])
    args = dict(current=current, run=run,
                machine=dict(**run, state="completed", checks=reports["checks"]),
                independent=dict(**run, priorVerdictsHidden=True, actorId=job["actor"],
                                 family=job["family"], result=job["report"], evidenceId=job["submission"]),
                contributors=dict(**run, complete=True, writers=[dict(actorId=a, family=f)
                                                                 for a, f in job["writers"]]))
    result = evaluate("assessReview", args)
    if result["reason"] != "reviewed" or result["verdict"] != job["report"]:
        raise ValueError(result)
    return result["verdict"]


def evaluate(fn, data):
    program = """import {readFileSync} from 'node:fs';
        import {reviewRevision, assessReview} from './unharness/review.ts';
        const input=JSON.parse(readFileSync(0, 'utf8'));
        console.log(JSON.stringify(process.argv[1]==='assessReview'?assessReview(input):reviewRevision(input)));"""
    out = subprocess.check_output(["node", "--input-type=module", "-e", program, fn],
                                  input=json.dumps(data).encode(), cwd=ROOT, timeout=15)
    return json.loads(out)


def check(file, request=BRIEF.request):
    digest = sha256(file.read_bytes()).hexdigest()
    current = dict(tenantId=TASK.tenant, projectId=TASK.project, contractId=TASK.contract,
                   requestId=request, operation="check", inputDigest=digest, policyDigest="a"*64,
                   packDigest="b"*64, allowedDiffDigest="c"*64, scopeDigest="d"*64,
                   repositories=[dict(name="example/app", base="1"*64, head=digest, mergeTree=digest)],
                   contracts=[dict(owner="example/app", path="spec.json", digest="e"*64)],
                   requiredChecks=["parse"])
    value = json.loads(file.read_bytes())
    return dict(current=current, checks=[dict(name="parse", result="pass", evidenceId="parse-"+digest)],
                observed="pass" if value.get("retry") is False else "fail")


async def call(client, name, **kwargs):
    result = await client.call_tool(name, kwargs)
    if result.isError:
        raise RuntimeError(str(result.content))
    return result.structuredContent


async def client(stack, actor, folder):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
                                   args=["-B", str(ROOT / "unharness/gui_stdio.py"),
                                         str(folder / (actor + ".json"))])
    streams = await stack.enter_async_context(stdio_client(params))
    connection = await stack.enter_async_context(ClientSession(*streams))
    await connection.initialize()
    assert {t.name for t in (await connection.list_tools()).tools} == {
        "listen", "send", "view", "active", "ack", "start", "report", "receive", "received"}
    return connection


async def partial_run(folder, peer, ids, actor, host, base):
    """Terminate only this experiment's isolated editor, after a real write and before completion."""
    file = folder / "partial.json"
    program = """import pathlib, sys
pathlib.Path(sys.argv[1]).write_bytes(b'{"entries":["first"],"retry":true}')
print("written", flush=True)
sys.stdin.buffer.read()
"""
    editor = await asyncio.create_subprocess_exec(sys.executable, "-I", "-B", "-c", program, str(file),
                                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert (await asyncio.wait_for(editor.stdout.readline(), 10)).rstrip(b"\r\n") == b"written"
        digest = sha256(file.read_bytes()).hexdigest()
        await call(peer, "report", **ids, kind="progress", evidence=digest)
        receipt = dict(**ids, target=base, observed=(actor, ACTORS[actor][1]), reason="limit",
                       evidence="observed-exit", checkpoint=digest, remaining="second", contributors=(),
                       actuals={candidate(actor, TASK).needs[0].window: 1}, children_terminated=True)
        assert editor.returncode is None
        try:
            host.record_stop(**receipt, terminated=False, edits_saved=False)
        except ValueError:
            assert host.status(ids["operation"])["windows"][0]["actual"] is None
        else:
            raise AssertionError("premature settlement")
    finally:
        if editor.returncode is None:
            editor.terminate()
        await asyncio.wait_for(editor.wait(), 10)
        editor.stdin.close()
    assert editor.returncode != 0
    snapshot = folder / "preserved.json"
    snapshot.write_bytes(file.read_bytes())
    assert host.record_stop(**receipt, terminated=editor.returncode is not None,
                            edits_saved=sha256(snapshot.read_bytes()).hexdigest() == digest) == "stopped"
    late = await peer.call_tool("report", dict(**ids, kind="done", evidence="late"))
    assert late.isError
    return digest


async def trial(folder):
    host = host_for(folder)
    sessions = {}

    def publish(actor, jobs):
        # Private host-owned directory, replace this actor's complete allowlist atomically.
        staging = folder / (actor + ".new")
        staging.write_text(json.dumps(binding(sessions[actor], jobs)), encoding="ascii")
        staging.replace(folder / (actor + ".json"))

    for actor, (_, family) in ACTORS.items():
        c = candidate(actor, TASK)
        w = c.needs[0].window
        host.ledger.configure(w, Policy(cap=30, protect=True))
        host.ledger.observe(w, Reading(START, END, 30))
        sessions[actor] = host.bind(Peer(actor, 1), c.route, family, END)
        publish(actor, [])
    trace = []
    async with AsyncExitStack() as stack:
        peers = {a: await client(stack, a, folder) for a in ACTORS}

        async def offer(task, brief, choices, **kwargs):
            (folder / (task.operation + ".target")).write_text(task.target, encoding="ascii")
            placed = host.schedule(source, brief, task, choices, defer=True, **kwargs)
            if placed["state"] != "reserved":
                raise AssertionError(placed)
            grant = [(task.operation, placed["generation"])]
            publish(source.actor, grant)
            notice = await call(peers[source.actor], "send", operation=task.operation,
                                generation=placed["generation"])
            assert notice["phase"] == "offered"
            publish(placed["actor"], grant)
            return placed["actor"], placed["generation"]

        async def begin(task, actor, generation):
            ui = peers[actor]
            notice, = [n for n in (await call(ui, "listen"))["notices"]
                       if n["kind"] == "request" and n["operation"] == task.operation]
            ids = dict(operation=task.operation, generation=generation)
            view = await call(ui, "view", **ids)
            assert view["target"] == task.target
            denied = await ui.call_tool("ack", {"seq": notice["seq"], "actor": "impostor"})
            assert denied.isError
            await call(ui, "ack", seq=notice["seq"])
            claim = dict(**ids, question=view["brief"]["question"], target=task.target)
            once = await call(ui, "start", **claim)
            assert once["start"] and not (await call(ui, "start", **claim))["start"]
            return dict(**ids, run=once["run"])

        async def finish(actor, ids, kind, evidence, reports=None):
            ui = peers[actor]
            await call(ui, "report", **ids, kind=kind, evidence=evidence)
            job = host.status(ids["operation"])
            assert job["phase"] == "submitted"
            decision = audit(job, reports) if reports else "done"
            w = candidate(actor, TASK).needs[0].window
            host.confirm(**ids, target=job["target"], evidence=evidence, actuals={w: 2},
                         decision=decision, observed=(actor, ACTORS[actor][1]), blind=True,
                         contributors=tuple(tuple(p) for p in job["writers"]))
            ack = await call(peers[source.actor], "receive", **ids, evidence=evidence)
            assert ack["decision"] == decision
            notice, = (await call(ui, "listen"))["notices"]
            assert notice["kind"] == "received" and notice["operation"] == ids["operation"]
            await call(ui, "ack", seq=notice["seq"])
            trace.append((ids["operation"], ids["generation"], actor, decision))
            return decision

        for i, (sender, recipient) in enumerate(permutations(ACTORS, 2)):
            source = Peer(sender, 1)
            ping = task_for(f"ping-{i}")
            # A transport probe is its own request. A shared request would make
            # every participant an author of the later implementation.
            probe = replace(BRIEF, request=ping.operation, remaining=ping.operation)
            actor, gen = await offer(ping, probe, [candidate(recipient, ping)])
            ids = await begin(ping, actor, gen)
            await finish(actor, ids, "done", "ack-"+ping.operation)
        assert len(trace) == 6
        directions = len(trace)
        trace.clear()
        source = Peer("codex", 1)
        # The old assignee hits a confirmed limit before starting. It cannot revive the old request.
        research = task_for("read")
        dest, _ = await offer(research, BRIEF, [candidate("ag", research)])
        old = (await call(peers[dest], "listen"))["notices"][0]
        ag_window = candidate("ag", research).needs[0].window
        host.ledger.observe(ag_window, Reading(now_ms(), END, 0, blocked=True))
        actor, gen = await offer(research, BRIEF, [candidate("claude", research)],
                           switch=Transfer(1, "limit", "unstarted", "remaining-2"))
        late = await peers[dest].call_tool("ack", {"seq": old["seq"]})
        assert late.isError and (actor, gen) == ("claude", 2)
        args = await begin(research, actor, gen)
        await finish(actor, args, "done", "requirements")
        host.ledger.observe(ag_window, Reading(now_ms(), END, 30))
        previous = research.operation
        authors = (("claude", "claude"),)
        file = folder / "policy.json"
        file.write_bytes(b"{}")
        # A real isolated file change, a machine parse and a separate semantic observation.
        for i in (1, 2):
            work = task_for("edit"+str(i), "implementation", sha256(file.read_bytes()).hexdigest())
            estimate = task_for("review"+str(i), "review", work.target)
            plan = ReviewPlan(estimate, (candidate("ag", estimate),), {}, authors)
            waiting = asyncio.create_task(call(peers["claude"], "listen", seconds=5))
            await asyncio.sleep(0.1)
            actor, gen = await offer(work, replace(BRIEF, previous=previous),
                               [candidate(a, work) for a in ("ag", "claude")], review_plan=plan)
            assert actor == "claude" and (await waiting)["notices"][0]["operation"] == work.operation
            ids = await begin(work, actor, gen)
            file.write_text(json.dumps({"retry": i == 1}), encoding="ascii")
            proof = sha256(file.read_bytes()).hexdigest()
            await finish(actor, ids, "done", proof)
            reports = check(file)
            review = replace(estimate, target=evaluate("reviewRevision", reports["current"]))
            reviewer, gen = await offer(review, replace(BRIEF, previous=work.operation, evidence=(proof,)),
                                  [candidate(a, review) for a in ("ag", "claude")], contributors=authors)
            assert reviewer == "ag"
            ids = await begin(review, reviewer, gen)
            assert check(file) == reports
            decision = await finish(reviewer, ids, reports["observed"], "audit-"+proof, reports)
            assert decision == ("fail" if i == 1 else "pass")
            previous = review.operation
        with transaction(host.path) as db:
            count, usage = db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()
            assert count == 12 and usage == 22
        assert not (await call(peers["codex"], "active"))["jobs"]
        result = dict(mode="synthetic-assistants/real-stdio", trace=list(trace), bookings=count,
                      simulated_usage=usage, directions=directions, runs=directions + len(trace))

        # Separate trial: a confirmed stop after a write, a host restart, then only the unstarted tail.
        card = replace(BRIEF, request="partial", remaining="both")
        initial = task_for("first-part", "implementation", "empty")
        estimate = task_for("tail-check", "review", initial.target)
        plan = ReviewPlan(estimate, (candidate("codex", estimate),), {}, ())
        first, gen = await offer(initial, card, [candidate("ag", initial)], review_plan=plan)
        ids = await begin(initial, first, gen)
        host.ledger.observe(ag_window, Reading(now_ms(), END, 0, blocked=True))
        checkpoint = await partial_run(folder, peers[first], ids, first, host, initial.target)
        host.revoke(sessions[first].peer)
        host = host_for(folder)
        notice, = (await call(peers[source.actor], "listen"))["notices"]
        assert notice["kind"] == "handoff"
        await call(peers[source.actor], "ack", seq=notice["seq"])
        old = await call(peers[source.actor], "view", operation=initial.operation, generation=gen)
        assert old["windows"][0]["actual"] == 1 and old["stop"]["checkpoint"] == checkpoint
        tail = task_for("second-part", "implementation", checkpoint)
        estimate = replace(estimate, target=checkpoint)
        earlier = ((first, ACTORS[first][1]),)
        plan = ReviewPlan(estimate, (candidate("codex", estimate),), {}, earlier)
        second, gen = await offer(tail, replace(card, previous=initial.operation, remaining=old["stop"]["remaining"]),
                                  [candidate(a, tail) for a in ACTORS], review_plan=plan)
        assert second == "claude"
        ids = await begin(tail, second, gen)
        snapshot = (folder / "preserved.json").read_bytes()
        assert sha256(snapshot).hexdigest() == checkpoint
        value = json.loads(snapshot)
        value["entries"].append("second")
        value["retry"] = False
        saved = folder / "finished.json"
        saved.write_text(json.dumps(value), encoding="ascii")
        proof = sha256(saved.read_bytes()).hexdigest()
        await finish(second, ids, "done", proof)
        source = sessions[second].peer
        reports = check(saved, card.request)
        assert json.loads(saved.read_bytes())["entries"] == ["first", "second"]
        review = replace(estimate, target=evaluate("reviewRevision", reports["current"]))
        authors = earlier + ((second, ACTORS[second][1]),)
        reviewer, gen = await offer(review, replace(card, previous=tail.operation, evidence=(proof,)),
                                    [candidate(a, review) for a in ACTORS], contributors=authors)
        assert reviewer == "codex"
        ids = await begin(review, reviewer, gen)
        assert await finish(reviewer, ids, "pass", "audit-"+proof, reports) == "pass"
        assert host.status(initial.operation)["successor"] == tail.operation
        with transaction(host.path) as db:
            totals = db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()
            assert totals[:] == (count + 3, usage + 5)
        result["after_stop"] = dict(editor_exited=True, late_rejected=True, entries=value["entries"],
                                    first=first, successor=second, reviewer=reviewer, additional_bookings=3,
                                    additional_simulated_usage=5)
        return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("do not disable the experiment checks")
    with TemporaryDirectory(prefix="unharness-journey-") as temp:
        print(json.dumps(asyncio.run(trial(Path(temp)))))
