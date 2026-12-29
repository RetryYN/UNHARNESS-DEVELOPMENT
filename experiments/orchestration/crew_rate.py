"""週の途中で消費倍率が変わる場合の編成比較。値は全て仮定。契約・課金・配役・承認は変えない。"""
from dataclasses import replace
from fractions import Fraction
from itertools import product

from crew_backcast import NAMES, NOW, latest
from crew_parallel import CREWS, PARAMS, options, staffed
from allowance import Window
from rate_periods import OPEN, Condition, Use, charge, judge, latest as known_conditions, rules_for

MIN = 60_000
LIMITS = ("全て仮定の小例で、編成の優劣の根拠にしない", "週次・短期の回復と繰越は扱わない（週次1枠だけ）",
          "内訳の無い利用が倍率の切替をまたぐと幅になり、収まらなければ未確認", "差戻し・再読・再試行の発生は置かない",
          "契約ごとに1人が順に持つ。渡し順は固定で、前倒しは予定開始を外すだけ",
          "表示の切替時刻は当てはまる条件の終了だけを見る（開始と、同じ倍率の後続版は区別しない）")


def schedule(case, crew, plan, advanced, params=PARAMS):
    """(工程, 検収の分, 利用) を開始順に返す。前倒しは予定開始を外すだけで、依存と担当の空きは守る。"""
    p, lead, tasks = params.get(crew, params["①基準構成"]), CREWS[crew][0], case["tasks"]
    free, done, rows = dict.fromkeys(NAMES, NOW), {}, []

    def use(op, name, amount, start, end):
        return name, Use(op, amount, start * MIN, name, "assumed", name, "any", "plan", end * MIN)

    def ready(k):
        floor = NOW if k in advanced else tasks[k].get("planned", NOW)
        return max(floor, free[plan[k][0]], *(done[n] for n in tasks[k]["needs"]), NOW)

    while len(done) < len(tasks):
        key = min((k for k in tasks if k not in done and all(n in done for n in tasks[k]["needs"])), key=ready)
        spec, (author, reviewer), start = tasks[key], plan[key], ready(key)
        switch = author != spec.get("holder", "codex")
        end = start + p["dispatch"] + p["consult_min"] + spec["minutes"][author] + p["switch_min"] * switch
        review = max(end, free[reviewer] if reviewer != author else end)
        done[key] = review + p["review_min"]
        free[author], free[reviewer] = max(free[author], end), done[key]
        uses = [use(f"{key}:work", author, spec["work"] + p["switch_pt"] * switch, start, end),
                use(f"{key}:review", reviewer, spec["review"], review, done[key])]
        if lead:
            takeover = p["takeover_pt"] * (lead != "claude" and not rows)
            uses.append(use(f"{key}:lead", lead, p["lead_pt"] + takeover, start, start + 1))
        uses += [use(f"{key}:consult:{n}", n, p["consult_pt"], start, start + 1) for n in NAMES if p["consult_pt"]]
        rows.append((key, done[key], uses, start, switch))
    return rows


def weekly(name):
    return Window("sim", "assumed", name, name, "weekly", 0, (NOW + 10_000) * MIN, "pt")


def switches(case, pairs):
    """契約ごとの最初の切替時刻（計上と同じミリ秒。分に丸めない）。その計画の利用に当てはまり、倍率が 1 へ戻る条件の終了だけ。"""
    known = known_conditions(case["conditions"], NOW * MIN)  # 予測時点で把握した最新版だけ
    found = {}
    for name, use in pairs:
        for c in rules_for(weekly(name), use, known):
            # 終了未定・取消し・予測前に終わった条件・1倍の条件は切替にしない
            if c.end != OPEN and c.end > c.start and c.end >= NOW * MIN and Fraction(c.multiplier) != 1:
                found[name] = min(found.get(name, c.end), c.end)
    return found


def verdict(case, pairs):
    """契約ごとに部品で判定する。査読の保護分は、査読でない利用にだけ効かせる。"""
    found = {}
    for name, c in case["contracts"].items():
        window = weekly(name)
        left, keep = latest(case, name)[1], c.get("review", 0)
        mine = [u for n, u in pairs if n == name]
        for uses, room in ((mine, left), ([u for u in mine if not u.op.endswith(":review")],
                                          None if left is None else left - keep)):
            if not uses:
                continue
            total = charge(window, uses, case["conditions"], NOW * MIN)  # 予測時点で知っている条件だけ
            got = judge(total, room, c.get("read_cap", 100), c.get("cap", 100))
            if got != "fits":
                found[name] = got
    return found


