"""時間比例の予測 (ledger.forecast) を逆算の対照として並べる。値は全て仮定。予約・停止・起動・承認はしない。"""
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from crew_backcast import EXAMPLES, LIMITS, NOW, answer, latest
from allowance import Ledger, Policy, Reading, Window
from placement import place
from test_placement import TASK, option  # 合成の候補。一時台帳に過去の消費を作るためだけに使う

NOTE = ("時間比例は、過去の消費の速さを回復時刻まで引き伸ばすだけの単純な対照。後続の難所・査読の需要や、"
        "回復後の枠を待つ選択は見ない。交代の判定は、不足が1ptでも予測されたら交代という単純な規則で、交代先は選ばない。"
        "逆算は直列版で、並行版とは比べていない")


def proportional(case, spent):
    """直近 NOW 分に契約ごとに spent[契約] pt 使ったとし、(不足が予測される量, 読みが欠けた契約) を返す。"""
    short, unknown = {}, []
    with TemporaryDirectory() as folder:
        ledger = Ledger(Path(folder) / "past.sqlite")
        for name, c in case["contracts"].items():
            left, used = latest(case, name)[1], spent.get(name, 0)
            if left is None:
                unknown.append(name)  # 0 や満タンで埋めない
            if left is None or not used:
                continue
            window = Window("org", "plan", name, name, "weekly", 0, NOW + c["reset"], "pt")
            ledger.configure(window, Policy(review=c.get("review", 0), protect=True))
            ledger.observe(window, Reading(0, window.end, left + used))
            task = replace(TASK, operation=f"past-{name}")  # 契約ごとに別の過去の作業
            past = option(window, used, task=task)
            place(ledger, task, [past], 1, reserve=True, pin=past.route.key())  # 一時台帳の中だけ
            ledger.settle(task.key(), {window: used}, 2)
            ledger.observe(window, Reading(NOW, window.end, left), reflected=(task.key(),))
            found = ledger.forecast(window, 0, NOW)
            if found["shortfall"]:
                short[name] = found["shortfall"]
    return short, unknown


def compare(case, spent):
    (short, unknown), back = proportional(case, spent), answer(case)
    verdict = "交代" if short else "未確認" if unknown else "①基準構成のまま"
    return dict(proportional=verdict, shortfall=short, unconfirmed=unknown, backcast=back["recommended"],
                differs=None if verdict == "未確認" else bool(short) == (back["recommended"] == "①基準構成"),
                limits=(*LIMITS, NOTE))


# 直近の消費（仮定）。少なく使った後に難所が来る例と、多く使った後の後続が軽い例。
TRIALS = {"A2 回復200分": {"codex": 2}, "B1 後続が軽い": {"codex": 20}}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("限界:", "。".join((*LIMITS, NOTE)))
    for title, spent in TRIALS.items():
        print(title, spent, compare(EXAMPLES[title], spent))
