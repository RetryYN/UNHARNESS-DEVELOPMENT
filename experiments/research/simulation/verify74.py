"""Collect sealed measurements first. Recompute the decision on receiver data."""
from collections import Counter
from functools import lru_cache
import json
import unharness74 as u
import ledger74
import wire74
import measured75
from diagnose74 import check_contract, isolate_capacity, HYPOTHESES
from infer73 import label

WIRE = (*u.FLOW, "missing","duplicates","hop_packets")
ROWS = (*u.BOOK,"preserved","no_early_start")


def child_trial():
    """Check a simulated exit timeline, without launching or terminating workers."""
    finished = set()
    def ready():
        return int(finished == {"parent", "child"})
    at_request = ready()
    finished.add("parent")
    lingering = ready()
    parent_only = int("parent" in finished)
    finished.add("child")
    return dict(case="synthetic", allowed_after_request=at_request,
                allowed_while_child_alive=lingering, allowed_after_both_exited=ready(),
                unsafe_parent_only_allows_while_child_alive=parent_only)


def read_wire(m,ev):
    r = wire74.observe(m,ev)
    if r["total"] != r["delivered"]+r["dropped"]+r["pending"] or not measured75.clean_ids(r):
        raise RuntimeError("ID conservation failed")
    return u.pack_row(r,WIRE)


def book_row(r):
    events = r["timeline"]
    before = events[:events.index("a2.start")] if "a2.start" in events else []
    no_early = ("a2.start" not in events or
                {"a1.parent","a1.child","a1.final","a1.released","a1.billed"} <= set(before))
    result = r["attempts"][0][3]
    preserved = r["before_late"] == r["attempts"] and result == ("completed" if r["final"] else None)
    return u.pack_row(r,u.BOOK) + [int(preserved),int(no_early)]


def unroll(wire):
    return {k:dict(zip(WIRE,row,strict=True)) for k,row in wire.items()}


def measure(pack, chosen):
    # Only design inputs and the proposal to compare cross the receiver boundary.
    wire = {f"{n}/{k}":row for n,rows in u.run_grid(pack,read_wire).items()
            for k,row in rows.items()}
    for group, cases in (("outside",u.points(pack,chosen)),("probe",u.followup(pack))):
        wire.update({group+"/"+k:read_wire(m,e) for k,m,e in cases})
    controls = u.combinations22(pack,read_wire)
    ledger, examples = {}, {}
    for key,row in unroll(wire).items():
        expanded = key in (u.BASE+"/inlet", chosen+"/inlet")
        for i,gap in enumerate(u.GAPS if expanded else [()]):
            for order in u.ORDERS if expanded else u.ORDERS[:1]:
                record = ledger74.observe(reachable=u.reachable(row),missing=gap,order=order)
                name = f"{key}/{i}/{order}"
                ledger[name] = book_row(record)
                if expanded and order==u.ORDERS[0] and gap in ((),("child",),("reserved",)):
                    examples[name] = record
    child = child_trial()
    return dict(wire_columns=WIRE, wire=wire, controls=controls, book_columns=ROWS, ledger=ledger,
                examples=examples, contests=ledger74.contest(), child=child)


def expanded_grid(raw, pack):
    wire = unroll(raw["wire"])
    return {n:{k:wire[f"{n}/{k}"] for k in u.events(pack)} for n in u.grid()}


def review_ledger(expected, raw, predicted):
    failures, counts = {}, Counter()
    for key,vector in raw["ledger"].items():
        name, i, order = key.rsplit("/",2)
        arrived = u.reachable(predicted[name])
        wanted = expected["books"][str(int(arrived))][int(i)]+[1,1]
        check = check_contract(dict(zip(ROWS,vector,strict=True)),dict(zip(ROWS,wanted,strict=True)))
        if check["status"] != "match":
            failures[key] = check
        counts["n"] += 1
        counts["starts"] += vector[0]
        counts["holds"] += vector[0] == 0
        counts["stale"] += vector[4]
        counts["early"] += not vector[-1]
        counts["unpreserved"] += not vector[-2]
        counts["reassigned_without_evidence"] += vector[0] and (int(i)>0 or not arrived)
    return dict(counts=counts, differences=failures)


