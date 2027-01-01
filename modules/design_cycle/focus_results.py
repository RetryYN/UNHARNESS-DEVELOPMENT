"""Bind supplied observations to the focused tests that cycle.py proposed. Keeps no ledger and runs nothing.

The observer gets assignments() without the expectation. An independent judge then adds match to each row.
"""
from engine import require, text

ROW = {"id", "target", "action", "observe", "run", "state", "observed", "match"}


def assignments(items, target):
    """Only tests with a fixed expectation can be observed. An undecided one goes back to the requirement."""
    require(text(target), "results: expected a target")
    return [dict(id=t["id"], target=target, action=t["action"], observe=t["observe"])
            for item in items for t in item["focus"] if t["expect"]]


def check(row):
    require(isinstance(row, dict) and row.keys() == ROW
            and all(text(row[k]) for k in ("id", "target", "action", "observe", "run"))
            and (row["state"] == "running" and row["observed"] is None and row["match"] is None
                 or row["state"] == "observed" and text(row["observed"]) and type(row["match"]) in (bool, type(None))),
            "results: malformed row")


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
    """Set execution of every proposed test for one target and carry open ones to the next step."""
    require(text(target) and isinstance(rows, list), "results: expected a target and rows")
    tests = {t["id"]: t for item in items for t in item["focus"]}
    found = {}
    for row in rows:
        check(row)
        require(row["id"] in tests, "results: unknown test")
        if row["target"] == target:  # Another version stays in the record but proves nothing here.
            require(all(row[k] == tests[row["id"]][k] for k in ("action", "observe")), "results: changed test")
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
