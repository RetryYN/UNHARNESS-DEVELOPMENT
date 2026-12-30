"""List finished work nobody has received, and workers who can take more. Reads files only; sends and saves nothing."""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path

from design_views import read, require, unique
from next_work import display as display_work, moment, select
from process_plan import identifiers, text

GOING, ENDED = {"queued", "running"}, {"completed", "failed", "interrupted", "cancelled"}
HOW = {"approval": "承認待ちで停止", "completed": "最終返答で終了", "failed": "失敗で終了",
       "interrupted": "中断", "cancelled": "取消し"}
HOLDS = {"background": "背景の試験待ち", "repair": "差戻しの修正を優先", "hold": "意図した保留"}
RUN = {"run", "state", "ended", "reply", "approval"}
RESULT = {"returns", "free", "busy", "awaiting", "unknown", "effect", "seen"}
SEEN = {"taken", "first", "last", "through", "ended", "asked", "open"}
STALE = 10  # Minutes. An older copy cannot show that a worker is still free.


def minutes(begin, end):
    return round((end - moment(begin)).total_seconds() / 60, 1)


def number(value, label):
    require(type(value) is int and value > 0, f"{label}: expected a run number")


def rows(book, key, required, optional=()):
    items = book.get(key, [])
    require(isinstance(items, list), f"{key}: expected a list")
    for row in items:
        require(isinstance(row, dict) and required <= row.keys() <= required | set(optional), f"{key}: check fields")
        for name in ("at", "content", "taken"):
            if row.get(name) is not None:
                moment(row[name])
    return items


def validate_before(before, now):
    require(isinstance(before, dict) and before.keys() - {"work"} == RESULT and isinstance(before["seen"], dict)
            and before["seen"], "before: expected an earlier --json result")
    for name, old in before["seen"].items():
        label = f"before {name}"
        require(text(name) and isinstance(old, dict) and old.keys() == SEEN
                and all(isinstance(old[k], list) for k in ("ended", "asked", "open")), f"{label}: check fields")
        require(old["taken"] is None or moment(old["taken"]) <= now, f"{label}: taken later than now")
        if old["last"] is None:
            require(old["first"] is None and old["through"] is None and not (old["ended"] or old["asked"] or old["open"]),
                    f"{label}: runs without a last number")
            continue
        number(old["first"], label)
        number(old["last"], label)
        require(old["taken"] is not None and type(old["through"]) is int and old["first"] <= old["last"]
                and old["first"] - 1 <= old["through"] <= old["last"], f"{label}: check taken, first and through")
        for key, fields in (("asked", {"run", "at"}), ("open", {"run", "kind", "content", "at", "shown"})):
            for r in old[key]:
                require(isinstance(r, dict) and r.keys() == fields, f"{label}: check {key}")
                number(r["run"], label)
                require(all(moment(r[k]) <= moment(old["taken"]) for k in fields & {"content", "at"}),
                        f"{label}: {key} later than taken")
        for n in old["ended"]:
            number(n, label)
        later, left = old["ended"] + [r["run"] for r in old["asked"]], [r["run"] for r in old["open"]]
        require(all(old["through"] < n <= old["last"] for n in later), f"{label}: ended or asked out of range")
        require(all(len(x) == len(set(x)) for x in (later, left)), f"{label}: duplicate run")
        for r in old["open"]:
            ended = r["run"] in settled(old) or r["run"] in old["ended"]
            require(type(r["shown"]) is bool and text(r["kind"]) and r["kind"] in HOW
                    and (ended or r["kind"] == "approval" and r["run"] in later),
                    f"{label}: open does not match ended and asked")


