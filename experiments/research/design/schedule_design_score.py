"""Compare synthetic job, identity and query panels separately."""
from statistics import mean, median
from collections import Counter

import coverage_probe
import identity_probe
from schedule_design_ci import DOCS, check, forecast, load, panel, time_to, validate


def sign(x):
    return 1 if x>=.05 else -1 if x<=-.05 else 0


def amounts(errors):
    return dict(n=len(errors),within20=sum(e<=20 for e in errors),
                median_pct=median(errors) if errors else None)


def lab_records():
    git = identity_probe.score()
    sql = coverage_probe.score()
    gf = identity_probe.fixed()["predictions"]
    _,sf = coverage_probe.frozen()
    out = {}
    for key,r in git["items"].items():
        p = gf[key]
        out[key] = dict(design=p["design_rate"],counts=p["same_observed"]/16,
                        aided=p["aided_rate"],aided_ms=p["aided_ms"],actual_ms=r["saved_ms"],
                        actual=r["rate"])
    for key,r in sql["rows"].items():
        p = sf["predictions"][key]
        out[key] = dict(design=p["design"],counts=1/(5 if key.startswith("reads") else 3),
                        aided=p["diagnosis"],aided_ms=p["old_ns"]*p["diagnosis"]/1e6,
                        actual_ms=(r["old_ns"]-r["new_ns"])/1e6,actual=r["gain"])
    return out


def lab_scores(rows):
    shorter = [r for r in rows if sign(r["actual"])==1]
    out = {}
    for method in ("design","counts","aided"):
        out[method] = dict(n=len(rows),choices=sum((r[method]>=.05)==(r["actual"]>=.05) for r in rows),
                           direction=sum(sign(r[method])==sign(r["actual"]) for r in rows),
                           false_change=sum(r[method]>=.05>r["actual"] for r in rows),
                           missed=sum(r["actual"]>=.05>r[method] for r in rows),
                           median_pp=median(100*abs(r[method]-r["actual"]) for r in rows),
                           shorter=amounts([100*abs(r[method]-r["actual"])/r["actual"] for r in shorter]))
    out["aided_ms"] = amounts([100*abs(r["aided_ms"]-r["actual_ms"])/r["actual_ms"] for r in shorter])
    return out


def compare(base,actual,prior,pred):
    d = sign(actual/base)
    f = sign(pred/prior)
    return dict(predicted_s=pred,direction=d,estimated_direction=f,choice=(f==1)==(d==1),
                correct=f==d,abs_s=abs(pred-actual),pp=100*abs(pred/prior-actual/base),
                pct=100*abs(pred-actual)/abs(actual) if d else None)


def totals(pairs):
    if not pairs:
        return {"n":0}
    return dict(n=len(pairs),choices=sum(r["choice"] for r in pairs),
                correct=sum(r["correct"] for r in pairs),mae_s=mean(r["abs_s"] for r in pairs),
                median_pp=median(r["pp"] for r in pairs),
                moved=amounts([r["pct"] for r in pairs if r["direction"]]),
                shorter=amounts([r["pct"] for r in pairs if r["direction"]==1]))


def analysis(exclude_known=False):
    spec = load("forecast")
    check(forecast()==spec)
    idx,pre,post = (load(s) for s in ("index","before","after"))
    check(post.keys()==pre.keys()==idx.keys())
    out = {}
    for key,v in spec.items():
        group = "split" if key=="notice" else key
        old = panel(idx,group,pre[group],"before")
        new = panel(idx,group,post[group],"after")
        counts = dict(Counter(j if isinstance(j,str) else "ok" for rid,j in post[group]))
        if exclude_known:
            flag = {rid for rid,_,_,known in idx[group]["after"]["runs"] if known}
            new = [j for rid,j in post[group] if rid not in flag and isinstance(j,dict)]
        row = out[key] = dict(n=[len(old),len(new)],all_after=counts)
        if min(row["n"])<3:
            continue
        b = median(time_to(j,["L"] if key=="notice" else ["A"]) for j in old)
        a = median(time_to(j,["P","S"] if key=="notice" else ["A"]) for j in new)
        check(b==v["aided_base_s"])
        row.update(before_s=b,after_s=a,actual_s=b-a,actual_pct=100*(b-a)/b)
        for m in ("design","aided"):
            if v[m+"_s"] is not None:
                row[m] = compare(b,b-a,v[m+"_base_s"],v[m+"_s"])
    common = [out[k] for k in DOCS if "design" in out[k]]
    paired = {m:totals([r[m] for r in common]) for m in ("design","aided")}
    return dict(rows=out,paired=paired,
                aided_all=totals([out[k]["aided"] for k in DOCS if "aided" in out[k]]))


def sensitivity():
    """Delete one round from both arms of one family, keeping the other one fixed."""
    out = {}
    for family in ("git","sql"):
        series = []
        if family=="git":
            raw = identity_probe.load("runs")
            data = {k:[[t for key,a,_,t,_ in raw if k==key and a==arm] for arm in [0,1]]
                    for k in identity_probe.workload()}
        else:
            data = {key:[[t for row in rows for m,t in row if m==mode] for mode in ("keep","remove")]
                    for key,rows in coverage_probe.load("runs").items()}
        source = lab_records()
        for omit in range(7 if family=="git" else 9):
            sub = []
            for k,(old,new) in data.items():
                before,after = (median(v[:omit]+v[omit+1:]) for v in (old,new))
                sub.append(dict(source[k],actual=1-after/before,actual_ms=(before-after)/1e6))
            series.append(lab_scores(sub))
        out[family] = {name:dict(choices=[r[name]["choices"] for r in series],
                                shorter_median_pct=[r[name]["shorter"]["median_pct"] for r in series])
                       for name in ("design","aided")}
    return out


def score():
    labs = lab_records()
    return dict(fixtures=labs, lab=lab_scores(list(labs.values())),
                git=lab_scores([v for k,v in labs.items() if k.startswith("id")]),
                sql=lab_scores([v for k,v in labs.items() if not k.startswith("id")]),
                pr=analysis(), pr_unseen=analysis(True), sensitivity=sensitivity())
