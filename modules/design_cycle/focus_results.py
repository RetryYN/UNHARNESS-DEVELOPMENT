"""Bind supplied observations to the focused tests that cycle.py proposed. Keeps no ledger and runs nothing.

The observer gets assignments() without the expectation. An independent judge then adds match and the expect it used.
A digest in the assignment could bind the expectation too, but an observer could recover short ones by guessing.
"""
import re
from unicodedata import normalize

from engine import require, text

TASK = ("id", "tag", "action", "observe")
ROW = {*TASK, "target", "run", "state", "observed", "match", "expect"}


def exposed(test):
    """The expectation is readable in what the observer gets, whatever its width, case or spacing."""
    expect = "".join(normalize("NFKC", test["expect"]).casefold().split()).strip("。.")
    if not expect:
        return False
    edge = "[a-z0-9]"  # "hold" is not shown by "threshold".
    pattern = r"\s*".join(map(re.escape, expect))
    pattern = (f"(?<!{edge})" if re.match(edge, expect) else "") + pattern
    pattern += f"(?!{edge})" if re.match(edge, expect[-1]) else ""
    return any(re.search(pattern, normalize("NFKC", test[k]).casefold()) for k in ("tag", "action", "observe"))


def assignments(items, target):
    """Only tests with a fixed expectation can be observed. An undecided one goes back to the requirement."""
    require(text(target), "results: expected a target")
    tasks, errors = [], {}
    for t in (t for item in items for t in item["focus"] if t["expect"]):
        if exposed(t):
            errors[t["id"]] = "not assigned: tag, action or observe shows the expectation"
        else:
            tasks.append({"target": target} | {k: t[k] for k in TASK})
    return tasks, errors


def check(row, n):
    require(row.keys() == ROW and text(row["run"])
            and (row["state"] == "running" and row["observed"] is None and row["match"] is None
                 or row["state"] == "observed" and isinstance(row["observed"], str) and row["observed"].strip()
                 and type(row["match"]) in (bool, type(None)))
            and (row["expect"] is None if row["match"] is None else text(row["expect"])),
            f"results: malformed row {n}")


def unrelated(row, n, test, target):
    """Why a row says nothing about the current proposal. Only a row that could count has to be well formed."""
    if row["target"] != target:
        return "other-target"
    if not test:
        return "unknown-test"
    check(row, n)
    if any(row[k] != test[k] for k in TASK):
        return "changed-test"
    if not test["expect"]:
        return "undecided-test"
    if row["match"] is not None and row["expect"] != test["expect"]:
        return "changed-expectation"
    return "exposed-expectation" if exposed(test) else None


def status(rows):
    """One run may report its start, its observation and the judgment. Anything else needs reconciliation."""
    if not rows:
        return "pending"
    done = [row for row in rows if row["state"] == "observed"]
    verdicts = {row["match"] for row in done} - {None}
    if len({row["run"] for row in rows}) > 1 or len({row["observed"] for row in done}) > 1 or len(verdicts) > 1:
        return "held"
    if not done:
        return "running"
    return {True: "matched", False: "mismatch"}[verdicts.pop()] if verdicts else "observed"


def settle(items, rows, target):
    """Set execution of every proposed test, carry open ones to the next step and count the rows left out."""
    require(text(target) and isinstance(rows, list), "results: expected a target and rows")
    tests = {t["id"]: t for item in items for t in item["focus"]}
    found, ignored = {}, {}
    for n, row in enumerate(rows, 1):
        require(isinstance(row, dict) and text(row.get("id")) and text(row.get("target")),
                f"results: malformed row {n}")
        reason = unrelated(row, n, tests.get(row["id"]), target)
        if reason:
            ignored[reason] = ignored.get(reason, 0) + 1
        else:
            found.setdefault(row["id"], []).append(row)
    for item in items:
        for t in item["focus"]:
            t["execution"] = status(found.get(t["id"], [])) if t["expect"] else "undecided"
            if t["execution"] not in ("matched", "undecided"):  # The requirement already has the undecided ones.
                item["feedback"].append(dict(step="observe", reason=t["id"] + " " + t["execution"], action=t["action"]))
        states = {t["execution"] for t in item["focus"]}
        if "mismatch" in states:
            item["state"] = "difference"
        elif states - {"matched"} and item["state"] == "checked":
            item["state"] = "incomplete"
    return ignored
