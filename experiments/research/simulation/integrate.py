"""A single synthetic load replay with five views. No action is authorized."""
import json
from collections import deque
from math import ceil
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH.parents[1] / "modules/design_cycle"))
from engine import decide, load_cartridge

BASE = dict(seconds=120, net=24, db=12, limit=200, period=20, phase=0, batch=40)
BATCH = dict(period=5, batch=20)
CHANGES = {"current": {}, "traffic": {"net": 36}, "db": {"db": 18}, "batch": BATCH,
           "db_batch": dict(db=18, **BATCH)}


def _p95(values):
    return sorted(values)[ceil(.95 * len(values)) - 1] if values else None


def _simulate(cfg):
    """The fixed 120-tick synthetic cohort, followed by a 120-tick drain."""
    if any(type(v) is not int or v < (0 if k in ("phase", "batch") else 1)
           for k, v in cfg.items()):
        raise ValueError("invalid scheduling input")
    inbound, front, stock = deque(), deque(), deque()
    waits, ages, completed = [], [], []
    reserved = refused = peak_net = peak_db = peak_stock = 0
    for tick in range(240):
        if tick < 120 and tick % 20 == 0:
            inbound.extend((tick, i % 9 >= 7) for i in range(180))
        for _ in range(min(len(inbound), cfg["net"])):
            front.append(inbound.popleft())
        if tick % cfg["period"] == cfg["phase"] and not reserved:
            reserved = min(cfg["batch"], len(stock))
        drained = min(cfg["db"], reserved)
        reserved -= drained
        for _ in range(drained):
            arrival, commit = stock.popleft()
            completed.append((arrival, tick))
            ages.append(tick - commit)
        for _ in range(min(len(front), cfg["db"] - drained)):
            arrival, write = front.popleft()
            if write:
                if len(stock) == cfg["limit"]:
                    refused += 1
                    continue
                stock.append((arrival, tick))
            waits.append(tick - arrival)
        peak_net = max(peak_net, len(inbound))
        peak_db = max(peak_db, len(front))
        peak_stock = max(peak_stock, len(stock))
        if tick == 119:
            result = dict(peakNet=peak_net, peakDb=peak_db, peakStock=peak_stock, peakIn=180,
                          completed=len(waits), refused=refused, waiting=len(inbound)+len(front),
                          finished=len(ages), writes=len(ages)+len(stock), endStock=len(stock),
                          p95Wait=_p95(waits), p95Job=_p95(ages))
    complete = not (refused or inbound or front or stock) and len(completed) == 240
    result.update(writeP95=_p95([t-a for a,t in completed]) if complete else None,
                  lastWrite=completed[-1][1] if complete else None)
    return result


def replay(changes):
    """Only capacity and scheduling are variable. All plans share one frozen event list."""
    if changes.get("current") != {} or any(set(c)-{"net","db","period","batch"} for c in changes.values()):
        raise ValueError("different baseline or scope")
    plans = {name: BASE | change for name,change in changes.items()}
    return dict(requests=1080, write_requests=240,
                results={name: _simulate(cfg) for name, cfg in plans.items()})


def metrics(m,requests):
    if (m["completed"]+m["refused"]+m["waiting"]!=requests or
            m["writes"]!=m["finished"]+m["endStock"]):
        raise ValueError("request or downstream accounting mismatch")
    # Both p95s concern completed observations only and have different denominators.
    return dict(write_to_job_p95_s=m["writeP95"],front_p95_s=m["p95Wait"], job_p95_s=m["p95Job"], rejected=m["refused"],
                pending_front=m["waiting"], pending_jobs=m["endStock"], peak_net=m["peakNet"],
                peak_db=m["peakDb"], peak_jobs=m["peakStock"])


def comparison(base, current, missed):
    """A change from the same load and observation window. Unknown stays unknown."""
    if current.keys() != base.keys():
        raise ValueError("different metrics")
    delta = {k:v-base[k] if v is not None and base[k] is not None else None
             for k,v in current.items()}
    return dict(forecast=current, delta_vs_current=delta, missed=missed,
                increased=[k for k,v in delta.items() if v is not None and v>0])


def integrate_views(report, decision):
    if set(report["views"]) != {"traffic","database","infrastructure","code","security"}:
        raise ValueError("incomplete scope")
    matches = [k for k,v in report["scenarios"].items() if not v["missed"]]
    return dict(report, performance_matches=matches,
                review_candidates=matches if decision["status"]=="ready" else [],
                adopted=None, execution_authorized=False)


