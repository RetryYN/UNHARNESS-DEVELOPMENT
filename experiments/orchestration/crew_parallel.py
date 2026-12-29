"""依存のない工程を並行させた編成の逆算。値は全て仮定。予約・停止・起動・承認はしない。"""
from itertools import product
import sys

from crew_backcast import NAMES, NOW, balances, charge
from placement import _identity  # 系列と担当の正規化は配役処理と同じものを使う

# 編成の違いを表す仮定値はここだけで変える。分と pt。可変案は①の値を使う。
HANDOFF = dict(switch_pt=4, switch_min=10, takeover_pt=4)  # 本線の作成者の交代と、指揮の引継ぎ
PARAMS = {"①基準構成": dict(dispatch=10, consult_min=0, consult_pt=0, review_min=20, lead_pt=2, **HANDOFF),
          "②指揮交代型": dict(dispatch=10, consult_min=0, consult_pt=0, review_min=20, lead_pt=2, **HANDOFF),
          "③指揮専任型": dict(dispatch=2, consult_min=0, consult_pt=0, review_min=20, lead_pt=4, **HANDOFF),
          "④マギ式": dict(dispatch=0, consult_min=10, consult_pt=1, review_min=10, lead_pt=0, **HANDOFF)}
# 指揮の契約と、工程ごとの作成できる担当・査読できる担当。担当は契約ごとに1人で、同時に1件だけ持つ。
CREWS = {"①基準構成": ("claude", dict(design=["codex"], impl=["codex"], side=["ag"]), ["claude", "ag"]),
         "②指揮交代型": ("codex", dict(design=["claude"], impl=["claude"], side=["ag"]), ["codex", "ag"]),
         "③指揮専任型": ("codex", dict(design=["claude", "codex"], impl=["claude", "codex"], side=["ag"]),
                    ["claude", "codex"]),
         "④マギ式": (None, dict(design=["claude"], impl=["codex"], side=["ag"]), list(NAMES)),
         "可変案": ("claude", dict.fromkeys(("design", "impl", "side"), list(NAMES)), list(NAMES))}
FOUR = list(CREWS)[:4]
LIMITS = ("入力と編成の値は全て仮定の合成値で、実績や効果の証明ではない", "差戻しと品質の差は扱わない",
          "指揮は案の中で固定。渡す順は固定で、手すきのまま待つ案は並べない", "査読の準備が査読を短くする効果は数えない",
          "独立作業と査読は本線の時間と枠を使わない時だけ始め、件数は控えめに出る", "時間比例の予測との対照は未実施")


def routes(contracts, name):
    """契約で実際に動く系列。画面の名前ではなく実行経路ごとに持つ。"""
    return contracts[name].get("routes", [contracts[name]["family"]])


def who(contracts, name, family):
    """(担当, 系列)。明示した担当名は加工しない。None は不明のまま渡す。"""
    return contracts[name].get("actor", name), family


def independent(case, task, author, reviewer):
    """著者と全関与者のどれとも担当も系列も違う経路があるか。不明、停止・撤回は通さない。"""
    contracts, history = case["contracts"], case["tasks"][task].get("contributors", ())
    if not isinstance(history, tuple) or contracts[author].get("stopped") or contracts[reviewer].get("stopped"):
        return False
    writers = [_identity(pair) for pair in (*history, who(contracts, author, contracts[author]["family"]))]
    return None not in writers and any(
        found and all(found[0] != actor and found[1] != family for actor, family in writers)
        for found in (_identity(who(contracts, reviewer, f)) for f in routes(contracts, reviewer)))


def options(case, crew, task):
    spec = case["tasks"][task]
    return [(a, r) for a, r in product(CREWS[crew][1][spec["kind"]], CREWS[crew][2])
            if independent(case, task, a, r) and not (spec["kind"] == "impl" and a == "ag")]