def validate(copy, book, before, now, stale):
    require(math.isfinite(stale) and stale >= 0, "stale: expected minutes, zero or more")
    require(isinstance(copy, dict) and copy.keys() == {"workers"} and isinstance(copy["workers"], dict)
            and copy["workers"], "copy: expected workers")
    require(isinstance(book, dict) and "since" in book and book.keys() <= {"since", "requests", "receipts", "holds"},
            "book: expected since, requests, receipts and holds")
    moment(book["since"])
    if before is not None:
        validate_before(before, now)
    identifiers(list(copy["workers"]), "workers")
    for name, worker in copy["workers"].items():
        if worker is None:  # The worker could not be read. This is not an idle worker.
            continue
        require(isinstance(worker, dict) and worker.keys() == {"taken", "runs"} and isinstance(worker["runs"], list),
                f"{name}: expected taken and runs")
        moment(worker["taken"])
        for run in worker["runs"]:
            require(isinstance(run, dict) and {"run", "state"} <= run.keys() <= RUN and text(run["state"]),
                    f"{name}: check the fields of a run")
            number(run["run"], name)
            for key in ("ended", "reply", "approval"):
                if run.get(key) is not None:
                    moment(run[key])
            require(run["state"] not in ENDED or run.get("ended"), f"{name} run {run['run']}: ended without a time")
        found = [run["run"] for run in worker["runs"]]
        require(len(found) == len(set(found)), f"{name}: duplicate run")
    requests = rows(book, "requests", {"id", "to", "run", "what", "at"})
    identifiers([r["id"] for r in requests], "requests")
    for r in requests:
        number(r["run"], r["id"])
        require(text(r["to"]) and text(r["what"]), f"{r['id']}: expected to and what")
        moment(r["at"])
    known = {r["id"]: r["to"] for r in requests}
    for r in rows(book, "receipts", {"worker", "run", "content", "closes"}, {"taken"}):
        number(r["run"], "receipts")
        require(text(r["worker"]), "receipts: expected a worker")
        require(text(r["content"]), "receipts: expected the time of the received content")
        identifiers(r["closes"], "closes")
        for key in r["closes"]:
            require(known.get(key) == r["worker"], f"closes: {key} is not a request to {r['worker']}")
    for h in rows(book, "holds", {"worker", "kind", "reason"}, {"run"}):
        require(text(h["worker"]) and h["kind"] in HOLDS and text(h["reason"]), "holds: check worker, kind and reason")
        if h["kind"] == "background":  # Tied to one run, so that an old note cannot hide a later return.
            number(h.get("run"), "holds")


def unread(run):
    """What this copy failed to read of the run. A missing key is not the same as null."""
    if run["state"] not in GOING | ENDED:
        return f"の状態が分からない（{run['state']}）"
    if run["state"] in GOING and "approval" not in run:
        return "が承認待ちかを読めていない"
    return "の返答の時刻を読めていない" if run["state"] in ENDED and "reply" not in run else None


def returned(run):
    """What this run left behind, as (kind, time of its content). None while it is still going."""
    if run["state"] in GOING:
        return ("approval", run["approval"]) if run["approval"] else None
    return run["state"], run["reply"] or run["ended"]


def settled(old):
    """Runs read as ended without a gap. The ones before "first" were never seen, so nothing is known of them."""
    return range(old["first"], old["through"] + 1) if old.get("first") else range(0)


def approvals(old):
    """The latest approval already seen, for each run not known to have ended."""
    return {r["run"]: r["at"] for r in old.get("asked", [])}


def unreceived(name, worker, book, old):
    """Runs whose latest content has no receipt. "shown" is false while a background wait holds one back."""
    got = {(r["run"], moment(r["content"])) for r in book.get("receipts", []) if r["worker"] == name}
    waiting = {h["run"] for h in book.get("holds", []) if h["worker"] == name and h["kind"] == "background"}
    earlier, asked = {r["run"]: r for r in old.get("open", [])}, approvals(old)
    runs = {r["run"]: r for r in worker["runs"]} if worker else {}
    found = []
    for run in sorted(runs.keys() | earlier):
        before = earlier.get(run)
        if run in runs and not unread(runs[run]):
            left = returned(runs[run])
            if left is None:
                continue
            kind, content = left
            if before is None and moment(content) < moment(book["since"]):
                continue
        elif before:  # Out of reach or unread now, but never received.
            kind, content = before["kind"], before["content"]
        else:
            continue
        if (run, moment(content)) in got:
            continue
        known = before and before["shown"]
        same = (known and moment(before["content"]) == moment(content) and before["kind"] == kind
                or kind == "approval" and run in asked and moment(asked[run]) == moment(content))
        held = kind != "approval" and run in waiting
        found.append(dict(run=run, kind=kind, content=content, at=before["at"] if before else content,
                          shown=bool(same) if held else True, held=held,
                          news="既出" if same else "変化" if known else "新規"))
    return found


