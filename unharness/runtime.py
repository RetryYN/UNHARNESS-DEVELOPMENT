"""Local receiver. Only dispatch/status are agent-facing. The host runs the read-only operations list
from the CLI, and owns the ledger and grants."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from sqlite3 import OperationalError
import subprocess
import sys
import time
from threading import Thread
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "experiments/process_review").is_dir():
    sys.path.insert(0, str(ROOT / "experiments/process_review"))
    from route import revision, route
else:
    sys.path.insert(0, str(ROOT / "tools"))
    from process_route import revision, route

# Only these trusted, read-only, single-process jobs are supported here.
COMMANDS = {
    "test": ("tools/check_vmodel_docs.py",),
    "integrate": ("tools/test_process_plan.py", "ResearchPlan"),
    "recovery": ("-m", "unittest", "discover", "-s", "modules/design_cycle", "-p", "test_recovery.py"),
}


def now_ms():
    return time.time_ns() // 1_000_000


def child_environment():
    # Windows needs SystemRoot to load Winsock when unittest.mock imports asyncio.
    # No editor credentials, proxy settings or provider variables accompany the job.
    return {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}


def version_action(requested, current, purpose):
    """Final records always bind to their own original target, never authorize new work."""
    if not requested:
        return "reconcile"
    if purpose == "finish":
        return "record"
    if purpose != "start" or not current:
        return "reconcile"
    return "start" if requested == current else "superseded"


def disposition(requested, current, *, simultaneous=False):
    """Classify a finished record. Original evidence is retained in every case."""
    if simultaneous or not requested or not current:
        return "reconcile"
    return "historical" if requested != current else "current"


INPUT_PATTERNS = (
    "tools/*.py", "unharness/*.py", "experiments/process_review/*.py",
    "experiments/research_quality/evidence.py", "modules/design_cycle/*.py",
    "modules/design_cycle/**/*.json", "docs/design/**/*.json", "docs/vmodel/*.*", "docs/adr/*.md",
    "docs/design/index.md", "REQUIREMENTS.md", "ACCEPTANCE.md", "HARNESS-POLICY.md",
)


def input_paths(root=None, patterns=None):
    """Ordered names shared by the original digest and opt-in host comparators."""
    base = ROOT if root is None else Path(root)
    selected = INPUT_PATTERNS if patterns is None else patterns
    for pattern in selected:
        # The same names and order on every OS. Windows paths ignore case when compared.
        yield from sorted(base.glob(pattern), key=lambda path: path.relative_to(base).parts)


def baseline(root=None, patterns=None):
    """Identify trusted checkout inputs. The host mounts them read-only during a job."""
    base = ROOT if root is None else Path(root)
    h = hashlib.sha256()
    for path in input_paths(root=base, patterns=patterns):
        if path.is_file():
            h.update(path.relative_to(base).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


@dataclass(frozen=True)
class Ticket:
    tenant: str
    contract: str
    project: str
    actor: str
    operation: str
    run: str
    plan: str
    target: str
    step: str
    assignment: str
    reservation: str
    pool: str
    unit: str = "launch"

    @property
    def namespace(self):
        return json.dumps([self.tenant, self.contract, self.project])

    def encode(self):
        fields = vars(self)  # All values are plain strings, so no deep copy is needed.
        if any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in fields.values()):
            raise ValueError("incomplete binding")
        if self.step not in COMMANDS or self.unit != "launch":
            raise ValueError("unsupported task or unit")
        return json.dumps(fields, sort_keys=True)


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
 ns TEXT, actor TEXT, op TEXT, ticket TEXT NOT NULL, PRIMARY KEY(ns,actor,op));
CREATE TABLE IF NOT EXISTS hidden_history (
 ns TEXT, actor TEXT, op TEXT, PRIMARY KEY(ns,actor,op));
CREATE TABLE IF NOT EXISTS live (
 ns TEXT, run TEXT, step TEXT, binding TEXT, enabled INTEGER, expires INTEGER,
 PRIMARY KEY(ns,run,step));
CREATE TABLE IF NOT EXISTS plans (
 ns TEXT, run TEXT, contract TEXT, snap TEXT, PRIMARY KEY(ns,run));
CREATE TABLE IF NOT EXISTS budgets (
 ns TEXT, pool TEXT, unit TEXT, capacity INTEGER NOT NULL, PRIMARY KEY(ns,pool));
CREATE TABLE IF NOT EXISTS observed (
 ns TEXT, run TEXT, step TEXT, seq INTEGER, data TEXT NOT NULL, PRIMARY KEY(ns,run,step));
CREATE TABLE IF NOT EXISTS launches (
 ns TEXT, actor TEXT, op TEXT, pool TEXT, reservation TEXT, state TEXT,
 started INTEGER, finished INTEGER, code INTEGER, PRIMARY KEY(ns,actor,op), UNIQUE(ns,reservation));
CREATE TABLE IF NOT EXISTS pending_starts (
 ns TEXT, reservation TEXT, stamp BLOB NOT NULL, PRIMARY KEY(ns,reservation));
CREATE INDEX IF NOT EXISTS usage ON launches(ns,pool);
"""


def _existing_file(path):
    """Never create a missing ledger. mode=ro could not recover an interrupted journal."""
    return "file:" + quote(os.fsencode(path), safe="") + "?mode=rw"