def capacity_diagnosis(frozen, measured):
    catalogue = {key:dict(zip(u.FLOW,r,strict=True)) for key,r in frozen["contrasts"].items()}
    measured = unroll(measured)
    results = {}
    for factors,key in HYPOTHESES.items():
        def experiment(f):
            a,b = key.split("/")
            return measured[("10" if f=="link" else a)+"/"+("16" if f=="receiver" else b)]
        row = measured[key]
        full = isolate_capacity(catalogue,row,experiment)
        reduced = isolate_capacity(catalogue,{**row,"sink_dropped":None},None)
        results[key] = dict(truth=label(factors),without_section=reduced["status"],
                            correct=full.get("remaining")==[label(factors)],**full)
    return results


def forecast_rows(frozen):
    v = {f"{name}/{k}":row for name,rows in frozen["grid"].items()
         for k,row in zip(frozen["events"],rows,strict=True)}
    for group,source in (("outside","holdout"),("probe","followup")):
        v.update({group+"/"+k:row for k,row in frozen[source].items()})
    return {k:dict(zip(u.FLOW,r,strict=True)) for k,r in v.items()}


def collect(frozen):
    result = measure(u.design(),frozen["chosen"])
    result["forecast_sha256"] = u.digest(frozen)
    return result


def _keys(f):
    return {f"{n}/{i}/{order}" for n in forecast_rows(f)
            for i,order in ([(j,s) for j in range(len(u.GAPS)) for s in u.ORDERS]
                            if n in (u.BASE+"/inlet", f["chosen"]+"/inlet") else [(0,u.ORDERS[0])])}


def audit(f, raw):
    if (raw["forecast_sha256"] != u.digest(f)
            or raw["wire_columns"]!=list(WIRE) or raw["book_columns"]!=list(ROWS)
            or set(raw["wire"])!=set(forecast_rows(f)) or set(raw["controls"])!=set(f["contrasts"])
            or set(raw["ledger"])!=_keys(f) or set(raw["contests"])!=set(f["contest"])):
        raise ValueError("unpaired measurements")
    before = {**forecast_rows(f), **{"control/"+k:dict(zip(u.FLOW,v,strict=True))
                                    for k,v in f["contrasts"].items()}}
    measured = {**unroll(raw["wire"]), **{"control/"+k:v for k,v in unroll(raw["controls"]).items()}}
    misses = {}
    for key,row in measured.items():
        fields = [k for k,v in before[key].items() if row[k]!=v]
        if not measured75.clean_ids(row):
            fields.append("identity")
        if fields:
            misses[key] = fields
    child = [raw["child"][k] for k in ("allowed_after_request","allowed_while_child_alive",
             "allowed_after_both_exited","unsafe_parent_only_allows_while_child_alive")]
    contests = {k:r["ok"] and [r["starts"],r["waiting"]]==f["contest"][k]
                for k,r in raw["contests"].items()}
    ledger = review_ledger(f,raw,before)
    diag = capacity_diagnosis(f,raw["controls"])
    ok = (not misses and not ledger["differences"] and all(contests.values())
          and child==f["child"] and all(r["correct"] for r in diag.values()))
    return dict(measurements_consistent=ok, wire=len(measured), differences=misses,
                at32=contests, at33=ledger, child=child, at22=diag)


def perf(r):
    return {k:r[k] for k in u.FLOW if k!="total"}


def stress(wire, target):
    rows = {}
    for name,r in wire.items():
        if name.startswith(("outside/","probe/")):
            rows[name] = dict(delivered=r["delivered"], dropped=r["dropped"], pending=r["pending"],
                              at=r["relay10_at"], in_time=u.reachable(r),
                              complete=r["delivered"]==target and measured75.clean_ids(r))
    return rows


