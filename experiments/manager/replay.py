"""Replay three failures of the lead under three checking schedules. Reads one file; sends and changes nothing."""
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent / "orchestration"))
from measure import dispatch  # The one definition of "startable work and a free worker at the same time".

GRACE, EVERY, HORIZON = 5, 10, 30  # Minutes. Assumed values for the replay, not measured ones.
KEY, DEFINING = ("goal", "request", "version", "generation"), ("ready", "request")
JOBS = ("ready", "assigned", "started", "waiting", "returned")
BOARD = ("begin", *JOBS, "request", "reply", "hold", "release", "handling")  # Today: no verdicts, no owners.
NEEDS = dict(assigned=("role",), started=("role",), waiting=("reason",), reply=("closes",), verdict=("result",),
             release=("releases",))
CONDITIONS = ("現行の巡回", "+指揮イベント監視", "+独立した定期照合")
ADVICE = {"未割当": ("空いた担当へ割り当てて通知する", "担当の割当、または理由と再開条件のある保留"),
          "未回答": ("依頼IDを指定して宛先へ照会する", "同じ版と世代で、その依頼IDを含む回答"),
          "収束担当なし": ("収束の担当を1人決め、旧担当の停止と差分を確かめる", "同じ世代の引取りと、次の査読結果")}


def whole(row):
    need = KEY + NEEDS.get(row["kind"], ())
    need += ("reason", "resume") if row["kind"] == "hold" and row.get("by") != "人" else ()
    closes = row.get("closes")
    listed = isinstance(closes, list) and all(isinstance(x, str) and x for x in closes)
    return all(row.get(name) for name in need) and (row["kind"] != "reply" or listed)


def order(row):
    return row["at"], row.get("seq", 0), row["id"]


def tied(a, b):
    """No record says which came first. An ID only names a record; it never orders two."""
    return a["at"] == b["at"] and (None in (a.get("seq"), b.get("seq")) or a["seq"] == b["seq"])


def unsettled(rows, effect):
    """Whether the outcome would depend on an order that is not recorded."""
    return any(tied(a, b) and effect(a) != effect(b) for a, b in combinations(rows, 2))


def work(row):
    """What a job record does to the work and its worker."""
    return row["kind"] if row["kind"] in ("ready", "returned") else ("bound", row.get("role"))


def latest(rows, now):
    """The job records that can still change what `overlapped` sees."""
    since = min(now - GRACE, max((r["at"] for r in rows), default=0))
    return [r for r in rows if r["at"] >= since]


def lifts(release, hold):
    """A release counts only if it names that stop, is recorded after it, and has the standing to lift it."""
    if not (whole(release) and release["releases"] == hold["id"]):
        return False
    if tied(release, hold) or order(release) < order(hold):
        return False
    if hold.get("by") == "人":
        return (release.get("by") == "人" and release["goal"] == hold["goal"]
                and release["generation"] >= hold["generation"])
    return all(release[k] == hold[k] for k in KEY)


def overlapped(rows, jobs, now):
    """True or False by `measure.dispatch` over the last GRACE minutes, None if the period is not observed."""
    if not (start := next((r for r in rows if r["kind"] == "begin"), None)):
        return None
    base = datetime.fromisoformat(start.get("base", "2026-01-01T00:00:00+00:00"))
    iso = lambda minute: (base + timedelta(minutes=minute)).isoformat()
    runs = {name: start.get("runs", {}).get(name, []) for name in ["進行", *start["workers"]]}  # A running worker is not free.
    events = [dict(r, event=r["kind"], job=r.get("request"), at=iso(r["at"])) for r in [start, *jobs]]
    window = dict(begin=iso(now - GRACE), end=iso(now))
    records = dict(window=window, lead="進行", retired={}, runs=runs)
    found = dispatch(records, [], [*events, dict(event="end", at=window["end"])])
    return None if found["unknown"] else found["ready"]["total"] == GRACE * 60


