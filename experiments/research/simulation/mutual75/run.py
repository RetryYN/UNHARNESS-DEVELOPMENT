"""Run P Compiler + P Checker, preserving the distinction between reached and passed."""
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import build
from predict import HERE, ORDERS, SITE, forecast, rank, cases, key, Endings, u
from diagnose74 import check_contract


def load(name):
    from predict import panel
    if name == "original":
        return panel()
    if name == "repaired":
        return panel(fixed=True)
    if name == "predicted":
        return forecast()
    raise ValueError("unexpected input")


def invoke(root, *args):
    r = subprocess.run(["p","check",*args],cwd=root,text=True,capture_output=True,timeout=60)
    text = r.stdout+r.stderr
    if r.returncode not in (0,1) or "Test case ::" not in text:
        raise RuntimeError("unexpected P checker version or outcome")
    return r.returncode,text


def check(root,name,args=(),strict=False):
    opts = ["--testcase","tc"+name,"--sch-random","--seed","75","--schedules","1","--verbose"]
    if args:
        opts += ["--max-steps",*map(str,args)]
    if strict:
        opts.append("--fail-on-maxsteps")
    code,out = invoke(root,*opts)
    if f"Found {code} bug" not in out or "Explored 1 schedule" not in out:
        raise RuntimeError("unexpected P checker version or outcome")
    return code,out


def census(root):
    rc,text = check(root,"Census")
    total,bad,auth = map(int,re.search(r'<PrintLog> CENSUS (\d+) (\d+) (\d+)',text).groups())
    ids = [(int(site),int(col)) for site,col in re.findall(r'<PrintLog> BAD (\d+) (\d+)',text)]
    if not (total==219*9 and bad==len(set(ids))==len(ids)):
        raise ValueError("census invariant failed")
    if not (bool(bad)==bool(rc)==("MEASUREMENT_CONTRACT" in text)):
        raise ValueError("census invariant failed")
    return dict(checked=total,violations=bad,authorized=auth,exit=rc,
                affected_sites=len({k for k,_ in ids}),by_column=dict(sorted(Counter(c for _,c in ids).items())))


def observation(root,name,args,strict):
    rc,out = check(root,name,args,strict)
    ids = [int(i) for i in re.findall(r'<PrintLog> VISIT (\d+)',out)]
    done = '<PrintLog> SCAN_DONE' in out
    fault = re.search(r'<ErrorLog> Assertion Failed: .*ROW_BREACH (\d+)',out)
    bound_error = re.search(r'<ErrorLog> Scheduling steps bound of (\d+) reached',out)
    hit = re.search(r"Hit the max-steps bound of '(\d+)'",out)
    if not (ids == ORDERS[name][:len(ids)]):
        raise ValueError("observation invariant failed")
    if not (rc == int(bool(fault or bound_error)) and not (fault and bound_error)):
        raise ValueError("observation invariant failed")
    if not (done or fault or bound_error or hit):
        raise RuntimeError("unexpected P checker version or outcome")
    if fault:
        if not (ids[-1]==int(fault[1])):
            raise ValueError("observation invariant failed")
    return dict(visited=len(ids),case=int(fault[1]) if fault else None,
                end="violation" if fault else "bound" if bound_error else "done" if done else "truncated",
                observations=dict(bugs=rc,done=int(done),assertion=int(bool(fault))),
                bound_reported=int(hit[1]) if hit else None)


def witness(root):
    # Never confuse a successful replay with a passing assertion.
    rc,log = check(root,"Forward",(9,9))
    if not (rc and "ROW_BREACH 6" in log):
        raise ValueError("witness invariant failed")
    path = root/"PCheckerOutput/BugFinding/Cross_0_0.schedule"
    data = path.read_text()
    (root/"witness.schedule").write_text(data)
    code,text = invoke(root,"--testcase","tcForward","--replay","witness.schedule","--verbose")
    if not ('Reproduced 1 bug.' in text and 'ROW_BREACH 6' in text):
        raise ValueError("witness invariant failed")
    return dict(check_exit=rc, replay_exit=code, reproduced=True)


def compare_scan(measured, expected):
    # None in 74's general-purpose measurement contract means missing. Here
    # only a *recorded* cutoff has an explicitly inapplicable failure index.
    actual = measured.copy()
    wanted = expected.copy()
    for row in (actual,wanted):
        if row.get("end") in ("truncated","bound") and "case" in row and row["case"] is None:
            row["case"] = "not_applicable"
    return check_contract(actual,wanted)


def score(rows,desired):
    first = {k:check_contract(rows[k],v) for k,v in desired.items()}
    checked = {k:compare_scan(rows[k],v) for k,v in desired.items()}
    return dict(first_comparison=dict(Counter(c["status"] for c in first.values())),
                different={k:c for k,c in checked.items() if c["status"]!="match"})


def main():
    expected = load("predicted")
    if len(expected["runs"]) != 63:
        raise ValueError("incomplete forecast")
    version = subprocess.check_output(["p","--version"],text=True)
    if "P version 3.1.0.0" not in version:
        raise ValueError("unexpected P checker version or outcome")
    out = {"p":"3.1.0.0","seed":75,"schedules_per_test":1}
    with tempfile.TemporaryDirectory() as tmp:
        for version in ("original","repaired"):
            raw = load(version)
            root = Path(tmp)/version
            src = build.compile_model(root,raw)
            dll = root/"PGenerated/PChecker/net8.0/PCheckerCore.dll"
            out[version] = dict(source=src,dll=hashlib.sha256(dll.read_bytes()).hexdigest(),census=census(root))
            if version=="original":
                out["witness"]=witness(root)
                rows = {key(n,a,s):observation(root,n,a,s) for n,a,_,s in cases()}
            else:
                out["controls"]={key(n,(b,b)):observation(root,n,(b,b),False)
                                  for n in ORDERS for b in (5,12)}
    out["tests"]=rows
    desired=expected["runs"]
    out.update(score(rows,desired))
    out["least_equal_limits"]=dict(forecast=rank(desired),observed=rank(rows))
    # Apply the existing engine to experimental predictions vs logged facts.
    result = Endings()
    diagnosis = Counter()
    for row in [*rows.values(),*out["controls"].values()]:
        read = row["observations"].get
        start = result.infer(read,budget=0)
        follow = result.infer(read,budget=1)
        if start["status"]=="ambiguous" and follow["first"]==(row["end"],) and follow["status"]=="unique":
            diagnosis[row["end"]]+=1
    out["ambiguous_then_classified"]=dict(diagnosis)
    out["order_at_five"]={}
    for name in ORDERS:
        actual = rows[key(name,(5,5))]
        base = rows[key("Forward",(5,5))]
        def metric(row):
            return dict(visited=row["visited"],detected=int(row["end"]=="violation"))
        out["order_at_five"][name]=u.integrate.comparison(metric(base),metric(actual),
                                      [] if actual["end"]=="violation" else ["assertion_not_reached"])
    print(json.dumps(out,indent=2))


if __name__=="__main__":
    main()
