"""Supervisor-only, local quota ledger. Read and write through one coordinator, never agent tools."""
from dataclasses import astuple, dataclass, replace
from fractions import Fraction
from math import ceil
import json

from runtime import transaction


def count(n):
    return type(n) is int and 0 <= n < 2**63


def tag(value):
    return isinstance(value, str) and value.strip() == value and value.lower() not in ("", "unknown")


@dataclass(frozen=True)
class Window:
    tenant: str
    contract: str
    source: str  # provider account or delegated budget, not a model alias
    pool: str
    kind: str
    start: int   # host-confirmed interval in milliseconds, not derived from day of week
    end: int
    unit: str

    def key(self):
        if (not all(map(tag, (self.tenant, self.contract, self.source, self.pool, self.kind, self.unit)))
                or not count(self.start) or not count(self.end) or self.start >= self.end):
            raise ValueError("unbound quota window")
        return json.dumps(astuple(self))


@dataclass(frozen=True)
class Policy:
    cap: int | None = None  # independent harness ceiling for the period, in window units
    review: int = 0
    emergency: int = 0
    protect: bool = False   # user explicitly requested reservation against provider reading
    benchmark: int = 0      # appended for previously stored four-field policies


@dataclass(frozen=True)
class Reading:
    checked: int
    fresh_until: int
    remaining: int | None
    blocked: bool = False  # explicit provider denial, never inferred from rounded usage


@dataclass(frozen=True)
class Balance:
    state: str
    checked: int | None
    reset: int
    remaining: int | None
    unreflected: int
    local_left: int | None
    protected: int
    available: int | None
    binding_limit: int | None
    blocked: bool
    unattributed: int = 0  # held from earlier periods until the host confirms when the usage ended
    unmatched: bool = False  # earlier usage in another unit may bind here
    refused: bool = False  # blocked by the period, an explicit denial or an unreadable protected value

    def pace(self, planned):
        """Ratio of remaining workload to allowance before reset. Forecast only."""
        if not count(planned):
            raise ValueError("invalid forecast")
        if self.available is None or self.available <= 0:
            return None
        return Fraction(planned, self.available)


_TABLES = (
    """CREATE TABLE IF NOT EXISTS allowance (
         k TEXT PRIMARY KEY, policy TEXT NOT NULL, reading TEXT)""",
    """CREATE TABLE IF NOT EXISTS quota_access (
         k TEXT PRIMARY KEY, checked INTEGER NOT NULL, blocked INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS quota_last_denial (
         k TEXT PRIMARY KEY, checked INTEGER NOT NULL)""",
    # Older writers update only allowance. Preserve the previous decision before
    # a missing reading overwrites it, including the first write after migration.
    """CREATE TRIGGER IF NOT EXISTS quota_keep_decision BEFORE UPDATE OF reading ON allowance
       WHEN json_extract(OLD.reading, '$[2]') IS NOT NULL OR json_extract(OLD.reading, '$[3]')=1
       BEGIN
         INSERT INTO quota_last_denial
         SELECT OLD.k, json_extract(OLD.reading, '$[0]') WHERE json_extract(OLD.reading, '$[3]')=1
         ON CONFLICT(k) DO UPDATE SET checked=max(checked,excluded.checked);
         INSERT INTO quota_access VALUES(OLD.k, json_extract(OLD.reading, '$[0]'),
                                         coalesce(json_extract(OLD.reading, '$[3]'), 0))
         ON CONFLICT(k) DO UPDATE SET checked=excluded.checked, blocked=excluded.blocked
         WHERE excluded.checked>quota_access.checked;
       END""",
    """CREATE TABLE IF NOT EXISTS placements (
         op TEXT PRIMARY KEY, binding TEXT NOT NULL, route TEXT NOT NULL, booked INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS portions (
         k TEXT, op TEXT, purpose TEXT NOT NULL, estimate INTEGER NOT NULL,
         actual INTEGER, settled INTEGER, reflected INTEGER, PRIMARY KEY(k,op))""",
    "CREATE INDEX IF NOT EXISTS portions_by_op ON portions(op)",
    """CREATE TABLE IF NOT EXISTS quota_runs (
         op TEXT PRIMARY KEY, started INTEGER, ended INTEGER, evidence TEXT)""",
    # Older writers do not consult the host's end record. Enforce its lower bound here too.
    """CREATE TRIGGER IF NOT EXISTS quota_end_order BEFORE UPDATE OF settled, reflected ON portions
       WHEN EXISTS (SELECT 1 FROM quota_runs WHERE op=NEW.op AND
                    ((NEW.settled IS NOT OLD.settled AND ended > NEW.settled)
                     OR coalesce(ended,started) > NEW.reflected))
       BEGIN SELECT RAISE(ABORT, 'usage after accounting'); END""",
)


