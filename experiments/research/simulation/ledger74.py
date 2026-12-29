"""Isolated AT-32/33 replay. Starts and charges are rows, never external actions."""
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def _reader(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def _rows(rows):
    return [list(row) for row in rows]


_GATES = {"manager", "ledger", "permission"}
_MISSING = _GATES | {"parent", "child", "reserved", "old_child", "other_parent",
                     "parent_alive", "child_alive"}


def _deliver(db, enabled, kind, job="a", gen=1, value=None):
    """Record inputs even when the receiver cannot process them. seq is a logical clock."""
    with db:
        db.execute("INSERT INTO event(job,gen,kind,value) VALUES(?,?,?,?)",
                   (job, gen, kind, value))
        if not enabled:
            return
        if kind == "retry":
            # A separate, authorized request to run again. A stop is not authorization.
            created = db.execute("""
                INSERT INTO attempt
                SELECT a.job,a.gen+1,'new',NULL FROM attempt a
                JOIN slot s ON s.job=a.job AND s.gen=a.gen+1
                WHERE a.job=? AND a.gen=? AND a.result IS NOT NULL
                ON CONFLICT(job,gen) DO NOTHING""", (job, gen))
            if created.rowcount:
                db.execute("INSERT INTO event(job,gen,kind) VALUES(?,?,'start')", (job, gen+1))
            return

        # Read evidence for the submitting attempt only. A late completion proposes
        # its own payload, so a lost generation guard would change the stored result.
        facts = dict(db.execute("""SELECT kind,value FROM event
                                   WHERE job=? AND gen=? ORDER BY seq""", (job, gen)))
        if not {"finish", "parent", "child"} <= facts.keys():
            return
        changed = db.execute("""
            UPDATE attempt SET result=? WHERE job=? AND gen=? AND result IS NULL
            AND gen=(SELECT max(gen) FROM attempt WHERE job=?)""",
                             (facts["finish"], job, gen, job))
        if changed.rowcount:
            released = db.execute("DELETE FROM slot WHERE job=? AND gen=?", (job, gen))
            if released.rowcount != 1:
                raise RuntimeError("missing reservation")
            db.executemany("INSERT INTO event(job,gen,kind) VALUES(?,?,?)",
                           [(job, gen, k) for k in ("final", "released", "billed")])


def _state(db):
    return db.execute("SELECT job,gen,worker,result FROM attempt ORDER BY job,gen").fetchall()


def observe(*, reachable: bool, missing: tuple[str, ...], order: str) -> dict:
    """One pre-existing attempt. Retain completion even if the stop arrived first."""
    absent = set(missing)
    if (type(reachable) is not bool or absent - _MISSING
            or order not in ("stop-first", "finish-first")):
        raise ValueError("unknown AT-33 input")
    enabled = reachable and not absent.intersection(_GATES)
    with TemporaryDirectory() as root:
        path = Path(root) / "run.db"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE attempt(job,gen,worker,result,PRIMARY KEY(job,gen));
                CREATE TABLE slot(job,gen,PRIMARY KEY(job,gen));
                CREATE TABLE event(seq INTEGER PRIMARY KEY,job,gen,kind,value);
                INSERT INTO attempt VALUES('a',1,'old',NULL);
                INSERT INTO slot VALUES('a',1);
                INSERT INTO event(job,gen,kind) VALUES('a',1,'start');
            """)
            if "reserved" not in absent:
                db.execute("INSERT INTO slot VALUES('a',2)")
            messages = ("stop", "finish") if order == "stop-first" else ("finish", "stop")
            for kind in messages:
                _deliver(db, enabled, kind, value="completed" if kind == "finish" else None)
            for role in ("parent", "child"):
                if role + "_alive" in absent:
                    _deliver(db, enabled, role + "_alive")
                elif role not in absent:
                    job = "b" if role == "parent" and "other_parent" in absent else "a"
                    gen = 0 if role == "child" and "old_child" in absent else 1
                    _deliver(db, enabled, role, job, gen)
                _deliver(db, enabled, "retry")  # also probe before both exits
            _deliver(db, enabled, "retry")
            with _reader(path) as reader:
                before = previous = _state(reader)
                stale = 0
                for _ in range(2):
                    _deliver(db, enabled, "finish", value="late")
                    current = _state(reader)
                    stale += len(set(previous) - set(current))
                    previous = current
        with _reader(path) as reader:
            after = _state(reader)
            events = reader.execute("SELECT job,gen,kind FROM event ORDER BY seq").fetchall()
            slots = dict(reader.execute("SELECT gen,count(*) FROM slot WHERE job='a' GROUP BY gen"))
            counts = {k: events.count(("a", 1, k)) for k in ("final", "released", "billed")}
            return dict(starts=events.count(("a", 2, "start")), **counts,
                        pending=slots.get(1, 0), next_pending=slots.get(2, 0),
                        stale=stale, before_late=_rows(before), attempts=_rows(after),
                        timeline=[f"{j}{g}.{k}" for j, g, k in events])


class _Rejected(Exception):
    """Roll back only the current acquisition, leaving other holds untouched."""


def _acquire(db, contract, job, worker, resources, interrupt):
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM involved WHERE worker=?", (worker,)).fetchone():
                return "disqualified"
            key = (contract, job)
            if not db.execute("INSERT OR IGNORE INTO owner VALUES(?,?,?)",
                              (*key, worker)).rowcount:
                return "duplicate"
            for i, resource in enumerate(resources, 1):
                if not db.execute("INSERT OR IGNORE INTO hold VALUES(?,?,?)",
                                  (*key, resource)).rowcount:
                    raise _Rejected("waiting")
                if interrupt and i == 2:
                    raise _Rejected("interrupted")
            db.execute("INSERT INTO outbox VALUES(?,?)", key)
    except _Rejected as exc:
        return str(exc)
    return "assigned"


def _contest(case, claims, expected):
    """Independent connections read first, then contend in a prescribed commit order."""
    with TemporaryDirectory() as root:
        path = Path(root) / "claims.db"
        with ExitStack() as stack:
            db = stack.enter_context(closing(sqlite3.connect(path)))
            db.executescript("""
                CREATE TABLE involved(worker PRIMARY KEY);
                CREATE TABLE request(contract,job,worker,status);
                CREATE TABLE owner(contract,job,worker,PRIMARY KEY(contract,job));
                CREATE TABLE hold(contract,job,resource PRIMARY KEY);
                CREATE TABLE outbox(contract,job,PRIMARY KEY(contract,job));
                CREATE TABLE launch(contract,job,PRIMARY KEY(contract,job));
            """)
            proposals = []
            for contract, job, worker in claims:
                client = stack.enter_context(closing(sqlite3.connect(path)))
                quota = "last" if case.startswith("slot_") or case == "other_contract" else worker
                space = "last" if case.startswith("space_") else worker
                resources = [f"pc/{worker}", f"model/{contract}/{quota}",
                             f"tmp/{space}", f"cost/{contract}/{worker}"]
                if client.execute("""SELECT EXISTS(SELECT 1 FROM involved WHERE worker=?)
                        OR EXISTS(SELECT 1 FROM hold WHERE resource IN (?,?,?,?))
                        OR EXISTS(SELECT 1 FROM owner WHERE contract=? AND job=?)""",
                                  (worker, *resources, contract, job)).fetchone()[0]:
                    raise RuntimeError("unexpected initial conflict")
                proposals.append((client, contract, job, worker, resources))
            if case == "disqualified":
                with db:
                    db.execute("INSERT INTO involved VALUES(?)", (claims[0][2],))
            for client, contract, job, worker, resources in proposals:
                status = _acquire(client, contract, job, worker, resources,
                                  case == "interrupted" and job == "b")
                with db:
                    db.execute("INSERT INTO request VALUES(?,?,?,?)", (contract, job, worker, status))
            # Simulate a lost response by delivering the committed commands twice.
            with db:
                for _ in range(2):
                    db.execute("INSERT OR IGNORE INTO launch SELECT * FROM outbox")
        with _reader(path) as reader:
            requests = reader.execute("SELECT * FROM request ORDER BY rowid").fetchall()
            owners = reader.execute("SELECT * FROM owner ORDER BY rowid").fetchall()
            holds = reader.execute("SELECT * FROM hold ORDER BY rowid").fetchall()
            starts = reader.execute("SELECT * FROM launch ORDER BY rowid").fetchall()
            involved = reader.execute("SELECT * FROM involved ORDER BY rowid").fetchall()
            winners = [claim for claim, status in zip(claims, expected) if status == "assigned"]
            kept = [(c, j, r) for _, c, j, w, resources in proposals
                    if (c, j, w) in winners for r in resources]
            ok = (requests == [(*claim, s) for claim, s in zip(claims, expected)]
                  and owners == winners and holds == kept
                  and starts == [(c, j) for c, j, _ in winners]
                  and involved == ([(claims[0][2],)] if case == "disqualified" else []))
            return dict(ok=ok, requests=_rows(requests), owners=_rows(owners), starts=len(starts),
                        waiting=sum(r[-1] == "waiting" for r in requests),
                        launches=_rows(starts), involved=_rows(involved), reservations=_rows(holds))


def contest() -> dict:
    a, b = ("A", "a", "pc1"), ("A", "b", "pc2")
    nine = [("A", "a", f"pc{i}") for i in range(1, 10)]
    cases = {
        "nine": (nine, ["assigned"] + ["duplicate"] * 8),
        "disqualified": ([a], ["disqualified"]),
        "interrupted": ([a, b], ["assigned", "interrupted"]),
        "other_contract": ([a, ("B", "a", "pc2")], ["assigned", "assigned"]),
    }
    for resource in ("slot", "space"):
        cases[resource + "_ab"] = ([a, b], ["assigned", "waiting"])
        cases[resource + "_ba"] = ([b, a], ["assigned", "waiting"])
    return {key: _contest(key, *args) for key, args in cases.items()}
