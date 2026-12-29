"""Render time-only recommendations and their scope from frozen inputs, not outcomes."""
from statistics import median

import coverage_probe as sql
import identity_probe as git
from schedule_design_ci import load, check, forecast, panel

ACTIONS = {
    "shard":"Windows試験だけを3分割し、Linuxは維持",
    "split":"Linuxの規約・静的検査と回帰を別ジョブに分割",
    "notice":"規約と静的検査を独立させ、回帰終了前に結果を返す",
    "gates":"規約・静的検査に成功してから重い検査を開始",
    "sequence":"Linuxの成功後にWindows試験を開始",
    "marker":"検査単位の完了印を記録",
    "early":"設計の未確定チェックを静的検査にも追加"
}


def priority(rate):
    if rate is None:
        return "hold"
    return "prioritize" if rate>=.05 else "keep"


def card(action,design_rate,aided_rate,signal,scope):
    return dict(action=action,scope=scope,signal=signal,design=priority(design_rate),
                aided=priority(aided_rate),design_rate=design_rate,aided_rate=aided_rate)


def generate():
    ci = {}
    tickets = forecast()
    check(tickets==load("forecast"))
    idx,pre = load("index"),load("before")
    for key,p in tickets.items():
        group = "split" if key=="notice" else key
        old = panel(idx,group,pre[group],"before")
        signal = dict(last_before_aggregate=p["last_unit"],n=len(old),
                      slowest_windows_wait_s=median(max(v[1]-v[0] for k,v in j.items()
                                                       if k.startswith("W")) for j in old),
                      estimated_saving_s=p["aided_s"])
        rate = p["design_s"]/p["design_base_s"] if p["design_s"] is not None else None
        ci[key] = card(ACTIONS[key],rate,p["aided_s"]/p["aided_base_s"],
                       signal,"light_results" if key=="notice" else "successful_full_pr")
    identity = {}
    for key,p in git.fixed()["predictions"].items():
        signal = dict(same_root=p["same_observed"],total=len(git.workload()[key]),
                      duplicate_ms=p["aided_ms"])
        identity[key] = card("同じ解決処理内で参照先が同じ場合に限って再読込を省略",
                             p["design_rate"],p["aided_rate"],signal,"root_resolution")
    stats = {}
    meta,record = sql.frozen()
    check(meta["design"]["remove"] not in meta["design"]["retained"])
    for key,p in record["predictions"].items():
        signal = dict(plan=record["plans"]["filtered"],old_ms=p["old_ns"]/1e6,
                      removable_ms=p["old_ns"]*p["diagnosis"]/1e6)
        stats[key] = card("未使用の集計 "+meta["design"]["remove"]+" だけを削除",
                          p["design"],p["diagnosis"],signal,key.split("-")[0])
    return dict(ci=ci,git=identity,sql=stats)