def check_pair(db, *, uri=False):
    """Paired hosts keep one matching revision across control, usage and disclosure."""
    file = db.execute("PRAGMA database_list").fetchone()[2]
    paired = db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='watch_pair'").fetchone()
    side = file + ".watch"
    if not paired and (not file or not os.path.lexists(side)):
        return False
    if (not paired or not file or not os.path.isfile(side)
            or os.path.islink(side) or os.path.samefile(file, side)):
        raise sqlite3.DatabaseError("missing supervision ledger")
    db.execute("ATTACH DATABASE ? AS observer", (_existing_file(side) if uri else side,))
    for schema in ("main", "observer"):
        if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete":
            raise sqlite3.DatabaseError("expected rollback journal")
    left, right = [db.execute(f"SELECT id FROM {s}.watch_pair").fetchall() for s in ("main", "observer")]
    if len(left) != 1 or left != right or not left[0][0]:
        raise sqlite3.DatabaseError("different supervision revisions")
    return True


_EXITED = object()
_BUSY_SLICE_MS = 5
# A stale WAL snapshot needs a new transaction. Never retry it in place.
_TRANSIENT_BUSY = frozenset(getattr(sqlite3, name) for name in (
    "SQLITE_BUSY", "SQLITE_BUSY_RECOVERY", "SQLITE_BUSY_TIMEOUT") if hasattr(sqlite3, name))


def _can_wait(db, error):
    return not db.in_transaction and getattr(error, "sqlite_errorcode", None) in _TRANSIENT_BUSY


def lock_step(db, key=None, *, exited=None, deadline=None, short=False):
    """Only transaction entry and the standalone live read can be repeated."""
    def attempt():
        if key is None:
            return db.execute("BEGIN IMMEDIATE")
        return db.execute("SELECT binding,enabled,expires FROM live WHERE ns=? AND run=? AND step=?",
                          key).fetchone()

    if not short:
        return attempt()
    start = time.monotonic()
    budget = db.execute("PRAGMA busy_timeout").fetchone()[0]
    until = start + budget / 1000
    if deadline is not None:
        until = min(until, deadline)
    try:
        while True:
            started = time.monotonic()
            left = max(0, int((until - started) * 1000))
            db.execute(f"PRAGMA busy_timeout={min(_BUSY_SLICE_MS, left)}")
            try:
                return attempt()
            except OperationalError as error:
                if not _can_wait(db, error) or time.monotonic() >= until:
                    raise
                if key is not None and exited and exited():
                    return _EXITED
                if left <= _BUSY_SLICE_MS:
                    raise
                # Some locks return immediately without invoking SQLite's busy handler.
                pause = started + _BUSY_SLICE_MS / 1000 - time.monotonic()
                if pause > 0:
                    time.sleep(pause)
                if time.monotonic() >= until:
                    raise
    finally:
        db.execute(f"PRAGMA busy_timeout={budget}")


