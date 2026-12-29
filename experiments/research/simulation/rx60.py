"""Isolated AT-32/33 receiver. Database rows stand in for launches and settlement.
The correction keeps the stimuli. It deduplicates notification receipts, restores
only the standby path on common failure and still holds on missing exit evidence.
"""
import argparse
from contextlib import closing
import json
import random
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory


def sheets():
    singles = "ok notify display intake restart charge late shared waiting leak failover"
    pairs = ["charge display", "late intake", "notify restart", "late display"]
    scenarios = [(s.split(), variant) for s in singles.split()+pairs for variant in (0,1)]
    random.Random(60).shuffle(scenarios)
    return {f"R{i:03}":case for i,case in enumerate(scenarios,1)}


def apply(db, faults, variant, fixed):
    db.executescript("""
        CREATE TABLE route(name TEXT PRIMARY KEY, domain TEXT);
        CREATE TABLE evidence(name TEXT PRIMARY KEY);
        CREATE TABLE receipt(seq INTEGER PRIMARY KEY, stage TEXT, ticket INTEGER,
                             delivery_index INTEGER, UNIQUE(stage,ticket,delivery_index));
        CREATE TABLE outcome(attempt INTEGER PRIMARY KEY, generation INTEGER);
        CREATE TABLE reservation(ticket INTEGER PRIMARY KEY);
    """)
    links = [("primary","inlet"),("standby","inlet")]
    if "shared" in faults and fixed:
        links[1] = ("standby","separate")
    db.executemany("INSERT INTO route VALUES (?,?)",links)
    if "shared" in faults:
        db.execute("DELETE FROM route WHERE domain='inlet'")
    if "failover" in faults:
        db.execute("DELETE FROM route WHERE name='primary'")
    for i,role in enumerate(("parent","child")):
        if "waiting" not in faults or i!=variant:
            db.execute("INSERT INTO evidence VALUES (?)",(role,))

    def record(stage, ticket, replay):
        # Two arrivals carry the same logical key. Faults give redelivery a new key.
        for copy in range(1+int(replay in faults)):
            db.execute("INSERT OR IGNORE INTO receipt(stage,ticket,delivery_index) VALUES (?,?,?)",
                       (stage,ticket,0 if fixed else copy))

    def ids(stage):
        return [r[0] for r in db.execute("SELECT seq FROM receipt WHERE stage=? ORDER BY seq",(stage,))]

    record("requests",100+variant,"intake")
    if not db.execute("SELECT 1 FROM route").fetchone():
        return
    if db.execute("SELECT count(*) FROM evidence").fetchone()[0]!=2:
        return
    for request in ids("requests"):
        db.execute("SAVEPOINT allocation")
        db.execute("INSERT INTO reservation VALUES (?)",(request,))
        if "leak" in faults:  # interrupt after reservation, before launch
            if fixed:
                db.execute("ROLLBACK TO allocation")
            db.execute("RELEASE allocation")
            continue
        record("attempts",request,"restart")
        db.execute("RELEASE allocation")

    generation = 2+variant
    for attempt,request in db.execute("SELECT seq,ticket FROM receipt WHERE stage='attempts'").fetchall():
        db.execute("INSERT INTO outcome VALUES (?,?)",(attempt,generation))
        if "late" in faults:
            old = generation-1
            db.execute("UPDATE outcome SET generation=? WHERE attempt=? AND (? OR generation=?)",
                       (old,attempt,not fixed,old))
        db.execute("DELETE FROM reservation WHERE ticket=?",(request,))
        record("released",attempt,None)
        record("billed",attempt,"charge")
        record("delivered",attempt,"notify")
    for notice in ids("delivered"):
        record("signals",notice,"display")


def observe(case_id, case, fixed):
    faults,variant = case
    with TemporaryDirectory() as root:
        path = Path(root)/"receiver.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            apply(db,faults,variant,fixed)
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            stages = dict(db.execute("SELECT stage,count(*) FROM receipt GROUP BY stage"))
            row = {name:stages.get(name,0) for name in
                   ("requests","attempts","released","billed","delivered","signals")}
            final,stale = db.execute("SELECT count(*),coalesce(max(generation<?),0) FROM outcome",
                                     (2+variant,)).fetchone()
            return dict(id=case_id,**row,final=final,stale=stale,
                        routes=db.execute("SELECT count(*) FROM route").fetchone()[0],
                        pending=db.execute("SELECT count(*) FROM reservation").fetchone()[0])


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--fixed",action="store_true")
    modes.add_argument("--key",action="store_true")
    args = parser.parse_args()
    if args.key:
        result = {k:f[0] if len(f)==1 else "multiple" for k,(f,_) in sheets().items()}
    else:
        result = [observe(k,v,args.fixed) for k,v in sheets().items()]
    print(json.dumps(result,separators=(",",":")))
