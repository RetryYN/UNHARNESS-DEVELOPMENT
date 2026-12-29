"""UNHARNESS F-017/025/026. Freeze first, replay separately. No remote actions."""
from copy import deepcopy
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH / "design"))
sys.path.insert(0, str(_RESEARCH.parent / "diagnostic_models"))
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CORE = ROOT / "modules/design_cycle"
sys.path.insert(0, str(CORE))
from engine import decide, facts, load_cartridge
from flow import simulate
from inverse25 import minimum
import integrate
from options import pareto
import trace60

BASE = "shared-8-8"
DEADLINE = 14
AXES = ("added_capacity", "edits", "max_wait")
FLOW = ("total", "delivered", "dropped", "pending", "peak", "max_delivered_wait_s",
        "sink_dropped", "sink_pending", "relay10_at")
BOOK = ("starts","final","released","billed","stale","pending","next_pending")
ORDERS = ("stop-first","finish-first")
ABSENT = ("parent","child","parent_alive","child_alive","old_child","other_parent",
          "reserved","manager","ledger","permission")
GAPS = [()] + [(x,) for x in ABSENT] + [
    ("parent","reserved"), ("child","permission"), ("manager","ledger"),
    ("old_child","other_parent"), ("child","reserved","permission")]
CONTEST = ("nine","slot_ab","slot_ba","space_ab","space_ba","disqualified",
           "interrupted","other_contract")
FEATURES = {"F-017":"AT-22","F-025":"AT-32","F-026":"AT-33"}


def design():
    pack = load_cartridge("unharness")
    goal = pack["review"]["goal"]
    if (pack["revision"] != 2 or set(pack["plan"]["features"]) != {"F-025","F-026"}
            or set(pack["common"]) != set(pack["review"]["mandatory"])
            or goal["seconds"] != 60 or pack["model"]["seconds"] != goal["seconds"]):
        raise ValueError("recheck UNHARNESS scope")
    return pack


def mapping():
    result = {}
    for key, at in FEATURES.items():
        path = ROOT / "docs/design/features" / (key+".json")
        f = json.loads(path.read_text(encoding="utf-8"))
        case = next(c for c in f["cases"] if c["id"] == at)
        result[key] = dict(source=f["source"], need=f["need"], at=at, expect=case["expect"],
                           system=case["system"], operations=case["operations"],
                           observe=case["observe"], path=path.relative_to(ROOT).as_posix())
    return result


def grid():
    return {f"{domain}-{a}-{b}": (domain,a,b)
            for domain,a,b in product(("shared","split"), range(8,12), range(8,12))}


def events(pack):
    return {"normal": pack["events"][pack["review"]["goal"]["event"]],
            "inlet": pack["events"][pack["review"]["retry"]],
            "main": pack["events"]["主回線断"], "backup":dict(fail=["standby"]),
            **{f"long_{k}":dict(fail=[k],start=10,end=60,switch=2)
               for k in ("primary","standby")}}


def model(pack, name):
    domain, a, b = grid()[name]
    m = deepcopy(pack["model"])
    links = {x["id"]:x for x in m["links"]}
    if domain == "split":
        links["standby"]["domain"] = "separate"
    links["primary"]["capacity"] = a
    links["standby"]["capacity"] = b
    if name == BASE and m != pack["model"]:
        raise ValueError("base grid does not reproduce the design")
    return m


def predict(m, event):
    arrival = []
    def receive(source, born, arrived, amount):
        if source=="relay" and born==10 and amount:
            arrival.append(arrived)
    run = simulate(m,event,on_delivery=receive)
    sink = run["queues"][m["sink"]]
    return {**{k:int(run[k]) if run[k] is not None else None for k in FLOW[:6]},
            "sink_dropped":int(sink["dropped"]), "sink_pending":int(sink["pending"]),
            "relay10_at":min(arrival, default=None)}


def reachable(row, deadline=DEADLINE):
    t = row["relay10_at"]
    return t is not None and t <= deadline


def forecast_book(pack, ready, missing):
    # Scope fixed to a trusted tenant, project, manager epoch and worker.
    evidence = facts(pack,"a",2)
    for e in evidence:
        if e["key"]=="child" and "old_child" in missing:
            e["revision"] = 1  # previous assignment
        if e["key"]=="parent" and "other_parent" in missing:
            e["target"] = "b"
    evidence = [e for e in evidence if e["key"] not in missing and e["key"]+"_alive" not in missing]
    unavailable = set(missing).intersection(pack["common"])
    if not ready:
        unavailable.update(("primary","standby"))
    result = decide(pack,"a",2,evidence,unavailable=unavailable)
    settled = int(bool(result["entry"]) and not result["missing"].get("exit"))
    return dict(starts=int(result["status"]=="ready"), final=settled, released=settled,
                billed=settled, stale=0, pending=1-settled, next_pending=int("reserved" not in missing))


def run_grid(pack, observer):
    return {name:{k:observer(model(pack,name),ev) for k,ev in events(pack).items()}
            for name in grid()}


