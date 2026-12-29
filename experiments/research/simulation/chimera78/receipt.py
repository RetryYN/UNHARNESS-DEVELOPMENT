"""Independent receiver reference. No predictions enter SQLite."""
from collections import Counter
from contextlib import closing
from fractions import Fraction
from itertools import permutations, product
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger74 import _deliver


def receipts(groups, spare, until):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE attempt(job,gen,worker,result,PRIMARY KEY(job,gen));
            CREATE TABLE slot(job,gen,PRIMARY KEY(job,gen));
            CREATE TABLE event(seq INTEGER PRIMARY KEY,job,gen,kind,value);
            INSERT INTO attempt VALUES('a',1,'old',NULL);
            INSERT INTO slot VALUES('a',1);
            INSERT INTO event(job,gen,kind) VALUES('a',1,'start');
        """)
        if spare:
            db.execute("INSERT INTO slot VALUES('a',2)")
        first = 0
        for t, batch in enumerate(groups, 1):
            for event in batch:
                if event == "D":
                    db.execute("INSERT OR IGNORE INTO slot VALUES('a',2)")
                elif event == "V":
                    # Only unconsumed reservations may be withdrawn.
                    db.execute("""DELETE FROM slot WHERE gen=2 AND NOT EXISTS
                                  (SELECT 1 FROM attempt WHERE gen=2)""")
                elif event == "R":
                    _deliver(db, t <= until, "retry")
                    n, = db.execute("SELECT count(*) FROM event WHERE gen=2 AND kind='start'").fetchone()
                    if n and not first:
                        first = t
                    if n > 1:
                        raise ValueError(("duplicate", groups))
                elif event == "F":
                    _deliver(db, True, "finish", value="complete")
                elif event in "PY":
                    _deliver(db, True, "parent", job="b" if event=="Y" else "a")
                elif event in "CX":
                    _deliver(db, True, "child", gen=0 if event=="X" else 1)
                else:
                    raise ValueError(event)
        should_settle = set("FPC") <= set("".join(groups))
        counts = dict(db.execute("""SELECT kind,count(*) FROM event
                                    WHERE gen=1 GROUP BY kind"""))
        if any(counts.get(k,0) != should_settle for k in ("final","released","billed")):
            raise ValueError(("settlement", groups))
        if db.execute("SELECT count(*) FROM attempt WHERE gen=2").fetchone()[0] != bool(first):
            raise ValueError(("audit", groups))
        return first


def orders(batch, weight):
    # Enumerate identities first. Several distinct draws can spell the same string.
    table = Counter()
    for indices in permutations(range(len(batch))):
        order = "".join(batch[i] for i in indices)
        rates = [weight if e=="R" else 1 for e in order]
        p = Fraction(1)
        for i, rate in enumerate(rates):
            p *= Fraction(rate, sum(rates[i:]))
        table[order] += p
    return sorted(table.items())


def observe(row):
    events = [orders(g, row["weight"]) for g in row["groups"]]
    for selection in product(*events):
        path, probabilities = zip(*selection)
        mass = Fraction(1)
        for p in probabilities:
            mass *= p
        yield path, receipts(path, row["spare"], row["until"]), mass
