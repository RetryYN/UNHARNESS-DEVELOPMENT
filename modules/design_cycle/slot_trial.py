"""F-025 / AT-32, last-slot reservation only. No work is started or billed.

Replay a specific interleaving on independent SQLite connections. All requests
have permission, budget and model quota. Only the machine slot can be scarce.
"""
import json
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory


# Each machine has one free slot. CLI and MCP submit *different* jobs.
REQUESTS = {
    "cli": ("contract-A", "pc-1"),
    "mcp": ("contract-A", "pc-1"),
    "same_contract": ("contract-A", "pc-2"),
    "other_contract": ("contract-B", "pc-3"),
}


def replay(path, order, guarded):
    with ExitStack() as stack:
        def connect():
            return stack.enter_context(closing(sqlite3.connect(path, isolation_level=None)))

        observer = connect()
        observer.execute("CREATE TABLE reservations(job TEXT PRIMARY KEY, contract TEXT, pc TEXT)")
        clients = {job: connect() for job in order}
        # Finish both reads before either reservation. No sleeps or scheduler assumptions.
        available = {
            job: db.execute("SELECT NOT EXISTS(SELECT 1 FROM reservations WHERE pc=?)",
                            (REQUESTS[job][1],)).fetchone()[0]
            for job, db in clients.items()
        }
        if not all(available.values()):
            raise RuntimeError("unexpected initial reservations")

        sql = "INSERT INTO reservations SELECT :job, :contract, :pc"
        if guarded:
            # Recheck the physical resource at the same atomic write boundary.
            sql += " WHERE NOT EXISTS(SELECT 1 FROM reservations WHERE pc=:pc)"
        waiting = []
        for job, db in clients.items():
            contract, pc = REQUESTS[job]
            if db.execute(sql, dict(job=job, contract=contract, pc=pc)).rowcount == 0:
                waiting.append(job)

        # Check durable ownership before release, independently of client return values.
        rows = observer.execute("SELECT job, contract, pc FROM reservations").fetchall()
        owners = {job: (contract, pc) for job, contract, pc in rows}
        expected_wait = [order[1]] if guarded else []
        expected = {job: slot for job, slot in REQUESTS.items() if job not in expected_wait}
        if waiting != expected_wait or owners != expected:
            raise RuntimeError(f"unexpected allocation: {waiting=}, {owners=}")
        return {"last_slot": sorted(job for job, (_, pc) in owners.items() if pc == "pc-1"),
                "waiting": waiting, "same_contract": "same_contract" in owners,
                "other_contract": "other_contract" in owners}


def run():
    trials = {}
    with TemporaryDirectory() as tmp:
        for first, second in (("cli", "mcp"), ("mcp", "cli")):
            order = (first, second, "same_contract", "other_contract")
            trials[first + "_first"] = {
                name: replay(Path(tmp) / f"{first}-{name}.db", order, guarded)
                for name, guarded in (("stale_read", False), ("conditional_write", True))
            }
    return trials


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
