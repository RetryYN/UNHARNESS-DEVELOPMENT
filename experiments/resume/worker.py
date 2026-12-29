"""Run in an isolated interpreter. Only the graph variant imports the temporary packages."""
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import TypedDict


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise PermissionError("offline trial")


sys.addaudithook(offline)
request = json.load(sys.stdin)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture as base

a = base.Assignment(**request["assignment"])
host = base.connect(Path(request["path"]))
until = request["until"]
crash = request["crash"]
log = host.path.with_suffix(".steps")


def record(name):
    with log.open("a", encoding="utf8") as stream:
        print(name, file=stream)


# Observe both drivers at the same host boundary.
for method in ("issue", "reserve", "recover", "prepare", "check", "receive"):
    def observe(*args, name=method, call=getattr(host, method), **kwargs):
        record(name)
        return call(*args, **kwargs)
    setattr(host, method, observe)


class State(TypedDict, total=False):
    operation: str
    order: dict
    result: dict


def candidate():
    sys.path.insert(0, request["deps"])
    from langgraph.graph import StateGraph, START, END
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command, interrupt

    def stage(name):
        if crash == name:
            os._exit(71)

    def issue(state):
        host.issue(a, until)
        stage("issue")
        return {}

    def reserve(state):
        if host.reserve(a.operation) != a:
            raise ValueError("assignment changed")
        stage("reserve")
        return {}

    def recover(state):
        host.recover(a)
        stage("recover")
        return {}

    def publish(state):
        if crash == "decision":
            host.node(a, "prepare", expires=until)
            stage("decision")
        order = host.prepare(a)
        stage("publish")
        return {"order": order}

    def check(state):
        if not host.check(a.operation) and host.receipt(a.operation) is None:
            raise ValueError("not ready")
        stage("check")
        return {}

    def deliver(state):
        if request["pause"]:
            interrupt("continue")
        if crash == "precommit":
            host.bridge = host.bridge.with_name("interrupt.ts")
        result = host.receive(a, state["order"])
        stage("committed")
        return {"result": result}

    graph = StateGraph(State)
    previous = START
    for step in (issue, reserve, recover, publish, check, deliver):
        graph.add_node(step.__name__, step)
        graph.add_edge(previous, step.__name__)
        previous = step.__name__
    graph.add_edge(previous, END)
    key = json.dumps(request["assignment"], sort_keys=True)
    config = {"configurable": {"thread_id": key}}
    with SqliteSaver.from_conn_string(str(host.path.with_suffix(".graph"))) as saver:
        app = graph.compile(checkpointer=saver)
        data = {"operation": a.operation}
        if request["resume"]:
            if not saver.get_tuple(config):
                raise RuntimeError("missing checkpoint")
            data = Command(resume=True) if request["pause"] else None
        result = app.invoke(data, config, durability="sync")
        if result.get("__interrupt__"):
            return {"state": "paused"}
        return result["result"]


try:
    outcome = (candidate() if request["deps"] else base.run(host, a, until, crash))
except subprocess.CalledProcessError as error:
    if crash == "precommit" and error.returncode == 71:
        os._exit(71)
    raise
except ValueError as error:
    if str(error) not in ("not ready", "stale or conflicting assignment", "recovery refused"):
        raise
    outcome = {"state": "held", "reason": str(error)}
print(json.dumps(outcome))
