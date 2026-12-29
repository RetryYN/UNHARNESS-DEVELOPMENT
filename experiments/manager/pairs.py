"""4方式 × 作業者の次候補提案あり／なしの模擬と、12/28の4状況の再生。値と時刻は全て仮定で、何も発注しない。"""
from datetime import datetime, timedelta, timezone
from itertools import product
import sys

from replay import dispatch, judge  # 取りこぼしと指揮の点検は既存の定義をそのまま使う

# 仮定値。check は指揮役が一覧を見る間隔、consult は着手前の合議。監督者の役は足さない。
CREWS = {"①基準構成": dict(main="codex", side=("ag",), check=10, consult=0),
         "②指揮交代型": dict(main="claude", side=("ag",), check=10, consult=0),
         "③指揮専任型": dict(main="codex", side=("claude", "ag"), check=5, consult=0),
         "④マギ式": dict(main="codex", side=("claude", "ag"), check=10, consult=3)}
REACT, REVIEW, BACKLOG, END = 1, 10, 2, 240  # 提案から割当まで、査読1件、査読待ちの上限、観測の終わり（分）
# 全方式で同じ仕事。hold は (理由, 解ける分)。partial は査読結果と一部重なる候補で、規則だけでは重複と決められない。
JOBS = {"M1": dict(main=True, minutes=30, ci=20), "M2": dict(main=True, minutes=20, needs=("M1",)),
        "S1": dict(minutes=15), "S2": dict(minutes=40), "公開判断後": dict(minutes=10, hold=("人の判断", 40)),
        "条件不明": dict(minutes=10, hold=("情報不足", 60)), "重複候補": dict(minutes=10, partial=True)}
NOTE = ("模擬。仮定の小例で方式の優劣は示さない。②は①と本線の担当名が違うだけで、担当数・所要時間・確認の間隔が同じなので差が出ない。"
        "④だけの遅れは合議3分の仮定から出ている。残枠の量は扱わない")


def run(crew, proposals, takes_side=True, jobs=JOBS):
    """takes_side は本線の担当が待ちの間に別の仕事を取るか。"""
    c = CREWS[crew]
    workers = (c["main"], *c["side"])
    busy, state, accepted, pending, log = {}, {}, {}, {}, []
    queue, reviewing, event_at, counts = [], None, None, dict(rule=0, child=0, duplicate=0, judging=0, back=0, hold=0, info=0)

    def note(t, job, event, **extra):
        log.append(dict(minute=t, job=job, event=event, **extra))

    for t in range(END):
        for worker, (job, until) in list(busy.items()):
            if until <= t:
                del busy[worker]
                note(t, job, "returned")
                event_at, counts["rule"] = t, counts["rule"] + 1
                state[job] = ("ci", t + jobs[job].get("ci", 0))
        for job, (kind, until) in list(state.items()):
            if kind == "ci" and until <= t:
                state[job] = ("review", None)
                queue.append(job)
        if reviewing and reviewing[1] <= t:
            accepted[reviewing[0]], reviewing, event_at = t, None, t
            counts["rule"] += 1
        if not reviewing and queue:
            queue.sort(key=lambda n: not jobs[n].get("main"))  # 本線の査読を先にする
            reviewing = (queue.pop(0), t + REVIEW)
        startable = []
        for name, job in jobs.items():
            if name in state:
                continue
            hold = job.get("hold")
            blocked = (hold[0] if hold and t < hold[1] else "依存" if any(n not in accepted for n in job.get("needs", ()))
                       else "査読の余力" if len(queue) >= BACKLOG else None)
            if hold and t < hold[1]:
                counts["info" if hold[0] == "情報不足" else "hold"] += 1
            if not blocked:
                startable.append(name)
                if job.get("partial"):  # 重複か分かるまでは着手できる仕事に数えない
                    pending.setdefault(name, t)
                    blocked = "重複の判定待ち"
            note(t, name, "waiting" if blocked else "ready", reason=blocked)
        held_by_side = c["main"] in busy and not jobs[busy[c["main"]][0]].get("main")
        counts["back"] += held_by_side and any(jobs[n].get("main") for n in startable)  # 本線復帰の遅れ（分）
        if t % c["check"] and not (proposals and event_at == t - REACT):
            continue
        for worker in workers:
            main = worker == c["main"]
            mine = [n for n in startable if bool(jobs[n].get("main")) == main]
            if main and not mine and takes_side:
                mine = [n for n in startable if not jobs[n].get("main")]
            if worker in busy or not mine:
                continue
            name = mine[0]
            startable.remove(name)
            if jobs[name].get("partial"):  # 曖昧な時だけ子に判断を頼み、重複なら着手しない
                counts["child"], counts["duplicate"] = counts["child"] + 1, counts["duplicate"] + 1
                counts["judging"] += t - pending[name]  # 判定を待った分は別に数える
                state[name] = ("duplicate", None)
                note(t, name, "returned")
                continue
            busy[worker], state[name] = (name, t + c["consult"] + jobs[name]["minutes"]), ("busy", None)
            note(t, name, "assigned", role=worker)
    return accepted, log, counts