def holes(worker, old):
    """Run numbers this copy leaves out, counted from the last look. Their returns may have been missed."""
    numbers = {r["run"] for r in worker["runs"]}
    first = min(numbers | {old["through"] + 1}) if old.get("first") else min(numbers)
    return sorted(set(range(first, max(numbers) + 1)) - numbers - set(settled(old)))


def unusable(worker, old, now):
    """Why nothing in this copy may be believed. The last look then stands, as it does after a failed read."""
    if worker is None:
        return "読めない"
    if moment(worker["taken"]) > now:
        return "写しの時刻が今より後"
    if old.get("taken") and moment(worker["taken"]) < moment(old["taken"]):
        return "前回より古い写し"
    if max((r["run"] for r in worker["runs"]), default=0) < (old.get("last") or 0):
        return "実行番号が前回より戻った"
    ended, asked = old.get("ended", []), approvals(old)
    for r in worker["runs"]:
        if any(r.get(k) and moment(r[k]) > moment(worker["taken"]) for k in ("ended", "reply", "approval")):
            return "写しの時刻より後の記録がある"
        if r["state"] in GOING and (r["run"] in ended or r["run"] in settled(old)):
            return "終わった実行が動作中に戻った"
        if r["state"] in GOING and r.get("approval") and r["run"] in asked and moment(r["approval"]) < moment(asked[r["run"]]):
            return "承認待ちが前回より戻った"
    return None


def remember(worker, old, left):
    """What the next look needs. Every run from "first" to "through" was read as ended; "ended" lists later ones."""
    kept = {"first": None, "last": None, "through": None, "ended": [], "asked": []} | {k: old[k] for k in SEEN & old.keys()}
    if worker and worker["runs"]:
        runs, before = worker["runs"], settled(old)
        first, last = min(r["run"] for r in runs), max(r["run"] for r in runs)
        # A later copy that leaves out an unsettled run is then noticed.
        unsettled = holes(worker, old) + [r["run"] for r in runs if r["run"] not in before
                                          and (r["state"] not in ENDED or unread(r))]
        through = min(unsettled) - 1 if unsettled else last
        ended = {*before, *kept["ended"], *(r["run"] for r in runs if r["state"] in ENDED)}
        asked = approvals(old) | {r["run"]: r["approval"] for r in runs if r["state"] in GOING and r.get("approval")}
        kept.update(first=min(first, kept["first"] or first), last=last, through=through,
                    ended=sorted(n for n in ended if n > through),
                    asked=[dict(run=n, at=asked[n]) for n in sorted(asked) if n > through and n not in ended])
    return dict(kept, taken=worker["taken"] if worker else old.get("taken"),
                open=[{k: r[k] for k in ("run", "kind", "content", "at", "shown")} for r in left])


def doubts(worker, old, now, stale):
    """Why this copy, though true, cannot show that the worker is free."""
    out = []
    age_minutes = (now - moment(worker["taken"])).total_seconds() / 60
    if age_minutes > stale:
        out.append(f"写しが古い（{round(age_minutes, 1)}分前）")
    if not worker["runs"]:
        out.append("実行の記録がない")
    elif missing := holes(worker, old):
        out.append(f"写しにない実行がある（{'、'.join(map(str, missing))}）")
    for run in worker["runs"]:
        if reason := unread(run):
            out.append(f"実行{run['run']}{reason}")
    return out