def _row(db, k):
    row = db.execute("SELECT * FROM allowance WHERE k=?", (k,)).fetchone()
    if not row:
        raise ValueError("unregistered window")
    return Policy(*json.loads(row["policy"])), Reading(*json.loads(row["reading"])) if row["reading"] else None


def _access_decision(reading):
    return reading is not None and (reading.blocked or reading.remaining is not None)


def _provider_blocked(db, w, now):
    # The JSON keys have a canonical prefix through the period kind. Range
    # bounds use the existing key indexes and avoid scanning unrelated pools.
    prefix = json.dumps(astuple(w)[:5])[:-1] + ","
    bounds = (prefix, prefix[:-1] + "-")
    row = db.execute("""SELECT blocked FROM (
        SELECT checked, 1 AS blocked FROM quota_last_denial WHERE k>=? AND k<?
        UNION ALL
        SELECT checked, blocked FROM quota_access WHERE k>=? AND k<?
        UNION ALL
        SELECT json_extract(reading, '$[0]'), coalesce(json_extract(reading, '$[3]'), 0)
        FROM allowance WHERE k>=? AND k<? AND
            (json_extract(reading, '$[2]') IS NOT NULL OR json_extract(reading, '$[3]')=1)
    ) WHERE blocked=1 OR checked<=? ORDER BY checked DESC, blocked DESC LIMIT 1""",
        (*bounds, *bounds, *bounds, now)).fetchone()
    return bool(row and row[0])


def launch_in(db, op, at):
    """Record a start made outside the GUI relay, in its own transaction. Relay starts are read from its jobs."""
    if not count(at) or not db.execute("SELECT 1 FROM placements WHERE op=? AND booked<=?", (op, at)).fetchone():
        raise ValueError("unbooked start")
    rows = _runs(db, "p.op=?", op).fetchall()
    old = _started(rows[0]) if rows else None
    if old == at:
        return
    if old is not None or any(r["settled"] is not None and r["settled"] < at for r in rows):
        raise ValueError("conflicting start")
    db.execute("INSERT INTO quota_runs(op,started) VALUES(?,?)", (op, at))


def _started(row):
    # Read relay jobs directly: a copy would miss starts by an older release or before migration.
    job = json.loads(row["job"]) if row["job"] else {}
    return job.get("started", job["issued"]) if "run" in job else row["started"]


def _runs(db, where, *values):
    gui = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='gui_jobs'").fetchone()
    return db.execute(f"""SELECT p.k,p.op,p.purpose,coalesce(p.actual,p.estimate) AS amount,p.settled,p.reflected,
                          r.started,r.ended,r.evidence,{'g.data' if gui else 'NULL'} AS job
                          FROM portions p LEFT JOIN quota_runs r ON r.op=p.op
                          {'LEFT JOIN gui_jobs g ON g.booking=p.op' if gui else ''} WHERE {where}""", values)


def _covers(row, when):
    return (when is not None and row["settled"] is not None
            and when >= max(row["settled"], _started(row) or 0, row["ended"] or 0))


def _reconciled(row):
    """A legacy writer may have acknowledged an observation made before the run."""
    return row["reflected"] if _covers(row, row["reflected"]) else None


def _carried(db, w):
    """Started runs of an earlier period in this pool, unless their usage is confirmed to end before this one."""
    # A settlement stamped before its start proves a clock fault, so it cannot place the usage in a period.
    # Older relay writers stored the start only in gui_jobs. Consult that same source before
    # using a settlement timestamp to exclude a completed job from the next period.
    for row in _runs(db, "r.ended>=? OR p.settled IS NULL OR p.settled>=? OR p.settled<r.started OR job IS NOT NULL",
                     w.start, w.start):
        start, settled, bound = _started(row), row["settled"], row["ended"]
        if start is None or not row["amount"]:
            continue
        if bound is None:
            bound = settled if settled is not None and settled >= start else _reconciled(row)
        if bound is not None and bound < w.start:
            continue
        old = Window(*json.loads(row["k"]))
        if old.end <= w.start and astuple(old)[:5] == astuple(w)[:5]:
            yield row, old.unit == w.unit


