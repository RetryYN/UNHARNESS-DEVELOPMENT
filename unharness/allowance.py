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
    """CREATE TABLE IF NOT EXISTS placements (
         op TEXT PRIMARY KEY, binding TEXT NOT NULL, route TEXT NOT NULL, booked INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS portions (
         k TEXT, op TEXT, purpose TEXT NOT NULL, estimate INTEGER NOT NULL,
         actual INTEGER, settled INTEGER, reflected INTEGER, PRIMARY KEY(k,op))""",
    "CREATE INDEX IF NOT EXISTS portions_by_op ON portions(op)",
)


def _row(db, k):
    row = db.execute("SELECT * FROM allowance WHERE k=?", (k,)).fetchone()
    if not row:
        raise ValueError("unregistered window")
    return Policy(*json.loads(row["policy"])), Reading(*json.loads(row["reading"])) if row["reading"] else None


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
            if old and old.blocked and reading.remaining is None:
                reading = replace(reading, blocked=True)  # a failed probe cannot clear a denial
            if old and reading.checked == old.checked and reading != old:
                raise ValueError("conflicting observation")
            for op in reflected:
                row = db.execute("SELECT settled FROM portions WHERE k=? AND op=?", (k, op)).fetchone()
                if not row or row["settled"] is None or row["settled"] > reading.checked:
                    raise ValueError("unconfirmed or later settlement")
                db.execute("UPDATE portions SET reflected=coalesce(reflected,?) WHERE k=? AND op=?",
                           (reading.checked, k, op))
            db.execute("UPDATE allowance SET reading=? WHERE k=?", (json.dumps(astuple(reading)), k))
            return True

    def settle(self, op, actuals, at):
        """Host-confirmed final consumption, including failures. A lost receipt stays reserved."""
        with transaction(self.path) as db:
            settle_in(db, op, actuals, at)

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
    for row in db.execute("""SELECT purpose, sum(coalesce(actual,estimate)) AS amount,
                       sum(CASE WHEN reflected IS NULL THEN coalesce(actual,estimate) ELSE 0 END) AS pending
                       FROM portions WHERE k=? GROUP BY purpose""", (k,)):
        used[row["purpose"]] = row["amount"]
        pending += row["pending"]
    # A charge draws down its own protected share, never another purpose’s share.
    keep = sum(max(0, getattr(policy, p) - used.get(p, 0))
               for p in ("review", "emergency", "benchmark") if p != purpose)
    left = None if policy.cap is None else policy.cap - sum(used.values())
    provider = None if remaining is None else remaining - pending
    def room(*amounts):
        values = [v for v in amounts if v is not None]
        return min(values) - keep if values else None
    hard = room(left, provider if policy.protect else None)
    blocked = not current or bool(r and r.blocked) or (policy.protect and remaining is None)
    return Balance(state, r.checked if r else None, w.end, remaining, pending, left, keep,
                   room(left, provider), hard, blocked)
