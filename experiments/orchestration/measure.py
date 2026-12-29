"""Measure how long roles waited for the lead in one fixed window. Reads the saved records only; no network.

A wait starts when a role's run ends and stops when its next run starts. Who opened that next run decides its kind.
"""
import argparse
from datetime import datetime
import json
from math import ceil
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent


def load(path=HERE / "records.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sec(at):
    return None if at is None else datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


def stats(minutes):
    """p90 is the nearest rank, so it is always a value that was observed."""
    if not minutes:
        return dict(n=0, total=0, median=None, p90=None, max=None)
    ordered = sorted(minutes)
    return dict(n=len(ordered), total=round(sum(ordered), 1), median=round(median(ordered), 1),
                p90=round(ordered[ceil(len(ordered) * 0.9) - 1], 1), max=round(ordered[-1], 1))


def overlap(begin, end, spans):
    """Seconds of [begin, end) covered by spans, counting overlapping spans once."""
    covered, reach = 0, begin
    for a, b in sorted(spans):
        a, b = max(a, reach), min(b, end)
        if a < b:
            covered += b - a
            reach = b
    return covered


def active(records, role):
    """Runs as (begin, end, opened by), clipped to the window or to when the role was withdrawn."""
    begin, end = sec(records["window"]["begin"]), sec(records["window"]["end"])
    end = min(end, sec(records["retired"].get(role)) or end)
    rows = []
    for start, stop, _, _, opener in records["runs"][role]:
        a, b = max(sec(start), begin), min(sec(stop) or end, end)
        if a <= b:
            rows.append((a, b, opener))
    return sorted(rows), begin, end


def gaps(records, role):
    """Idle time as (begin, end, opened by). The opener is None when nothing resumed the role in time."""
    rows, reach, end = active(records, role)
    out = []
    for a, b, opener in rows:
        if a > reach:
            out.append((reach, a, opener))
        reach = max(reach, b)
    if reach < end:
        out.append((reach, end, None))
    return out


def kind(opener, lead):
    known = {None: "未完", lead: "進行の連絡", "自分": "自分で再開", "利用者": "利用者の連絡", "定期": "定期の見回り"}
    return known.get(opener, "他の担当の連絡")


def idle(records):
    """Idle time per role, and the waits that only the lead's message ended."""
    lead = records["lead"]
    roles, waits = {}, []
    for role in records["runs"]:
        if role == lead:
            continue
        rows, begin, end = active(records, role)
        by = {}
        for a, b, opener in gaps(records, role):
            by.setdefault(kind(opener, lead), []).append((b - a) / 60)
            if opener == lead:
                waits.append((role, a, b))
        busy = overlap(begin, end, [(a, b) for a, b, _ in rows])
        roles[role] = dict(span=round((end - begin) / 60, 1), busy=round(busy / 60, 1),
                           idle={k: stats(v) for k, v in by.items()})
    return roles, waits


def concurrency(records):
    """Percent of the window by how many roles other than the lead had a run going."""
    begin, end = sec(records["window"]["begin"]), sec(records["window"]["end"])
    runs = [[(a, b) for a, b, _ in active(records, role)[0]] for role in records["runs"] if role != records["lead"]]
    edges = sorted({begin, end} | {x for rows in runs for row in rows for x in row})
    out = {}
    for a, b in zip(edges, edges[1:]):
        n = sum(any(x <= a and b <= y for x, y in rows) for rows in runs)
        out[n] = out.get(n, 0) + b - a
    return {n: round(100 * out[n] / (end - begin)) for n in sorted(out)}


def assignments(records, waits):
    """From a role's last report in its finished run to the lead's message that restarted it.

    A message carries the time it was taken in, not sent. One taken in after the run ended was sent
    at an unknown earlier moment, so it is counted apart, from the end of the run.
    """
    lead, done, late, behind, silent = records["lead"], [], [], [], 0
    for role, a, b in waits:
        opened = max((x for x, _, _ in active(records, role)[0] if x < a), default=a)
        sent = [sec(at) for at, who, to in records["messages"]
                if who == role and to == lead and opened <= sec(at) < b]
        if not sent:
            silent += 1
        elif max(sent) <= a:
            done.append((b - max(sent)) / 60)
        else:
            late.append((b - a) / 60)
            behind.append((max(sent) - a) / 60)
    return dict(done=stats(done), late=stats(late), behind=stats(behind), without_report=silent)


def receipts(records):
    """From taking a report in to the lead's next visible action: a lower bound, it may concern something else."""
    lead = records["lead"]
    acts = sorted([sec(at) for at in records["lead_said"]]
                  + [sec(at) for at, who, _ in records["messages"] if who == lead])
    done, pending = [], 0
    for at, _, to in records["messages"]:
        if to != lead:
            continue
        later = next((x for x in acts if x > sec(at)), None)
        if later is None:
            pending += 1
        else:
            done.append((later - sec(at)) / 60)
    queue = [(sec(start) - sec(asked)) / 60 for start, _, _, asked, _ in records["runs"][lead] if asked]
    late = {u["what"]: round((sec(u["noticed"]) - sec(u["done"])) / 60, 1) for u in records["undelivered"]}
    return dict(reaction=stats(done), pending=pending, queue=stats(queue), undelivered=late)


def routes(records):
    lead, out = records["lead"], dict(to_lead=0, from_lead=0, direct=0)
    for _, who, to in records["messages"]:
        out["to_lead" if to == lead else "from_lead" if who == lead else "direct"] += 1
    return out


def rework(records):
    """Verdicts by source. A withdrawn pass and a check before the formal review are not counted as sent back."""
    by, prs, posted = {}, {}, []
    for v in records["verdicts"]:
        name = "事前の指摘" if v["pre"] and v["result"] == "F" else dict(P="合格", F="差戻し", V="合格の取消し")[v["result"]]
        by.setdefault(name, {}).setdefault(v["source"], 0)
        by[name][v["source"]] += 1
        if name == "差戻し":
            prs[f"#{v['pr']}"] = prs.get(f"#{v['pr']}", 0) + 1
        if v["returned"] and v["source"] == "GitHub":
            posted.append((sec(v["at"]) - sec(v["returned"])) / 60)
    return dict(by=by, prs=dict(sorted(prs.items(), key=lambda x: -x[1])), posted=stats(posted))


def sent_by(records, role, taken):
    """The latest moment a report can have been sent: a role sends only while its run is going."""
    ends = [sec(stop) for start, stop, *_ in records["runs"].get(role, ()) if sec(start) <= taken]
    return min(taken, ends[-1]) if ends and ends[-1] is not None else taken


def repairs(records):
    """From the report that sent a version back to the next verdict posted on that PR, split by who repaired it.

    A verdict can be posted long after its report, even after the repair. Without a report on record the
    posting stands in for it, unless the next version was already committed by then: that one is unclear.
    """
    lead_made = {tuple(x) for x in records["lead_repairs"]}
    rows = [v for v in records["verdicts"] if v["source"] == "GitHub" and not v["pre"] and v["result"] != "V"]
    found = {(x["pr"], x["version"]): x for x in records["returns_found"]}
    out, unclear = {True: [], False: []}, {True: 0, False: 0}
    small, pending, posted = {}, 0, 0
    for i, v in enumerate(rows):
        if v["result"] != "F":
            continue
        later = next((w for w in rows[i + 1:] if w["pr"] == v["pr"] and w["version"] != v["version"]), None)
        if later is None:
            pending += 1
            continue
        key = v["pr"], v["version"][:7]
        report = v if v["returned"] else found.get(key)
        begin = sent_by(records, report["by"], sec(report["returned"])) if report else sec(v["at"])
        if not report:
            made = sec(records["commits"].get(later["version"][:7]))
            if made is not None and made <= begin:
                unclear[key in lead_made] += 1
                continue
            posted += 1
        minutes = (sec(later["at"]) - begin) / 60
        out[key in lead_made].append(minutes)
        if v["pr"] in records["small_repairs"]:
            small[f"#{v['pr']}"] = round(minutes, 1)
    return dict(lead=stats(out[True]), others=stats(out[False]), small=small, pending=pending,
                unclear=dict(lead=unclear[True], others=unclear[False]), from_posting=posted)


def held(records, waits):
    """Waits for the lead that fell inside each span when the lead was also writing code."""
    out = {}
    for s in records["spans"]:
        a, b, per = sec(s["begin"]), sec(s["end"]), {}
        for role, x, y in waits:
            if (inside := min(b, y) - max(a, x)) > 0:
                per[role] = per.get(role, 0) + inside / 60
        out[s["name"]] = dict(minutes=round((b - a) / 60, 1), waiting={k: round(v, 1) for k, v in per.items()})
    return out


def waiting_rate(records, waits, spans):
    """Percent of the roles' available time spent waiting for the lead, inside spans and outside them."""
    inside = sum(overlap(a, b, spans) for _, a, b in waits)
    total = sum(b - a for _, a, b in waits)
    room = room_in = 0
    for role in records["runs"]:
        if role != records["lead"]:
            _, begin, end = active(records, role)
            room += end - begin
            room_in += overlap(begin, end, spans)
    rest = room - room_in
    return dict(inside=round(100 * inside / room_in) if room_in else None,
                outside=round(100 * (total - inside) / rest) if rest else None)


def lead_busy_by_length(records, waits):
    """Percent of the waiting time when the lead was running, by the length of the wait."""
    runs = [(a, b) for a, b, _ in active(records, records["lead"])[0]]
    out = {}
    for name, low, high in (("5分未満", 0, 300), ("5〜30分", 300, 1800), ("30分以上", 1800, float("inf"))):
        rows = [(a, b) for _, a, b in waits if low <= b - a < high]
        total = sum(b - a for a, b in rows)
        out[name] = dict(n=len(rows), busy=round(100 * sum(overlap(a, b, runs) for a, b in rows) / total, 1) if total else None)
    return out


def job_changes(events, workers):
    """Only closed observation periods certify the job inventory."""
    changes, pending, reasons = {}, None, {"lock", "review"}
    last = float("-inf")
    for row in events:
        stamp, event = row["at"], row["event"]
        t = sec(stamp)
        if datetime.fromisoformat(stamp.replace("Z", "+00:00")).tzinfo is None or t < last:
            raise ValueError("時差付きの時刻順で記録してください")
        last = t
        if event == "begin" and pending is None:
            pending = [(t, row)]
        elif pending is None or event not in ("ready", "assigned", "started", "waiting", "returned", "end"):
            raise ValueError("観測区間または出来事が不正です")
        elif event == "end":
            for at, change in pending + [(t, row)]:
                changes.setdefault(at, []).append(change)
                if change["event"] == "waiting":
                    reasons.add(change["reason"])
            pending = None
        else:
            if not row.get("job") or (event in ("assigned", "started") and not row.get("role")):
                raise ValueError("仕事または担当がありません")
            if row.get("role") is not None and row["role"] not in workers:
                raise ValueError("担当の稼働記録がありません")
            if event == "waiting":
                row = dict(row, reason=(row.get("reason") or "").strip())
                if not row["reason"]:
                    raise ValueError("待ちの理由がありません")
            pending.append((t, row))
    return changes, reasons


def dispatch(records, waits, events):
    """Sweep run and job boundaries, measuring elapsed seconds rather than person-seconds."""
    lead = records["lead"]
    runs, begin, end = active(records, lead)
    workers = {k: active(records, k) for k in records["runs"] if k != lead}
    room = sum(z - a for _, a, z in workers.values())
    lead_runs = [(a, b) for a, b, _ in runs]
    boundaries = {begin, end, *(z for _, _, z in workers.values())}
    blocked = [(k, a, b) for k in workers for a, b, who in gaps(records, k) if who in ("自分", "利用者")]
    for role in records["runs"]:
        boundaries.update(t for a, b, _ in active(records, role)[0] for t in (a, b))

    changes, reasons = job_changes(events, workers)
    edges = sorted(boundaries | {t for t in changes if t <= end})
    jobs, ready, queues, quiet = None, [], {k: [] for k in reasons}, []
    known = 0

    def add(spans, a, b):
        if spans and spans[-1][1] == a:
            spans[-1][1] = b
        else:
            spans.append([a, b])

    for a, b in zip(edges, edges[1:]):
        for row in changes.get(a, []):
            event = row["event"]
            if event in ("begin", "end"):
                jobs = {} if event == "begin" else None
            elif event == "returned":
                jobs.pop(row["job"], None)
            else:
                jobs[row["job"]] = row
        if a < begin or a >= end:
            continue
        running = {k for k, (rows, _, _) in workers.items() if any(x <= a < y for x, y, _ in rows)}
        if len(running) <= 1 and not any(x <= a < y for x, y in lead_runs):
            if sum(x <= a < y for _, x, y in waits) >= 3:
                add(quiet, a, b)
        if jobs is None:
            continue
        known += b - a
        free = {k for k, (_, _, z) in workers.items() if a < z} - running
        free -= {k for k, x, y in blocked if x <= a < y}
        free -= {j.get("role") for j in jobs.values() if j["event"] != "ready"}
        if free and any(j["event"] == "ready" for j in jobs.values()):
            add(ready, a, b)
        for reason in {j["reason"] for j in jobs.values() if j["event"] == "waiting"}:
            add(queues[reason], a, b)

    def summary(spans):
        lengths = [b - a for a, b in spans]
        busy = sum(overlap(a, b, lead_runs) for a, b in spans)
        return dict(n=len(spans), total=sum(lengths), longest=max(lengths, default=0),
                    lead_busy=busy, lead_idle=sum(lengths) - busy)

    return dict(lead_pct=round(100 * overlap(begin, end, lead_runs) / (end - begin), 1),
                wait_pct=round(100 * sum(b - a for _, a, b in waits) / room, 1) if room else None,
                quiet=summary(quiet), unknown=end - begin - known, ready=summary(ready) if known else None,
                queues={k: summary(queues[k]) for k in sorted(queues)} if known else None)


def measure(records, events=()):
    roles, waits = idle(records)
    rows, begin, end = active(records, records["lead"])
    lead_runs = [(a, b) for a, b, _ in rows]
    users = [(sec(w["begin"]), sec(w["end"]) or end) for w in records["user_waits"]]
    coding = [(sec(s["begin"]), sec(s["end"])) for s in records["spans"]]
    people = {}
    for i in records["interventions"]:
        people[i["via"]] = people.get(i["via"], 0) + 1
    return dict(minutes=round((end - begin) / 60, 1), lead_busy=round(overlap(begin, end, lead_runs) / 60, 1),
                dispatch=dispatch(records, waits, events), roles=roles, waits=stats([(b - a) / 60 for _, a, b in waits]),
                waits_over_5=sum(b - a >= 300 for _, a, b in waits),
                waits_over_30=stats([(b - a) / 60 for _, a, b in waits if b - a >= 1800]),
                lead_busy_by_length=lead_busy_by_length(records, waits), concurrency=concurrency(records),
                rates=dict(lead_busy=waiting_rate(records, waits, lead_runs),
                           lead_coding=waiting_rate(records, waits, coding),
                           user_wait=waiting_rate(records, waits, users)),
                assignments=assignments(records, waits), receipts=receipts(records), routes=routes(records),
                rework=rework(records), repairs=repairs(records), interventions=people, held=held(records, waits),
                missing=[m["item"] for m in records["missing"]])


def line(s):
    if not s["n"]:
        return "0件"
    return f"{s['n']}件 合計{s['total']} 中央値{s['median']} p90 {s['p90']} 最大{s['max']}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--jobs", type=Path)
    parser.add_argument("--records", type=Path, default=HERE / "records.json")
    args = parser.parse_args()
    events = map(json.loads, args.jobs.read_text(encoding="utf-8").splitlines()) if args.jobs else ()
    r = measure(load(args.records), events)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    print(f"時間の単位は分。区間 {r['minutes']}、進行の稼働 {r['lead_busy']}")
    print("指揮の計測（秒、pctは%、nullは不明）", json.dumps(r["dispatch"], ensure_ascii=False))
    for role, x in r["roles"].items():
        print(f"{role}: 対象{x['span']} 稼働{x['busy']}")
        for k, s in x["idle"].items():
            print(f"  {k}: {line(s)}")
    print(f"進行の連絡で終わった空き: {line(r['waits'])}、5分以上{r['waits_over_5']}件")
    print(f"  30分以上: {line(r['waits_over_30'])}")
    for name, x in r["lead_busy_by_length"].items():
        print(f"  {name}の{x['n']}件のうち、進行が稼働していた時間の割合: {x['busy']}%")
    print("同時に稼働した担当の数（区間に占める割合）:", "、".join(f"{n}担当 {x}%" for n, x in r["concurrency"].items()))
    for name, key in (("進行の稼働中", "lead_busy"), ("進行が自分で実装中", "lead_coding"), ("利用者の返事待ち", "user_wait")):
        print(f"  担当の時間に占める割当待ち {name}: {r['rates'][key]['inside']}%、それ以外: {r['rates'][key]['outside']}%")
    print(f"返却→次の割当: {line(r['assignments']['done'])}、返却の記録なし{r['assignments']['without_report']}件")
    print(f"  取込みが実行の終了より後の返却（終了→次の割当）: {line(r['assignments']['late'])}")
    print(f"  その終了→取込み: {line(r['assignments']['behind'])}")
    print(f"取込み→進行の次の動き: {line(r['receipts']['reaction'])}、未完{r['receipts']['pending']}件")
    print(f"進行の処理待ち: {line(r['receipts']['queue'])}")
    print(f"届かなかった返却: {r['receipts']['undelivered']}")
    print(f"連絡の経路: {r['routes']}")
    print(f"判定: {r['rework']['by']}")
    print(f"PRごとの差戻し: {r['rework']['prs']}")
    print(f"返却→GitHubへの記載: {line(r['rework']['posted'])}")
    print(f"差戻しの返却→次の判定 進行が修正: {line(r['repairs']['lead'])}")
    print(f"差戻しの返却→次の判定 それ以外: {line(r['repairs']['others'])}、次の判定なし{r['repairs']['pending']}件")
    print(f"  返却の時刻が不明で除外: {r['repairs']['unclear']}、GitHubへの記載で代用{r['repairs']['from_posting']}件")
    print(f"  小さい修正を進行が直接処理: {r['repairs']['small']}")
    print(f"人間の介入: {r['interventions']}")
    for name, h in r["held"].items():
        print(f"{name}: {h['minutes']}、その間の割当待ち {h['waiting']}")
    print("欠測:", "、".join(r["missing"]))


if __name__ == "__main__":
    main()
