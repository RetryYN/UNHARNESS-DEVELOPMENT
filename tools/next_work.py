"""Show the next startable work for each free worker, with exclusions. Nothing is reserved or started."""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from design_views import read, read_feature, references, require, unique
from process_plan import identifiers, text

STATES = ("open", "reserved", "done")
FIELDS = {"id", "title", "state", "priority", "registered", "owners"}
OPTIONAL = {"needs", "feature", "sources"}
# An unconfirmed condition is not a confirmed blocker. Both prevent the start.
UNVERIFIED = {"state-unknown", "dependency-unknown", "feature-unplanned", "feature-unavailable",
              "source-unavailable"}
REASONS = {
    "done": "完了済み",
    "reserved": "予約済み",
    "state-unknown": "状態を取得できない",
    "outside-scope": "空いている担当の範囲外",
    "dependency": "前提が未完",
    "dependency-unknown": "前提の状態を確認できない",
    "feature-unplanned": "前提の機能に対応する作業が一覧にない",
    "feature-unavailable": "機能の正本を取得できない",
    "source-unreviewed": "上流の審査が未完",
    "source-changed": "上流が別の版",
    "source-unavailable": "上流を取得できない",
}


def moment(value):
    require(text(value), "registered: expected a timestamp")
    result = datetime.fromisoformat(value)
    require(result.tzinfo is not None, f"registered: missing timezone {value}")
    return result


def rank(task):
    """Priority, then registration, then ID. Numbers inside an ID compare as numbers."""
    parts = [int(p) if i % 2 else p for i, p in enumerate(re.split(r"([0-9]+)", task["id"]))]
    return task["priority"], moment(task["registered"]), parts, task["id"]


def validate(board):
    require(isinstance(board, dict) and board.keys() == {"workers", "tasks", "observed"},
            "expected workers, tasks and observed")
    identifiers(board["workers"], "workers")
    require(board["workers"], "workers: expected at least one")
    require(isinstance(board["observed"], dict), "observed: expected sources by ID")
    if board["tasks"] is None:  # The list could not be read. This is not an empty list.
        return {}
    require(isinstance(board["tasks"], list), "tasks: expected a list, or null if unavailable")
    tasks = {}
    for row in board["tasks"]:
        require(isinstance(row, dict) and FIELDS <= row.keys() <= FIELDS | OPTIONAL
                and text(row["id"]) and text(row["title"]), "tasks: check fields, id and title")
        key = row["id"]
        require(key not in tasks, f"{key}: duplicate task")
        require(row["state"] is None or row["state"] in STATES, f"{key}: unknown state")
        require(type(row["priority"]) is int and row["priority"] >= 0, f"{key}: invalid priority")
        identifiers(row["owners"], f"{key} owners")
        require(set(row["owners"]) <= set(board["workers"]), f"{key}: unknown owner")
        identifiers(row.get("needs", []), f"{key} needs")
        if row.get("feature") is not None:  # null, like a null state, could not be read.
            references([row["feature"]], "F")
        sources = row.get("sources", {})
        require(isinstance(sources, dict) and all(map(text, sources.values())),
                f"{key}: expected source versions")
        rank(row)
        tasks[key] = row
    return tasks


def isolate(board):
    """Replace each wrong row by one of unknown state. Only work that may depend on it waits with it."""
    if not isinstance(board, dict) or not isinstance(board.get("tasks"), list):
        validate(board)
        return board, {}
    validate(dict(board, tasks=[]))
    rows, faults = {}, {}
    for row in board["tasks"]:
        require(isinstance(row, dict) and text(row.get("id")), "tasks: check fields, id and title")
        key, first = row["id"], rows.get(row["id"], row)
        try:
            require(key not in rows, f"{key}: duplicate task")
            validate(dict(board, tasks=[row]))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            faults[key] = str(exc)
            blank = dict(id=key, title=key, state=None, priority=0, registered="1970-01-01T00:00:00+00:00", owners=[])
            feature = row.get("feature")
            known = isinstance(feature, str) and re.fullmatch("F-[0-9]{3,}", feature)
            if row.keys() - FIELDS - OPTIONAL or first.get("feature", "") != row.get("feature", ""):
                blank["feature"] = None
            elif "feature" in row:
                blank["feature"] = feature if known else None
            row = blank
        rows[key] = row
    return dict(board, tasks=list(rows.values())), faults


def prerequisites(tasks, *, design_dir=None):
    """Combine declared needs with the feature order. A feature gap holds only the task that needs it."""
    by_feature = {}
    for key, row in tasks.items():
        if "feature" in row:
            by_feature.setdefault(row["feature"], []).append(key)
    needs, gaps = {}, {}
    for key, row in tasks.items():
        found, seen = list(row.get("needs", [])), set()
        pending = [row["feature"]] if "feature" in row else []
        gaps[key] = []
        while pending:
            feature = pending.pop(0)
            if feature in seen:
                continue
            seen.add(feature)
            if feature != row["feature"]:
                found.extend((*by_feature.get(feature, []), *by_feature.get(None, [])))
                if feature not in by_feature:
                    gaps[key].append(("feature-unplanned", feature))
            try:
                loaded = read_feature(feature) if design_dir is None else read_feature(feature, design_dir=design_dir)
                parents = loaded.get("depends_on")
                references(parents, "F")
            except ValueError:
                gaps[key].append(("feature-unavailable", feature))
                continue
            pending.extend(parents)
        needs[key] = sorted(set(found))
    return needs, gaps