def simulate(case, bal, crew, plan, params=PARAMS):
    """空いた担当へ本線、査読、独立作業の順に渡し、検収の時刻を返す。"""
    p, lead, tasks = params.get(crew, params["①基準構成"]), CREWS[crew][0], case["tasks"]
    free, used, accepted, review_at = dict.fromkeys(NAMES, 0), {}, {}, {}
    t, prev, waited, switches, stop, taken, log = 0, "codex", False, 0, None, lead != "codex", []
    queue = sorted(tasks, key=lambda k: tasks[k]["kind"] == "side")
    main_only = {k: v for k, v in tasks.items() if v["kind"] != "side"}
    # 本線だけで流した時の担当の使用時間。独立作業はここに重ねず、本線の時刻を動かさない。
    busy = simulate(dict(case, tasks=main_only), bal, crew, plan, params)["log"] if main_only != tasks else []

    def clash(who, end):
        return any(w == who and begin < end and t < done for begin, done, w, _ in busy)

    def cost(task, extra=0):
        (author, reviewer), spec = plan[task], tasks[task]
        rows = [(author, "work", spec["work"] + extra), (reviewer, "review", spec["review"])]
        rows += [(lead, "work", p["lead_pt"])] if lead else []
        return rows + [(n, "work", p["consult_pt"]) for n in NAMES if p["consult_pt"]]

    def reserve():  # 未着手の本線に残す分。渡す順に作成者が替わるたび交代費を含める
        rows, before = [], prev
        for k in queue:
            if tasks[k]["kind"] != "side" and k not in review_at:
                rows += cost(k, p["switch_pt"] * (plan[k][0] != before))
                before = plan[k][0]
        return rows

    while t <= case["deadline"] and not stop:
        wake = [done for _, done, _, _ in busy]
        for task in sorted(queue, key=lambda k: k not in review_at):  # 査読待ちを先に渡す
            (author, reviewer), side = plan[task], tasks[task]["kind"] == "side"
            if task in review_at:
                end = t + p["review_min"] // (2 if side else 1)
                if max(review_at[task], free[reviewer]) <= t and not (side and clash(reviewer, end)):
                    accepted[task] = free[reviewer] = end
                    log.append((t, free[reviewer], reviewer, task))
                    queue.remove(task)
                continue
            if free[author] > t or any(accepted.get(n, t + 1) > t for n in tasks[task]["needs"]):
                continue
            switch = not side and author != prev
            end = (t + p["dispatch"] + p["consult_min"] + tasks[task]["minutes"][author]
                   + p["switch_min"] * switch)
            handoff = [] if taken else [(lead, "work", p["takeover_pt"])]  # 本線の分には重ねて足さない
            charges = cost(task, p["switch_pt"] * switch) + handoff
            if side:  # 本線の時間と枠を残せる時だけ始める。回復は待たない。
                if clash(author, end):
                    continue
                _, at, _, _, failed = charge(case, bal, used, t, charges + reserve())
                if failed or at > t:
                    continue
            book, at, after, _, failed = charge(case, bal, used, t, charges)
            if failed:
                stop = failed
                break
            if at > t:
                wake.append(at)
                continue
            used, waited, taken = book, waited or after, True
            prev, switches = (prev if side else author), switches + switch
            review_at[task] = free[author] = end
            log.append((t, free[author], author, task))
        later = [x for x in (*free.values(), *wake) if x > t]
        if not later:
            break
        t = min(later)
    main = [k for k in tasks if tasks[k]["kind"] != "side"]
    done = [accepted[k] for k in main if accepted.get(k, t + 10**6) <= case["deadline"]]
    verdict = ("条件付き成立" if waited else "成立") if len(done) == len(main) else stop or "不成立"
    side = sum(accepted[k] <= case["deadline"] for k in accepted if k not in main)
    return dict(verdict=verdict, reached=len(done), minutes=max(done, default=0), side=side,
                waited=waited, switches=switches, log=log)


def staffed(case, crew, params=PARAMS):
    """指揮の契約と、合議に使う契約がどれも停止していない編成だけ使える。"""
    p, lead = params.get(crew, params["①基準構成"]), CREWS[crew][0]
    involved = ([lead] if lead else []) + (list(NAMES) if p["consult_pt"] else [])
    return not any(case["contracts"][name].get("stopped") for name in involved)


def rank(r, crew):
    """本線の到達点と時刻が先、次に同じ期間の独立作業。同じなら現行、固定案、可変案の順で残す。"""
    return (-r["reached"], r["minutes"], -r["side"], r["waited"], r["switches"], list(CREWS).index(crew))