def assessment(rows, target, scenarios=None, deadline=DEADLINE):
    """Minimize added MB/s, then edits, then max delivered wait, given all limits."""
    costs, missed = {}, {}
    for name, matrix in rows.items():
        domain,a,b = grid()[name]
        failures, waits = [], []
        for key in scenarios or matrix.keys():
            r = matrix[key]
            if (r["total"] != target or r["delivered"] != target or r["pending"]
                    or r["dropped"] or r.get("missing") or r.get("duplicates")):
                failures.append(key+"/delivery")
            if not reachable(r, deadline):
                failures.append(key+"/evidence")
            waits.append(r["max_delivered_wait_s"])
        costs[name] = dict(added_capacity=a+b-16, edits=int(domain=="split")+(a!=8)+(b!=8),
                           max_wait=None if None in waits else max(waits), missed=len(failures))
        missed[name] = failures
    viable = {n:r for n,r in costs.items() if not r["missed"] and r["max_wait"] is not None}
    winner = minimum(viable, {"missed":0}, AXES)
    return dict(selected=winner, pareto=pareto(viable,AXES), eligible=list(viable),
                costs=costs, missed=missed)

def points(pack, winner):
    """Not used to rank. Late outages, altered scheduling and receiver limits."""
    for n in (BASE,winner):
        for name,ev in {
            "switch4":dict(fail=["primary"],start=10,end=60,switch=4),
            "last5_main":dict(fail=["primary"],start=55,end=60,switch=2),
            "last5":dict(fail=["standby"],start=55,end=60,switch=2),
            "bursty":dict(domains=["inlet"],start=10,end=25,switch=2),
            "both_down":dict(fail=["primary","standby"],start=10,end=25,switch=2),
            "slow_manager":{}
        }.items():
            m = model(pack,n)
            if name == "bursty":
                m["sources"]["relay"] = [7,4,4,1]
            if name == "slow_manager":
                m["service"] = 8
            yield n+"/"+name,m,ev


def followup(pack):
    # One change at a time and combined, for the cases outside the selection set.
    for a,b,link in ((10,10,"primary"),(10,11,"primary"),(10,10,"standby"),(11,10,"standby")):
        for switch in (1,2):
            name = f"split-{a}-{b}"
            yield f"{link}/{name}/switch{switch}",model(pack,name),dict(
                fail=[link],start=55,end=60,switch=switch)
    for b in (10,11):
        yield f"delayed/standby{b}",model(pack,f"split-10-{b}"),dict(
            fail=["primary"],start=10,end=60,switch=3 if b==10 else 4)
    m = model(pack,"split-10-10")
    m["service"] = 9
    yield "manager9",m,{}


def combinations22(pack, observer):
    # A single working link, with controlled network and manager limits.
    rows = {}
    for main,service in product((8,10),(8,16)):
        m = model(pack,f"split-{main}-10")
        m["service"] = service
        rows[f"{main}/{service}"] = observer(m,dict(fail=["standby"]))
    return rows


def pack_row(row, keys):
    return [row[k] for k in keys]


def compact(rows):
    return {name:[pack_row(r,FLOW) for r in mat.values()] for name,mat in rows.items()}


def seal():
    pack = design()
    paths = [CORE/"packs/unharness.json", CORE/"flow.py", CORE/"engine.py", _RESEARCH/"design/inverse25.py",
             ROOT/"docs/vmodel/L4-architecture.md",ROOT/"docs/vmodel/L4-data.md",
             *(ROOT/v["path"] for v in mapping().values()),
             *(HERE/f for f in ("integrate.py","infer73.py","options.py","trace60.py",
                                "unharness74.py","diagnose74.py","ledger74.py","wire74.py"))]
    rows = run_grid(pack,predict)
    target = pack["review"]["goal"]["totalMB"]
    choice = assessment(rows,target)
    selected = choice["selected"]
    if selected is None:
        raise ValueError("no candidate for the registered workload")
    return dict(sources={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest() for p in paths},
                events=list(events(pack)), flow_columns=FLOW, grid=compact(rows),
                target=target, deadline=DEADLINE, chosen=selected,
                deadline_sweep={str(t):assessment(rows,target,deadline=t)["selected"]
                                for t in range(10,16)},
                holdout={key:pack_row(predict(m,ev),FLOW) for key,m,ev in points(pack,selected)},
                followup={key:pack_row(predict(m,ev),FLOW) for key,m,ev in followup(pack)},
                contrasts={k:pack_row(r,FLOW) for k,r in combinations22(pack,predict).items()},
                ledger_columns=BOOK, gaps=GAPS, orders=ORDERS,
                books={str(int(v)):[pack_row(forecast_book(pack,v,g),BOOK) for g in GAPS]
                       for v in (False,True)},
                contest={name:[2 if name=="other_contract" else int(name!="disqualified"),
                               int(name.startswith(("slot","space")))] for name in CONTEST},
                child=[0,0,1,1])


def encoded(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False)



def digest(forecast):
    return sha256(encoded(forecast).encode("utf-8")).hexdigest()


def frozen():
    """Freeze the present synthetic inputs in memory, without historical records."""
    return json.loads(encoded(seal()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["forecast","verify"])
    a = ap.parse_args()
    if a.step == "forecast":
        print(encoded(seal()))
    else:
        import verify74
        print(encoded(verify74.run(frozen())))