def blockers(task, tasks, needs, gaps, observed, free):
    state = task["state"]
    if state != "open":
        return [{"reason": state or "state-unknown", "detail": task["id"]}]
    found = []
    if not set(task["owners"]).intersection(free):
        found.append(("outside-scope", "、".join(task["owners"]) or "担当の指定なし"))
    for key in needs[task["id"]]:
        if key not in tasks or tasks[key]["state"] is None:
            found.append(("dependency-unknown", key))
        elif tasks[key]["state"] != "done":
            found.append(("dependency", key))
    found.extend(gaps[task["id"]])
    for key, version in task.get("sources", {}).items():
        current = observed.get(key)
        if not (isinstance(current, dict) and text(current.get("version"))
                and type(current.get("reviewed")) is bool):
            found.append(("source-unavailable", key))
        elif current["version"] != version:
            found.append(("source-changed", f"{key} {version} → {current['version']}"))
        elif not current["reviewed"]:
            found.append(("source-unreviewed", key))
    return [{"reason": reason, "detail": detail} for reason, detail in found]


def assign(ready, free):
    """Keep every free worker busy where possible, without dropping a higher-ranked task for it."""
    held = {}

    def place(task, tried):
        for worker in free:
            if worker in task["owners"] and worker not in tried:
                tried.add(worker)
                if worker not in held or place(held[worker], tried):
                    held[worker] = task
                    return True
        return False

    for task in ready:
        place(task, set())
    return {worker: held[worker]["id"] for worker in free if worker in held}


def decided_by(first, second):
    if second is None:
        return "次点なし"
    names = ("優先度", "登録時刻", "作業ID", "作業ID")
    return next(name for name, a, b in zip(names, rank(first), rank(second)) if a != b)


def available(board, free):
    free = list(board["workers"]) if free is None else free
    identifiers(free, "free workers")
    require(set(free) <= set(board["workers"]), "free workers: unknown worker")
    return free


def select(board, free=None, *, design_dir=None):
    tasks = validate(board)
    free = available(board, free)
    if board["tasks"] is None:
        return {"outcome": "unavailable", "assigned": {}, "ready": [], "excluded": {},
                "idle": free}
    needs, gaps = prerequisites(tasks) if design_dir is None else prerequisites(tasks, design_dir=design_dir)
    ready, excluded = [], {}
    for task in sorted(tasks.values(), key=rank):
        found = blockers(task, tasks, needs, gaps, board["observed"], free)
        if found:
            excluded[task["id"]] = found
        else:
            ready.append(task)
    assigned = assign(ready, free)
    unverified = any(row["reason"] in UNVERIFIED for rows in excluded.values() for row in rows)
    return {"outcome": "selected" if assigned else "unverified" if unverified else "none",
            "assigned": assigned,
            "ready": [{"id": a["id"], "ahead_by": decided_by(a, b)}
                      for a, b in zip(ready, [*ready[1:], None])],
            "excluded": excluded, "idle": [w for w in free if w not in assigned]}


def start_blockers(board, key, worker, free=None):
    """Check one start against a list read just now. An earlier selection carries no weight."""
    tasks = validate(board)
    require(worker in board["workers"], f"unknown worker {worker}")
    free = [worker] if worker in available(board, free) else []
    if key not in tasks:
        return [{"reason": "state-unknown", "detail": key}]
    return blockers(tasks[key], tasks, *prerequisites(tasks), board["observed"], free)


def explain(rows):
    return "、".join(f"{REASONS[r['reason']]}（{r['detail']}）" for r in rows)


def display(result, board):
    titles = {t["id"]: t["title"] for t in board["tasks"] or []}
    print({"selected": "着手候補あり", "none": "着手できる作業なし",
           "unverified": "候補なし。未確認の条件があります",
           "unavailable": "作業一覧を取得できず判定不能"}[result["outcome"]])
    print("選定のみ。予約・起動・承認は行いません。着手の直前に --start で再確認します。")
    for worker, key in result["assigned"].items():
        print(f"{worker}  {key} {titles[key]}")
    for worker in result["idle"]:
        print(f"{worker}  割当なし")
    if result["ready"]:
        print("着手できる順  " + " > ".join(f"{r['id']}（{r['ahead_by']}）" for r in result["ready"]))
    for key, rows in result["excluded"].items():
        if rows[0]["reason"] != "done":
            print(f"除外  {key} {titles[key]}  {explain(rows)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", help="work list JSON file or - for stdin")
    parser.add_argument("--free", action="append", help="worker that can take work now (default: all)")
    parser.add_argument("--start", nargs=2, metavar=("TASK", "WORKER"), help="recheck one start on this list")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        board = (json.load(sys.stdin, object_pairs_hook=unique) if args.board == "-"
                 else read(Path(args.board)))
        if args.start:
            found = start_blockers(board, *args.start, args.free)
        else:
            result = select(board, args.free)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    if args.start:
        if args.json:
            print(json.dumps(found, ensure_ascii=False, indent=2))
        else:
            print("着手不可  " + explain(found) if found else "着手できます。予約は行っていません。")
        raise SystemExit(1 if found else 0)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        display(result, board)


if __name__ == "__main__":
    main()
