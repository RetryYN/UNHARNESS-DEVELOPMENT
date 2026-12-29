"""Deterministic fluid experiment for many senders and one manager.

A tick is one second. All traffic is in MB. Link capacities are per direction.
Shortest-hop routes use link declaration order for ties. At each tick, senders
enqueue first, then each active egress serves its FIFO once in descending
distance order (node ID breaks ties). This approximates zero propagation delay.
A node has one next hop to the sink, so its egress queue stays at the node
across reroutes. The manager has its own service limit. At each queue only the
residual after service uses buffer space. Tail overflow is lost, never retried.
"""
from collections import defaultdict, deque
from fractions import Fraction
from math import isfinite
from sys import float_info
from typing import NamedTuple


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _name(value):
    _require(isinstance(value, str) and value.strip() == value and value, "invalid identifier")
    return value


def _amount(value, field, *, positive=False):
    _require(type(value) in (int, float) and 0 <= value <= float_info.max
             and (not positive or value > 0), f"invalid {field}")
    # Interpret input as decimal MB. All queue and accounting operations are exact.
    return Fraction(str(value))


def _number(value):
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("flow result out of numeric range") from exc
    _require(isfinite(result), "flow result out of numeric range")
    return result


def _inputs(model, scenario):
    _require(isinstance(model, dict) and isinstance(scenario, dict), "expected model and scenario")
    sink = _name(model.get("sink"))
    service = _amount(model.get("service"), "service", positive=True)
    buffer = _amount(model.get("buffer"), "buffer")
    seconds = model.get("seconds")
    _require(type(seconds) is int and seconds > 0, "invalid seconds")
    start, end = scenario.get("start", 0), scenario.get("end", seconds)
    switch = scenario.get("switch", 0)
    _require(all(type(x) is int for x in (start, end, switch)) and
             0 <= start <= end <= seconds and switch >= 0, "invalid event window")
    scope = scenario.get("switch_scope", "affected")
    _require(scope in ("all", "affected"), "invalid switch_scope")

    links, domains, nodes = {}, defaultdict(set), set()
    rows = model.get("links")
    _require(isinstance(rows, list) and rows, "missing links")
    for row in rows:
        _require(isinstance(row, dict), "invalid link")
        key, a, b = (_name(row.get(k)) for k in ("id", "a", "b"))
        _require(a != b and key not in links, f"self-loop or duplicate link {key}")
        links[key] = (a, b, _amount(row.get("capacity"), key, positive=True))
        nodes.update((a, b))
        if "domain" in row:
            domains[_name(row["domain"])].add(key)
    _require(sink in nodes, f"unknown sink {sink}")

    def selection(field, known):
        values = scenario.get(field, [])
        _require(isinstance(values, list) and all(_name(v) in known for v in values)
                 and len(values) == len(set(values)), f"unknown or duplicate {field}")
        return set(values)

    failed = selection("fail", links)
    for domain in selection("domains", domains):
        failed.update(domains[domain])
    _require(not failed or start < end, "empty failure window")
    profiles = model.get("sources")
    _require(isinstance(profiles, dict) and profiles, "missing sources")
    sources = {}
    for key, profile in profiles.items():
        _require(key in nodes and key != sink and isinstance(profile, list) and profile,
                 f"invalid source {key}")
        sources[key] = [_amount(v, key) for v in profile]
    return sink, service, buffer, seconds, start, end, switch, scope, links, failed, nodes, sources


class _Plan(NamedTuple):
    order: list
    egress: dict
    paths: dict
    edges: dict


def _plan(sink, links, failed, nodes, sources):
    adjacency = defaultdict(list)
    for key, (a, b, capacity) in links.items():
        if key not in failed:
            adjacency[a].append((b, key, capacity))
            adjacency[b].append((a, key, capacity))
    distance = {sink: 0}
    todo = deque([sink])
    while todo:
        node = todo.popleft()
        for peer, _, _ in adjacency[node]:
            if peer not in distance:
                distance[peer] = distance[node] + 1
                todo.append(peer)
    order = sorted(nodes, key=lambda n: (-distance.get(n, -1), n))
    egress, paths, edges = {}, {sink: [sink]}, {sink: []}
    for node in reversed(order):
        if node == sink:
            continue
        if node not in distance:
            paths[node], edges[node] = [], []
            continue
        hop = next(h for h in adjacency[node] if distance.get(h[0]) == distance[node] - 1)
        egress[node] = hop
        paths[node] = [node, *paths[hop[0]]]
        edges[node] = [hop[1], *edges[hop[0]]]
    return _Plan(order, egress, {n: paths[n] for n in sources}, edges)