def integrated(f, raw):
    import scope74
    result = audit(f,raw)
    pack = u.design()
    scoped = scope74.replay(pack)
    actual = expanded_grid(raw,pack)
    wire = unroll(raw["wire"])
    forecast = forecast_rows(f)
    pred = {name:{e:forecast[f"{name}/{e}"] for e in u.events(pack)} for name in u.grid()}
    selected = f["chosen"]
    normal = measured75.assessment(actual,f["target"],["normal"])
    plan = u.assessment(pred,f["target"])
    checked = measured75.assessment(actual,f["target"])
    if selected != plan["selected"]:
        raise ValueError("forecast winner mismatch")
    # Forecast and observation agree on the selection only within this bounded grid.
    comparisons = {n:dict(resources=plan["costs"][n],missed=plan["missed"][n])
                   for n in pred}
    for n in (u.BASE,"shared-10-10","split-8-8","split-9-9",selected):
        comparisons[n] = dict(resources=plan["costs"][n],missed=plan["missed"][n],
            events={e:{**u.integrate.comparison(perf(pred[u.BASE][e]),perf(row),
                       [v for v in plan["missed"][n] if v.startswith(e+"/")]),
                       "measured":perf(actual[n][e]),
                       "started":raw["ledger"][f"{n}/{e}/0/stop-first"][0]}
                    for e,row in pred[n].items()})
    bounds = {str(t):measured75.assessment(actual,f["target"],deadline=t)["selected"] for t in range(10,16)}
    proposal_agrees = (selected==checked["selected"] and plan["eligible"]==checked["eligible"]
                       and f["deadline_sweep"]==bounds)
    # No production identity provider or verified authorization is in this trial.
    outcome = dict(status="hold",
                   reason="実行と割当世代だけで照合する接続は対象外。全識別項目の取得元と実接続が未確認。")
    stress_rows = stress(wire,f["target"])
    sample = raw["ledger"][selected+"/inlet/0/stop-first"]
    reference = dict(zip(ROWS,sample,strict=True))
    guards = {}
    for key,change in (("missing",{"released":None}),("leak",{"released":0,"pending":1}),
                       ("double",{"billed":2}),("late",{"stale":1})):
        guards[key] = check_contract(reference|change,reference)
    result.update(negative_controls=guards,proposal_agrees=proposal_agrees)
    result["measurement_checks_passed"] = (result["measurements_consistent"] and proposal_agrees
            and scoped["scoped_ok"] and guards["missing"]["status"]=="missing" and
            all(guards[k]["status"]=="contradiction" for k in ("leak","double","late")))
    return u.integrate.integrate_views(dict(
        scenario="unharness-74", question="終了報告が届くか。届いても再割当を止める条件は何か。",
        input=dict(pack="unharness",revision=pack["revision"],goal=pack["review"]["goal"],
                   events=u.events(pack),source_hash=raw["forecast_sha256"]),
        goal="実験上の追加条件は各障害でも60秒内の全量到達、終了証拠は時刻14まで。",
        evidence_kind="design, discrete forecast, isolated local replay",
        trace=u.mapping(), views=dict(
            traffic=dict(fields=list(u.FLOW),unit="論理MB、論理秒",matched_id="relay at 10 / first"),
            infrastructure=dict(grid=len(actual),resources=list(u.AXES),normal_only=normal["selected"],
                                ranked=selected,pareto=plan["pareto"],measured=checked["selected"],
                                checks_by_deadline=bounds,matched=checked["eligible"]),
            database=dict(ledger=raw["book_columns"],examples=list(raw["examples"]),
                          reservation_tests=result["at32"]),
            code=dict(stop_order=list(u.ORDERS),replays=result["at33"],child=raw["child"]),
            security=dict(decision=outcome,mandatory=pack["common"],scope=scoped)),
        scenarios=comparisons,
        validation=result, additional=stress_rows,
        routes={k:u.trace60.locate(k,contract=None if k=="shared" else True)
                for k in ("shared","leak","waiting","late")},
        unmeasured=["実機転送速度と実負荷","実課金","実際の起動と実権限","複数管理機の世代交代"],
        next="障害時の期限を決め、対象の全項目を実データと照合。計測欠落は保留。",
    ),outcome)



def run(frozen):
    return integrated(frozen, json.loads(u.encoded(collect(frozen))))


def revision():
    import revised74
    return revised74.check(revised74.forecast())


@lru_cache(maxsize=1)
def _trial_bytes(encoded_forecast):
    return u.encoded(collect(json.loads(encoded_forecast)))


def synthetic():
    """Repeatable isolated trial. Each caller receives its own copy."""
    return json.loads(_trial_bytes(u.encoded(u.frozen())))


if __name__ == "__main__":
    result = run(u.frozen())
    result["revised"] = revision()
    print(u.encoded(result))
