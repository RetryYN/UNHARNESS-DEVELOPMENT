"""Bind supplied observations to the focused tests that cycle.py proposed. Keeps no ledger and runs nothing.

The observer gets assignments() without the expect field. An independent judge then adds match and the expect it used.
Nothing here reads the wording for hints. The author of the definition does that before handing an assignment over.
"""
import hmac
import json
import re

from engine import require, text

WORDING = ("id", "tag", "action", "observe")
ROW = {*WORDING, "target", "definition", "run", "state", "observed", "match", "expect"}
_UNSET = object()


def hex64(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def read_key(path):
    """The caller keeps this secret from the observer."""
    key = path.read_text(encoding="utf-8").strip()
    require(hex64(key), "results: expected a key file with 64 lowercase hexadecimal digits")
    return bytes.fromhex(key)


def seal(pack, test, key):
    """Identify one test: its own wording and the whole definition except the wording of each expectation.

    A plain digest would let an observer confirm a guessed expectation that another field repeats. Without the key
    nobody can. The order of fields counts because routes are listed by priority.
    """
    review = pack["review"]
    questions = [q | {"expect": ""} for q in review["questions"]]
    raw = json.dumps([pack | {"review": review | {"questions": questions}}, *(test[k] for k in WORDING)])
    return hmac.digest(key, raw.encode(), "sha256").hex()


def _all_assignments(items, target, packs, key):
    require(text(target), "results: expected a target")
    return [dict(id=t["id"], target=target, definition=seal(packs[item["id"]], t, key), tag=t["tag"],
                 action=t["action"], observe=t["observe"]) for item in items for t in item["focus"] if t["expect"]]


def _collect_rows(items, rows, target, task_list):
    require(isinstance(rows, list), "results: expected rows")
    tasks = {task["definition"]: task for task in task_list}
    expect = {t["id"]: t["expect"] for item in items for t in item["focus"]}
    found, ignored = {}, {}
    for n, row in enumerate(rows, 1):
        require(isinstance(row, dict) and text(row.get("target")) and hex64(row.get("definition")),
                f"results: malformed row {n}")
        try:
            reason, content = None, json.dumps(row, sort_keys=True, allow_nan=False)
        except ValueError:  # Python also reads NaN and Infinity, which no JSON file may contain.
            raise ValueError(f"results: malformed row {n}") from None
        if row["target"] != target:
            reason = "other-target"
        elif row["definition"] not in tasks:
            reason = "other-test"
        else:
            require(sound(row, tasks[row["definition"]]), f"results: malformed row {n}")
            if row["match"] is not None and row["expect"] != expect[row["id"]]:
                reason = "changed-expectation"  # The judgment is void. The observation still happened.
                row = row | {"match": None, "expect": None}
                row.pop("return_to", None)
            found.setdefault(row["id"], []).append(row)
        if reason:
            ignored.setdefault(reason, set()).add(content)  # A resent row is the same row.
    return found, ignored


def assignments(items, target, packs, key, *, rows=_UNSET):
    """Only tests with a fixed expectation can be observed. An undecided one goes back to the requirement."""
    task_list = _all_assignments(items, target, packs, key)
    if rows is _UNSET:
        return task_list
    found, _ = _collect_rows(items, rows, target, task_list)
    return [task for task in task_list if status(found.get(task["id"], [])) == "pending"]


def sound(row, task):
    """A row about a current test repeats its assignment and reports one possible stage."""
    fields = row.keys()
    routed = (fields == ROW | {"return_to"} and row.get("match") is False
              and row["return_to"] in ("implementation", "design", "observe", "unknown"))
    return ((fields == ROW or routed) and task.items() <= row.items() and text(row["run"])
            and (row["state"] == "running" and row["observed"] is None and row["match"] is None
                 or row["state"] == "observed" and isinstance(row["observed"], str) and row["observed"].strip()
                 and not re.search(r"[\ud800-\udfff]", row["observed"])
                 and type(row["match"]) in (bool, type(None)))
            and (row["expect"] is None if row["match"] is None else text(row["expect"])))


def hold_details(rows):
    """Return sorted hold reasons and conflicting values for contradictory rows."""
    done = [row for row in rows if row["state"] == "observed"]
    runs = sorted({row["run"] for row in rows})
    observed = sorted({row["observed"] for row in done})
    verdicts = sorted({row["match"] for row in done} - {None})
    routes = sorted({row["return_to"] for row in done if row.get("return_to") and row["return_to"] != "unknown"})
    reasons, conflicts = [], {}
    for condition, reason, key, values in (
        (len(runs) > 1, "conflicting-runs", "runs", runs),
        (len(observed) > 1, "conflicting-observations", "observed", observed),
        (len(verdicts) > 1, "conflicting-verdicts", "verdicts", verdicts),
        (len(routes) > 1, "conflicting-return-to", "return_to", routes),
    ):
        if condition:
            reasons.append(reason)
            conflicts[key] = values
    return sorted(reasons), conflicts


def status(rows):
    """One run may report its start, its observation and the judgment. Anything else needs reconciliation."""
    if not rows:
        return "pending"
    reasons, _ = hold_details(rows)
    if reasons:
        return "held"
    done = [row for row in rows if row["state"] == "observed"]
    if not done:
        return "running"
    verdicts = {row["match"] for row in done} - {None}
    return {True: "matched", False: "mismatch"}[verdicts.pop()] if verdicts else "observed"


def settle(items, rows, target, packs, key):
    """Set execution of every proposed test, carry open ones to the next step and count what was not used.

    Only a row that names another target or another definition is left out. Every other defect refuses the input,
    because the row may be the one that contradicts the rest.
    """
    require(isinstance(rows, list), "results: expected rows")
    task_list = assignments(items, target, packs, key)
    found, ignored = _collect_rows(items, rows, target, task_list)
    for item in items:
        for t in item["focus"]:
            t["execution"] = status(found.get(t["id"], [])) if t["expect"] else "undecided"
            if t["execution"] not in ("matched", "undecided"):  # The requirement already has the undecided ones.
                entry = dict(step="observe", reason=t["id"] + " " + t["execution"], action=t["action"])
                if t["execution"] == "mismatch":
                    judgments = [r for r in found[t["id"]] if r["match"] is False]
                    # status has already excluded conflicting runs, observations and destinations.
                    route = next((r["return_to"] for r in judgments
                                  if r.get("return_to", "unknown") != "unknown"), "unknown")
                    row = judgments[0]
                    entry.update(step=route, run=row["run"], observed=row["observed"], expect=t["expect"])
                elif t["execution"] == "held":
                    reasons, conflicts = hold_details(found[t["id"]])
                    entry.update(hold_reasons=reasons, conflicts=conflicts, expect=t["expect"])
                item["feedback"].append(entry)
        # A matched test leaves nothing to do, so its proposal is no longer carried either.
        done = tuple(t["id"] + " " for t in item["focus"] if t["execution"] == "matched")
        item["feedback"] = [row for row in item["feedback"] if not row["reason"].startswith(done)]
        states = {t["execution"] for t in item["focus"]}
        if "mismatch" in states:
            item["state"] = "difference"
        elif states - {"matched"} and item["state"] == "checked":
            item["state"] = "incomplete"
    return {reason: len(ignored[reason]) for reason in sorted(ignored)}  # Whatever order the rows came in.
