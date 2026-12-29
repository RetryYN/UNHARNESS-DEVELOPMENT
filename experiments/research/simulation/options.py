"""Enumerate a bounded CMS what-if grid. No prices or production permissions."""
from itertools import product
import json

import integrate as i

GRID = dict(net=(24,36), db=tuple(range(12,19)), period=(20,10,8,6,5,4,3,2), batch=(40,20,10))
LATENCY = "write_to_job_p95_s"
COST = ("extra_db_per_s","extra_net_per_s","scheduled_checks","changed_settings")
ORDERS = {
    "db_first": COST + (LATENCY,),
    "checks_first": ("scheduled_checks","extra_db_per_s","extra_net_per_s","changed_settings",LATENCY),
    "latency_first": (LATENCY,) + COST,
}


def generate():
    plans = {}
    for values in product(*GRID.values()):
        change = {k:v for k,v in zip(GRID,values,strict=True) if i.BASE[k]!=v}
        slug = "-".join(map(str,values))
        name = next((k for k,v in i.CHANGES.items() if v==change),slug)
        plans[name] = change
    return plans


def dominates(a, b, axes=ORDERS["db_first"]):
    return all(a[k]<=b[k] for k in axes) and any(a[k]<b[k] for k in axes)


def pareto(rows, axes=ORDERS["db_first"]):
    return [k for k,v in rows.items() if not any(dominates(u,v,axes) for u in rows.values())]


def build(evidence=None,unavailable=()):
    previous = i.build(evidence,unavailable)
    plans = generate()
    data = i.replay(plans)
    base = i.metrics(data["results"]["current"],data["requests"])
    outputs = {}
    for name,change in plans.items():
        config = i.BASE | change
        m = i.metrics(data["results"][name],data["requests"])
        if name in i.CHANGES and m!=previous["scenarios"][name]["forecast"]:
            raise ValueError("different reference result")
        outputs[name] = dict(
            change=change, **m, missed=i.compare(base,m)["missed"],
            extra_db_per_s=config["db"]-i.BASE["db"],
            extra_net_per_s=config["net"]-i.BASE["net"],
            scheduled_checks=len(range(config["phase"],config["seconds"],config["period"])),
            changed_settings=len(change))
    matches = [k for k,v in outputs.items() if not v["missed"]]
    rankable = {k:outputs[k] for k in matches if outputs[k][LATENCY] is not None}
    frontier = pareto(rankable)
    rankings = {key:sorted(frontier,key=lambda k:tuple(outputs[k][a] for a in order))
                for key,order in ORDERS.items()}
    ref = outputs["db_batch"]
    cheaper = [k for k in rankings["db_first"] if dominates(outputs[k],ref)]
    # Re-filter before ranking. Constraining the two stage p95s can change dominance.
    preserved = pareto({k:v for k,v in rankable.items() if dominates(v,ref)
                        and all(v[m]<=ref[m] for m in ("front_p95_s","job_p95_s"))})
    approval = previous["views"]["security"]["decision"]
    return dict(scenario=previous["scenario"],input=previous["input"],goal=previous["goal"],
                evidence_kind=previous["evidence_kind"],grid=GRID,outputs=outputs,
                performance_matches=matches,pareto=frontier,order=ORDERS,rankings=rankings,
                alternatives_to_db_batch=cheaper,preserve_stage_p95_vs_db_batch=preserved,
                approval=approval,
                review_candidates=frontier if approval["status"]=="ready" else [],
                adopted=None,execution_authorized=False,
                scope="固定した合成負荷で現状を含む候補を再生。実料金と工数は未測定です。",
                accounting="目標達成後に追加枠、120秒の周期到来数、変更設定数、書込全体p95を最小化。"
                           "周期到来は空振りを含み、実際の起動回数とは異なります。"
                           "標準の順位では利用者側と後処理の各p95は目標の合否にのみ使い、別に旧併用案の各p95も守る案を示します。")


if __name__=="__main__":
    print(json.dumps(build(),ensure_ascii=False,allow_nan=False,separators=(",",":")))
