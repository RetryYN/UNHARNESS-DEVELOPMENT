"""Compare review and merge lead times between fixed windows. Reads the saved records only; no network.

A window includes its begin and excludes its end, so the merge that opens a window counts in it.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
RULES = ("github", "earliest")
PHASES = ("review_wait", "review", "rework", "ci", "merge_permission_wait")


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def sec(at):
    return None if at is None else datetime.fromisoformat(at).timestamp()


def timestamp(at):
    value = datetime.fromisoformat(at)
    if value.utcoffset() is None:
        raise ValueError("expected a timestamp with a UTC offset")
    return value.timestamp()


def phase_times(phases, begin, end):
    """Count wall time across a cohort, showing exactly which known phases overlap."""
    if phases.keys() - set(PHASES):
        raise ValueError("unknown phase")
    events = defaultdict(Counter, {begin: Counter(), end: Counter()})
    missing = []
    for phase in PHASES:
        spans = phases.get(phase)
        if spans is None:
            missing.append(phase)
            continue
        for start, stop in spans:
            start, stop = timestamp(start), timestamp(stop)
            if start >= stop:
                raise ValueError("phase interval must be nonempty")
            start, stop = max(start, begin), min(stop, end)
            if start < stop:
                events[start][phase] += 1
                events[stop][phase] -= 1
    active, elapsed = Counter(), Counter()
    previous = begin
    for at, changes in sorted(events.items()):
        # Multiple PRs or CI jobs in the same phase count only once in wall time.
        if at > previous:
            elapsed[tuple(p for p in PHASES if active[p])] += at - previous
        active.update(changes)
        previous = at
    return dict(by_phase_seconds={p: None if p in missing else sum(s for ps, s in elapsed.items() if p in ps)
                                  for p in PHASES},
                overlaps=[dict(phases=list(ps), seconds=s) for ps, s in sorted(elapsed.items()) if len(ps) > 1],
                covered_seconds=sum(s for ps, s in elapsed.items() if ps),
                unclassified_seconds=elapsed[()], missing=missing)


def verdict_time(v, rule):
    """GitHub's first record wins. 'earliest' shows how much late write-ups on GitHub change the result."""
    known = [(sec(v[k]), k) for k in ("github", "log") if v[k]]
    if not known:
        return None, None
    return known[0] if rule == "github" else min(known)


def stats(minutes):
    if not minutes:
        return dict(n=0, median=None, min=None, max=None)
    return dict(n=len(minutes), median=round(median(minutes), 1), min=round(min(minutes), 1),
                max=round(max(minutes), 1))


def rows(records, rule):
    out = []
    for pr in records["prs"]:
        times = [verdict_time(v, rule) for v in pr["verdicts"]]
        verdicts = [dict(v, at=at, source=source) for v, (at, source) in zip(pr["verdicts"], times)]
        out.append(dict(n=pr["n"], created=sec(pr["created"]), landed=sec(pr["landed"]),
                        closed=sec(pr["closed"]), rejected=sec(pr["rejected"]), operation=pr["operation"], verdicts=verdicts))
    return out


def ended(pr, at):
    """Landed or withdrawn before this time."""
    return any(t is not None and t < at for t in (pr["landed"], pr["closed"]))


def first_reviews(prs, begin, end):
    """Pre-reviews are skipped. 'pre' lists the PRs in this window that had one before the first formal verdict."""
    done, open_, unknown, before, withdrawn, pre = [], [], [], [], [], []
    for pr in prs:
        first = next((v for v in pr["verdicts"] if not v["pre"]), None)
        counted = len(done) + len(open_)
        if pr["created"] >= end or ended(pr, begin):
            continue
        if first and first["before_creation"]:
            if pr["created"] >= begin:
                before.append(pr["n"])
        elif first and first["at"] is not None:
            if begin <= first["at"] < end:
                done.append((pr["n"], (first["at"] - pr["created"]) / 60, first["source"]))
            elif first["at"] >= end:
                open_.append((pr["n"], (end - pr["created"]) / 60))
        elif not pr["verdicts"] and pr["closed"] is not None and pr["closed"] < end:
            withdrawn.append(pr["n"])
        # A missing record is never a zero wait. Without any record an open PR counts as waiting.
        elif first or ended(pr, end):
            if pr["created"] >= begin:
                unknown.append(pr["n"])
        else:
            open_.append((pr["n"], (end - pr["created"]) / 60))
        early = pr["verdicts"][0] if pr["verdicts"] and pr["verdicts"][0]["pre"] else None
        if early and len(done) + len(open_) > counted and (early["at"] is None or early["at"] < end):
            pre.append(pr["n"])
    return dict(done=done, open=open_, unknown=unknown, before_creation=before, withdrawn=withdrawn, pre=pre)


