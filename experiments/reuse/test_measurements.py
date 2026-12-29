"""AT-23/49. Rebuild two read models from the same scoped, immutable observations."""
import json
import sqlite3
import sys
import unittest
from itertools import permutations
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "modules/design_cycle")]
from engine import load_cartridge
from process_plan import compile_plan
from recovery import compare


class Cohort(NamedTuple):
    tenantId: str = "t"
    projectId: str = "p"
    contractId: str = "c"
    product: str = "one"
    revision: str = "v2"
    condition: str = "local"
    period: str = "w1"


class Attempt(NamedTuple):
    requestId: str = "request"
    runId: str = "root"
    workerId: str = "worker"
    controlEpoch: int = 1
    assignmentEpoch: int = 1


class Fact(NamedTuple):
    key: str  # stable upstream sample, usage opportunity or incident, not message ID
    kind: str = "delta"
    unit: str = "token"
    attempt: Attempt = Attempt()
    cohort: Cohort = Cohort()
    source: str = "record"


# Expected slots come from the execution/deployment records, not the list of received values.
# A receipt is immutable. Never choose "first arrived" when the same fact disagrees.
SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE expected(id TEXT PRIMARY KEY, cohort TEXT, kind TEXT, unit TEXT, source TEXT,
    sample TEXT, parent TEXT, UNIQUE(cohort,source,unit,sample)) STRICT;
CREATE TABLE receipt(id TEXT REFERENCES expected, payload TEXT NOT NULL, PRIMARY KEY(id,payload)) STRICT;
CREATE VIEW observation AS
  SELECT e.*, count(r.id) n, CASE WHEN count(r.id)=1 THEN min(payload) END data
  FROM expected e LEFT JOIN receipt r ON r.id=e.id GROUP BY e.id;
CREATE VIEW meter AS
  SELECT *, json_extract(data,'$[0]') amount FROM observation WHERE kind IN ('delta','total');
CREATE VIEW opportunity AS
  SELECT *, json_extract(data,'$[0]') status, json_extract(data,'$[1]') intervention,
         json_extract(data,'$[2]') recurrence FROM observation WHERE kind='use';