def judge(rows, now):
    """The only rules. Every condition uses them; `rows` is what that check could see."""
    unique = []
    for row in sorted(rows, key=order):
        if row not in unique:
            unique.append(row)
    rows, ids = unique, Counter(r["id"] for r in unique)
    clash = {r.get("request") for r in rows if ids[r["id"]] > 1}  # Every request that shares a contradicting ID.
    defined = [r for r in rows if r["kind"] in DEFINING and whole(r)]
    current, out = {r["request"]: r for r in sorted(defined, key=lambda r: (r["generation"], order(r)))}, []
    jobs_of = {}
    for r in rows:
        head = current.get(r.get("request"))
        if r["kind"] in JOBS and whole(r) and (not head or all(r[k] == head[k] for k in KEY)):
            jobs_of.setdefault(r["request"], []).append(r)
    unclear = {name for name, found in jobs_of.items() if unsettled(latest(found, now), work)}
    for name in sorted({r["request"] for r in rows if r.get("request")}):
        mine = [r for r in rows if r.get("request") == name]
        head, broken = current.get(name), [r for r in mine if not whole(r)]
        same = [r for r in mine if head and all(r.get(k) == head[k] for k in KEY)]
        holds = [r for r in mine if r["kind"] == "hold" and whole(r) and (r.get("by") == "人" or r in same)]
        releases = [r for r in mine if r["kind"] == "release"]
        stray = [r for r in releases if not any(lifts(r, h) for h in mine if h["kind"] == "hold" and whole(h))]
        # A person's stop outlives new versions and generations.
        held = [h for h in holds if not any(lifts(r, h) for r in releases)]
        rival = [r for r in defined if head and r["request"] == name and r["generation"] == head["generation"]]
        line = [r for r in mine if head and all(r.get(k) == head[k] for k in ("goal", "generation"))]
        verdicts = [r for r in line if r["kind"] == "verdict"]
        counted = [r for r in verdicts if r.get("result") == "差戻し" or r.get("version") == head["version"]]
        doubt = (bool(broken or stray) or name in clash or name in unclear  # Missing, contradicting or unordered.
                 or unsettled(counted, lambda r: r.get("result") == "差戻し") or unsettled([r for r in rival if r["at"] == head["at"]],
                                                             lambda r: (r["goal"], r["version"], r.get("to"))))
        if held or any(r["kind"] == "handling" for r in same):  # Silences the signs, never a doubt.
            if doubt:
                out.append(finding("記録", mine, True, head, mine, broken + stray))
            continue
        signs, old = [], head and now - head["at"] >= GRACE
        jobs = [r for r in same if r["kind"] in JOBS and whole(r)]
        if old and jobs and (jobs[-1]["kind"] == "ready" or name in unclear):
            others = [r for r in rows if r["kind"] in JOBS[1:] and r.get("request") != name and whole(r)]
            found = overlapped(rows, sorted(jobs + others, key=order), now)
            other = bool(unclear - {name})  # Whether a worker is free may hang on another job's order.
            if found is not False or other or name in unclear:
                signs.append(("未割当", [head], found is None or other))
        if old and head["kind"] == "request":
            replies = [r for r in rows if r["kind"] == "reply" and r.get("to") == head.get("to")]
            asked = min(r["at"] for r in defined if all(r[k] == head[k] for k in KEY))
            if not any(whole(r) and name in r["closes"] and r["at"] >= asked
                       and all(r[k] == head[k] for k in KEY if k != "request") for r in replies):
                signs.append(("未回答", [head], not all(map(whole, replies))))
        back = []
        for r in verdicts:
            if r.get("result") == "差戻し":
                back.append(r)
            elif r.get("version") == head["version"]:  # A late pass of an older version closes nothing.
                back = []
        if len(back) >= 2 and not any(r["kind"] == "owner" for r in line):
            signs.append(("収束担当なし", back, False))
        if not signs and (doubt or not head and any(r["kind"] in (*JOBS, "reply", "verdict", "owner") for r in mine)):
            signs = [("記録", mine, True)]
        out += [finding(sign, evidence, unknown or doubt, head, mine, broken + stray) for sign, evidence, unknown in signs]
    return out


def finding(sign, evidence, unknown, head, mine, faulty):
    action, recheck = ADVICE.get(sign, ("", "欠けた記録がそろった後"))
    return dict(sign=sign, status="不明" if unknown else "検出", key=[(head or mine[0]).get(k) for k in KEY],
                evidence=[r["id"] for r in (faulty or evidence)], recheck=recheck,
                next="欠けた記録を照会する" if unknown else action)


def replay(rows, condition, horizon=HORIZON):
    """Notices in time order. A finding that stays in the same state is told once."""
    checks = [(r["at"], BOARD) for r in rows if r["kind"] == "patrol"]
    checks += [(r["at"], None) for r in rows if condition != CONDITIONS[0] and r["kind"] not in ("begin", "patrol")]
    checks += [(t, None) for t in range(0, horizon + 1, EVERY) if condition == CONDITIONS[2]]
    told, out = set(), []  # `told` holds the states already reported.
    for now, view in sorted(checks, key=lambda c: (c[0], c[1] is None)):
        found = judge([r for r in rows if r["at"] <= now and (view is None or r["kind"] in view)], now)
        states = {(f["sign"], f["status"], *f["key"]): f for f in found}
        out += [dict(f, at=now) for state, f in states.items() if state not in told]
        told = set(states) if view is None else told | set(states)  # A narrow view closes nothing.
    return out


def load(path=HERE / "records.json"):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = lambda items: [r if r["kind"] in ("begin", "patrol") else {**data["key"], **r} for r in items]
    cases = {name: rows(items) for name, items in data["failures"].items()}  # Controls add rows to a failure.
    return cases | {name: cases[c["of"]] + rows(c["add"]) for name, c in data["controls"].items()}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--json" in sys.argv:  # Every notice with its evidence, next step and recheck.
        found = {n: {c: replay(r, c) for c in CONDITIONS} for n, r in load().items()}
        sys.exit(print(json.dumps(found, ensure_ascii=False, indent=1)))
    print("| 入力 | 進行役の巡回 | " + " | ".join(CONDITIONS) + " |\n| --- | --- | --- | --- | --- |")
    for name, rows in load().items():
        for label, seen in (("動作", rows), ("停止", [r for r in rows if r["kind"] != "patrol"])):
            cells = ["、".join(f"{f['status']}:{f['sign']}({f['at']}分)" for f in replay(seen, c)) or "通知なし"
                     for c in CONDITIONS]
            print(f"| {name} | {label} | " + " | ".join(cells) + " |")
