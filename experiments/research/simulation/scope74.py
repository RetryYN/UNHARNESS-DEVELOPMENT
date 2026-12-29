"""Supplemental AT-33 counterexample from L4-data. Verified upstream scope is assumed."""
import json
import sqlite3
from contextlib import closing

from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH.parents[1] / "modules/design_cycle"))
from engine import decide, facts

FIELDS = ("tenant_id","project_id","run_id","control_epoch","assignment_epoch","worker_id")
ACTIVE = ("local","project","a",2,2,"pc1")


def identity(scope, narrow=False):
    if (not isinstance(scope,tuple) or len(scope)!=6
            or any(type(v) is not str or not v.strip() for v in (scope[0],scope[1],scope[2],scope[5]))
            or any(type(v) is not int or v < 1 for v in scope[3:5])):
        raise ValueError("incomplete attempt identity")
    # The narrow projection is an intentionally inadequate comparison adapter.
    return (scope[2] if narrow else json.dumps(scope,separators=(",",":")),scope[4])


def candidate(pack, active, child_scopes, *, narrow=False, unavailable=()):
    try:
        target, revision = identity(active,narrow)
        valid = [identity(scope,narrow) for scope in child_scopes]
    except ValueError:
        return "hold"
    ev = [x for x in facts(pack,target,revision) if x["key"]!="child"]
    ev.extend(dict(kind="exit",key="child",target=k,revision=r) for k,r in valid)
    return decide(pack,target,revision,ev,unavailable=unavailable)["status"]


def replay(pack):
    """Persist incoming receipts and test each stage from a separate scoped query."""
    cases = {}
    for i,key in enumerate(FIELDS):
        wrong = list(ACTIVE)
        wrong[i] = 1 if isinstance(ACTIVE[i],int) else "other"
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE exit(tenant,project,run,control,assignment,worker);
                CREATE TABLE old_attempt(pending,final,released,billed,starts);
                INSERT INTO old_attempt VALUES(1,0,0,0,0);
            """)
            stages = []
            for receipt in (tuple(wrong),ACTIVE,tuple(wrong),ACTIVE):
                with db:
                    db.execute("INSERT INTO exit VALUES(?,?,?,?,?,?)", receipt)
                    db.execute("""UPDATE old_attempt SET pending=0,final=final+1,released=released+1,
                               billed=billed+1,starts=starts+1 WHERE pending=1 AND EXISTS
                               (SELECT 1 FROM exit WHERE tenant=? AND project=? AND run=?
                                AND control=? AND assignment=? AND worker=?)""", ACTIVE)
                stored = db.execute("SELECT * FROM exit ORDER BY rowid").fetchall()
                actual = list(db.execute("SELECT * FROM old_attempt").fetchone())
                stages.append(dict(narrow=candidate(pack,ACTIVE,stored,narrow=True),
                                   scoped=candidate(pack,ACTIVE,stored),ledger=actual))
            cases[key] = stages
    return dict(columns=["pending","final","released","billed","starts"],cases=cases,
                narrow_false_ready=[k for k,v in cases.items() if v[0]["narrow"]=="ready"],
                scoped_ok=all(s["scoped"] == ("ready" if i else "hold") and
                              s["ledger"] == ([0,1,1,1,1] if i else [1,0,0,0,0])
                              for v in cases.values() for i,s in enumerate(v)))
