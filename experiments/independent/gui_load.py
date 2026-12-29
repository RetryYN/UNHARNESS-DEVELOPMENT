"""Concurrent GUI requests on three real MCP pipes, with synthetic actors and quota windows."""
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
from dataclasses import replace
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns as tick

from gui_journey import ACTORS, BRIEF, END, START, TASK, Peer, Policy, Reading, binding, call, candidate
from gui_journey import client, host_for, task_for, transaction
from machine_soak import LIMITS, PERIOD, host_stats, observe
from runtime import baseline
from soak import stats


async def block(folder, host, sessions, clients, block_id, limit, jobs):
    # Pre-bind one batch before opening admission. No editor configuration or live account is used.
    grants = {a: [] for a in ACTORS}
    work = {}
    for i, (sender, dest) in enumerate(list(permutations(ACTORS, 2)) * (jobs // 6)):
        op = f"trial-{block_id}-{i}"
        task = task_for(op)
        (folder / (op + ".target")).write_text(task.target, encoding="ascii")
        result = host.schedule(sessions[sender].peer, replace(BRIEF, remaining=op),
                               task, [candidate(dest, task)])
        assert result["state"] == "reserved" and result["actor"] == dest
        for a in (sender, dest):
            grants[a].append((op, 1))
        work[op] = sender, dest
    for a in ACTORS:
        temp = folder / (a + ".new")
        temp.write_text(json.dumps(binding(sessions[a], grants[a])), encoding="ascii")
        temp.replace(folder / (a + ".json"))
    batches = await asyncio.gather(*(call(c, "listen") for c in clients.values()))
    notices = {m["operation"]: m for b in batches for m in b["notices"] if m["kind"] == "request"}
    assert notices.keys() == work.keys()
    queue = asyncio.Semaphore(limit)
    inflight = peak = 0

    async def execute(op):
        nonlocal inflight, peak
        sender, dest = work[op]
        peer = clients[dest]
        async with queue:
            entered = tick()
            inflight += 1
            peak = max(peak, inflight)
            ids = dict(operation=op, generation=1)
            assert notices[op]["sender"] == sender
            await call(peer, "ack", seq=notices[op]["seq"])
            item = await call(peer, "view", **ids)
            assert item["phase"] == "acknowledged" and item["brief"]["remaining"] == op
            claim = dict(**ids, target=item["target"], question=item["brief"]["question"])
            started = await call(peer, "start", **claim)
            assert started["start"]
            receipt = dict(**ids, run=started["run"], evidence="proof-" + op)
            await call(peer, "report", **receipt, kind="done")
            w = candidate(dest, TASK).needs[0].window
            await asyncio.to_thread(host.confirm, **receipt, observed=(dest, ACTORS[dest][1]),
                                    actuals={w: 2}, target=item["target"], decision="done")
            assert (await call(clients[sender], "receive", **receipt))["decision"] == "done"
            replay = await call(peer, "start", **claim)
            assert not replay["start"] and replay["run"] == started["run"]
            inflight -= 1
            return entered, tick(), started["run"]

    begin = tick()
    tasks = [asyncio.create_task(execute(op)) for op in work]
    try:
        rows = await asyncio.wait_for(asyncio.gather(*tasks), 45)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    end = max(t for _, t, _ in rows)
    assert peak == limit and len({run for _, _, run in rows}) == jobs
    batches = await asyncio.gather(*(call(c, "listen") for c in clients.values()))
    received = [m for b in batches for m in b["notices"]]
    assert all(m["kind"] == "received" and m["item"] == "proof-" + m["operation"] for m in received)
    assert Counter(m["operation"] for m in received) == Counter(work.keys())
    with transaction(host.path) as db:
        book = db.execute("SELECT count(*), sum(actual), count(settled) FROM portions").fetchone()
        count = (block_id + 1) * jobs
        assert book[:] == (count, count * 2, count)
    return (begin, end), [((a-begin)/1e6, (b-a)/1e6, (b-begin)/1e6) for a, b, _ in rows]


async def trial(folder, jobs=36, rounds=3):
    assert jobs >= max(LIMITS) and jobs % 6 == 0 and rounds > 0
    digest = baseline()
    host = host_for(folder)
    results = {n: [] for n in LIMITS}
    order = [LIMITS[(i+j) % len(LIMITS)] for i in range(rounds) for j in range(len(LIMITS))]
    sessions = {}
    cap = len(order) * jobs * 3
    for a, (_, family) in ACTORS.items():
        proposal = candidate(a, TASK)
        w = proposal.needs[0].window
        host.ledger.configure(w, Policy(cap=cap, protect=True))
        host.ledger.observe(w, Reading(START, END, cap))
        sessions[a] = host.bind(Peer(a, 1), proposal.route, family, END)
        (folder / (a + ".json")).write_text(json.dumps(binding(sessions[a], [])), encoding="ascii")
    async with AsyncExitStack() as stack:
        clients = {a: await client(stack, a, folder) for a in ACTORS}
        with ThreadPoolExecutor(1) as pool:
            stop = Event()
            capture = pool.submit(observe, stop)
            try:
                for i, limit in enumerate(order):
                    results[limit].append(await block(folder, host, sessions, clients, i, limit, jobs))
            finally:
                stop.set()
            memory, samples = capture.result()
    assert digest == baseline()
    with transaction(host.path) as db:
        jobs_in_db = [json.loads(r[0]) for r in db.execute("SELECT data FROM gui_jobs")]
        assert len(jobs_in_db) == len({j["run"] for j in jobs_in_db}) == jobs * len(order)
        assert all(j["phase"] == "received" for j in jobs_in_db)
        routes = Counter((j["source"], j["actor"]) for j in jobs_in_db)
        assert len(routes) == 6 and len(set(routes.values())) == 1
    report = {}
    for limit, batches in results.items():
        spans = [span for span, _ in batches]
        elapsed = sum(b-a for a, b in spans) / 1e9
        rows = [row for _, group in batches for row in group]
        queue, service, total = zip(*rows)
        report[limit] = dict(jobs=len(rows), jobs_per_second=round(len(rows)/elapsed, 2),
                             rates=[round(jobs*1e9/(b-a), 2) for a, b in spans],
                             queue_ms=stats(queue), service_ms=stats(service), total_ms=stats(total),
                             host=host_stats(samples, spans))
    return dict(mode="synthetic-assistants/real-stdio", baseline=digest, order=order,
                per_direction=next(iter(routes.values())), checks=len(jobs_in_db), replay_starts=0,
                sample_period_ms=PERIOD//1_000_000, memory_mib=memory,
                runner_sha256_lf=sha256(Path(__file__).read_text(encoding="utf8").encode()).hexdigest(),
                measurements=report)


if __name__ == "__main__":
    if not __debug__ or sys.platform != "win32":
        raise RuntimeError("requires Windows counters and active assertions")
    with TemporaryDirectory(prefix="unharness-gui-load-") as tmp:
        print(json.dumps(asyncio.run(trial(Path(tmp))), indent=2))
