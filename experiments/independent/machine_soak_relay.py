"""Measure the isolated GUI relay trial with three local MCP sessions and no live models."""
import asyncio
from collections import Counter
from contextlib import AsyncExitStack, ExitStack, contextmanager
import ctypes as c
from functools import partial
import importlib.metadata
import json
from pathlib import Path
import sqlite3
import struct
import sys
from time import perf_counter_ns as tick
from types import SimpleNamespace
from unittest.mock import patch

ROW = struct.Struct("<QQQI")


def meter(destination, short):
    """Use the same transaction body. Only the trial's BEGIN policy is selectable."""
    from contention import short_begin
    import runtime

    class Timed(sqlite3.Connection):
        begin = acquired = None

        def execute(self, sql, *args):
            if sql != "BEGIN IMMEDIATE":
                return super().execute(sql, *args)
            if self.begin is None:
                self.begin = tick()
                self.retries = 0
            else:
                # A fresh attempt by runtime.lock_step on this connection.
                self.retries += 1
            if short:
                cursor, self.retries = short_begin(super(), 5)
            else:
                cursor = super().execute(sql, *args)
            self.acquired = tick()
            return cursor

        def __exit__(self, *exc):
            try:
                return super().__exit__(*exc)
            finally:
                if self.acquired is not None:
                    destination.write(ROW.pack(self.begin, self.acquired, tick(), self.retries))
                    self.begin = self.acquired = None

    def connect(*args, **kwargs):
        return sqlite3.connect(*args, **kwargs, factory=Timed)

    runtime.sqlite3 = SimpleNamespace(connect=connect, Row=sqlite3.Row, Error=sqlite3.Error,
                                      DatabaseError=sqlite3.DatabaseError)


@contextmanager
def trial_meter(destination, policy):
    """Select one policy for this isolated trial, preserving the unmodified default."""
    import runtime
    if policy not in ("standard", "short", "candidate"):
        raise ValueError("unknown trial policy")
    with ExitStack() as stack:
        stack.callback(setattr, runtime, "sqlite3", runtime.sqlite3)
        # The older experiment and the candidate must never wrap one another.
        meter(destination, policy == "short")
        if policy == "candidate":
            stack.enter_context(patch.object(runtime, "lock_step", partial(runtime.lock_step, short=True)))
        yield


def bind_cpus(count):
    kernel = c.WinDLL("kernel32", use_last_error=True)
    process = c.c_void_p(-1)
    allowed, system = c.c_size_t(), c.c_size_t()
    if not kernel.GetProcessAffinityMask(process, c.byref(allowed), c.byref(system)):
        raise c.WinError(c.get_last_error())
    bits = [1 << i for i in range(allowed.value.bit_length()) if allowed.value & 1 << i]
    if not 0 < count <= len(bits):
        raise ValueError("invalid CPU request")
    if not kernel.SetProcessAffinityMask(process, c.c_size_t(sum(bits[:count]))):
        raise c.WinError(c.get_last_error())


async def session(stack, root, source, policy):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
                                   args=["-I", "-B", __file__, str(root), str(source), policy, "serve"])
    streams = await stack.enter_async_context(stdio_client(params))
    client = await stack.enter_async_context(ClientSession(*streams))
    await client.initialize()
    assert {t.name for t in (await client.list_tools()).tools} == {
        "listen", "send", "view", "active", "ack", "start", "report", "receive", "received"}
    return client


async def burst(root, folder, policy, limits, jobs, *, controller=None):
    import gui_load as load
    from gui_journey import ACTORS, END, START, TASK, Peer, Policy, Reading, binding, candidate
    from runtime import baseline, transaction

    digest = baseline()
    host = load.host_for(folder)
    sessions = {}
    for actor, (_, family) in ACTORS.items():
        proposal = candidate(actor, TASK)
        window = proposal.needs[0].window
        cap = jobs * 3 * len(limits)
        host.ledger.configure(window, Policy(cap=cap, protect=True))
        host.ledger.observe(window, Reading(START, END, cap))
        sessions[actor] = host.bind(Peer(actor, 1), proposal.route, family, END)
        (folder / (actor + ".json")).write_text(json.dumps(binding(sessions[actor], [])), encoding="ascii")

    # Park the last pre-load result until the controller opens this block.
    original, ready = load.call, 0

    async def call(client, name, **kwargs):
        nonlocal ready
        result = await original(client, name, **kwargs)
        if name == "listen":
            ready += 1
            if ready % (len(ACTORS) * 2) == len(ACTORS):
                print(json.dumps(dict(ready=True, baseline=digest, sdk=importlib.metadata.version("mcp"))),
                      flush=True)
                if sys.stdin.readline().strip() != "run":
                    raise RuntimeError("observer disconnected")
        return result

    async with AsyncExitStack() as stack:
        if controller is None:
            stack.enter_context(patch.object(load, "call", call))
        clients = {a: await session(stack, root, folder / (a + ".json"), policy) for a in ACTORS}
        for i, limit in enumerate(limits):
            run = partial(load.block, folder, host, sessions, clients, i)
            if controller is not None:
                await controller(limit, run)
                continue
            span, durations = await run(limit, jobs)
            print(json.dumps(measure(folder, span, durations)), flush=True)
            if sys.stdin.readline().strip() != "next":
                raise RuntimeError("lost observer before next block")
    assert digest == baseline()
    total = jobs * len(limits)
    with transaction(host.path) as db:
        received = [json.loads(r[0]) for r in db.execute("SELECT data FROM gui_jobs")]
        assert len(received) == len({j["run"] for j in received}) == total
        assert all(j["phase"] == "received" for j in received)
        routes = Counter((j["source"], j["actor"]) for j in received)
        assert len(routes) == 6 and set(routes.values()) == {total//6}
    return dict(received=total, per_direction=total//6, replay_starts=0)


def measure(folder, span, durations):
    begin, end = span
    jobs = len(durations)
    log = [row for f in folder.glob("*.timing") for row in ROW.iter_unpack(f.read_bytes())
           if begin <= row[0] and row[2] <= end]
    # ack, view, start, report, confirm, receive, replay. Verify that no timing was lost.
    if len(log) != jobs * 7:
        raise RuntimeError(f"incomplete transaction sample ({len(log)} of {jobs * 7})")
    return dict(span=[begin, end], durations=durations, retries=sum(row[3] for row in log),
                db_ms=[(row[1] - row[0])/1e6 for row in log], held_ms=[(row[2] - row[1])/1e6 for row in log])


if __name__ == "__main__":
    if not __debug__ or sys.platform != "win32":
        raise RuntimeError("requires Windows with assertions enabled")
    root, source, policy, action = Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:5]
    sys.path[:0] = [str(root / "experiments/independent"), str(root / "unharness")]
    if action == "serve":
        from gui_stdio import attach, server
        with source.with_suffix(".timing").open("xb", buffering=0) as log, trial_meter(log, policy):
            server(attach(source)).run(transport="stdio")
    elif action == "host":
        cpus, jobs, *limits = map(int, sys.argv[5:])
        bind_cpus(cpus)
        with (source / "host.timing").open("xb", buffering=0) as log, trial_meter(log, policy):
            print(json.dumps(asyncio.run(burst(root, source, policy, limits, jobs))), flush=True)
    else:
        raise ValueError("unknown trial action")
