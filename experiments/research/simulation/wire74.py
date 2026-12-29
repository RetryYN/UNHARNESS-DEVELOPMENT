"""整数MBを論理秒で再生する。各ホップで1 MBを8バイトのID 1通として
メモリ内の方向別キューで渡す。実回線の帯域や遅延は測定しない。
"""

from collections import defaultdict, deque
from contextlib import ExitStack, closing
import sqlite3


def _routes(model, blocked):
    """送信点ごとにリンク記載順で幅優先探索。切替判定には全区間を残す。"""
    graph = defaultdict(list)
    for link in model["links"]:
        a, b, key = link["a"], link["b"], link["id"]
        if key not in blocked:
            graph[a].append((key, b))
            graph[b].append((key, a))

    def path(start):
        todo = deque([(start, ())])
        seen = {start}
        while todo:
            node, prefix = todo.popleft()
            if node == model["sink"]:
                return prefix
            for key, dest in graph[node]:
                if dest not in seen:
                    seen.add(dest)
                    todo.append((dest, prefix + ((key, dest),)))
        return ()

    nodes = set(model["sources"]) | set(graph)
    return {node: path(node) for node in nodes - {model["sink"]}}



def _channels(links):
    return {(link["id"], side): deque()
            for link in links for side in (link["a"], link["b"])}


def _transfer(pair, uid):
    pair.append(uid.to_bytes(8, "big"))
    packet = pair.popleft()
    if len(packet) != 8:
        raise ValueError("invalid message size")
    return int.from_bytes(packet, "big")


def _counts(db, peak, hops):
    total, = db.execute("SELECT count(*) FROM issued").fetchone()
    count, unique = db.execute("SELECT count(*), count(DISTINCT id) FROM outcome").fetchone()
    result = dict(total=total, delivered=0, pending=0, dropped=0, peak=peak,
                  duplicates=count - unique, missing=total - unique, hop_packets=hops,
                  max_delivered_wait_s=None)
    for state, n, wait in db.execute("""
        SELECT state, count(*), max(at_s - born_s)
        FROM outcome JOIN issued USING (id) GROUP BY state
    """):
        result[state] = n
        if state == "delivered":
            result["max_delivered_wait_s"] = wait
    result["relay10_at"], = db.execute("""
        SELECT min(at_s) FROM outcome WHERE state='delivered'
          AND id = (SELECT min(id) FROM issued WHERE source='relay' AND born_s=10)
    """).fetchone()
    return result


def observe(model, scenario):
    """期限までの処理済み・廃棄・待機を発生台帳と照合する。"""
    seconds, limit, service = model["seconds"], model["buffer"], model["service"]
    start, end = scenario.get("start", 0), scenario.get("end", seconds)
    switch = scenario.get("switch", 0)
    capacities = {link["id"]: link["capacity"] for link in model["links"]}
    profiles = model["sources"]
    numbers = [seconds, limit, service, start, end, switch, *capacities.values()]
    for profile in profiles.values():
        if not profile:
            raise ValueError("empty source profile")
        numbers.extend(profile)
    if any(type(n) is not int or n < 0 for n in numbers):
        raise ValueError("expected nonnegative integer MB and seconds")

    blocked = set(scenario.get("fail", []))
    blocked.update(link["id"] for link in model["links"]
                   if link.get("domain") in scenario.get("domains", []))
    normal = _routes(model, set())
    fault = _routes(model, blocked)
    sink = model["sink"]
    queues = {node: deque() for node in [*normal, sink]}
    peak = hops = sink_dropped = 0
    with ExitStack() as stack:
        channels = _channels(model["links"])
        db = stack.enter_context(closing(sqlite3.connect(":memory:")))
        db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE issued(id INTEGER PRIMARY KEY, source TEXT, born_s INTEGER);
            CREATE TABLE outcome(id INTEGER REFERENCES issued(id), state TEXT, at_s INTEGER);
        """)
        for t in range(seconds):
            for source, profile in profiles.items():
                for _ in range(profile[t % len(profile)]):
                    row = db.execute("INSERT INTO issued(source,born_s) VALUES (?,?)", (source, t))
                    queues[source].append(row.lastrowid)

            outage = start <= t < end
            routes = fault if outage else normal
            for node in sorted(normal, key=lambda n: (-len(routes.get(n, ())), n)) + [sink]:
                q = queues[node]
                route = routes.get(node)
                if node == sink:
                    for _ in range(min(service, len(q))):
                        db.execute("INSERT INTO outcome VALUES (?,'delivered',?)", (q.popleft(), t))
                elif route and not (outage and t < start + switch and route != normal[node]):
                    key, dest = route[0]
                    for _ in range(min(capacities[key], len(q))):
                        queues[dest].append(_transfer(channels[key, node], q.popleft()))
                        hops += 1
                while len(q) > limit:
                    db.execute("INSERT INTO outcome VALUES (?,'dropped',?)", (q.pop(), t))
                    if node == sink:
                        sink_dropped += 1
            peak = max(peak, sum(map(len, queues.values())))

        db.executemany("INSERT INTO outcome VALUES (?,'pending',?)",
                       ((uid, seconds) for q in queues.values() for uid in q))
        db.commit()
        result = _counts(db, peak, hops)
        result.update(sink_dropped=sink_dropped, sink_pending=len(queues[sink]))
        return result
