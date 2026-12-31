"""Host-side link from the reservation table to next_work and back. Decides nothing by itself."""
import json

from reserve import covers, transaction
from allowance import count


class Link:
    def __init__(self, desk):
        self.desk = desk

    def _state(self, db):
        now = self.desk._advance(db)
        row = db.execute("SELECT snapshot FROM board").fetchone()
        live = db.execute("SELECT * FROM leases WHERE state='pending'").fetchall()
        return now, json.loads(row[0]) if row else None, live

    def offer(self, workers=None):
        """Select from the published list plus the ledger, read together.

        Each candidate carries the generation it was read at, so a later change refuses it."""
        with transaction(self.desk.path) as db:
            now, published, live = self._state(db)
            latest = dict(db.execute("SELECT task,max(generation) FROM leases GROUP BY task").fetchall())
        if now is None or not published:
            return {"outcome": "unavailable", "excluded": {}, "candidates": {}}
        board, grants, free = published
        held, busy = {r["task"] for r in live}, {r["worker"] for r in live}
        granted = {task for task, grant in grants.items() if now < grant["until"]}
        # The desk would refuse these. Offering them keeps a worker from an unrelated task.
        overlaps = {task: r["task"] for r in live for path in json.loads(r["paths"]) for task in granted - held
                    if any(covers(path, p) or covers(p, path) for p in grants[task]["paths"])}
        idle = [w for w in free if w not in busy and (workers is None or w in workers)]

        def row(task):
            if task["state"] == "open" and task["id"] in held:
                return dict(task, state="reserved")
            # Without an owner it cannot be assigned, but still counts as a prerequisite.
            if task["id"] in overlaps:
                return dict(task, owners=[w for w in task["owners"] if w not in idle])
            return task if task["id"] in granted else dict(task, owners=[])

        tasks = board["tasks"] and [row(task) for task in board["tasks"]]
        # Only for these is a missing owner the result of the overlap itself.
        staffed = {task["id"] for task in board["tasks"] or [] if not set(task["owners"]).isdisjoint(idle)}
        found = self.desk.selector.select(dict(board, tasks=tasks), idle)
        for task in overlaps.keys() & found["excluded"].keys():
            found["excluded"][task] = [r for r in found["excluded"][task] if r["reason"] != "outside-scope"
                                       or task not in staffed] + [{"reason": "overlap", "detail": overlaps[task]}]
        return {"outcome": found["outcome"], "excluded": found["excluded"], "candidates": {
            worker: dict(task=task, worker=worker, target=grants[task]["target"], previous=latest.get(task, 0))
            for worker, task in found["assigned"].items()}}

    def listed(self):
        """The published list and the latest lease of each task, read together.

        A host that changes the list starts from this and publishes `version` + 1. If another host got
        there first the desk answers `rejected`, so a completion recorded meanwhile is never undone.
        `written` tells work that only lacks its completion from work that has to be done again.
        Without a clock a pending lease may have expired, so its `state` is None, as for an unreadable task."""
        with transaction(self.desk.path) as db:
            now, *_ = self._state(db)
            row = db.execute("SELECT snapshot,capacity,version FROM board").fetchone()
            leases = db.execute("""SELECT *, EXISTS (SELECT 1 FROM writes WHERE task=own.task
                AND generation=own.generation) AS written FROM leases AS own
                WHERE generation=(SELECT max(generation) FROM leases WHERE task=own.task)""").fetchall()
        if not row:
            return None
        board, grants, free = json.loads(row["snapshot"])
        leases = [dict(r, state=None) if now is None and r["state"] == "pending" else r for r in leases]
        return dict(board=board, grants=grants, free=free, capacity=row["capacity"], version=row["version"],
                    leases={r["task"]: dict({k: r[k] for k in ("generation", "worker", "target", "expires", "state")},
                                            written=bool(r["written"])) for r in leases})

    def claim(self, request, candidate, expires):
        """Reserve one candidate. `valid` is the state now, also when the reply is only a receipt."""
        reply, value = self.desk.reserve(request, expires=expires, **candidate)
        if reply == "overlap":  # The desk names the task holding the paths, not a generation.
            return dict(self.status(candidate["task"], None), reply=reply, overlaps=value)
        return dict(self.status(candidate["task"], value), reply=reply)

    def status(self, task, generation):
        with transaction(self.desk.path) as db:
            now, _, live = self._state(db)
            current = db.execute("SELECT max(generation) FROM leases WHERE task=?", (task,)).fetchone()[0]
        # COMMIT can wait for readers. Keep the receipt but check the deadline again.
        lease = next((r for r in live if r["task"] == task and r["generation"] == generation), None)
        valid = False
        if now is not None and lease is not None:
            tick = self.desk.clock()
            valid = count(tick) and tick < lease["expires"]
        return dict(generation=generation, current=current or 0, valid=valid)

    def finish(self, task, generation, worker, version):
        """Check the lease and publish the completion in one transaction, which also ends the lease.

        The host must record the completion in its own list first, or its next list reopens the task.
        A result written before the lease expired or was stopped still counts, until someone else takes
        the task or a published list breaks a condition of the lease."""
        with transaction(self.desk.path) as db:
            now, published, _ = self._state(db)
            lease = db.execute("SELECT * FROM leases WHERE task=? ORDER BY generation DESC LIMIT 1",
                               (task,)).fetchone()
            if not lease or (lease["generation"], lease["worker"]) != (generation, worker):
                return "stale"
            if lease["state"] == "revoked":
                return "revoked"
            if not db.execute("SELECT 1 FROM writes WHERE task=? AND generation=?", (task, generation)).fetchone():
                return "unwritten"
            if now is None:
                return "unavailable"
            # Every list since the reservation kept its conditions. The deadline passes without a list.
            board, grants, free = published
            if now >= grants[task]["until"]:
                return "outside_grant"
            tasks = [dict(row, state="done") if row["id"] == task else row for row in board["tasks"]]
            capacity = db.execute("SELECT capacity FROM board").fetchone()[0]
            return self.desk._publish(db, dict(board, tasks=tasks), grants, free, capacity, version)