def evaluate(case, crew, plan, advanced, params=PARAMS):
    rows, pairs, reached, short = schedule(case, crew, plan, advanced, params), [], 0, None
    for key, finished, uses, _, _ in rows:
        for name, use in uses:  # 同じ週次枠は1つにまとめて数える。条件は枠を持つ契約のものを使う
            pool = case["contracts"][name].get("pool", name)
            pairs.append((pool, replace(use, source=pool, pool=pool)))
        found = verdict(case, pairs)
        if found and not short:
            short = (key, found)  # 最初に不足する工程と契約ごとの判定
        reached += not short and finished <= case["deadline"]
    states = set(short[1].values()) if short else set()
    state = next((s for s in ("short", "hold", "unknown") if s in states),
                 "fits" if reached == len(rows) else "late")
    own = switches(case, pairs)
    switch = min(own.values()) if own else None  # どの契約の切替よりも前かを見る時刻
    after = {}  # 切替後に始まる難所と査読に残す量（契約ごと。足し合わせない）
    for name, u in pairs:
        hard = case["tasks"][u.op.split(":")[0]]["kind"] == "impl" or u.op.endswith(":review")
        if switch is not None and u.at >= own.get(name, switch) and hard:  # 自分の切替が無ければ最初の切替
            after[name] = after.get(name, 0) + u.amount
    return dict(verdict=state, reached=reached, minutes=max(f for _, f, _, _, _ in rows),
                first_short=short, before_switch=[k for k, _, _, at, _ in rows if switch is None or at * MIN < switch],
                keep_after_switch=after, handover_at=[at for _, _, _, at, moved in rows if moved])


def candidates(case, crews=CREWS, params=PARAMS):
    movable = [k for k, t in case["tasks"].items() if t.get("planned", NOW) > NOW]
    for crew in (c for c in crews if staffed(case, c, params)):  # 停止中の指揮・合議を使う編成は外す
        for picks in product(*(options(case, crew, k) for k in case["tasks"])):
            for flags in product((False, True), repeat=len(movable)):
                yield crew, dict(zip(case["tasks"], picks)), [k for k, f in zip(movable, flags) if f]


def recommend(case, params=PARAMS, crews=CREWS):
    """成立、到達、時刻、交代数、前倒し数の順。同じなら現行、固定案、可変案の順。"""
    def rank(item):
        crew, plan, advanced = item
        r = evaluate(case, crew, plan, advanced, params)
        return (r["verdict"] != "fits", -r["reached"], r["minutes"], len(r["handover_at"]), len(advanced),
                list(CREWS).index(crew))

    found = min(candidates(case, crews, params), key=rank, default=None)
    if found is None:  # 独立査読か指揮が成り立つ編成が無い
        return dict(crew=None, plan=None, advanced=[], result=dict(verdict="未成立"), limits=LIMITS)
    crew, plan, advanced = found
    return dict(crew=crew, plan=plan, advanced=advanced, result=evaluate(case, crew, plan, advanced, params),
                limits=LIMITS)


def example(switch, codex, *tasks, ag=30):
    """合成の例。Codex だけ switch 分まで 0.5 倍。tasks は (名前, 種類, 依存, pt, 分, 予定開始)。"""
    rows = {k: dict(kind=kind, needs=needs, work=work, review=2, planned=planned,
                    minutes=dict.fromkeys(NAMES, minutes)) for k, kind, needs, work, minutes, planned in tasks}
    campaign = Condition("campaign", 1, "codex", "assumed", "codex", "weekly", ("*",), ("plan",), "0.5",
                         0, switch * MIN, 0, "仮定")
    return dict(deadline=600, tasks=rows, conditions=[campaign],
                observed=[(NOW, "claude", 60), (NOW, "codex", codex), (NOW, "ag", ag)],
                contracts={n: dict(family=f) for n, f in zip(NAMES, ("claude", "gpt", "gemini"))})


def table(case):
    """固定4案と可変案のそれぞれの最良を並べる。"""
    return [dict(recommend(case, crews=[crew]), crew=crew) for crew in CREWS]  # 未成立の行も編成名を残す


TASKS = (("a", "design", [], 8, 40, NOW), ("c", "impl", ["a"], 12, 40, NOW), ("b", "design", [], 4, 10, 400))
# 例1: 残量は同じで、0.5倍が続くか終わった後か。例2: 後回しの工程を置かず、交代費の有無を比べる。
EXAMPLES = {"例1 切替前(0.5倍が続く)": example(400, 20, *TASKS),
            "例1 切替後(1倍)": example(NOW, 20, *TASKS),
            "例2 交代費込み": example(NOW, 26, *TASKS[:2], (*TASKS[2][:5], NOW), ag=0)}
FREE_HANDOFF = {n: dict(v, switch_pt=0, switch_min=0, takeover_pt=0) for n, v in PARAMS.items()}

if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print("限界:", "。".join(LIMITS))
    for title, case in EXAMPLES.items():
        print(title, "推奨:", recommend(case)["crew"])
        for row in table(case):
            print("  ", row["crew"], row["plan"], "前倒し", row["advanced"], row["result"])
    print("例2 交代費を0にした場合の推奨:", recommend(EXAMPLES["例2 交代費込み"], FREE_HANDOFF)["crew"])
