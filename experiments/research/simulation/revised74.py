"""Secondary comparison. The end-of-window trials do not train the first selection."""
from itertools import product

import unharness74 as u
import wire74
import measured75
import ledger74


def ending(pack, observer, design, seconds, duration, link):
    return observer(u.model(pack,design),
                    dict(fail=[link],start=60-duration,end=60,switch=seconds))


def plans(pack):
    # Preserve the initial six constraints. Require the last five seconds in both directions.
    a = u.assessment(u.run_grid(pack,u.predict),pack["review"]["goal"]["totalMB"])
    rows = {}
    for n, switch in product(a["eligible"],(2,1)):
        events = {"late_"+k:ending(pack,u.predict,n,switch,5,k)
                  for k in ("primary","standby")}
        price = a["costs"][n]
        rows[f"{n}/{switch}"] = dict(design=n,switch=switch,added=price["added_capacity"],
                                    switch_change=2-switch,events=events,
                                    failures=len(u.assessment({n:events},540)["missed"][n]))
    selected = u.minimum(rows,{"failures":0},("switch_change","added"))
    return rows,selected


def inputs(pack, switch):
    for key,ev in u.events(pack).items():
        e = dict(ev)
        if e.get("switch"):
            e["switch"] = switch
        yield key,e
    for duration,link in product(range(1,7),("primary","standby")):
        yield f"{duration}/{link}",dict(fail=[link],start=60-duration,end=60,switch=switch)
    yield "common_outage",dict(fail=["primary","standby"],start=10,end=25,switch=switch)


def forecast():
    p = u.design()
    candidates,selected = plans(p)
    if not selected:
        raise ValueError("no candidate in the restricted redesign")
    winner = candidates[selected]
    n = winner["design"]
    trials = {k:u.pack_row(u.predict(u.model(p,n),e),u.FLOW)
              for k,e in inputs(p,winner["switch"])}
    return dict(selected=selected, feasible=[k for k,v in candidates.items() if not v["failures"]],
                late={k:[r["pending"] for r in v["events"].values()] for k,v in candidates.items()},
                trials=trials)


def check(f):
    p = u.design()
    n, seconds = f["selected"].split("/")
    actual = {k:wire74.observe(u.model(p,n),e) for k,e in inputs(p,int(seconds))}
    if set(actual)!=set(f["trials"]):
        raise ValueError("incomplete follow-up")
    mismatches = [k for k,row in actual.items() if u.pack_row(row,u.FLOW)!=f["trials"][k]
                  or not measured75.clean_ids(row)]
    missed = measured75.assessment({n:actual},540)["missed"][n]
    attempts = {}
    for k,r in actual.items():
        obs = ledger74.observe(reachable=u.reachable(r),missing=(),order="stop-first")
        expect = u.forecast_book(p,u.reachable(dict(zip(u.FLOW,f["trials"][k],strict=True))),())
        attempts[k] = u.pack_row(obs,u.BOOK)
        if attempts[k]!=u.pack_row(expect,u.BOOK):
            mismatches.append(k+"/ledger")
    return dict(selected=f["selected"], mismatches=mismatches, missed=missed, ledger=attempts,
                actual={k:u.pack_row(r,u.FLOW) for k,r in actual.items()})


if __name__ == "__main__":
    print(u.encoded(forecast()))