def rereviews(prs, begin, end, include_pre):
    """From each rejection or withdrawn pass to the next verdict of the same PR. GitHub is the source only when both ends are."""
    done, open_, unknown = [], [], []
    for pr in prs:
        line = [v for v in pr["verdicts"] if include_pre or not v["pre"]]
        for v, nxt in zip(line, [*line[1:], None]):
            if v["result"] == "P":
                continue
            if nxt and (v["at"] is None or nxt["at"] is None or nxt["at"] < v["at"]):
                at = nxt["at"] if nxt["at"] is not None else v["at"]
                if at is not None and begin <= at < end:
                    unknown.append(pr["n"])
            elif nxt and begin <= nxt["at"] < end:
                source = "github" if v["source"] == nxt["source"] == "github" else "log"
                done.append((pr["n"], (nxt["at"] - v["at"]) / 60, source))
            elif v["at"] is not None and v["at"] < end and (not nxt or nxt["at"] >= end) and not ended(pr, end):
                open_.append((pr["n"], (end - v["at"]) / 60))
    return dict(done=done, open=open_, unknown=unknown)


def standing_pass(pr, at):
    """Time of the pass in force. 'unknown': a pass is in force but its time was not recorded."""
    standing = None
    for v in pr["verdicts"]:
        if v["at"] is not None and v["at"] > at:
            break
        standing = (v["at"] if v["at"] is not None else "unknown") if v["result"] == "P" else None
    return standing


def split(begin, end, waits):
    """Minutes of [begin, end] by recorded cause. The rest stays 'その他', not explained away."""
    out = {w["kind"]: 0.0 for w in waits}
    for w in waits:
        stop = end if w["end"] is None else sec(w["end"])
        out[w["kind"]] += max(0.0, min(end, stop) - max(begin, sec(w["begin"]))) / 60
    out["その他"] = (end - begin) / 60 - sum(out.values())
    return out


def merges(prs, waits, begin, end):
    """A pass no longer waits to merge once the user has rejected the proposal, unless a newer pass follows."""
    done, open_, unknown, rejected = [], [], [], []
    for pr in prs:
        landed = pr["landed"] is not None and begin <= pr["landed"] < end
        if not landed and (pr["created"] >= end or ended(pr, end)):
            continue
        until = pr["landed"] if landed else end
        since = standing_pass(pr, until)
        if since is None:
            if landed:
                unknown.append(pr["n"])
        elif pr["rejected"] is not None and pr["rejected"] < until and (since == "unknown" or since <= pr["rejected"]):
            rejected.append(pr["n"])
        elif since == "unknown":
            unknown.append(pr["n"])
        else:
            (done if landed else open_).append((pr["n"], (until - since) / 60, split(since, until, waits)))
    return dict(done=done, open=open_, unknown=unknown, rejected=rejected)


def backlog(prs, at):
    ages = sorted(((at - p["created"]) / 60, p["n"]) for p in prs if p["created"] < at and not ended(p, at))
    return dict(count=len(ages), oldest=ages[-1][1] if ages else None, **stats([a for a, _ in ages]))


def duplicate_checks(runs, begin, end):
    """Second and later runs of one workflow on one resulting tree. A moved base gives a new tree."""
    seen, out = set(), dict(runs=0, minutes=0.0, repeat_pr=[], after_merge=[], cancelled=0, unknown=0)
    for run in sorted(runs, key=lambda r: (sec(r["started"]), r["id"])):
        start, stop = sec(run["started"]), sec(run["ended"])
        inside = begin <= stop < end
        if run["conclusion"] == "cancelled":
            out["cancelled"] += inside
            continue
        key = run["workflow"], run["tree"]
        repeated = run["tree"] is not None and key in seen
        seen.add(key)
        if not inside:
            continue
        out["runs"] += 1
        out["minutes"] += (stop - start) / 60
        out["unknown"] += run["tree"] is None
        if repeated:
            out["repeat_pr" if run["event"] == "pull_request" else "after_merge"].append((stop - start) / 60)
    return out


def measure(records, runs, window, rule="github"):
    begin, end = sec(window["begin"]), sec(window["end"])
    if end > sec(records["as_of"]):
        raise ValueError("window is not finished in the saved records")
    prs, waits = rows(records, rule), records["waits"]
    landed = [p for p in prs if p["landed"] is not None and begin <= p["landed"] < end]
    return dict(
        name=window["name"], begin=window["begin"], end=window["end"], minutes=round((end - begin) / 60, 1),
        rule=rule, created=sum(begin <= p["created"] < end for p in prs), landed=len(landed),
        operations=len({p["operation"] for p in landed}),
        first=first_reviews(prs, begin, end), formal=rereviews(prs, begin, end, False),
        all_reviews=rereviews(prs, begin, end, True), merge=merges(prs, waits, begin, end),
        backlog_begin=backlog(prs, begin), backlog_end=backlog(prs, end),
        checks=duplicate_checks(runs, begin, end))