def exhaustive(case, params=PARAMS):
    """全候補を並べる。"""
    bal = balances(case)
    for crew in (c for c in CREWS if staffed(case, c, params)):
        for picks in product(*(options(case, crew, k) for k in case["tasks"])):
            plan = dict(zip(case["tasks"], picks))
            yield rank(simulate(case, bal, crew, plan, params), crew), crew, plan


def backcast(case, params=PARAMS, crews=CREWS):
    """本線の検収時刻の下限を到達点から見積もり、最良に届かない割当の枝を落とす。"""
    bal, best = balances(case), [((1,), None, None)]
    keys = sorted(case["tasks"], key=lambda k: case["tasks"][k]["kind"] == "side")
    main = [k for k in keys if case["tasks"][k]["kind"] != "side"]
    for crew in crews:
        p = params.get(crew, params["①基準構成"])
        choice = {k: options(case, crew, k) for k in keys}
        if not staffed(case, crew, params) or not all(choice.values()):
            continue  # 指揮・合議の停止か、独立査読が成り立たない作業がある

        def walk(plan):
            bound = sum(p["dispatch"] + p["consult_min"] + p["review_min"] + min(
                case["tasks"][k]["minutes"][a] for a, _ in ([plan[k]] if k in plan else choice[k])) for k in main)
            if best[0][0][0] == -len(main) and bound > best[0][0][1]:
                return
            if len(plan) == len(keys):
                found = rank(simulate(case, bal, crew, plan, params), crew)
                if found < best[0][0]:
                    best[0] = (found, crew, dict(plan))
                return
            for pick in choice[keys[len(plan)]]:
                walk(plan | {keys[len(plan)]: pick})

        walk({})
    return best[0]


def boundary(case, crew, key):
    """編成の仮定値を1ずつ増やし、4編成の最良がその編成でなくなる最初の値と次の最良を返す。"""
    for value in range(PARAMS[crew][key] + 1, 61):
        found = backcast(case, PARAMS | {crew: PARAMS[crew] | {key: value}}, FOUR)[1]
        if found != crew:
            return value, found


def report(case):
    """可変案を含む推奨と、4編成の中の最良。"""
    def show(found):
        if found[1] is None:
            return dict(crew=None, plan=None, result=dict(verdict="未成立"))
        got = simulate(case, balances(case), found[1], found[2])
        return dict(crew=found[1], plan=found[2], result={k: v for k, v in got.items() if k != "log"})

    return dict(recommended=show(backcast(case)), best_of_four=show(backcast(case, crews=FOUR)), limits=LIMITS)


def example(claude, codex, ag):
    """合成の例（仮定）。本線2工程と、依存のない軽作業・査読の準備。"""
    def task(kind, needs, work, review, **minutes):
        return dict(kind=kind, needs=needs, work=work, review=review, minutes=minutes)

    tasks = dict(design=task("design", [], 8, 5, claude=30, codex=30, ag=45),
                 impl=task("impl", ["design"], 14, 5, claude=50, codex=40, ag=70),
                 light=task("side", [], 4, 2, claude=30, codex=30, ag=30),
                 review_prep=task("side", [], 4, 2, claude=20, codex=20, ag=30))
    return dict(deadline=240, tasks=tasks, observed=[(NOW, "claude", claude), (NOW, "codex", codex),
                                                     (NOW, "ag", ag)],
                contracts=dict(claude=dict(family="claude", reset=600, review=10),
                               codex=dict(family="gpt", reset=600, review=6),
                               ag=dict(family="gemini", reset=600)))


# 4編成のそれぞれが4編成中の最良になる例 (Claude, Codex, AG の残り) と、境目を調べる仮定値。
EXAMPLES = {"①基準構成": ((30, 30, 8), "dispatch"), "②指揮交代型": ((36, 18, 8), "lead_pt"),
            "③指揮専任型": ((36, 50, 8), "dispatch"), "④マギ式": ((30, 26, 8), "consult_min")}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("限界:", "。".join(LIMITS))
    for crew, (left, key) in EXAMPLES.items():
        print(left, report(example(*left)))
        print(f"  境目: {crew} の {key} {PARAMS[crew][key]} →", boundary(example(*left), crew, key))