@contextmanager
def transaction(path, *, short=False):
    with closing(sqlite3.connect(path, timeout=3, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        with db:
            # Omit the default: measurement tools choose it by wrapping lock_step.
            lock_step(db, short=True) if short else lock_step(db)
            paired = check_pair(db)
            initial = db.total_changes
            yield db
            if paired and db.total_changes != initial:
                revision_id = os.urandom(16).hex()
                for schema in ("main", "observer"):
                    db.execute(f"UPDATE {schema}.watch_pair SET id=?", (revision_id,))


def available_task(db, key, *, expected=None):
    """Agent-facing proof of registration and independent access to this operation."""
    if any(type(item) is not str for item in key):
        return None
    task = db.execute("""SELECT ticket FROM tasks
                         WHERE ns=? AND actor=? AND op=? AND NOT EXISTS (
                           SELECT 1 FROM hidden_history h
                           WHERE h.ns=tasks.ns AND h.actor=tasks.actor AND h.op=tasks.op)""", key).fetchone()
    if task and (expected is None or task[0] == expected.encode()):
        return task
    return None


def insert_task(db, t, encoded):
    # Never attach a new ticket to an orphaned launch or a withdrawn identity.
    key = t.namespace, t.actor, t.operation
    if existing(db, key) or db.execute("SELECT 1 FROM hidden_history WHERE ns=? AND actor=? AND op=?", key).fetchone():
        raise ValueError("missing original registration")
    db.execute("INSERT INTO tasks VALUES(?,?,?,?)", (*key, encoded))


class Control:
    """Supervisor-only writes. These methods are never registered as client tools."""
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA)

    def register(self, t):
        encoded = t.encode()
        with transaction(self.path) as db:
            key = (t.namespace, t.actor, t.operation)
            row = db.execute("SELECT ticket FROM tasks WHERE ns=? AND actor=? AND op=?", key).fetchone()
            if not row:
                insert_task(db, t, encoded)
            elif row[0] != encoded:
                raise ValueError("operation already bound to another input")

    def set_history(self, t, *, readable):
        """Host only. Repeating a grant or registration never resets this decision."""
        if type(readable) is not bool:
            raise ValueError("invalid visibility")
        with transaction(self.path) as db:
            key = t.namespace, t.actor, t.operation
            row = db.execute("SELECT ticket FROM tasks WHERE ns=? AND actor=? AND op=?", key).fetchone()
            if not row or row[0] != t.encode():
                raise ValueError("registration mismatch")
            if readable:
                db.execute("DELETE FROM hidden_history WHERE ns=? AND actor=? AND op=?", key)
            else:
                db.execute("INSERT OR IGNORE INTO hidden_history VALUES(?,?,?)", key)

    def publish(self, t, plan, snap):
        if revision(plan) != t.plan or snap["plan"] != t.plan or snap["run"] != t.run:
            raise ValueError("plan or run mismatch")
        with transaction(self.path) as db:
            key = (t.namespace, t.run)
            old = db.execute("SELECT contract,snap FROM plans WHERE ns=? AND run=?", key).fetchone()
            if type(snap["as_of"]) is not int or (old and (
                    json.loads(old["contract"]) != plan or json.loads(old["snap"])["as_of"] >= snap["as_of"])):
                raise ValueError("plan change or non-increasing snapshot")
            origin = snap.get("origin_ms")
            if old and origin != json.loads(old["snap"]).get("origin_ms"):
                raise ValueError("run clock changed")
            if t.target.startswith("scope-v1:") or origin is not None:
                if (type(origin) is not int or origin < 0 or snap["as_of"] < 0
                        or origin + 1000 * snap["as_of"] > now_ms()):
                    raise ValueError("missing or invalid run clock")
            db.execute("INSERT OR REPLACE INTO plans VALUES(?,?,?,?)",
                       (*key, json.dumps(plan), json.dumps(snap)))

    def revoke(self, t):
        # A delayed stop may only affect the original slot and assignment.
        # Retry entry at short intervals so that busy receipts do not starve a stop.
        with transaction(self.path, short=True) as db:
            return db.execute("UPDATE live SET enabled=0 WHERE ns=? AND run=? AND step=? AND binding=?",
                              (t.namespace, t.run, t.step, t.encode())).rowcount

    def grant(self, t, *, enabled, expires):
        if type(enabled) is not bool or type(expires) is not int:
            raise ValueError("invalid grant")
        with transaction(self.path) as db:
            db.execute("INSERT OR REPLACE INTO live VALUES(?,?,?,?,?,?)",
                       (t.namespace, t.run, t.step, t.encode(), enabled, expires))

    def limit(self, t, capacity):
        # Absolute capacity, not replenishment. Reapplying the grant never restores spent units.
        if type(capacity) is not int or capacity < 0:
            raise ValueError("invalid capacity")
        with transaction(self.path) as db:
            db.execute("INSERT OR REPLACE INTO budgets VALUES(?,?,?,?)",
                       (t.namespace, t.pool, t.unit, capacity))


def executable_step(rec, step):
    if not rec or rec["state"] not in ("unstarted", "rework"):
        return False
    # A legacy plan with no declared question is a reason to check scope,
    # not evidence against an already authorized local regression/recovery.
    return (rec["action"] == "candidate" or
            (step in ("test", "recovery") and rec["action"] == "review_question"
             and rec["questions"] == ["scope_check"]))


_SQLITE_ENCODINGS = {"UTF-8": "utf-8", "UTF-16le": "utf-16-le", "UTF-16be": "utf-16-be"}


def _decode_json_column(db, typ, raw):
    """Decode a TEXT or BLOB JSON column using the ledger's encoding without sqlite3 UTF-8 coercion."""
    if typ == "blob":
        return raw
    if typ != "text":
        raise ValueError("damaged record")
    encoding = _SQLITE_ENCODINGS.get(db.execute("PRAGMA encoding").fetchone()[0])
    if encoding is None:
        raise ValueError("unsupported ledger encoding")
    return raw.decode(encoding, "strict")


def plan_gap(db, t, *, catalog=None):
    ctx = db.execute(
        "SELECT typeof(contract), CAST(contract AS BLOB), typeof(snap), CAST(snap AS BLOB) "
        "FROM plans WHERE ns=? AND run=?",
        (t.namespace, t.run)).fetchone()
    if not ctx:
        return "missing_plan"
    plan = json.loads(_decode_json_column(db, ctx[0], ctx[1]))
    snap = json.loads(_decode_json_column(db, ctx[2], ctx[3]))
    if revision(plan) != t.plan or snap["run"] != t.run or snap["plan"] != t.plan:
        return "plan_changed"
    if t.target.startswith("scope-v1:") and type(snap.get("origin_ms")) is not int:
        return "missing_clock"
    rec = (route(plan, snap) if catalog is None else route(plan, snap, catalog=catalog))["steps"].get(t.step)
    if not executable_step(rec, t.step):
        return rec["action"] if rec else "outside_target"
    return None


def current_target(db, t, verify=None):
    base = baseline() if verify is None else verify()
    if not base:
        return None
    if not t.target.startswith("scope-v1:"):
        return base
    from handoff import binding
    return binding(db, t, base)[0]


def reason(db, t, owned=False, verify=None, *, catalog=None):
    live = db.execute("SELECT * FROM live WHERE ns=? AND run=? AND step=?",
                      (t.namespace, t.run, t.step)).fetchone()
    if not live or not live["enabled"]:
        return "authority"
    if live["binding"] != t.encode():
        return "binding"
    gap = plan_gap(db, t) if catalog is None else plan_gap(db, t, catalog=catalog)
    if gap:
        return gap
    budget = db.execute("SELECT unit,capacity FROM budgets WHERE ns=? AND pool=?",
                        (t.namespace, t.pool)).fetchone()
    spent = db.execute("SELECT count(*) FROM launches WHERE ns=? AND pool=?",
                       (t.namespace, t.pool)).fetchone()[0]
    if not budget or budget["unit"] != t.unit or spent + int(not owned) > budget["capacity"]:
        return "budget"
    if owned and version_action(t.target, current_target(db, t, verify), "start") != "start":
        return "target_changed"
    if live["expires"] <= now_ms():
        return "expired"
    return None


def existing(db, key):
    row = db.execute("SELECT state,started,finished,code FROM launches WHERE ns=? AND actor=? AND op=?",
                     key).fetchone()
    return dict(row) if row else None


def _unrepeated(rows, schema, table, *columns):
    """Whether the key constraint still holds, or no row repeats the key that lost it."""
    return rows("""SELECT 1 FROM pragma_index_list(?2,?1) i WHERE "unique" AND NOT partial AND (
                       SELECT group_concat(coalesce(name,'')) FROM pragma_index_info(i.name,?1))=?3""",
                schema, table, ",".join(columns)) or not rows(
        f"SELECT 1 FROM {schema}.{table} GROUP BY {','.join(columns)} HAVING count(*)>1 LIMIT 1")


def _rows(db, me):
    """Load this actor's visible rows and every row whose identity SQL cannot prove. Parse after writers may continue.

    Every row gets the same scan, and only visible rows cost more, so the time does not count hidden operations.
    """
    def rows(sql, *values):
        return db.execute(sql, values).fetchall()

    def same(a, b):
        return " AND ".join(f"{a}.{column}={b}.{column}" for column in ("ns", "actor", "op"))

    def quoted(condition):
        """Ticket.encode() also escapes non-ASCII text. SQLite does not, but is faster for the rest.

        Only a condition after WHEN stops at the first match. Elsewhere SQLite may call both functions.
        """
        return f"({condition.format(quote='json_quote')} OR {condition.format(quote='dumps')})"

    db.create_function("dumps", 1, json.dumps, deterministic=True)
    paired = check_pair(db, uri=True)
    tables = {name for name, in rows("SELECT name FROM main.sqlite_schema WHERE type='table'")}
    if "watch_record" in tables and not paired:
        raise ValueError("supervision record without its pair")
    sides = ("main", "observer") if paired else ()
    # Repeated hidden rows are counted below. Two launches of one operation differ in their reservation, so one is a stray.
    operation, claim = ("ns", "actor", "op"), ("ns", "reservation")
    keys = [("main", "tasks", *operation), ("main", "launches", *claim),
            *((side, "watch_record", *operation) for side in sides)]
    # Nobody can tell whom these rows concern. They name their owner once or belong to a pair that disagrees.
    detached = []
    pending = "0"  # Ledgers predating this optional table have no start evidence to compare.
    if "pending_starts" in tables:
        keys.append(("main", "pending_starts", *claim))
        link = "p.ns=l.ns AND p.reservation=l.reservation"
        detached.append(f"pending_starts p WHERE NOT EXISTS (SELECT 1 FROM launches l WHERE {link})")
        pending = f"EXISTS (SELECT 1 FROM pending_starts p WHERE {link})"
    for side, other in zip(sides, reversed(sides)):
        detached.append(f"""{side}.watch_record w WHERE NOT EXISTS (
            SELECT 1 FROM tasks t, launches l, {other}.watch_record o
            WHERE {same('t', 'w')} AND {same('l', 'w')} AND {same('o', 'w')}
            AND t.ticket=w.ticket AND l.reservation=w.reservation)""")
    hidden = {number for number, in rows(f"SELECT t.rowid FROM hidden_history h CROSS JOIN tasks t ON {same('t', 'h')}")}
    if (not all(_unrepeated(rows, *key) for key in keys)
            or len(hidden) != rows("SELECT count(*) FROM hidden_history")[0][0]
            or any(rows(f"SELECT 1 FROM {source} LIMIT 1") for source in detached)):
        raise ValueError("records of different launches")

    # Ticket.encode() escapes quotes inside a value, so a fragment that starts with one is never part of a value.
    tasks, unproven = [], []
    spaces = rows("SELECT DISTINCT ns FROM tasks")
    only = "+" if len(spaces) == 1 else ""  # An index that selects every row is slower than none. "+" avoids it.
    for ns, in spaces:
        names = json.loads(ns)
        if json.dumps(names) != ns:
            raise ValueError("damaged namespace")
        tenant, contract, project = map(json.dumps, names)
        end = f'", "tenant": {tenant}, "unit": "launch"}}'.encode()
        actor = quoted("""instr(ticket,'{{"actor": '||{quote}(actor)||', "assignment": "')=1""")
        op = quoted("""instr(ticket,?6||{quote}(op)||', "plan": "')""")
        # CASE also fixes the order. Looking for hidden rows of this actor only would reveal how many there are.
        for number, *owner, op, ticket in rows(f"""SELECT rowid,ns,actor,op,ticket FROM tasks WHERE {only}ns=?3 AND (
                CASE WHEN rowid IN (SELECT value FROM json_each(?8)) THEN 0 ELSE actor=?2 AND ns=?1 END OR CASE
                WHEN typeof(ticket)='text' AND typeof(actor)='text' AND typeof(op)='text'
                AND substr(CAST(ticket AS BLOB),?4)=?5 AND {actor} AND {op} AND instr(ticket,?7) THEN 0 ELSE 1 END)""",
                *me, ns, -len(end), end, f'", "contract": {contract}, "operation": ', f'", "project": {project}, "reservation": "',
                json.dumps([*hidden])):
            if (*owner,) == me and number not in hidden:
                tasks.append((number, op, ticket))
            else:
                unproven.append((*owner, ticket))
    # Undecodable text in a receipt concerns only its own operation. It never equals an identity.
    db.text_factory = lambda raw: raw.decode("utf-8", "surrogateescape")
    claimed = quoted("""instr(ticket,'", "reservation": '||{quote}(l.reservation)||', "run": "')""")
    strays = [tuple(row) for row in rows(f"""SELECT l.ns,l.actor,l.reservation
        FROM launches l LEFT JOIN tasks t ON {same('t', 'l')}
        WHERE CASE WHEN typeof(l.reservation)='text' AND {claimed} THEN 0 ELSE 1 END""")]
    holders = rows("SELECT ns,actor,ticket FROM tasks") if strays else []
    shown, numbers = "json_each(?1) n CROSS JOIN tasks t ON t.rowid=n.value", json.dumps([row[0] for row in tasks])
    launches = rows(f"""SELECT t.rowid,l.pool,l.state,l.started,l.finished,l.code,{pending}
        FROM {shown} CROSS JOIN launches l ON {same('l', 't')}""", numbers)
    records = [rows(f"""SELECT t.rowid,phase,child,started,ended,code,outcome,reaped,owner,receiver,expires
        FROM {shown} CROSS JOIN {side}.watch_record l ON {same('l', 't')}""", numbers) for side in sides]
    try:
        observed = rows(f"""SELECT run,step,seq,data FROM observed WHERE ns=?2 AND (run,step) IN (
            SELECT json_extract(ticket,'$.run'),json_extract(ticket,'$.step') FROM {shown}
            WHERE instr(ticket,'"target": "scope-v1:'))""", numbers, me[0])
    except sqlite3.Error:
        observed = []  # Only the comparison with the current target depends on it.
    return (unproven, strays, holders), (tasks, launches, records), observed


def _elsewhere(me, unproven, strays, holders):
    """Raise unless each damaged row is provably another actor's: both copies of its owner name the same one.

    Guessing from fewer remains could reveal hidden work or call a started operation unprocessed.
    """
    def named(ticket):
        t = json.loads(ticket)
        return json.dumps([t[name] for name in ("tenant", "contract", "project")]), t["actor"], t["reservation"]

    held = {}
    for ns, actor, ticket in holders:
        held.setdefault((ns, named(ticket)[2]), set()).add((ns, actor))
    owners = [((ns, actor), {named(ticket)[:2]}) for ns, actor, ticket in unproven]
    owners += [((ns, actor), held.get((ns, reservation))) for ns, actor, reservation in strays]
    if any(owner == me or copies != {owner} for owner, copies in owners):
        raise ValueError("damaged identity")


def _ledger(me, tasks, launches, records):
    """Join this actor's records to the one launch that each registration describes."""
    records = [{number: tuple(values) for number, *values in side} for side in records]
    receipts = {number: (values, pending, [side[number] for side in records if number in side])
                for number, *values, pending in launches}
    names, actor = json.loads(me[0]), me[1]
    listed = []
    for number, op, encoded in tasks:
        t = Ticket(**json.loads(encoded))
        if [t.tenant, t.contract, t.project, t.actor, t.operation] != [*names, actor, op] or encoded != t.encode():
            raise ValueError("damaged registration")
        listed.append((op, t, receipts.get(number)))
    return sorted(listed, key=lambda row: row[0])


def _receipt(t, evidence, now):
    """Repeat a receipt only if every record can describe this one run. Otherwise it needs reconciliation."""
    (pool, state, *values), pending, records = evidence
    started, finished, code = values
    filled = {"claimed": 0, "unused": 0, "running": 1, "finished": 3, "historical": 3, "stopped": 3, "timeout": 3}
    count = filled.get(state)
    if (count is None or pool != (None if state == "unused" else t.pool)
            or any(type(v) is not int for v in values[:count]) or any(v is not None for v in values[count:])
            or count and not 0 <= started <= (finished if count == 3 else now) <= now
            # Linux reports a signal as -1 to -64, Windows an unsigned 32-bit value. A ledger can move between them.
            or count == 3 and not -64 <= code <= 0xFFFFFFFF
            or pending and (state != "claimed" or records)
            or records and (records[0] != records[1] or not _supervised(state, started, finished, code, now, records[0]))):
        return {"state": "reconcile"}
    return {"state": state, "started": started, "finished": finished, "code": code}


def _supervised(state, started, finished, code, now, record):
    """Whether the supervisor's record is one that this receipt can leave behind."""
    phase, child, began, ended, exit_code, outcome, reaped, owner, receiver, expires = record
    phases, reapable = {"claimed": (("waiting", "permitted"), (None,)), "unused": (("waiting",), (-9,)),
                        "running": (("started", "exited"), (None,))}.get(state, (("exited",), (None, -9, 75)))
    numbers = child, began, ended, exit_code
    count = {"started": 2, "exited": 4}.get(phase, 0)
    if (phase not in phases or reaped not in reapable or began != started
            or any(type(v) is not int for v in numbers[:count]) or any(v is not None for v in numbers[count:])
            or type(owner) is not str or not owner or type(receiver) is not int or type(expires) is not int
            # The receiver is alive when it starts the child, so the two never share a number.
            or receiver <= 0 or count and (child <= 0 or child == receiver)
            or count == 4 and not -64 <= exit_code <= 255):  # Supervision runs on Linux only.
        return False
    if phase != "exited":
        return outcome is None
    if state == "running":  # The exit is observed, but not settled yet.
        return outcome in ("finished", "stopped", "timeout") and started <= ended <= now
    if reaped is not None and not (state == outcome and finished == ended < expires):
        return False  # Recovery copies the observed exit into the receipt while the grant is valid.
    return (outcome == ("finished" if state == "historical" else state) and exit_code == code
            and started <= ended <= finished)


def _consume_start(db, t, stamp):
    """Match the exact committed claim. A stamp alone never proves non-execution."""
    if not db.execute("""DELETE FROM pending_starts WHERE ns=? AND reservation=? AND stamp=?
            AND EXISTS (SELECT 1 FROM launches WHERE ns=? AND actor=? AND op=?
                AND pool=? AND reservation=? AND state='claimed'
                AND started IS NULL AND finished IS NULL AND code IS NULL)""",
            (t.namespace, t.reservation, stamp, t.namespace, t.actor, t.operation,
             t.pool, t.reservation)).rowcount:
        raise sqlite3.DatabaseError("different launch claim")


class Receiver:
    def __init__(self, path, tenant, contract, project, actor, *, verify=None, witness=None,
                 commands=None, cwd=None, catalog=None):
        # Installed by the trusted host, never taken from a request.
        self.path = path
        self.verify = verify
        self.witness = witness
        self._commands = commands
        self._cwd = cwd
        self._catalog = catalog
        self.identity = (json.dumps([tenant, contract, project]), actor)
        # Only this receiver witnessed which side of the OS call failed.
        self._deferred = {}

    def status(self, operation):
        try:
            with closing(sqlite3.connect(self.path, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")  # Read grant and receipt from the same snapshot.
                check_pair(db)
                key = (*self.identity, operation)
                if not available_task(db, key):
                    return {"state": "not_found"}
                return existing(db, key) or {"state": "not_found"}
        except (sqlite3.Error, OSError):
            return {"state": "reconcile"}

    def operations(self):
        """List this actor's visible operations without starting, claiming or settling anything."""
        groups = {"unprocessed": [], "confirmed": [], "unresolved": []}
        try:
            if not Path(self.path).is_file():
                return {"state": "reconcile"}
            base = baseline() if self.verify is None else self.verify()
            with closing(sqlite3.connect(_existing_file(self.path), timeout=3, uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                if db.execute("PRAGMA encoding").fetchone()[0].upper() != "UTF-8":
                    return {"state": "reconcile"}
                damaged, mine, observed = _rows(db, self.identity)
                now = now_ms()
            _elsewhere(self.identity, *damaged)
            listed = _ledger(self.identity, *mine)
            seen = {tuple(row[:2]): row for row in observed}
            if len(seen) != len(observed):
                raise ValueError("repeated identity")
            for op, t, evidence in listed:
                try:
                    if t.target.startswith("scope-v1:"):
                        from handoff import bound
                        current = t.target == bound(seen.get((t.run, t.step)), t, base)[0]
                    else:
                        current = t.target == base
                except (TypeError, ValueError, KeyError, RecursionError):
                    current = False
                receipt = _receipt(t, evidence, now) if evidence else {"state": "unprocessed"}
                group = {"unprocessed": "unprocessed", "finished": "confirmed"}.get(receipt["state"], "unresolved")
                groups[group].append(dict(receipt, operation=t.operation, target=t.target, current=current))
        except Exception:  # Includes any failure of the host's verifier.
            return {"state": "reconcile"}
        return dict(groups, state="listed")

    def _command(self, t):
        return (COMMANDS if self._commands is None else self._commands)[t.step]

    def _wait(self, child, t):
        deadline = time.monotonic() + 60
        # wait(timeout) can cost a complete polling interval on a fast child.
        # A blocking waiter signals immediately while the host still monitors revocation.
        waiter = Thread(target=child.wait, daemon=True)
        waiter.start()

        def exited():
            return not waiter.is_alive() and type(child.returncode) is int

        def finish(state):
            if state != "finished":
                child.kill()
                waiter.join()
            if type(child.returncode) is not int:
                raise subprocess.SubprocessError("unconfirmed child exit")
            return child.returncode, state

        while True:
            waiter.join(0.1)
            if not waiter.is_alive():
                return finish("finished")
            read_start = time.monotonic()
            timeout = max(0, min(1, deadline - read_start))
            with closing(sqlite3.connect(self.path, timeout=timeout)) as db:
                try:
                    live = lock_step(db, (t.namespace, t.run, t.step), exited=exited, deadline=deadline)
                except OperationalError as error:
                    if not _can_wait(db, error):
                        raise
                    # SQLite truncates fractional milliseconds. Only the final
                    # slice may wait for the child, still inside the original read budget.
                    left = deadline - time.monotonic()
                    if left > 0:
                        if exited():
                            return finish("finished")
                        if left > (_BUSY_SLICE_MS + 1) / 1000 or deadline > read_start + 1:
                            # The monitor cannot confirm continued authority. Stop here
                            # so the confirmed exit reaches the normal settlement path
                            # instead of being discarded by dispatch's cleanup.
                            if waiter.is_alive():
                                return finish("stopped")
                            raise
                        waiter.join(left)
                        if not waiter.is_alive():
                            return finish("finished")
                        if time.monotonic() < deadline:
                            raise
                    return finish("timeout")
            if live is _EXITED:
                # Dispatch still checks the binding, expiry and target before recording a result.
                return finish("finished")
            revoked = not live or not live[1] or live[0] != t.encode() or live[2] <= now_ms()
            if revoked or time.monotonic() >= deadline:
                return finish("stopped" if revoked else "timeout")

    def _record_exit(self, t, started, code, state):
        """Settle this exact launch. A repeated dispatch can retry entry, never the body."""
        key = (t.namespace, t.actor, t.operation)
        entered = False
        try:
            with transaction(self.path, short=True) as db:
                entered = True
                live = db.execute("SELECT * FROM live WHERE ns=? AND run=? AND step=?",
                                  (t.namespace, t.run, t.step)).fetchone()
                historical = (not live or not live["enabled"] or live["expires"] <= now_ms()
                              or live["binding"] != t.encode()
                              or disposition(t.target, current_target(db, t, self.verify)) != "current"
                              or (plan_gap(db, t) if self._catalog is None
                                  else plan_gap(db, t, catalog=self._catalog)) is not None)
                if historical and state == "finished":
                    state = "historical"
                written = db.execute("""UPDATE launches SET state=?,finished=?,code=?
                    WHERE ns=? AND actor=? AND op=? AND state='running' AND pool=? AND reservation=?
                    AND started=? AND finished IS NULL AND code IS NULL AND EXISTS (
                        SELECT 1 FROM tasks WHERE ns=? AND actor=? AND op=? AND ticket=?)""",
                    (state, now_ms(), code, *key, t.pool, t.reservation, started, *key, t.encode())).rowcount
                if not available_task(db, key, expected=t):
                    return {"state": "not_found"}
                return existing(db, key) if written == 1 else {"state": "reconcile"}
        except OperationalError as error:
            if (not entered and self.witness is None
                    and getattr(error, "sqlite_errorcode", None) in _TRANSIENT_BUSY):
                self._deferred[(os.getpid(), *key)] = (Receiver._record_exit, (t, started, code, state))
            raise

    def _record_unused(self, t, stamp):
        """Return just this unspent unit, retaining the original operation and reservation."""
        key = (t.namespace, t.actor, t.operation)
        entered = False
        try:
            with transaction(self.path) as db:
                entered = True
                if not db.execute("SELECT 1 FROM tasks WHERE ns=? AND actor=? AND op=? AND ticket=?",
                                  (*key, t.encode())).fetchone():
                    return {"state": "not_found"}
                _consume_start(db, t, stamp)
                db.execute("UPDATE launches SET state='unused',pool=NULL WHERE ns=? AND actor=? AND op=?", key)
                db.execute("UPDATE live SET enabled=0 WHERE ns=? AND run=? AND step=? AND binding=?",
                           (t.namespace, t.run, t.step, t.encode()))
                if not available_task(db, key, expected=t):
                    return {"state": "not_found"}
                return existing(db, key)
        except OperationalError as error:
            if not entered and getattr(error, "sqlite_errorcode", None) in _TRANSIENT_BUSY:
                self._deferred[(os.getpid(), *key)] = (Receiver._record_unused, (t, stamp))
            raise

    def _resume_deferred(self, operation):
        """Only a previously observed outcome can be recorded. Never starts work."""
        if type(operation) is not str or self.witness is not None:
            return None
        observed = self._deferred.pop((os.getpid(), *self.identity, operation), None)
        if observed is None:
            return None
        try:
            record, args = observed
            return record(self, *args)
        except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError, RecursionError):
            return {"state": "reconcile"}

    def dispatch(self, operation):
        key = (*self.identity, operation)
        child = None
        pending = None
        try:
            resumed = self._resume_deferred(operation)
            if resumed is not None:
                return resumed
            with transaction(self.path, short=True) as db:
                task = available_task(db, key)
                if not task:
                    return {"state": "not_found"}
                prior = existing(db, key)
                if prior:
                    return prior
                t = Ticket(**json.loads(task["ticket"]))
                if (t.namespace, t.actor, t.operation) != key:
                    return {"state": "held", "reason": "scope"}
                gap = reason(db, t) if self._catalog is None else reason(db, t, catalog=self._catalog)
                if gap:
                    return {"state": "held", "reason": gap}
                if t.target.startswith("scope-v1:"):
                    # Validate readable observation syntax before claiming budget/operation ID; keep verify() in phase 2.
                    from handoff import binding
                    binding(db, t, "probe")
                # A durable claim is mandatory before the OS boundary. Never relaunch
                # an ambiguous receipt, even after process/connection loss.
                if not db.execute("INSERT OR IGNORE INTO launches VALUES(?,?,?,?,?,'claimed',NULL,NULL,NULL)",
                                  (*key, t.pool, t.reservation)).rowcount:
                    return {"state": "held", "reason": "reservation"}
                stamp = None
                if self.witness:
                    self.witness.claim(db, t)
                elif self.witness is None and db.execute("""
                        SELECT 1 FROM sqlite_schema WHERE name='pending_starts' AND type='table'
                        AND NOT EXISTS (SELECT 1 FROM sqlite_schema WHERE name='watch_pair')""").fetchone():
                    # Ledgers predating this optional table keep their original replay semantics.
                    stamp = os.urandom(16)
                    db.execute("INSERT INTO pending_starts VALUES(?,?,?)", (t.namespace, t.reservation, stamp))
            if self.witness:
                # The permission record must commit before any possible OS call.
                self.witness.permit(t)
            # Only the gap after a successful claim commit and before the next
            # transaction body can establish that Popen was never attempted.
            pending = stamp
            with transaction(self.path, short=True) as db:
                pending = None
                if stamp is not None:
                    _consume_start(db, t, stamp)
                visible = available_task(db, key, expected=t)
                gap = (reason(db, t, owned=True, verify=self.verify) if self._catalog is None
                       else reason(db, t, owned=True, verify=self.verify, catalog=self._catalog)) if visible else None
                if not visible or gap:
                    # No OS call was made. Roll back this reservation only.
                    if self.witness:
                        self.witness.cancel(db, t)
                    db.execute("DELETE FROM launches WHERE ns=? AND actor=? AND op=? AND state='claimed'", key)
                    return {"state": "held", "reason": gap} if visible else {"state": "not_found"}
                if self.witness:
                    self.witness.require_permit(db, t)
                child = subprocess.Popen([sys.executable, "-E", "-s", "-B", *self._command(t)],
                                         cwd=ROOT if self._cwd is None else self._cwd,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, env=child_environment(), close_fds=True)
                started = now_ms()
                db.execute("UPDATE launches SET state='running',started=? WHERE ns=? AND actor=? AND op=?",
                           (started, *key))
                if self.witness:
                    self.witness.started(db, t, child, started)
            code, state = self._wait(child, t)
            if type(code) is not int or child.returncode != code:
                raise subprocess.SubprocessError("unconfirmed child exit")
            if self.witness:
                self.witness.exited(t, child, code, state)
            # Finalization must not require a second launch grant or running budget.
            result = self._record_exit(t, started, code, state)
            if self.witness and result["state"] in ("finished", "historical", "stopped", "timeout"):
                self.witness.settled(t)
            return result
        except OperationalError as error:
            if pending is not None and getattr(error, "sqlite_errorcode", None) in _TRANSIENT_BUSY:
                self._deferred[(os.getpid(), *key)] = (Receiver._record_unused, (t, pending))
            return {"state": "reconcile"}
        except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError, RecursionError):
            return {"state": "reconcile"}
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()


def serve(receiver):
    from mcp.server.fastmcp import FastMCP

    class OperationServer(FastMCP):
        async def call_tool(self, name, arguments):
            # This transport negotiated a legacy session. Per-request versioning
            # needs a separate adapter. Don't silently execute it as a legacy call.
            meta = self.get_context().request_context.meta
            if meta is not None and {"io.modelcontextprotocol/protocolVersion",
                                     "io.modelcontextprotocol/clientCapabilities"} & meta.model_fields_set:
                raise ValueError("per-request MCP versioning is unsupported on this session")
            # FastMCP can silently discard extra keys during argument conversion.
            if arguments.keys() != {"operation"} or type(arguments["operation"]) is not str:
                raise ValueError("expected only a text operation ID")
            return await super().call_tool(name, arguments)

    server = OperationServer("unharness-local", log_level="ERROR")

    @server.tool()
    def dispatch(operation: str) -> dict[str, object]:
        return receiver.dispatch(operation)

    @server.tool()
    def status(operation: str) -> dict[str, object]:
        return receiver.status(operation)

    server.run(transport="stdio")


def main(*, verify=None, witness=None):
    """Trusted launchers may supply a verifier. Tool arguments cannot choose one."""
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("identity", nargs=4, metavar="ID", help="host-bound tenant contract project actor")
    parser.add_argument("command", choices=("dispatch", "status", "operations", "stdio"))
    parser.add_argument("operation", nargs="?")
    args = parser.parse_args()
    receiver = Receiver(args.db, *args.identity, verify=verify, witness=witness)
    if args.command == "stdio":
        serve(receiver)
    elif args.command == "operations":
        if args.operation is not None:
            parser.error("operations takes no operation")
        print(json.dumps(receiver.operations()))
    elif not args.operation:
        parser.error("operation required")
    else:
        print(json.dumps(getattr(receiver, args.command)(args.operation)))


if __name__ == "__main__":
    main()