def compare(base,current):
    missed = [k for k in ("rejected","pending_front","pending_jobs") if current[k]!=0]
    for k in ("front_p95_s","job_p95_s"):
        if current[k] is None or base[k] is None or base[k]<=0 or 5*current[k]>4*base[k]:
            missed.append(k)
    return comparison(base,current,missed)


def interaction(values,key):
    """Additional saving beyond the isolated changes, on one common cohort."""
    v = [values[name][key] for name in ("current","db","batch","db_batch")]
    if None in v:
        return None
    base,db,batch,both = v
    return (base-both)-(base-db)-(base-batch)


def build(evidence=None, unavailable=()):
    pack = load_cartridge("cms")
    target,revision = "demo-article",1
    if evidence is None:
        evidence = [dict(target=target,revision=revision,kind="approval",key="A")]
    decision = decide(pack,target,revision,evidence,unavailable=unavailable)
    data = replay(CHANGES)
    values = {k:metrics(m,data["requests"]) for k,m in data["results"].items()}
    cases = {}
    for name,v in values.items():
        m = data["results"][name]
        cases[name] = dict(change=CHANGES[name].copy(), front_completed=m["completed"],
                           writes=m["writes"], jobs_finished=m["finished"], last_write_t_s=m["lastWrite"],
                           **compare(values["current"],v))
    return integrate_views({
        "scenario": "cms-demo-v1",
        "question": "同じ要求列で、利用者の待ちと書込後の処理を両方短縮し、120秒以内に処理を終えられるか。",
        "evidence_kind": "synthetic",
        "scope": "単一の合成負荷の性能試算。実測・実行許可・採用判定は含みません。",
        "input": dict(source="integrate.py synthetic FIFO model", baseline=BASE.copy(),
                      requests=data["requests"],write_requests=data["write_requests"],follow_up_s=120,
                      peak_requests_per_s=data["results"]["current"]["peakIn"]),
        "goal": "完了分の前景待ちと後処理の各p95を現状比20%以上短縮し、拒否と両方の残件をゼロにします。",
        "views": {
            "traffic": dict(scope="到着と通信通過", inputs=["requests","peak_requests_per_s"],
                            outputs=["peak_net"], unit="件"),
            "database": dict(scope="通信後のDB待ちと書込確定", inputs=["db"],
                             outputs=["peak_db"],unit="件"),
            "infrastructure": dict(scope="通信とDBの共有容量",inputs=["net","db"],
                                   unit="件/秒",outputs=[], role="供給上限。待ちを再加算しません。"),
            "code": dict(scope="確定後の処理周期とまとめる件数",inputs=["period","batch"],
                         outputs=["peak_jobs","pending_jobs"],unit="件"),
            "security": dict(source="modules/design_cycle/engine.py: decide, packs/cms.json",
                             rule_revision=pack["revision"], target=target, revision=revision,
                             assumption=pack["note"], decision=decision, limit=pack["limit"])},
        "shared_outputs": {"seconds":["front_p95_s","job_p95_s","write_to_job_p95_s"],
                           "requests":["rejected","pending_front"]},
        "excluded": "54〜56のCPU時間は別の試行です。実際のDB枠や通信容量への換算根拠がなく、この試算への加算には使いません。",
        "accounting": "前景は到着から処理まで、後処理は書込確定から処理までの秒数です。p95同士を足しません。差は変更後−現状です。",
        "cohort": "write_to_job_p95_s は書込要求の到着から後処理終了まで。120秒の集計後に新規流入なしでさらに120秒追跡し、全書込をFIFOで対応できる場合のみ算出します。これは追加の指標です。",
        "unmeasured": {"database":["SQL実行時間","ロック待ち"],"traffic":["実回線の転送量"],
                       "infrastructure":["CPU使用率","運用費用"],"security":["本人確認","実権限","失効","脆弱性"],
                       "code":["実コードの処理時間"]},
        "interaction_s": interaction(values,"write_to_job_p95_s"),
        "scenarios": cases,
        "next": "実権限・失効を別途確認し、同じ要求列で未完了と処理時間を実測します。"}, decision)


if __name__=="__main__":
    print(json.dumps(build(),ensure_ascii=False,indent=2,allow_nan=False))