class Ledger:
    def __init__(self, path):
        self.path = path
        with transaction(path) as db:
            for sql in _TABLES:
                db.execute(sql)

    def configure(self, w, policy):
        """Host policy only. A budget change never clears outstanding operations."""
        shares = (policy.review, policy.emergency, policy.benchmark)
        if (type(policy.protect) is not bool or not all(map(count, shares))
                or (policy.cap is not None and (not count(policy.cap) or sum(shares) > policy.cap))
                or (not policy.protect and policy.cap is None and any(shares))):
            raise ValueError("invalid allocation")
        # Keep the original on-disk shape until the new purpose is actually configured.
        fields = astuple(policy)
        if not policy.benchmark:
            fields = fields[:-1]
        key = w.key()
        with transaction(self.path) as db:
            for row in db.execute("SELECT k FROM allowance WHERE k<>?", (key,)):
                old = Window(*json.loads(row[0]))
                if (astuple(old)[:5] == astuple(w)[:5] and old.end > w.start and w.end > old.start):
                    raise ValueError("overlapping period or changed unit")
            db.execute("""INSERT INTO allowance(k,policy) VALUES(?,?)
                          ON CONFLICT(k) DO UPDATE SET policy=excluded.policy""",
                       (key, json.dumps(fields)))

    def observe(self, w, reading, *, reflected=()):
        """Accept only an explicit per-operation reconciliation, not a guess from a percent delta."""
        k = w.key()
        if (not count(reading.checked) or not count(reading.fresh_until)
                or not w.start <= reading.checked < reading.fresh_until <= w.end
                or (reading.remaining is not None and not count(reading.remaining))
                or type(reading.blocked) is not bool
                or (reading.remaining is None and reflected)):
            raise ValueError("wrong period or missing reconciliation")
        with transaction(self.path) as db:
            _, old = _row(db, k)
            if old and reading.checked < old.checked:
                return False
            for observed in (old, reading):
                if _access_decision(observed):
                    db.execute("""INSERT INTO quota_access VALUES(?,?,?)
                        ON CONFLICT(k) DO UPDATE SET checked=excluded.checked, blocked=excluded.blocked
                        WHERE excluded.checked>quota_access.checked""",
                        (k, observed.checked, observed.blocked))
            if old and old.blocked and reading.remaining is None:
                reading = replace(reading, blocked=True)  # a failed probe cannot clear a denial
            if old and reading.checked == old.checked and reading != old:
                raise ValueError("conflicting observation")
            for op in reflected:
                row = (_runs(db, "p.k=? AND p.op=?", k, op).fetchone()
                       or next((r for r, _ in _carried(db, w) if r["op"] == op), None))
                if not row or not _covers(row, reading.checked):
                    raise ValueError("unconfirmed or later usage")
                if _reconciled(row) is None:
                    db.execute("UPDATE portions SET reflected=? WHERE k=? AND op=?", (reading.checked, row["k"], op))
            db.execute("UPDATE allowance SET reading=? WHERE k=?", (json.dumps(astuple(reading)), k))
            return True

    def settle(self, op, actuals, at):
        """Host-confirmed final consumption, including failures. A lost receipt stays reserved."""
        with transaction(self.path) as db:
            settle_in(db, op, actuals, at)

    def close_run(self, op, ended, evidence, at):
        """Host-confirmed time of the last usage, children included. A report or settlement time is not proof."""
        if not count(ended) or not count(at) or ended > at or not tag(evidence):
            raise ValueError("unconfirmed end")
        with transaction(self.path) as db:
            rows = _runs(db, "p.op=?", op).fetchall()
            begin = _started(rows[0]) if rows else None
            if begin is None or ended < begin or any(
                    (r["settled"] is not None and begin <= r["settled"] < ended)
                    or (r["reflected"] is not None and begin <= r["reflected"] < ended) for r in rows):
                raise ValueError("unknown start or inconsistent end")
            if rows[0]["ended"] is not None and (rows[0]["ended"], rows[0]["evidence"]) != (ended, evidence):
                raise ValueError("conflicting end")
            db.execute("""INSERT INTO quota_runs VALUES(?,?,?,?) ON CONFLICT(op)
                          DO UPDATE SET ended=excluded.ended,evidence=excluded.evidence""",
                       (op, begin, ended, evidence))

    def balance(self, w, now, purpose="work"):
        with transaction(self.path) as db:
            return inspect(db, w, now, purpose)

    def forecast(self, w, since, now):
        """Extrapolate only observed settlements. No synthetic daily limit or automatic grant."""
        if not count(since) or not count(now) or not w.start <= since < now < w.end:
            raise ValueError("wrong forecast period")
        with transaction(self.path) as db:
            balance = inspect(db, w, now, "work")
            spent = db.execute("""SELECT sum(actual) FROM portions
                                  WHERE k=? AND settled>? AND settled<=?""",
                               (w.key(), since, now)).fetchone()[0]
        if spent is None:
            return None
        scale = Fraction(w.end - now, now - since)
        planned = ceil(spent * scale)
        return dict(observed=spent, projected=planned, until=w.end,
                    shortfall=None if balance.available is None else max(0, planned - balance.available))


