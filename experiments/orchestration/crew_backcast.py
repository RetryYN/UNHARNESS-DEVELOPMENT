"""週次の残り枠と回復時刻から編成を逆算する模擬。値は全て仮定。予約・停止・起動・承認はしない。"""
from functools import lru_cache
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path[:0] = [str(Path(__file__).resolve().parents[2] / d) for d in ("unharness", "tools")]
from allowance import Ledger, Policy, Reading, Window  # noqa: E402
from next_work import select  # noqa: E402

NOW, MS, NAMES, LEADS = 100, 60_000, ("claude", "codex", "ag"), ("claude", "codex", "magi")
LIMITS = ("工程は直列だけで、並行作業は扱わない", "指揮は1つの案の中で固定",
          "入力は全て仮定の合成値で、実績や効果の証明ではない")
START = (0, "codex", (), False, 0, None, None)  # 経過分, 直前の作成者, 枠の使用, 回復待ち, 交代, 不足, 停止理由


def order(stages):
    """着手候補の選定を繰り返し、依存を満たす順にする。"""
    done = []
    while len(done) < len(stages):
        rows = [dict(id=k, title=k, state="done" if k in done else "open", priority=0, owners=["w"],
                     registered="2026-01-01T00:00:00+00:00", needs=s["needs"]) for k, s in stages.items()]
        done.append(select(dict(workers=["w"], tasks=rows, observed={}))["ready"][0]["id"])
    return done


@lru_cache(maxsize=None)
def window_balance(name, reset, seen, after, review):
    """1契約の [現在, 回復後]。入力が同じなら使い回し、台帳の読み書きを繰り返さない。"""
    end, rows = (NOW + reset) * MS, []
    with TemporaryDirectory() as folder:
        ledger = Ledger(Path(folder) / "sim.sqlite")
        for start, stop, at, left in ((0, end, seen[0] * MS, seen[1]), (end, end * 2, end, after)):
            window = Window("sim", "assumed", name, name, "weekly", start, stop, "pt")
            ledger.configure(window, Policy(review=review, protect=True))
            ledger.observe(window, Reading(at, stop, left))
            read = max(at, NOW * MS)
            rows.append(None if left is None else tuple(
                ledger.balance(window, read, p).available for p in ("work", "review")))
    return tuple(rows)


def latest(case, name):
    """NOW までの最新の読み (時刻, 残量)。未来の観測は読まず、同時刻なら欠測を採る。"""
    return max(((at, left) for at, key, left in case["observed"] if key == name and at <= NOW),
               key=lambda r: (r[0], r[1] is None, r[1] or 0), default=(NOW, None))


def balances(case):
    """契約ごとに [現在, 回復後] の (作業の上限, 査読の上限)。不明は None。未来の観測は読まない。"""
    result = {}
    for name, c in case["contracts"].items():
        result[name] = window_balance(name, c["reset"], latest(case, name), c.get("after"), c.get("review", 0))
    return result


def choices(case, stage):
    """作成と査読が別の系列になる組だけ。難所は AG に渡さない。"""
    hard, contracts = case["stages"][stage]["hard"], case["contracts"]
    return [(a, r) for a, r in product(NAMES, NAMES)
            if contracts[a]["family"] != contracts[r]["family"] and not (hard and a == "ag")]


def charge(case, bal, used, t, charges):
    """枠は契約ごとに合算し、足りなければ回復を待つ。(使用, 開始時刻, 回復後を使うか, 不足, 停止理由)。"""
    waited, lacked = False, None
    while True:
        book = dict(used)
        for name, purpose, amount in charges:
            name = case["contracts"][name].get("pool", name)  # 同じ週次枠は1回だけ数える
            phase, work, review = book.get(name, (0, 0, 0))
            if phase == 0 and t >= case["contracts"][name]["reset"]:
                phase, work, review = 1, 0, 0  # 旧週の残りは持ち越さない
            room = bal[name][phase]
            work, review = work + amount * (purpose == "work"), review + amount * (purpose == "review")
            # 保護した査読分は作業の上限にだけ効かせ、査読の消費から重ねて引かない。
            if room is None or (purpose == "work" and work > room[0]) or work + review > room[1]:
                break
            book[name], waited = (phase, work, review), waited or phase == 1
        else:
            return book, t, waited, lacked, None
        lacked = lacked or name
        if phase or bal[name][0] is None:
            return used, t, waited, lacked, "未確認" if room is None else "不成立"
        t = case["contracts"][name]["reset"]


def step(case, bal, state, stage, lead, pick):
    """1工程を進める。"""
    t, prev, used, waited, moves, short, _ = state
    spec, (author, reviewer), switch = case["stages"][stage], pick, pick[0] != prev
    takeover = t == 0 and lead == "codex"  # 指揮を Claude から移す引継ぎ
    charges = [(author, "work", spec["work"] + 4 * switch), (reviewer, "review", spec["review"])]
    charges += [(n, "work", 1) for n in NAMES] if lead == "magi" else [(lead, "work", 2 + 4 * takeover)]
    book, t, after, lacked, stop = charge(case, bal, used, t, charges)
    short, waited = short or (lacked and (lacked, stage)), waited or after
    if stop:
        return (t, prev, used, waited, moves, short, stop)
    t += spec["minutes"][author] + 10 + 10 * (switch or takeover) + 5 * (lead == "magi")  # 10分は査読
    stop = "不成立" if t > case["deadline"] else None
    return (t, author, tuple(sorted(book.items())), waited, moves + switch, short, stop)


