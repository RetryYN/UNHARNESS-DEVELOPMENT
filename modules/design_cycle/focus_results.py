"""Bind supplied observations to the focused tests that cycle.py proposed. Keeps no ledger and runs nothing.

The observer gets assignments() without the expect field. An independent judge then adds match and the expect it used.
Nothing here reads the wording for hints. The author of the definition does that before handing an assignment over.
"""
import hmac
import json
import os
import re
import secrets

from engine import require, text

TASK = {"id", "target", "definition", "tag", "action", "observe"}
ROW = TASK | {"run", "state", "observed", "match", "expect"}


def read_key(path, create=False):
    """The caller keeps this secret from the observer. Only --assign may start a new one."""
    if create and not path.exists():
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as stream:
            stream.write(secrets.token_hex(32))
    key = path.read_text(encoding="utf-8").strip()
    require(re.fullmatch("[0-9a-f]{64}", key), "results: expected a key file made by --assign")
    return bytes.fromhex(key)


def seal(pack, key):
    """Identify the whole definition except the wording of each question's expectation.

    A plain digest would let an observer confirm a guessed expectation that another field repeats. Without the key
    nobody can. The order of fields counts because routes are listed by priority.
    """
    review = pack["review"]
    questions = [q | {"expect": ""} for q in review["questions"]]
    raw = json.dumps(pack | {"review": review | {"questions": questions}})
    return hmac.digest(key, raw.encode(), "sha256").hex()


def assignments(items, target, seals):
    """Only tests with a fixed expectation can be observed. An undecided one goes back to the requirement."""
    require(text(target), "results: expected a target")
    return [dict(id=t["id"], target=target, definition=seals[item["id"]], tag=t["tag"], action=t["action"],
                 observe=t["observe"]) for item in items for t in item["focus"] if t["expect"]]


def check(row, n):
    require(row.keys() == ROW and text(row["run"])
            and (row["state"] == "running" and row["observed"] is None and row["match"] is None
                 or row["state"] == "observed" and isinstance(row["observed"], str) and row["observed"].strip()
                 and type(row["match"]) in (bool, type(None)))
            and (row["expect"] is None if row["match"] is None else text(row["expect"])),
            f"results: malformed row {n}")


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


def settle(items, rows, target, seals):
    """Set execution of every proposed test, carry open ones to the next step and count what was not used."""
    require(isinstance(rows, list), "results: expected rows")
    tasks = {task["id"]: task for task in assignments(items, target, seals)}
    expect = {t["id"]: t["expect"] for item in items for t in item["focus"]}
    found, ignored = {}, {}
    for n, row in enumerate(rows, 1):
        require(isinstance(row, dict) and text(row.get("id")) and text(row.get("target")),
                f"results: malformed row {n}")
        key, reason, content = row["id"], None, json.dumps(row, sort_keys=True)
        if row["target"] != target:
            reason = "other-target"
        elif key not in expect:
            reason = "unknown-test"
        elif not expect[key]:
            reason = "undecided-test"
        elif any(row.get(k) != v for k, v in tasks[key].items()):
            reason = "changed-test"
        else:  # Only a row about the current test has to be well formed.
            check(row, n)
            if row["match"] is not None and row["expect"] != expect[key]:
                reason = "changed-expectation"  # The judgment is void. The observation still happened.
                row = row | {"match": None, "expect": None}
            found.setdefault(key, []).append(row)
        if reason:
            ignored.setdefault(reason, set()).add(content)  # A resent row is the same row.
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
    return {reason: len(contents) for reason, contents in ignored.items()}