def missed(crew, log, main, jobs=JOBS):
    """依存・権限・査読の余力を満たす仕事と空き担当が同時にあった分。本線と独立の仕事を分けて dispatch で数える。"""
    c, base = CREWS[crew], datetime(2026, 1, 1, tzinfo=timezone.utc)
    iso = lambda minute: (base + timedelta(minutes=minute)).isoformat()
    workers = [c["main"], *c["side"]]
    able = [c["main"]] if main else workers  # 本線は本線の担当だけ。独立の仕事は全員が取れる
    rows = [dict(job=f"対象外:{w}", event="assigned", role=w, minute=0) for w in workers if w not in able]
    for r in log:
        other = r["event"] == "ready" and bool(jobs[r["job"]].get("main")) != main
        rows.append(dict(r, event="waiting", reason="対象外") if other else r)
    records = dict(window=dict(begin=iso(0), end=iso(END)), lead="進行", retired={},
                   runs={name: [] for name in ("進行", *workers)})
    events = [dict(r, at=iso(r["minute"])) for r in rows]
    found = dispatch(records, [], [dict(event="begin", at=iso(0)), *events, dict(event="end", at=iso(END))])
    return found["ready"]["total"] // 60


def summary(crew, proposals):
    accepted, log, counts = run(crew, proposals)
    alone = run(crew, proposals, takes_side=False)[0]
    return dict(main_accept=accepted["M2"], missed_main=missed(crew, log, True), missed_side=missed(crew, log, False),
                added_delay=accepted["M2"] - alone["M2"], **counts)


def known_cases():
    """12/28の4状況。at は順序を表す仮の値で、投稿の間隔や作業時間ではない。"""
    key = dict(goal="g", version="v1", generation=1)

    def row(kind, request, at=0, **extra):
        return dict(key, id=f"{kind}-{request}-{at}", kind=kind, request=request, at=at, **extra)

    start = dict(key, id="begin", kind="begin", at=0, workers=["Codex", "Claude"])
    cases = {
        "公開範囲の確認中": [row("ready", "公開"), row("hold", "公開", by="人"), row("ready", "準備")],
        "CI待ち": [row("ready", "本線"), row("hold", "本線", reason="CI", resume="CI完了"),
                  row("ready", "案1"), row("assigned", "案1", 1, role="Codex")],
        "公開中の合流停止": [row("ready", "合流A"), row("hold", "合流A", by="人"), row("ready", "合流B")],
        "CI失敗の波及": [row("ready", "移管分"), row("handling", "移管分"), row("ready", "独立分")],
    }
    return {name: [(f["status"], f["sign"], f["key"][1]) for f in judge([start, *rows], 10)]
            for name, rows in cases.items()}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(NOTE)
    for crew, proposals in product(CREWS, (True, False)):
        print(crew, "提案あり" if proposals else "提案なし", summary(crew, proposals))
    print(known_cases())