class _Queue:
    def __init__(self):
        self.chunks = deque()
        self.pending = self.peak = self.dropped = 0

    def push(self, born, amount):
        if amount:
            self.chunks.append((born, amount))
            self.pending += amount

    def serve(self, capacity, buffer, receive):
        while self.chunks and capacity:
            born, amount = self.chunks.popleft()
            take = min(capacity, amount)
            if amount > take:
                self.chunks.appendleft((born, amount - take))
            self.pending -= take
            capacity -= take
            receive(born, take)
        while self.pending > buffer:
            born, amount = self.chunks.pop()
            excess = min(amount, self.pending - buffer)
            if amount > excess:
                self.chunks.append((born, amount - excess))
            self.pending -= excess
            self.dropped += excess
        self.peak = max(self.peak, self.pending)


def simulate(model, scenario, *, on_delivery=None):
    """Run a periodic workload. Failures span [start,end), then recover instantly.

    Optional on_delivery(source, born, delivered, amount) observes processed
    chunks without changing capacity, queue order or the accounting window.
    During the first switch seconds of the event, changed routes pause. With
    switch_scope='all' every non-manager egress pauses instead. Isolated nodes
    wait in place. Timeline point t records cumulative values after tick t.
    """
    (sink, service, buffer, seconds, start, end, switch, scope,
     links, failed, nodes, sources) = _inputs(model, scenario)
    normal = _plan(sink, links, set(), nodes, sources)
    outage = _plan(sink, links, failed, nodes, sources)
    paused = {n for n in nodes if n != sink and (scope == "all" or normal.edges[n] != outage.edges[n])}
    queues = {n: _Queue() for n in sorted(nodes)}
    total = delivered = peak = max_wait = 0
    timeline = []

    def deliver(born, amount):
        nonlocal delivered, max_wait
        if on_delivery is not None:
            born, source = born
            on_delivery(source, born, t, amount)
        delivered += amount
        max_wait = max(max_wait, t - born)

    for t in range(seconds):
        active = bool(failed) and start <= t < end
        switching = active and t < start + switch
        plan = outage if active else normal
        for n, profile in sources.items():
            amount = profile[t % len(profile)]
            total += amount
            queues[n].push(t if on_delivery is None else (t, n), amount)
        for node in plan.order:
            if node == sink:
                queues[node].serve(service, buffer, deliver)
            elif node not in plan.egress or (switching and node in paused):
                queues[node].serve(0, buffer, None)
            else:
                peer, _, rate = plan.egress[node]
                queues[node].serve(rate, buffer, queues[peer].push)
        pending = sum(q.pending for q in queues.values())
        dropped = sum(q.dropped for q in queues.values())
        if total != delivered + dropped + pending:
            raise ArithmeticError(f"mass imbalance at {t}")
        peak = max(peak, pending)
        state = ("switching" if switching else "fault" if active else
                 "restored" if failed and t >= end else "normal")
        timeline.append({"t": t, "state": state, "total": _number(total),
                         "delivered": _number(delivered), "dropped": _number(dropped),
                         "pending": _number(pending)})

    return {**{k: timeline[-1][k] for k in ("total", "delivered", "dropped", "pending")},
            "peak": _number(peak), "max_delivered_wait_s": max_wait if delivered else None,
            "failed": sorted(failed), "normal_paths": normal.paths, "paths": outage.paths,
            "path_edges": {n: outage.edges[n] for n in sources},
            "isolated": sorted(n for n in sources if not outage.paths[n]),
            "switching": sorted(paused.intersection(sources)) if failed and switch else [],
            "queues": {n: {"peak": _number(q.peak), "dropped": _number(q.dropped),
                           "pending": _number(q.pending)} for n, q in queues.items()},
            "timeline": timeline}