def conflicts(records):
    """Verdicts whose hand-written log time differs from GitHub by two minutes or more."""
    out = []
    for pr in records["prs"]:
        for v in pr["verdicts"]:
            if v["github"] and v["log"]:
                gap = (sec(v["log"]) - sec(v["github"])) / 60
                if abs(gap) >= 2:
                    out.append((pr["n"], v["version"][:7], v["result"], round(gap, 1)))
    return out


def cell(values):
    s = stats(values)
    return "0件" if not s["n"] else f"{s['median']}（{s['min']}〜{s['max']}、{s['n']}件）"


def share(values, kind):
    """Sum over PRs, so PRs waiting side by side each count. Not elapsed time."""
    total = sum(v[1] for v in values)
    part = sum(v[2][kind] for v in values)
    return f"{part:.1f}（{part / total:.0%}）" if total else "—"


def table(results, waits):
    kinds = [*dict.fromkeys(w["kind"] for w in waits), "その他"]
    lines = [("区間（JST）", lambda r: f"{r['begin'][11:19]}〜{r['end'][11:19]}")]
    for label, key in (("初回査読待ち", "first"), ("差戻し→再判定（正式）", "formal"),
                       ("差戻し→再判定（事前も含む）", "all_reviews"), ("合格→合流", "merge")):
        lines += [(label, lambda r, k=key: cell([v[1] for v in r[k]["done"]])),
                  (label + " 未完の経過", lambda r, k=key: cell([v[1] for v in r[k]["open"]])),
                  (label + " 観測不能", lambda r, k=key: f"{len(r[k]['unknown'])}件")]
        if key != "merge":
            lines.append((label + " 時刻の出所", lambda r, k=key: "GitHub {}／進行記録 {}".format(
                *[sum(v[2] == s for v in r[k]["done"]) for s in ("github", "log")])))
        if key == "first":
            lines += [(label + " " + name, lambda r, k=k: f"{len(r['first'][k])}件") for name, k in (
                ("作成前に判定済み", "before_creation"), ("査読前に取下げ", "withdrawn"), ("除いた事前の確認があるPR", "pre"))]
        if key == "merge":
            lines.append((label + " 不承認のため除外", lambda r: f"{len(r['merge']['rejected'])}件"))
    for state, label in (("done", "合流分の延べ時間"), ("open", "合流待ちの延べ時間")):
        lines += [(f"{label}: {k}", lambda r, k=k, s=state: share(r["merge"][s], k))
                  for k in kinds]
    lines += [("合流件数／操作回数", lambda r: f"{r['landed']}／{r['operations']}"),
              ("新規PR", lambda r: f"{r['created']}件")]
    lines += [(f"未合流（{label}）", lambda r, k=k: f"{r[k]['count']}件、最長 #{r[k]['oldest']} {r[k]['max']}、"
               f"中央値 {r[k]['median']}") for label, k in (("開始", "backlog_begin"), ("終了", "backlog_end"))]
    lines.append(("CI実行（取消しを除く）", lambda r: f"{r['checks']['runs']}回、{r['checks']['minutes']:.1f}"))
    lines += [(f"同じツリーの重複検査（{label}）", lambda r, k=k: f"{len(r['checks'][k])}回、{sum(r['checks'][k]):.1f}")
              for label, k in (("PR", "repeat_pr"), ("合流後", "after_merge"))]
    lines.append(("CIの取消し／ツリー不明", lambda r: f"{r['checks']['cancelled']}回／{r['checks']['unknown']}回"))
    head = ["項目（時間は分、中央値（最小〜最大、件数））", *[r["name"] for r in results]]
    body = [[label, *[f(r) for r in results]] for label, f in lines]
    return "\n".join("| " + " | ".join(row) + " |" for row in [head, ["---"] * len(head), *body])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rule", choices=RULES, default="github")
    parser.add_argument("--json", action="store_true", help="print per-PR values")
    parser.add_argument("--conflicts", action="store_true", help="list GitHub and log time differences")
    args = parser.parse_args()
    records, runs = load("records.json"), load("runs.json")
    if args.conflicts:
        for row in conflicts(records):
            print(*row)
        return
    results = [measure(records, runs, w, args.rule) for w in records["windows"]]
    print(json.dumps(results, ensure_ascii=False, indent=1) if args.json else table(results, records["waits"]))


if __name__ == "__main__":
    main()