def fixed(case):
    """固定4案の (指揮, 工程ごとの (作成, 査読))。"""
    design = [case["stages"][k]["kind"] == "design" for k in order(case["stages"])]
    return {"①基準構成": ("claude", [("codex", "claude")] * len(design)),
            "②指揮交代型": ("codex", [("claude", "codex")] * len(design)),
            "③指揮専任型": ("codex", [("claude", "codex") if d else ("codex", "claude") for d in design]),
            "④マギ式": ("magi", [("claude" if d else "codex", "ag") for d in design])}


def result(state, reached):
    verdict = state[6] or ("条件付き成立" if state[3] else "成立")
    return dict(verdict=verdict, reached=reached, minutes=state[0], waited=state[3], switches=state[4],
                short=state[5])


def rank(r, current):
    """検収の到達点、時刻、回復待ちへの依存、交代数の順。同じなら現行を残す。"""
    return (-r["reached"], r["minutes"], r["waited"], r["switches"], not current)


def replay(case, bal, lead, picks):
    state, ids = START, order(case["stages"])
    for reached, (stage, pick) in enumerate(zip(ids, picks)):
        if pick not in choices(case, stage):
            return result((*state[:6], "不成立"), reached)  # 独立査読が成り立たない
        state = step(case, bal, state, stage, lead, pick)
        if state[6]:
            return result(state, reached)
    return result(state, len(ids))


def candidates(case):
    ids = order(case["stages"])
    return [(lead, list(p)) for lead in LEADS for p in product(*(choices(case, k) for k in ids))]


def backcast(case, bal, sure=False):
    """到達点の側から各工程の最良を決め、初手まで戻る。sure=True は回復を当てにする案を避ける。"""
    ids, current = order(case["stages"]), fixed(case)["①基準構成"]

    @lru_cache(maxsize=None)
    def best(i, lead, state, same):
        if state[6] or i == len(ids):
            r = result(state, i - bool(state[6]))
            return (sure and r["waited"], *rank(r, same)), r, ()
        options = (best(i + 1, lead, step(case, bal, state, ids[i], lead, p), same and p == current[1][i])
                   + (p,) for p in choices(case, ids[i]))
        key, r, rest, pick = min(options, key=lambda x: x[0])
        return key, r, (pick, *rest)

    found = {lead: best(0, lead, START, lead == current[0]) for lead in LEADS}
    lead = min(LEADS, key=lambda x: found[x][0])
    return lead, list(found[lead][2]), found[lead][1]


def answer(case):
    bal, ids, plans = balances(case), order(case["stages"]), fixed(case)
    lead, picks, best = backcast(case, bal)
    current, switch_if = plans["①基準構成"], {}

    def changed(**values):
        return dict(case, contracts={n: dict(c, **values) if n == short else c
                                     for n, c in case["contracts"].items()})

    def topped(extra):  # 回復を待たずに現行で成立するか
        return dict(never, observed=[(a, k, v + extra if k == short and a <= NOW and v is not None else v)
                                     for a, k, v in case["observed"]])

    # 回復が来ないとした場合に、現行で最初に足りなくなる (契約, 工程)。
    never = dict(case, contracts={n: dict(c, reset=10**5) for n, c in case["contracts"].items()})
    shortage = replay(never, bal, *current)["short"]
    if shortage:
        short = shortage[0]
        stays = [m for m in range(1, case["deadline"] + 1) if backcast(changed(reset=m), bal)[:2] == current]
        extra = next((n for n in range(201)
                      if replay(topped(n), balances(topped(n)), *current)["verdict"] == "成立"), None)
        switch_if = dict(contract=short, stay_if_reset_within=max(stays, default=None), extra_points=extra)
    keep = {}  # 後続の査読に残す量。契約ごとに持ち、別の契約とは足さない
    for stage, (_, reviewer) in zip(ids[1:], picks[1:]):
        keep[reviewer] = keep.get(reviewer, 0) + case["stages"][stage]["review"]
    safe = backcast(case, bal, sure=True)
    return dict(recommended=next((n for n, p in plans.items() if p == (lead, picks)), "可変案"),
                first=(ids[0], lead, *picks[0]) if picks else None, plan=picks, result=best,
                keep_for_later_review=keep, first_shortage=shortage, switch_if=switch_if,
                fallback_without_recovery=None if safe[2]["waited"] else (*safe[:2], safe[2]["verdict"]),
                fixed={n: replay(case, bal, *p) for n, p in plans.items()}, candidates=len(candidates(case)), limits=LIMITS)


def example(reset, *later):
    """合成の例（仮定）。later は設計に続く工程の (作業pt, 難所か)。"""
    stages = {"design": dict(kind="design", needs=[], hard=False, work=8, review=5,
                             minutes=dict(claude=30, codex=30, ag=45))}
    for n, (work, hard) in enumerate(later, 1):
        stages[f"impl{n}"] = dict(kind="implement", needs=[list(stages)[-1]], hard=hard, work=work, review=5,
                                  minutes=dict(claude=50, codex=40, ag=70))
    return dict(deadline=240, stages=stages,
                contracts=dict(claude=dict(family="claude", reset=600, review=10),
                               codex=dict(family="gpt", reset=reset, review=6, after=60),
                               ag=dict(family="gemini", reset=600)),
                observed=[(NOW, "claude", 70), (NOW, "codex", 26), (NOW, "ag", 40)])


EXAMPLES = {"A1 回復30分": example(30, (12, True), (9, False)),
            "A2 回復200分": example(200, (12, True), (9, False)),
            "B1 後続が軽い": example(200, (5, False)),
            "B2 後続が難所と査読": example(200, (12, True), (9, False))}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("限界:", "。".join(LIMITS))
    for title, case in EXAMPLES.items():
        print(title, answer(case))
        if "--all" in sys.argv:
            for plan in candidates(case):
                print(plan, replay(case, balances(case), *plan)["verdict"])