"""


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def register(db, fact, parent=None):
    if fact.kind == "use" and fact.unit != "opportunity":
        raise ValueError("one opportunity per use record")
    db.execute("INSERT INTO expected VALUES(?,?,?,?,?,?,?)",
               (encode(fact), encode(fact.cohort), fact.kind, fact.unit, fact.source, fact.key, parent))


def receive(db, fact, *payload):
    def nonnegative(n):
        return type(n) is int and 0 <= n <= 2**63 - 1

    match fact.kind, payload:
        case ("delta" | "total"), (n,):
            valid = n is None or nonnegative(n)
        case "use", ("used", action, recurrence):
            valid = all(v is None or (nonnegative(v) and v < 2) for v in (action, recurrence))
        case "use", (reason,):
            valid = reason in ("not_shown", "ineligible", "rejected", "failed", "unobserved")
        case "incident", (start, end):
            valid = nonnegative(start) and (end is None or (nonnegative(end) and end >= start))
        case _:
            valid = False
    if not valid:
        raise ValueError("invalid observation")
    db.execute("INSERT INTO receipt VALUES(?,?) ON CONFLICT DO NOTHING", (encode(fact), encode(payload)))


def usage(db, cohort=Cohort(), unit="token"):
    # In this fixture each parent covers exactly the declared disjoint deltas in its group.
    return db.execute("""
        WITH groups_ AS (
          SELECT parent, sum(amount) FILTER(WHERE kind='delta') known,
                 count(*) FILTER(WHERE amount IS NULL) gaps,
                 count(*) FILTER(WHERE kind='total') parents,
                 max(amount) FILTER(WHERE kind='total') reported
          FROM meter WHERE cohort=? AND unit=? GROUP BY source, parent)
        SELECT sum(known), sum(gaps),
          CASE WHEN sum(gaps)=0 AND count(*) FILTER(WHERE parents>1 OR
             (parents=1 AND (parent IS NULL OR reported IS NOT known)))=0 THEN sum(known) END
        FROM groups_""", (encode(cohort), unit)).fetchone()


def effect(db, cohort=Cohort()):
    # Observed counts remain visible. An absent opportunity can change the denominator.
    return db.execute("""
        WITH counts AS (
          SELECT count(*) planned, count(*) FILTER(WHERE status IS NULL OR status='unobserved') gaps,
                 count(*) FILTER(WHERE status='used') uses, sum(intervention) actions, sum(recurrence) returns_,
                 count(intervention) known_actions, count(recurrence) known_returns
          FROM opportunity WHERE cohort=?)
        SELECT planned, gaps, uses, actions, returns_,
          CASE WHEN gaps=0 AND uses=known_actions THEN 1.0*actions/nullif(uses,0) END,
          CASE WHEN gaps=0 AND uses=known_returns THEN 1.0*returns_/nullif(uses,0) END
        FROM counts""", (encode(cohort),)).fetchone()


class Measurements(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)

    def test_meter_replays(self):
        db = self.db
        a = Fact("x", attempt=Attempt(runId="child-A"))
        b = Fact("y", attempt=Attempt(runId="child-B"))
        other, total = Fact("z"), Fact("parent", "total")
        for item in (a, b, total):
            register(db, item, "root")
        register(db, other)
        # Independent records for a caller/actual model, verdict and rework are joined via the fact.
        db.execute("CREATE TABLE run_detail(id TEXT PRIMARY KEY, caller, model, verdict, rework)")
        db.executemany("INSERT INTO run_detail VALUES(?,?,?,?,?)",
                       [(encode(a), "A", "same", "accepted", 0), (encode(b), "B", "same", "rejected", 1)])
        for order in permutations([(a, 7), (b, 4), (other, 2), (total, 11), (a, 7)]):
            db.execute("DELETE FROM receipt")
            for row in order:
                receive(db, *row)
            self.assertEqual(db.execute("SELECT sum(amount) FROM meter").fetchone(), (24,))
            self.assertEqual(usage(db), (13, 0, 13))
        self.assertEqual(db.execute("""SELECT caller,model,verdict,rework,sum(amount) FROM meter
            LEFT JOIN run_detail USING(id) WHERE kind='delta'
            GROUP BY caller,model,verdict,rework ORDER BY caller""").fetchall(),
            [(None, None, None, None, 2), ("A", "same", "accepted", 0, 7), ("B", "same", "rejected", 1, 4)])
        self.assertEqual(db.execute("""SELECT parent,sum(amount) FROM meter WHERE kind='delta'
                                     GROUP BY parent ORDER BY parent""").fetchall(), [(None, 2), ("root", 11)])

    def test_source_mislabels_rollup_as_delta(self):
        # The same numbers can represent four separate charges or three plus a subtotal.
        # No value-based rule can distinguish them without a reliable source contract.
        for key, value in (("x", 7), ("y", 4), ("z", 2), ("subtotal", 11)):
            row = Fact(key)
            register(self.db, row)
            receive(self.db, row, value)
        self.assertEqual(usage(self.db), (24, 0, 24))
        with self.assertRaises(sqlite3.IntegrityError):
            register(self.db, Fact("subtotal", "total"), "root")

    def test_partial_late_and_conflicting_reports(self):
        db = self.db
        one, two, parent = Fact("a"), Fact("b"), Fact("parent", "total")
        for item in (one, two, parent):
            register(db, item, "p")
        receive(db, parent, 11)
        receive(db, one, 7)
        self.assertEqual(usage(db), (7, 1, None))
        receive(db, two, 4)
        self.assertEqual(usage(db), (11, 0, 11))
        for reports in ((7, 8), (8, 7)):
            db.execute("DELETE FROM receipt WHERE id=?", (encode(one),))
            for amount in reports:
                receive(db, one, amount)
            self.assertEqual(usage(db), (4, 1, None))
        db.execute("DELETE FROM receipt")
        for row in [(parent, 15), (one, 7), (two, 4)]:
            receive(db, *row)
        self.assertEqual(usage(db), (11, 0, None))  # no inference about the residual 4
        with self.assertRaises(ValueError):
            receive(db, one, 7, "unrequested-field")
        with self.assertRaises(ValueError):
            receive(db, one, -1)

    def test_identity_and_units(self):
        db = self.db
        base = Fact("k")
        register(db, base)
        receive(db, base, 0)
        for field in Cohort._fields:
            moved = base._replace(cohort=Cohort()._replace(**{field: "other"}))
            with self.assertRaises(sqlite3.IntegrityError):
                receive(db, moved, 4)
            register(db, moved)
            receive(db, moved, 4)
            self.assertEqual(usage(db, moved.cohort), (4, 0, 4))
        for field in Attempt._fields:
            shifted = base._replace(attempt=Attempt()._replace(**{field: 2 if field.endswith("Epoch") else "a"}))
            with self.assertRaises(sqlite3.IntegrityError):
                receive(db, shifted, 5)
        self.assertEqual(usage(db), (0, 0, 0))
        for i, name in enumerate(("resume", "capacity", "resume")):
            data = (ROOT / f"docs/design/examples/{name}.json").read_bytes()
            self.assertEqual(compile_plan(json.loads(data))["mode"], "plan-only")
            sample = Fact(str(i), unit="byte", attempt=Attempt(runId=f"r{i}"))
            register(db, sample)
            for _ in range(2):
                receive(db, sample, len(data))
        self.assertEqual(usage(db, unit="byte"), (1061, 0, 1061))
        register(db, Fact("unknown"))
        receive(db, Fact("unknown"), None)
        self.assertEqual(usage(db), (0, 1, None))
        self.assertEqual(usage(db, unit="yen"), (None, None, None))

    def test_effect_replays_and_conflict(self):
        db = self.db
        a, b, c, d = [Fact(k, "use", "opportunity") for k in "abcd"]
        for item in (a, b, c, d):
            register(db, item)
        rows = [(a, "used", 1, 0), (b, "used", 0, 1), (c, "failed"), (d, "rejected")]
        for order in permutations([*rows, rows[0]]):
            db.execute("DELETE FROM receipt")
            for row in order:
                receive(db, *row)
            raw = [row[2] for row in order if row[1] == "used"]
            self.assertEqual((sum(raw), len(raw)), (2, 3))
            self.assertEqual(effect(db), (4, 0, 2, 1, 1, .5, .5))
        receive(db, a, "used", 0, 0)
        self.assertEqual(effect(db), (4, 1, 1, 0, 1, None, None))

    def test_unobserved_and_unused(self):
        with self.assertRaises(ValueError):
            register(self.db, Fact("wrong", "use", "token"))
        db = self.db
        cases = [Fact(str(i), "use", "opportunity") for i in range(7)]
        for item in cases:
            register(db, item)
        for item, reason in zip(cases, ("not_shown", "ineligible", "rejected", "failed", "unobserved")):
            receive(db, item, reason)
        self.assertEqual(effect(db), (7, 3, 0, None, None, None, None))
        receive(db, cases[5], "used", 0, None)
        self.assertEqual(effect(db), (7, 2, 1, 0, None, None, None))
        receive(db, cases[6], "used", 1, 1)
        self.assertEqual(effect(db), (7, 1, 2, 1, 1, None, None))

    def test_scope_ambiguity_and_missing_denominator(self):
        db = self.db
        a, b = [Fact(k, "use", "opportunity") for k in "ab"]
        register(db, a)
        receive(db, a, "used", 0, 0)
        # An opportunity omitted by the source is invisible, even if every receipt is valid.
        self.assertEqual(effect(db)[-2:], (0., 0.))
        register(db, b)
        self.assertEqual(effect(db)[-2:], (None, None))
        for field in ("revision", "product", "condition", "period"):
            other = b._replace(cohort=Cohort()._replace(**{field: "old"}))
            register(db, other)
            receive(db, other, "used", 1, 1)
            self.assertEqual(effect(db, other.cohort)[-2:], (1., 1.))
            self.assertEqual(effect(db)[-2:], (None, None))
        receive(db, b, "used", 1, None)
        self.assertEqual(effect(db), (2, 0, 2, 1, 0, .5, None))
        # No eligible use is different from a measured zero-intervention rate.
        unused = a._replace(cohort=Cohort(revision="v3"))
        register(db, unused)
        receive(db, unused, "ineligible")
        self.assertEqual(effect(db, unused.cohort), (1, 0, 0, None, None, None, None))

    def test_recovery(self):
        db = self.db
        pack = load_cartridge("unharness")
        event = pack["events"][pack["review"]["retry"]]
        paths = compare(pack["model"], event)["cases"]
        start = event["start"]
        register(db, Fact("missing", "incident", "s"))
        for name in ("immediate", "spread", "open"):
            item = Fact(name, "incident", "s")
            register(db, item)
            finish = None if name == "open" else event["end"] + paths[name]["clear_after_s"]
            receive(db, item, start, finish)
            receive(db, item, start, finish)
        self.assertEqual(db.execute("""SELECT sample, n, json_extract(data,'$[1]')-json_extract(data,'$[0]')
            FROM observation WHERE cohort=? AND kind='incident' ORDER BY sample""",
            (encode(Cohort()),)).fetchall(),
            [("immediate", 1, 30), ("missing", 0, None), ("open", 1, None), ("spread", 1, 40)])
        with self.assertRaises(ValueError):
            receive(db, item, start, start - 1)
        self.assertEqual(event["end"] - start, 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
