"""Observe the 74 receiver in isolated SQLite databases, without reading predictions."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger74 import _deliver

KINDS = {"F":"finish", "P":"parent", "C":"child", "X":"child", "Y":"parent", "R":"retry"}


def observe(trace, spare):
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
        start = None
        for i, event in enumerate(trace, 1):
            if event == "D":
                db.execute("INSERT INTO slot VALUES('a',2)")
            else:
                _deliver(db, True, KINDS[event], job="b" if event=="Y" else "a",
                         gen=0 if event=="X" else 1, value="completed" if event=="F" else None)
            count, = db.execute("SELECT count(*) FROM event WHERE kind='start' AND gen=2").fetchone()
            if count and start is None:
                start = i
            if count > 1 or count != db.execute("SELECT count(*) FROM attempt WHERE gen=2").fetchone()[0]:
                raise ValueError(("duplicate or missing start", trace, i))
        current = "SELECT result FROM attempt WHERE job='a' AND gen=1"
        result, = db.execute(current).fetchone()
        if result is not None:
            _deliver(db, True, "finish", value="late")
            if db.execute(current).fetchone() != ("completed",):
                raise ValueError(("overwritten", trace))
        effects = dict(db.execute("""SELECT kind,count(*) FROM event WHERE gen=1
                      AND kind IN ('final','released','billed') GROUP BY kind"""))
        expected = int(all(c in trace for c in "FPC"))
        if (int(result is not None) != expected or
                any(effects.get(k,0) != expected for k in ("final", "released", "billed"))):
            raise ValueError(("settlement", trace, result, effects))
        return start, expected
