"""模擬の査読候補を実際の配役処理 (placement.place) と突き合わせ、査読者のいない作業を完了予測から外す。
値は全て仮定。一時台帳の中だけで照合し、予約・停止・起動・承認はしない。
"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from crew_backcast import NAMES, NOW, balances, charge, latest, order
from crew_parallel import backcast, options, simulate, who
from allowance import Ledger, Policy, Reading, Window
from placement import ReviewPlan, place
from test_placement import REVIEW, TASK, option  # 合成の候補


def actual_reviewers(case, task, author):
    """著者の契約に対して配役処理が受け付ける査読の契約と、断った理由を返す。"""
    spec, contracts, windows = case["tasks"][task], case["contracts"], {}
    with TemporaryDirectory() as folder:
        ledger = Ledger(Path(folder) / "check.sqlite")
        for name, c in contracts.items():
            pool = c.get("pool", name)  # 同じ週次枠は1つの window にする
            if pool not in windows:
                p, (at, left) = contracts[pool], latest(case, pool)
                windows[pool] = window = Window("org", "plan", pool, "shared", "weekly", 0, NOW + p["reset"], "pt")
                ledger.configure(window, Policy(review=p.get("review", 0), protect=True))
                ledger.observe(window, Reading(at, window.end, left))
        identities = {}

        def candidate(name, family, job, points):
            c = contracts[name]
            item = option(windows[c.get("pool", name)], points, f"{name}-{family}", task=job)
            identities[item.route.key()] = who(contracts, name, family)
            return replace(item, approved_until=NOW) if c.get("stopped") else item  # 停止・撤回は許可切れ

        writer = candidate(author, contracts[author]["family"], TASK, spec["work"])
        readers = {name: [candidate(name, f, REVIEW, spec["review"])
                          for f in contracts[name].get("routes", [contracts[name]["family"]])] for name in NAMES}
        plan = ReviewPlan(REVIEW, tuple(x for rows in readers.values() for x in rows), identities,
                          spec.get("contributors", ()))
        out = place(ledger, TASK, [writer], NOW, review_plan=plan)
    found = out.get("reviews", {}).get(writer.route.key())
    if found is None or "rejected" not in found:  # 著者が断られたか、関与者が不明
        return set(), {(found or {}).get("reason") or out["reasons"][writer.route.key()]}
    ok = {name for name, rows in readers.items() if any(x.route.key() not in found["rejected"] for x in rows)}
    return ok, set(found["rejected"].values())


def simulated_reviewers(case, task, author, bal):
    """模擬の options のうち、今の残枠で著者と査読の両方を賄える契約。"""
    spec = case["tasks"][task]
    rows = {r: charge(case, bal, {}, 0, [(author, "work", spec["work"]), (r, "review", spec["review"])])
            for a, r in options(case, "可変案", task) if a == author}
    return {r for r, (_, at, _, _, failed) in rows.items() if not failed and not at}


def forecast(case):
    """査読者のいない作業と後続を外し、続けられる別件だけで逆算する。"""
    excluded = {}
    for task in order(case["tasks"]):
        spec = case["tasks"][task]
        if any(n in excluded for n in spec["needs"]):
            excluded[task] = "前提の作業が査読できない"
            continue
        results = [actual_reviewers(case, task, a) for a in NAMES if not (spec["kind"] == "impl" and a == "ag")]
        if not any(ok for ok, _ in results):
            excluded[task] = "独立査読者がいない: " + ", ".join(sorted(set().union(*(why for _, why in results))))
    rest = {k: dict(v, needs=[n for n in v["needs"] if n not in excluded])
            for k, v in case["tasks"].items() if k not in excluded}
    remaining = dict(case, tasks=rest)
    _, crew, plan = backcast(remaining) if rest else (None, None, None)
    verdict = simulate(remaining, balances(case), crew, plan)["verdict"] if crew else "未成立"
    return dict(excluded=excluded, continuing=list(rest), verdict=verdict, crew=crew, plan=plan)