def settle_in(db, op, actuals, at):
    """Use the same transaction for settlement and the host receipt."""
    if not count(at) or not actuals or not all(map(count, actuals.values())):
        raise ValueError("missing usage")
    rows = db.execute("""SELECT k,actual,booked FROM portions JOIN placements USING(op)
                        WHERE op=?""", (op,)).fetchall()
    amounts = {w.key(): n for w, n in actuals.items()}
    if set(amounts) != {r["k"] for r in rows}:
        raise ValueError("different scopes")
    run = _runs(db, "p.op=?", op).fetchone()
    if run["settled"] is None:  # a replay changes nothing
        if run["ended"] is not None and at < run["ended"]:  # keep the reservation until resolved
            raise ValueError("inconsistent settlement")
        begin = _started(run)
        if begin is not None and at < begin:  # accepted, but keep the start so that the fault stays visible
            db.execute("INSERT OR IGNORE INTO quota_runs(op,started) VALUES(?,?)", (op, begin))
    for r in rows:
        n = amounts[r["k"]]
        if at < r["booked"] or (r["actual"] is not None and r["actual"] != n):
            raise ValueError("inconsistent settlement")
        db.execute("""UPDATE portions SET actual=?,settled=? WHERE op=? AND k=? AND actual IS NULL""",
                   (n, at, op, r["k"]))


def inspect(db, w, now, purpose):
    if purpose not in {"review", "emergency", "work", "benchmark"} or not count(now):
        raise ValueError("invalid usage context")
    k = w.key()
    policy, r = _row(db, k)
    current = w.start <= now < w.end
    fresh = current and r and r.checked <= now < r.fresh_until
    remaining = r.remaining if fresh else None
    state = ("period" if not current else "missing" if not r or r.remaining is None
             else "fresh" if fresh else "stale")
    used = {}
    pending = 0
    for row in _runs(db, "p.k=?", k):
        used[row["purpose"]] = used.get(row["purpose"], 0) + row["amount"]
        if _reconciled(row) is None:
            pending += row["amount"]
    # Usage in this period is possible but its share is unknown: hold it all, outside the protected shares.
    carried, unattributed, unmatched = 0, 0, False
    for row, same_unit in _carried(db, w):
        if same_unit:
            carried += row["amount"]
            unattributed += row["amount"] if row["ended"] is None else 0
            pending += row["amount"] if _reconciled(row) is None else 0
        else:  # An official value cannot show how much of a local cap in another unit was used.
            if policy.cap is not None or (policy.protect and _reconciled(row) is None):
                unmatched = True
    # A charge draws down its own protected share, never another purpose’s share.
    keep = sum(max(0, getattr(policy, p) - used.get(p, 0))
               for p in ("review", "emergency", "benchmark") if p != purpose)
    left = None if policy.cap is None else policy.cap - sum(used.values()) - carried
    provider = None if remaining is None else remaining - pending
    def room(*amounts):
        values = [v for v in amounts if v is not None]
        return min(values) - keep if values else None
    hard = room(left, provider if policy.protect else None)
    refused = not current or _provider_blocked(db, w, now) or (policy.protect and remaining is None)
    return Balance(state, r.checked if r else None, w.end, remaining, pending, left, keep,
                   room(left, provider), hard, refused or unmatched, unattributed, unmatched, refused)
