"""Compare a removable aggregate and retained queries using synthetic input."""
from contextlib import closing
from random import Random
from statistics import median
from time import perf_counter_ns
import sqlite3

SIZES = [24,240,2400,24000]
SCOPES = ("stats","reads")
COUNT = "SELECT count(*) FROM "
DROP = COUNT+"gate_runs WHERE coalesce(plan_id, '') = ''"


def require(ok):
    if not ok:
        raise ValueError("unexpected synthetic contract, fixture, or trial")


def load(label):
    if label == "design":
        return dict(ref="synthetic", design=dict(remove="blank", retained=["gate", "workflow"],
                                                  keep_counts=2, drop_counts=1),
                    fixture={"gate_runs": "gate_run_id gate_id plan_id status checked_at evidence_path".split(),
                             "workflow_runs": ("workflow_run_id plan_id name workflow phase status "
                                               "payload human_required created").split()})
    if label == "forecast":
        profiles = {f"{scope}-{n}": [[n*(10 if scope == "stats" else 80) + i, n*2]
                                     for i in range(7)] for scope in SCOPES for n in SIZES}
        return dict(profiles=profiles, sqlite=sqlite3.sqlite_version, plans={"filtered":"synthetic"},
                    predictions=predict(load("design"), profiles))
    if label == "runs":
        rows = {}
        for scope in SCOPES:
            for n in SIZES:
                key = f"{scope}-{n}"
                count = n * (11 if scope == "stats" else 85)
                rows[key] = [[[m, count - (n*2 if m == "remove" else 0)] for m in names]
                             for names in order(key)]
        return rows
    raise ValueError("unknown aggregate panel")


def database(n,meta):
    require(meta == load("design") and n in SIZES)
    db = sqlite3.connect(":memory:")
    for table,names in meta["fixture"].items():
        defs = [x+(" INTEGER" if x=="human_required" else " TEXT") for x in names]
        defs[0] += " PRIMARY KEY"
        db.execute(f"CREATE TABLE {table} ({','.join(defs)})")
    for i in range(n):
        key = f"row-{i:08}"
        plan = (None,"","p","q")[i%4]
        db.execute("INSERT INTO gate_runs VALUES(?,?,?,?,?,?)",
                   (key,"g",plan,"ok","2000-01-01",f"traces/{key}"))
        db.execute("INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?,?)",
                   (key,plan,"d","example","phase","ready",None,0,"2000-01-01"))
    db.commit()
    db.execute("PRAGMA query_only = ON")
    return db


def batch(db,scope,n,mode):
    loops = max(1,(60000 if scope=="stats" else 6000)//n)
    diagnostic = mode=="profile"
    removed_ns = 0
    start = perf_counter_ns()
    for _ in range(loops):
        if scope=="reads":
            gate = db.execute("SELECT gate_run_id,gate_id,plan_id,status,checked_at,evidence_path "
                              "FROM gate_runs").fetchall()
            workflow = db.execute("SELECT workflow_run_id,plan_id,workflow,phase FROM workflow_runs "
                                  "WHERE workflow='example'").fetchall()
            require(len(gate)==len(workflow)==n)
            del gate,workflow
        a = db.execute(COUNT+"gate_runs").fetchone()[0]
        b = db.execute(COUNT+"workflow_runs").fetchone()[0]
        if mode!="remove":
            if diagnostic:
                t = perf_counter_ns()
            blank = db.execute(DROP).fetchone()[0]
            if diagnostic:
                removed_ns += perf_counter_ns()-t
            require(blank==n//2)
        require(a==b==n)
    total = perf_counter_ns()-start
    return [total/loops,removed_ns/loops] if diagnostic else total/loops


def predict(meta,profiles):
    require(meta == load("design"))
    d = meta["design"]
    proxy = d["drop_counts"]/(d["drop_counts"]+d["keep_counts"])
    out = {}
    for scope in SCOPES:
        for n in SIZES:
            key = f"{scope}-{n}"
            rows = profiles[key]
            require(len(rows)==7 and all(0<b<a for a,b in rows))
            rate = median(b/a for a,b in rows)
            out[key] = dict(design=proxy,diagnosis=rate,old_ns=median(a for a,b in rows),
                            keep_or_drop=["drop" if r>=.05 else "keep" for r in (proxy,rate)])
    return out


def prepare():
    meta = load("design")
    profiles = {}
    query_plans = {}
    for scope in SCOPES:
        for n in SIZES:
            with closing(database(n,meta)) as db:
                for kind,sql in (("all",COUNT+"gate_runs"),("filtered",DROP)):
                    query_plans[kind] = db.execute("EXPLAIN QUERY PLAN "+sql).fetchone()[-1]
                require(all(query_plans.values()))
                rows = [batch(db,scope,n,"profile") for _ in range(7)]
                profiles[f"{scope}-{n}"] = rows
    return dict(sqlite=sqlite3.sqlite_version,plans=query_plans,profiles=profiles,
                predictions=predict(meta,profiles))


def order(key):
    rng = Random(key+"-coverage-v1")
    for _ in range(9):
        yield rng.sample(["keep","remove"],2)


def frozen():
    meta,forecast = load("design"),load("forecast")
    require(predict(meta,forecast["profiles"])==forecast["predictions"])
    return meta,forecast


def run():
    meta,forecast = frozen()
    require(forecast["sqlite"]==sqlite3.sqlite_version)
    results = {}
    for key in forecast["predictions"]:
        scope,n = key.split("-")
        with closing(database(int(n),meta)) as db:
            results[key] = [[[m,batch(db,scope,int(n),m)] for m in names] for names in order(key)]
    return results


def score():
    _,forecast = frozen()
    trials = load("runs")
    require(trials.keys()==forecast["predictions"].keys())
    rows = {}
    for key,group in trials.items():
        for row,names in zip(group,order(key),strict=True):
            require([m for m,t in row]==names and all(t>0 for m,t in row))
        base,after = [median(t for row in group for m,t in row if m==method)
                      for method in ("keep","remove")]
        gain = 1-after/base
        rows[key] = dict(old_ns=base,new_ns=after,gain=gain)
        for method in ("design","diagnosis"):
            rate = forecast["predictions"][key][method]
            rows[key][method] = dict(hit=(gain>=.05)==(rate>=.05),
                                     pp=100*abs(rate-gain),
                                     error_pct=100*abs(rate-gain)/gain if gain>=.05 else None)
    report = {}
    for method in ("design","diagnosis"):
        numbers = [r[method] for r in rows.values()]
        err = [r["error_pct"] for r in numbers if r["error_pct"] is not None]
        report[method] = dict(n=len(numbers),correct=sum(r["hit"] for r in numbers),
            shorter=len(err),within20=sum(e<=20 for e in err),median_error_pct=median(err) if err else None,
            median_pp=median(r["pp"] for r in numbers))
    return dict(rows=rows,summary=report)