def watch(copy, book, before=None, now=None, stale=STALE):
    now = now or datetime.now(timezone.utc)
    validate(copy, book, before, now, stale)
    seen = before["seen"] if before else {}
    closed = {i for r in book.get("receipts", []) for i in r["closes"]}
    requests = [r for r in book.get("requests", []) if r["id"] not in closed]
    out = dict(returns=[], free=[], busy=[], awaiting=[], unknown=[], effect="未測定", seen={})
    known = copy["workers"].keys() | seen.keys()
    named = {r["to"] for r in requests} | {h["worker"] for h in book.get("holds", [])}
    seen_runs = {}
    for name in sorted(known | named):
        worker, old = copy["workers"].get(name), seen.get(name, {})
        if reason := unusable(worker, old, now) if name in copy["workers"] else "写しに担当がない":
            worker, why = None, [reason]
        else:
            why = doubts(worker, old, now, stale)
        left = unreceived(name, worker, book, old)
        if name in known:  # A misspelled name in the book must not live on after its correction.
            out["seen"][name] = remember(worker, old, left)
        left = [r for r in left if not r["held"]]
        out["returns"] += [dict(worker=name, waited=minutes(r["at"], now),
                                **{k: r[k] for k in ("run", "kind", "content", "at", "news")}) for r in left]
        runs = sorted(worker["runs"], key=lambda r: r["run"]) if worker else []
        last = runs[-1] if runs else None
        seen_runs[name] = runs
        going = [r for r in runs if r["state"] in GOING]
        holds = [h for h in book.get("holds", []) if h["worker"] == name
                 and (h["kind"] != "background" or last and h["run"] == last["run"])]
        if why:
            out["unknown"] += [dict(worker=name, reason=reason) for reason in why]
        elif left:
            out["busy"].append(dict(worker=name, reason="未受領の返却がある"))
        elif going:  # Any run, not only the last one.
            approval = all(r["approval"] for r in going)
            out["busy"].append(dict(worker=name, reason="承認待ち（受領済み）" if approval else "稼働中"))
        elif holds:
            out["busy"] += [dict(worker=name, reason=f"{HOLDS[h['kind']]}（{h['reason']}）") for h in holds]
        elif mine := [r["id"] for r in requests if r["to"] == name]:
            out["busy"].append(dict(worker=name, reason=f"終わっていない依頼がある（{'、'.join(mine)}）"))
        else:
            out["free"].append(dict(worker=name, since=last["ended"], minutes=minutes(last["ended"], now)))
    unsure = {u["worker"] for u in out["unknown"]}
    open_runs = {(r["worker"], r["run"]) for r in out["returns"]}
    for r in requests:
        runs = seen_runs[r["to"]]
        state = ("返却あり・未受領" if (r["to"], r["run"]) in open_runs else "不明" if r["to"] in unsure
                 else "未着手" if runs[-1]["run"] < r["run"]
                 else "実行中" if any(x["state"] in GOING and x["run"] >= r["run"] for x in runs) else "実行は終了・未完")
        out["awaiting"].append(dict(id=r["id"], worker=r["to"], what=r["what"], minutes=minutes(r["at"], now), state=state))
    return out


def candidates(result, board):
    """Hand only the workers known to be free to the existing selection."""
    require(isinstance(board, dict) and isinstance(board.get("workers"), list), "board: expected workers")
    return select(board, [f["worker"] for f in result["free"] if f["worker"] in board["workers"]])


def display(result):
    print("記録の写しからの表示です。送信・受領・割当は行いません。効果は未測定です。")
    for r in sorted(result["returns"], key=lambda r: (r["news"] == "既出", -r["waited"])):
        print(f"未受領  [{r['news']}] {r['worker']} 実行{r['run']}  {HOW[r['kind']]}  {r['waited']}分  内容の時刻 {r['content']}")
    for r in result["awaiting"]:
        print(f"返却待ち  {r['id']} {r['worker']}  {r['what']}  {r['minutes']}分  {r['state']}")
    for r in result["free"]:
        print(f"空き  {r['worker']}  {r['minutes']}分（{r['since']} から）")
    for r in result["busy"]:
        print(f"対象外  {r['worker']}  {r['reason']}")
    for r in result["unknown"]:
        print(f"不明  {r['worker']}  {r['reason']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy", type=Path, help="copy of each worker's recent runs (JSON)")
    parser.add_argument("book", type=Path, help="requests, receipts and holds (JSON)")
    parser.add_argument("--before", type=Path, help="the previous --json result")
    parser.add_argument("--board", type=Path, help="work list for next_work.py")
    parser.add_argument("--now", type=moment, help="time to measure from (default: the current time)")
    parser.add_argument("--stale", type=float, default=STALE, help="minutes after which a copy is too old")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        before = read(args.before) if args.before else None
        require(before is not None or not args.before, "before: expected an earlier --json result")
        result = watch(read(args.copy), read(args.book), before, args.now, args.stale)
        if args.board:
            board = read(args.board)
            result["work"] = candidates(result, board)
    except (ValueError, OSError, RecursionError, KeyError, TypeError) as exc:
        parser.error(f"{type(exc).__name__}: {exc}")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    display(result)
    if args.board:
        display_work(result["work"], board)


if __name__ == "__main__":
    main()
