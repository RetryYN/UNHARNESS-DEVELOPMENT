"""Reproduce the synthetic comparison, then examine separate design counterexamples."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH.parents[1] / "modules/design_cycle"))
sys.path.insert(0, str(_RESEARCH.parent / "diagnostic_models"))
from engine import decide, facts, flow_rows, load_cartridge
import options
import run60
import rx60
import trace60 as trace

HERE = run60.HERE


def sealed():
    cases = rx60.sheets()
    def observe(fixed):
        return trace.freeze([rx60.observe(k,v,fixed) for k,v in cases.items()])
    predictions = observe(False)
    answer = {k:f[0] if len(f)==1 else "multiple" for k,(f,_) in cases.items()}
    if predictions.keys()!=answer.keys():
        raise ValueError("missing case")
    scores = {}
    for mode in trace.MODES:
        pairs = [(answer[k],v[mode]["match"]) for k,v in predictions.items()]
        single = [(a,b) for a,b in pairs if a!="multiple"]
        multi = [b for a,b in pairs if a=="multiple"]
        scores[mode] = dict(
            single_hits=sum(a==b for a,b in single),
            single_wrong=sum(b is not None and a!=b for a,b in single),
            single_held=sum(b is None for a,b in single),
            multi_wrong=sum(b is not None for b in multi),multi_held=multi.count(None),
            extra=sum(len(v[mode]["fields"])-len(trace.INITIAL) for v in predictions.values()))
    fixed = observe(True)
    if fixed.keys()!=answer.keys():
        raise ValueError("unpaired correction")
    after = {k:v["all"]["match"] for k,v in fixed.items()}
    return dict(scores=scores,after=Counter(after.values()),
                cases={k:dict(injected=v[0],after=after[k]) for k,v in rx60.sheets().items()})


def violations(row, *, one_to_one):
    """Post hoc. One complete logical operation. A count mismatch is a lead only."""
    if not one_to_one or any(type(row.get(f))!=int or row[f]<0 for f in trace.FIELDS):
        return None
    # No claims on legitimate branching, unpaired records or unfinished operations.
    if (row["routes"] not in (1,2) or row["pending"] or row["stale"]>1 or
            not row["attempts"]==row["final"]==row["released"]):
        return None
    checks = {"intake":(row["requests"],1), "restart":(row["attempts"],row["requests"]),
              "charge":(row["billed"],row["final"]), "notify":(row["delivered"],row["final"]),
              "display":(row["signals"],row["delivered"]), "late":(row["stale"],0)}
    if any(v<expected for v,expected in checks.values()):
        return None
    return [k for k,(v,expected) in checks.items() if v>expected]


def supplemental():
    prior = {frozenset(f) for f,_ in rx60.sheets().values()}
    kinds = ("intake","restart","charge","notify","display","late")
    scores = {}
    for n in (2,3):
        cases = [combo for combo in combinations(kinds,n) if frozenset(combo) not in prior]
        exact = held = clears = 0
        for combo in cases:
            before,after = [rx60.observe("new",(combo,0),corrected) for corrected in (False,True)]
            held += trace.classify(before,"all")["match"] is None
            exact += set(violations(before,one_to_one=True) or ())==set(combo)
            clears += violations(after,one_to_one=True)==[]
        scores[str(n)] = dict(total=len(cases),catalogue_held=held,edges_exact=exact,cleared=clears)
    return scores


def routing():
    base = load_cartridge("unharness")
    rows = {}
    for split,main,spare in [(False,8,8),(False,8,9),(True,8,8),(True,8,9),(True,9,9),(True,10,10)]:
        p = deepcopy(base)
        links = {x["id"]:x for x in p["model"]["links"]}
        links["primary"].update(capacity=main)
        links["standby"].update(capacity=spare,domain="backup" if split else "inlet")
        # Reverse the fixed link failure too. Keep the supplied outage interval unchanged.
        p["events"]["予備回線断"] = {"fail":["standby"]}
        for label,link in (("主","primary"),("予備","standby")):
            p["events"][label+"長期断・切替あり"] = dict(fail=[link],start=10,end=60,switch=2)
        outage = [k for k,v in links.items() if v.get("domain")=="inlet"]
        ev = facts(p,"sample",2)
        def status(missing=(),evidence=ev):
            return decide(p,"sample",2,evidence,unavailable=outage+list(missing))["status"]
        guards = {key:status([key]) for key in p["review"]["mandatory"]}
        for e in ev:
            guards[e["key"]] = status(evidence=[x for x in ev if x!=e])
        key = ("split" if split else "shared")+f"-{main}-{spare}"
        rows[key] = dict(during_inlet=status(),missing=guards,
                         flow={v["label"]:{k:x for k,x in v.items() if k!="label"} for v in flow_rows(p)})
    return dict(context=trace.context(),goal=base["review"]["goal"],alternatives=rows)


def measurements(rows):
    summary = run60.summarize(rows)
    baseline = {(x["tick_ms"],x["repeat"]):x for x in rows if x["arm"]=="current"}
    result = {}
    for t,arms in summary.items():
        matched,passed = 0, Counter()
        for x in rows:
            if x["tick_ms"]!=t:
                continue
            b = baseline[t,x["repeat"]]
            success = x["pending_jobs"]==0 and all(x[f]<=.8*b[f] for f in ("front","job"))
            matched += success==arms[x["arm"]]["goal"][0]
            passed[x["arm"]] += int(success)
        result[str(t)] = dict(median_agree=sum(v["goal"][0]==v["goal"][1] for v in arms.values()),
                              per_run_agree=matched,per_arm_pass=passed,
                              gain_hits=sum(v["hit"] is True for v in arms.values()),
                              eligible=sum(v["hit"] is not None for v in arms.values()),
                              misses=[k for k,v in arms.items() if v["hit"] is False],
                              overall_ms={k:round(v["measured_ms"][2],4) for k,v in arms.items()})
    return result


def return_path(name, *, comparable=True, **evidence):
    """Use version-matched names and link a proposed action to its acceptance case."""
    if not comparable:
        return dict(action="版・入力・環境をそろえて再比較",step=None,layer="L11",proposal=None)
    finding = trace.locate(name,**evidence)
    step = finding["step"]
    if step is None:
        return finding
    processes = json.loads((trace.ROOT/"docs/design/process.json").read_text(encoding="utf-8"))
    key = {"03":"spec","04":"design","08":"red","09":"build","12":"observe"}[step]
    finding["process"] = processes["components"][key]["name"]
    if "feature" in finding:
        f = json.loads((trace.ROOT/("docs/design/features/"+finding["feature"]+".json")).read_text(encoding="utf-8"))
        case = next(c for c in f["cases"] if c["id"]==finding["at"])
        finding.update(expect=case["expect"],check=f["check"],design=f["design"],
                       mapping="related" if name in ("shared","display","notify") else "direct")
        if step in ("03","08","12"):
            finding["hypothesis"] = finding.pop("proposal")
    return finding


def follow(row, *, one_to_one):
    # Once all evidence is open, connect each local deviation to its own test.
    edges = violations(row,one_to_one=one_to_one)
    if not one_to_one:
        return [return_path(None)]
    if edges:
        return [return_path(name) for name in edges]
    match = trace.classify(row,"all")["match"]
    return [return_path(match)]


def build(rows=None):
    grid = options.build()
    if any(grid["outputs"][k]!=v for k,v in run60.plan()["options"].items()):
        raise ValueError("forecasts changed")
    locked = sealed()
    examples = {}
    for k,v in rx60.sheets().items():
        if len(v[0]) == 2 and v[1] == 0:
            row = rx60.observe(k,v,False)
            examples[k] = dict(observed=row,paths=follow(row,one_to_one=True))
    return dict(sealed=locked,supplemental_after_opening=supplemental(),examples_after_opening=examples,routing=routing(),
                triage={k:return_path(k) for k in trace.LINKS},
                conditional_examples={
                    "outage_goal_missing":return_path("shared",expected=False),
                    "goal_specified_design_missing":return_path("shared",contract=False),
                    "injected_old_result":return_path("late",contract=True,reproduced=True),
                    "incomplete":return_path(None,observed=False),
                    "different_versions":return_path(None,comparable=False)},
                measurements=measurements(rows) if rows is not None else None,
                choices=dict(total=len(grid["outputs"]),met=len(grid["performance_matches"]),
                             frontier=grid["pareto"],first={k:v[0] for k,v in grid["rankings"].items()},
                             preserve=grid["preserve_stage_p95_vs_db_batch"],
                             approved=grid["approval"]["status"],adopted=grid["adopted"]))


if __name__=="__main__":
    print(json.dumps(build(),ensure_ascii=False,allow_nan=False,indent=2))
