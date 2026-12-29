"""Compare selected pure functions of a reviewed source on synthetic input, without importing its package.

  python3 -I -S -B experiments/reuse/upstream.py
  python3 -I -S -B experiments/reuse/upstream.py --source FOLDER --pins pins.json

The default source is fixtures/upstream. For another source, pins.json maps the two parts to a file, the SHA-256
of the version you reviewed, and local names: {"meaning": {"file": "a.py", "sha256": "...",
"names": {"compare_axes": "their_function"}}, "operations": {...}}. Only the listed functions, the module-level
constants they use and imports from the list below are evaluated. This is not a sandbox for unreviewed code.
"""
import argparse
import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sys

SAMPLE = Path(__file__).resolve().parent / "fixtures/upstream"
PARTS = {"meaning": ("compare_axes", "compare_impacts"),
         "operations": ("judge", "disk_reason", "week_start", "plan_chunks")}
PINS = {part: dict(file=part + ".py", sha256=None, names={n: n for n in names}) for part, names in PARTS.items()}
ALLOWED = dict(re=re, math=math, datetime=datetime, timedelta=timedelta, timezone=timezone)


def load(folder, pin, wanted):
    """Return the reviewed functions by their public name. Module bodies and entry points never run."""
    name = PurePosixPath(pin["file"])
    if name.is_absolute() or ".." in name.parts or "\\" in pin["file"] or ":" in pin["file"]:
        raise ValueError("source path")
    data = (folder / name).read_bytes()
    if pin["sha256"] is not None and hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("unexpected source bytes: review this version first")
    defined = {}
    for node in ast.parse(data).body:
        if isinstance(node, ast.FunctionDef):
            defined[node.name] = node
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            defined[node.targets[0].id] = node
    pending, needed = [pin["names"][key] for key in wanted], set()
    if not set(pending) <= defined.keys():
        raise ValueError("missing function")
    while pending:
        key = pending.pop()
        if key not in needed:
            needed.add(key)
            pending += [n.id for n in ast.walk(defined[key]) if isinstance(n, ast.Name) and n.id in defined]
    body = [node for key, node in defined.items() if key in needed]
    if any(isinstance(n, (ast.Import, ast.ImportFrom)) for node in body for n in ast.walk(node)):
        raise ValueError("import inside a function")
    if any(node.decorator_list for node in body if isinstance(node, ast.FunctionDef)):
        raise ValueError("decorated function")
    scope = dict(ALLOWED)
    exec(compile(ast.Module(sorted(body, key=lambda n: n.lineno), []), name.name, "exec"), scope)
    return {key: scope[pin["names"][key]] for key in wanted}


def meaning(f):
    needs = [dict(axis="revision", when="always", expected="v2"), dict(axis="risk", when="impact", expected="low")]
    fact = dict(axis="revision", value="v2", scope="demo")

    def axes(facts, **options):
        found = f["compare_axes"](needs, facts, **options)
        return [found["states"]["revision"], found["states"]["risk"], found["findings"]]

    yield "axes current", axes([fact]), ["match", "not_applicable", []]
    yield "axes missing", axes([]), ["unknown", "not_applicable", ["missing_fact"]]
    yield "axes conflict", axes([fact, dict(fact, value="v1")]), ["conflict", "not_applicable", ["conflicting_facts"]]
    yield "axes old record only", axes([], history=("revision",)), ["unknown", "not_applicable", ["only_previous_version"]]
    yield "axes requested impact", axes([fact], impact_requested=True), ["match", "unknown", ["missing_fact"]]
    rows = [dict(consumer=c, delta="d1", affected=c == "A", scope="demo" if c != "D" else "other") for c in "ABD"]
    for deltas, unaffected, unknown in ((["d1"], ["B"], ["C", "D"]), (["d1", "d2"], [], ["B", "C", "D"])):
        yield f"impacts of {len(deltas)}", f["compare_impacts"](list("ABCD"), deltas, rows, "demo"), dict(
            affected=["A"], unaffected=unaffected, unknown=unknown)
    yield "impacts without a change", f["compare_impacts"](list("ABCD"), [], rows, "demo"), dict(
        affected=[], unaffected=[], unknown=list("ABCD"))


def operations(f):
    for line, expected in (("1日5件まで", "needs_source"), ("決定 2030-01-02 1日5件まで", "recorded"),
                           ("決定 2030-01-02 「1日5件まで」", "quoted"), ("承認待ち", "needs_source"),
                           ("承認待ちにしない", "denied"), ("上限を勝手に足さない", "denied"),
                           ("毎日五件を限度とする", "needs_source"), ("5件を確認した", "none")):
        yield "wording " + line, f["judge"](line), expected
    for args, held in (((40, 6, 4), False), ((40, 6, 5), True), ((40, 0, 12), True)):
        yield f"disk {args}", bool(f["disk_reason"](*args)), held
    zone = timezone(timedelta(hours=9))
    for day, hour, minute, expected in ((2, 10, 59, 26), (2, 11, 0, 2), (3, 0, 0, 2)):
        # 2 January 2030 is a Wednesday. The week changes at 11:00 local time.
        found = f["week_start"](datetime(2030, 1, day, hour, minute, tzinfo=zone))
        yield f"week {day} {hour}:{minute:02}", [found.day, found.hour, found.utcoffset() == timedelta(hours=9)], [expected, 11, True]
    yield "chunks", f["plan_chunks"](["z", "a", "b", "c"], {"a": 1900, "b": 100, "c": 2001}), [["a", "b"], ["c"], ["z"]]


def compare(folder=SAMPLE, pins=PINS):
    result = []
    for part, check in (("meaning", meaning), ("operations", operations)):
        functions = load(folder, pins[part], PARTS[part])
        for name, actual, expected in check(functions):
            result.append(dict(case=name, ok=actual == expected, **({} if actual == expected else dict(actual=actual))))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--pins", type=Path)
    args = parser.parse_args()
    if bool(args.source) != bool(args.pins):
        parser.error("--source and --pins belong together")
    if args.source:
        if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
            parser.error("start another source with python3 -I -S -B")
        pins = json.loads(args.pins.read_text(encoding="utf-8"))
        if any(not re.fullmatch("[0-9a-f]{64}", str(pins[part]["sha256"])) for part in PARTS):
            parser.error("every part needs a reviewed SHA-256")
        rows = compare(args.source, pins)
    else:
        rows = compare()
    print(json.dumps(dict(synthetic=not args.source, cases=rows), ensure_ascii=False, indent=2, default=str))
    return int(not all(row["ok"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
