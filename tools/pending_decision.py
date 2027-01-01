"""Keep what waits for a decision, and hand it back once when that is settled. Nothing is run, posted or approved."""
import argparse
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3

from design_views import ROOT, read, require
from instruction_watch import DECISION, INVALID, MODES, RESUME as LISTED, Watch, effects, followers, in_force, instant
from next_work import blockers, prerequisites, validate
from process_plan import identifiers, text
from allowance import count
from runtime import transaction

FIELDS = {"operation", "task", "target", "reason", "grounds", "release", "next", "requires", "steps",
          "adoption", "decider", "question"}
ANSWER = {"operation", "value", "target", "by", "scope", "reference", "version", "observation", "issued"}
FACTS = {"target", "checks", "steps", "read"}
# Only the first one is a question by itself. A refusal or a failed read says nothing about who has to answer.
REASONS = ("decision", "denied", "unavailable")
OUTCOMES = ("done", "stopped", "denied")
KINDS = ("held", "answered", "asked", "resumed", "settled")
REVIEW = "review"
# The record no longer says what the list or the target does. Nobody is asked about that.
OUTDATED = {"adoption-outdated", "adoption-unrecorded", "target-changed", "done-elsewhere", "decider-conflict"}
# What a question can settle, and what was said already and has to be looked at instead.
OPEN = {"adoption-missing", "permission-missing"}
ANSWERED = {"permission-refused", "permission-changed", "permission-conflicting"}
RESUME = {
    **LISTED,
    "done": "一覧の完了と、未完了の工程の食い違いを照合した後",
    "list-unavailable": "作業一覧を取得できた後",
    "adoption-outdated": "一覧が今求める版で保留を記録し直した後",
    "adoption-unrecorded": "一覧が今求める採用の決定を受領した後",
    "decider-conflict": "拒否の時とその後に次の担当だったことのない判断者で記録し直した後",
    "adoption-missing": "採用の決定を受領した後",
    "adoption-withdrawn": "採用の決定を改めて受領した後",
    "adoption-changed": "採用の決定を照合し直した後",
    "permission-missing": "実行を認める回答を記録した後",
    "permission-refused": "実行を認める新しい回答を記録した後",
    "permission-changed": "編集・削除された回答を照合し直した後",
    "permission-conflicting": "食い違う回答を照合し直した後",
    "source-unread": "Issueを読み直した後",
    "post-unread": "投稿がこの操作への回答かを照合し、回答か `read` に残した後",
    "facts-unavailable": "対象の現状を取得できた後",
    "facts-outdated": "直近の記録より後に読み始めた現状で照合した後",
    "target-changed": "現在の版で記録し直した後",
    "check-unavailable": "検査の結果を取得できた後",
    "check-outdated": "対象の版で検査し直した後",
    "check-failed": "検査に合格した後",
    "review-not-independent": "作成に関与していない担当の査読を受領した後",
    "step-unknown": "実行済みかどうかを照合した後",
    "done-elsewhere": "全工程を実行した版と、保留中の版の違いを照合した後",
    "result-unknown": "再開した操作の結果を記録した後",
    "record-unusable": "前の版が保存した受け付けられない記録を照合し、新しい記録ファイルで記録し直した後",
}


def named(value):
    """A name that reads the same as another one but differs in the record would pass for someone else."""
    return text(value) and value == value.strip() and value.isprintable()


def person(name):
    """For every comparison of who someone is. Upper and lower case are one person. An alias is not known here."""
    return name and name.casefold()


def words(value, name):
    require(isinstance(value, dict) and value and all(map(text, [*value, *value.values()])), f"{name}: expected names and values")


def check_hold(row):
    require(isinstance(row, dict) and row.keys() <= FIELDS | {"refusal"}, f"expected {'、'.join(sorted(FIELDS))}")
    # Only a refusal is told apart by name. Earlier versions saved none, so saved records may lack it.
    require("refusal" not in row or row.get("reason") == "denied" and text(row["refusal"]),
            "refusal: expected an identifier, with the reason denied only")
    gaps = [k for k in sorted(FIELDS) if k not in row or not row[k] and k not in ("task", "requires", "adoption", "decider", "question")]
    require(not gaps, f"missing: {'、'.join(gaps)}")
    require(all(text(row[k]) for k in ("operation", "grounds", "release", "next")),
            "expected the operation, the grounds, what releases it and who goes on")
    require(row["reason"] in REASONS, "unknown reason")
    require(all(row[k] is None or text(row[k]) for k in ("task", "decider", "question")), "task, decider or question")
    require((row["decider"] is None) == (row["question"] is None),
            f"missing: {'question' if row['question'] is None else 'decider'}")
    require(all(row[k] is None or named(row[k]) for k in ("decider", "next")), "decider or next: a name without spaces around it")
    require(person(row["decider"]) != person(row["next"]),
            f"{row['next']} is to go on and cannot release it. Name another decider or next")
    words(row["target"], "target")
    identifiers(row["requires"], "requires")
    identifiers(row["steps"], "steps")
    if row["adoption"] is not None:
        words(row["adoption"], "adoption")
        require(row["adoption"].keys() == {"key", "version"} and row["adoption"]["key"].startswith(DECISION) and row["task"],
                "adoption: expected a decision key and version of a task")


def check_answer(row):
    require(isinstance(row, dict) and ANSWER <= row.keys() <= ANSWER | {"correct"}, "answer: check fields")
    require(all(text(row[k]) for k in ("operation", "by", "scope", "reference")), "expected who answered what, and where")
    require(named(row["by"]), "by: expected a name without spaces around it")
    require(row["value"] in ("yes", "no") and type(row.get("correct", False)) is bool, "expected yes or no")
    if row["target"] is not None:  # None only if the original covers any version.
        words(row["target"], "target")


def saved(raw):
    """The data of a row, or None if it is not one JSON object."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def unusable(row, data):
    """Why a saved record does not pass the checks of today, or None. Of the later kinds only what is read here."""
    try:
        require(data is not None, "expected a JSON object")
        if row["kind"] == "held":
            check_hold(data)
        elif row["kind"] == "answered":
            check_answer({k: value for k, value in data.items() if k != "at"})
            require("correct" in data and count(data["at"]), "answer: check fields")
        elif row["kind"] == "asked":
            require(text(data.get("reference")), "asked: expected where it was asked")
        elif row["kind"] == "resumed":
            require(type(data.get("attempt")) is int and text(data.get("step")), "resumed: expected the attempt and the step")
        else:
            require(data.get("outcome") in OUTCOMES, "settled: expected an outcome")
    except INVALID as exc:
        return f"{row['kind']} {row['seq']}: {exc}"


class Pending:
    """Shares the record of `Watch`, so an edit or a removal of an answer is seen here too.

    Adoption is what `Watch` received for a `decision:` key. Whether one operation can be run is
    recorded here. Neither stands in for the other. The host confirms every answer against its original."""
    def __init__(self, watch):
        self.watch, self.path = watch, watch.path

    def _load(self, db):
        found = {}
        for row in db.execute(f"SELECT * FROM log WHERE kind IN ({','.join('?' * len(KINDS))}) ORDER BY seq", KINDS):
            data = saved(row["data"])
            one = found.setdefault(row["ref"], self._new())
            if row["kind"] in ("held", "resumed", "settled"):
                one["at"] = row["at"]
            bad = unusable(row, data)
            data = data or {}
            self._refuse(one, data, row["at"])
            if bad:  # It releases nothing. Only this operation waits, and its work stays taken.
                one["unusable"] = bad
                if row["kind"] == "held" and not one["hold"]:
                    one["hold"] = {**dict.fromkeys(FIELDS), "operation": row["ref"], **{
                        k: data[k] for k in ("task", "next") if text(data.get(k))}}
                    # Unless the row says which work it holds, or that it holds none, it can be any work.
                    one["unnamed"] = not ("task" in data and (data["task"] is None or text(data["task"])))
            elif row["kind"] == "held":
                self._take(one, data, row["seq"], row["at"])
            elif row["kind"] == "answered":
                same = one["answers"].get(data["reference"], [])
                if data["correct"]:
                    for given in same:
                        given["misread"] = True
                if data["correct"] or same and same[0]["observation"] != data["observation"]:
                    same = []
                # The right to answer is weighed when it is recorded, and no later record gives it.
                given = dict(data, seq=row["seq"], misread=False, void=bool(one["hold"]) and not self._entitled(one, data["by"]) or any(
                    g["void"] and (g["reference"], person(g["by"])) == (data["reference"], person(data["by"])) for g in one["told"]))
                one["answers"][data["reference"]] = [*same, given]
                one["told"].append(given)
                if one["hold"] and self._questions(one):
                    self._number(one)
            elif row["kind"] == "asked":
                for question in (q for rows in one["questions"].values() for q in rows.values()):
                    if question["number"] == data.get("question"):
                        question["asked"] = data["reference"]
                # An earlier version numbered differently. What it put was about the wording that stood then.
                if "question" not in data and one["hold"] and one["hold"]["question"]:
                    for question in self._questions(one).values():
                        question["asked"] = question["asked"] or data["reference"]
            elif row["kind"] == "resumed":
                one.update(attempt=data["attempt"], running=data, outcome=None)
            else:
                one.update(running=None, outcome=data)
        return found

    @staticmethod
    def _new():
        """`told` keeps every reading of every answer, and `left` when each person was last to go on before someone else.
        `denied` is when it was refused last, and `refused` when it was first refused or answered with a no."""
        return dict(hold=None, at=-1, denied=None, refused=None, answers={}, told=[], left={}, adoption=0,
                    questions={}, numbers=0, attempt=0, running=None, outcome=None, unusable=None, unnamed=False)

    def _take(self, one, row, seq, at):
        """The state once this hold is recorded."""
        old = one["hold"]
        if old:
            one["left"][person(old["next"])] = at
        if not old or old["adoption"] != row["adoption"]:
            one["adoption"] = seq
        one["hold"], one["unnamed"] = row, False
        if not old:
            for given in one["told"]:
                given["void"] = not self._entitled(one, given["by"])
        self._number(one)

    @staticmethod
    def _refuse(one, row, at):
        """An earlier permission does not reach past a refusal, and the earlier questions are used up."""
        denied = "denied" in (row.get("reason"), row.get("outcome"))
        if denied:
            one.update(denied=at, questions={})
        if denied or row.get("value") == "no":  # An edit can have made it a no at any time since it was issued.
            one["refused"] = min(value for value in (at, row.get("issued"), one["refused"]) if count(value))

    @staticmethod
    def _questions(one, new=None):
        """What was asked, or can be, with this wording about this version of this person, by what gave rise to it:
        the record (0), or each yes that permitted it and can fall away."""
        hold = one["hold"]
        key = json.dumps([hold["target"], person(hold["decider"]), hold["question"]], sort_keys=True)
        return one["questions"].get(key, {}) if new is None else one["questions"].setdefault(key, new)

    def _number(self, one):
        """Give a new question its number. Whatever else is recorded, one that has a number is the same question."""
        rows = self._questions(one, new={})
        gap, last = self._recorded(one)
        for cause in (0, *([] if gap else [min(row["seq"] for row in last)])):
            if cause not in rows:
                one["numbers"] += 1
                rows[cause] = dict(number=one["numbers"], asked=None)

    @staticmethod
    def _refusals(one):
        return [given for given in one["told"] if given["value"] == "no"]

    @staticmethod
    def _barred(one, by):
        """Whoever was to go on when it was refused, or later, cannot release it. Leaving at the same moment is not before."""
        return one["refused"] is not None and (
            person(by) == person(one["hold"]["next"]) or one["left"].get(person(by), -1) >= one["refused"])

    def _entitled(self, one, by):
        """Whether a yes from this person counts."""
        if self._barred(one, by):
            return False
        if one["hold"]["decider"]:
            return person(by) == person(one["hold"]["decider"])
        return all(person(given["by"]) == person(by) for given in self._refusals(one))

    @staticmethod
    def _over(one):
        return bool(one["outcome"]) and one["outcome"]["outcome"] == "done"

    def _adoption(self, db, task, key, version):
        states = self.watch._states(db)
        found, what = effects(states), (task, key)
        if in_force(what, states, found)[0] == version:
            return None
        value, ref = found[1].get(what, (None, None))
        if what in found[2] or ref and states[ref]["state"] == "edited":
            return "adoption-changed", found[2].get(what, ref)
        if ref and value is None:
            return "adoption-withdrawn", ref
        return "adoption-missing", f"{key} {version}"

    def _listed(self, db, hold, board, tasks, order):
        """What the list requires now before this work goes on. The record only says what it was at that time."""
        name, recorded = hold["task"], hold["adoption"] or dict(key=None, version=None)
        if name is None:
            return []
        if name not in tasks:
            return [("list-unavailable" if board["tasks"] is None else "state-unknown", name)]
        task, found = tasks[name], []
        wanted = {key: value for key, value in task.get("sources", {}).items() if key.startswith(DECISION)}
        if hold["adoption"] and wanted.get(recorded["key"]) != recorded["version"]:
            found.append(("adoption-outdated", f"{recorded['key']} {recorded['version']} → {wanted.get(recorded['key'])}"))
        for key, version in wanted.items():
            gap = self._adoption(db, name, key, version)
            if gap and key != recorded["key"]:
                found.append(("adoption-unrecorded", f"{key} {version}"))
            elif gap and version == recorded["version"]:
                found.append(gap)
        # The record already reserves the work and names who goes on. A decision is weighed above, for this work alone.
        observed = {key: dict(value, reviewed=True) if key in wanted and isinstance(value, dict)
                    and type(value.get("reviewed")) is bool else value for key, value in board["observed"].items()}
        task = dict(task, state="open") if task["state"] == "reserved" else task
        return [*found, *((row["reason"], row["detail"]) for row in blockers(
            task, tasks, *order, observed, task["owners"]) if row["reason"] != "outside-scope")]

    def _counted(self, one):
        """A refusal for one version also ends what was allowed before it."""
        return [row for row in one["told"] if row["value"] == "no" or not row["void"]
                and self._entitled(one, row["by"]) and row["target"] in (None, one["hold"]["target"])]

    def _refused(self, one):
        """Where the last answer that still stands for this version is a no."""
        rows = [row for same in one["answers"].values() for row in same
                if row in self._counted(one) and row["target"] in (None, one["hold"]["target"])]
        newest = max((row["at"] for row in rows), default=0)
        return "、".join(sorted({row["reference"] for row in rows if row["at"] == newest and row["value"] == "no"}))

    def _recorded(self, one):
        """What the permission lacks by the record alone, and the answers that decide it."""
        operation, rows = one["hold"]["operation"], self._counted(one)
        if not rows:
            return ("permission-missing", operation), []
        # Readings that were replaced count here too. Changing the last answer brings back no earlier one.
        newest = max(row["at"] for row in rows)
        last = [row for same in one["answers"].values() for row in same if row["at"] == newest and row in rows]
        here = self._refused(one)
        if not last:
            return ("permission-refused", here) if here else (
                "permission-missing", f"{operation}（訂正・編集の後の回答がない）"), []
        refs = "、".join(sorted({row["reference"] for row in last}))
        # Readings of one text that differ are never settled by picking one of them.
        if len({row["value"] for row in last}) > 1 or any(len(one["answers"][row["reference"]]) > 1 for row in last):
            return ("permission-conflicting", refs), []
        if last[0]["value"] == "no":
            return ("permission-refused", here) if here else ("permission-missing", f"{refs}（別の版への回答）"), last
        if any(row["at"] >= newest for row in self._refusals(one)):
            return ("permission-missing", f"{operation}（「いいえ」の後の新しい回答がない）"), last
        if one["denied"] is not None and newest <= one["denied"]:
            return ("permission-missing", f"{operation}（拒否の後の回答がない）"), last
        return None, last

    def _permission(self, db, one):
        """The same, with what became of the posts since."""
        gap, last = self._recorded(one)
        for row in last:
            if row["observation"] is not None:
                now = db.execute("SELECT current,seen FROM refs WHERE ref=?", (row["reference"],)).fetchone()
                if now["current"] is None:
                    return "permission-missing", f"{row['reference']}（削除された）"
                if (now["current"], now["seen"]) != (row["version"], row["observation"]):
                    return "permission-changed", row["reference"]
        return gap

    def _missing(self, db, one):
        if one["unusable"]:
            return [("record-unusable", one["unusable"])]
        wanted = one["hold"]["adoption"]
        found = wanted and self._adoption(db, one["hold"]["task"], **wanted), self._permission(db, one)
        return [gap for gap in found if gap]

    def _declined(self, one):
        """Whether the last word on this version was a no, even if that was edited or removed since.
        One that was recorded wrongly and corrected was never said."""
        said = [row["at"] for row in self._refusals(one) if not row["misread"] and row["target"] in (None, one["hold"]["target"])]
        return bool(said) and not any(row["value"] == "yes" and row["at"] > max(said) for row in self._counted(one))

    def _conflict(self, one, refused):
        """While the permission is missing, a decider whose yes would not count is not asked."""
        decider = one["hold"]["decider"]
        return [("decider-conflict", decider)] if refused and decider and not self._entitled(one, decider) else []

    def _question(self, one, found):
        """The one that is open: about the permission that fell away last, or while it stands, what the record asks."""
        rows = list(self._questions(one).values())
        return rows[-1 if found & (ANSWERED | {"permission-missing"}) else 0] if rows and one["hold"]["question"] else None

    def _due(self, one, found):
        """What to do about the question, given every reason to wait: `ask`, `clarify` or nothing.

        Only a question about this version that nobody refused and that was not put yet is asked.
        After a no, nobody is asked until a later yes was recorded."""
        if found & OUTDATED:
            return "clarify"
        if found & ANSWERED or not found & OPEN or self._declined(one):
            return None
        question = self._question(one, found)
        if not question:
            return "clarify"
        # Any of them told the person about an adoption that is missing.
        rows = [question] if "permission-missing" in found else self._questions(one).values()
        return None if any(row["asked"] for row in rows) else "ask"

    def _dropped(self, db, one, row):
        """What an earlier record required and this one leaves out. A new version changes nothing about it."""
        old = one["hold"]
        if not old:
            return []
        found = [] if set(old["requires"]) <= set(row["requires"]) else ["requires"]
        # In the same order too. Otherwise what has to come first is skipped.
        found += [] if [step for step in row["steps"] if step in old["steps"]] == old["steps"] else ["steps"]
        found += [k for k in ("task", "decider") if old[k] and (not row[k] or k == "task" and row[k] != old[k])]
        if old["adoption"] and old["adoption"] != row["adoption"]:
            # Another version is fine, but not going back to one adopted before this one was required.
            new, states = row["adoption"], self.watch._states(db)
            if not new or new["key"] != old["adoption"]["key"]:
                found.append("adoption")
            else:
                version, receipt = in_force((row["task"], new["key"]), states, effects(states))
                if version == new["version"] and receipt < one["adoption"]:
                    found.append("adoption")
        return found

    def _known_work(self, known):
        """While a hold does not say which work it is about, no work can be said to be free."""
        unnamed = sorted(name for name, one in known.items() if one["unnamed"] and not self._over(one))
        require(not unnamed, f"{'、'.join(unnamed)}: record-unusable。対象の作業が分からないため、全作業を保留する。"
                             f"{RESUME['record-unusable']}")

    def hold(self, row):
        """Record one operation on one version. What is already decided is not asked again."""
        check_hold(row)
        require(row["reason"] != "denied" or "refusal" in row, "missing: refusal (an identifier of this refusal)")
        with transaction(self.path) as db:
            known = self._load(db)
            one = known.get(row["operation"]) or self._new()
            require(not self._over(one), "already done. Name another operation")
            if "refusal" in row:  # Sent again it changes nothing. A new refusal has a name that was not used.
                sent = [data for data in (saved(r["data"]) for r in db.execute(
                    "SELECT data FROM log WHERE kind='held' AND ref=?", (row["operation"],)))
                    if data and data.get("refusal") == row["refusal"]]
                if sent:
                    require(row in sent, "refusal: already recorded with other contents. Name the new refusal")
                    return self._missing(db, one)
            if one["hold"] == row and self._questions(one):
                return self._missing(db, one)
            require(not (one["unusable"] and one["hold"]), f"{one['unusable']}: saved by an earlier version and cannot be used")
            require(not one["running"], "resumed: settle that attempt first")
            if row["task"] is not None:
                self._known_work(known)
            require(row["task"] is None or all(
                name == row["operation"] or not other["hold"] or other["hold"]["task"] != row["task"] or self._over(other)
                for name, other in known.items()), f"{row['task']}: held for another operation. Give each its own task")
            dropped = self._dropped(db, one, row)
            require(not dropped, f"{'、'.join(dropped)}: required before and cannot be dropped or reordered")
            after, at = deepcopy(one), self.watch.clock()
            self._refuse(after, row, at)
            self._take(after, row, 0, at)
            require(not self._barred(after, row["decider"]),
                    f"refused: {row['decider']} was to go on and cannot release it. Name another decider")
            missing = self._missing(db, after)
            require(row["reason"] != "decision" or row["question"]
                    or not any(reason.endswith("-missing") for reason, _ in missing),
                    f"missing: decider、question ({'、'.join(reason for reason, _ in missing)})")
            self.watch._log(db, "held", row["operation"], row)
            return self._missing(db, self._load(db)[row["operation"]])

    def answer(self, row):
        """Record an answer that the host checked. False for a repeat. It can come before the hold."""
        check_answer(row)
        bare = {k: row[k] for k in ANSWER}
        with transaction(self.path) as db:
            state, known = self.watch._states(db).get(row["reference"]), self._load(db)
            if state:
                now = db.execute("SELECT * FROM refs WHERE ref=?", (row["reference"],)).fetchone()
                require(now["current"] and (now["current"], now["seen"]) == (row["version"], row["observation"]),
                        "changed since it was read")
                require(row["issued"] in (None, state["issued"]), "issued: differs from the original")
                bare["issued"] = state["issued"]
                # An edit does not make a yes newer, but it can be when the no was given.
                at = max(state["issued"], now["updated"]) if row["value"] == "no" else state["issued"]
            else:
                require("://" not in row["reference"], "not an entry of a watched Issue")
                require(row["version"] is None and row["observation"] is None and count(row["issued"])
                        and row["issued"] <= self.watch.clock(), "expected only when it was given")
                require(all(given["issued"] == row["issued"] for one in known.values() for given in one["told"]
                            if given["reference"] == row["reference"]),
                        "issued: differs from before. A new answer needs its own reference")
                at = row["issued"]
            one, correct = known.get(row["operation"]) or self._new(), row.get("correct", False)
            told = [(dict({k: given[k] for k in ANSWER}, by=person(given["by"])), given["correct"]) for given in one["told"]]
            again = dict(bare, by=person(bare["by"]))
            # A correction counts once too, so sending an old one again cannot undo a later one.
            if (again, True) in told or not correct and (again, False) in told:
                return False
            if correct:
                same = one["answers"].get(row["reference"])
                require(same, "nothing to correct")
                # It would not count, because only a later yes lifts a no. Taking a permission back is always recorded.
                require(row["value"] == "no" or all(given["value"] == "yes" for given in same),
                        "a correction does not lift a refusal. Record the later yes with its own reference")
            self.watch._log(db, "answered", row["operation"], dict(bare, correct=correct, at=at))
        return True

    def asked(self, operation, number, reference):
        """The question with this number was put to the person. Until then it stays in `ask`."""
        require(text(reference), "expected where it was asked")
        with transaction(self.path) as db:
            one = self._load(db).get(operation)
            question = one and one["hold"] and not one["running"] and not self._over(one) and self._question(
                one, {reason for reason, _ in self._missing(db, one)})
            # A note that comes late or twice is not about the question that is open now.
            require(question and number == question["number"], "not the question to ask now")
            if not question["asked"]:
                self.watch._log(db, "asked", operation, dict(question=number, reference=reference))

    def settle(self, operation, attempt, outcome, detail):
        """How a resumed operation ended. `stopped` means checked: nothing is running and it can be resumed."""
        require(outcome in OUTCOMES and text(detail), "expected an outcome and its grounds")
        data = dict(attempt=attempt, outcome=outcome, detail=detail)
        with transaction(self.path) as db:
            one = self._load(db).get(operation)
            require(one and type(attempt) is int and attempt == one["attempt"] > 0, "not the last attempt")
            if one["outcome"]:
                require(one["outcome"]["outcome"] == outcome, "already settled")
                return
            self.watch._log(db, "settled", operation, data)

    def _unread(self, db, since):
        """A withdrawal can be in any watched Issue, so one that was not read holds the operation back."""
        checked = dict(db.execute("SELECT url,checked FROM sources").fetchall())
        return [("source-unread", url) for url in sorted(self.watch.sources) if checked.get(url, -1) < since]

    def _unmatched(self, db, one, read):
        """Posts that nobody has compared with this operation yet, with the observation to name in `read`.

        That `Watch` handled a post does not show whether it answers this. Only an answer recorded
        from it does, or that it is older than the last answer, which it could not change."""
        told = {(row["reference"], row["observation"]) for row in one["told"]}
        last = max((row["at"] for row in self._counted(one)), default=0)
        # Of a post that was skipped by the first read and removed later, the author is not known.
        authors = {ref: state.get("author") for ref, state in self.watch._states(db).items()}
        return {row["ref"]: row["seen"] for row in db.execute("SELECT * FROM refs WHERE seen>0 ORDER BY ref")
                if (authors[row["ref"]] is None or authors[row["ref"]].casefold() in self.watch.authors)
                and read.get(row["ref"]) != row["seen"]
                and (row["current"] is not None and row["handled"] != row["seen"]
                     or (row["ref"], row["seen"]) not in told and row["updated"] >= last)}

    @staticmethod
    def _progress(hold, facts):
        """The first step that is left, None if all are done, or a reason."""
        done = [facts["steps"].get(step) for step in hold["steps"]]
        if any(type(value) is not bool for value in done) or done != sorted(done, reverse=True):
            return None, ("step-unknown", "、".join(s for s, value in zip(hold["steps"], done) if value is not True))
        return next((s for s, value in zip(hold["steps"], done) if not value), None), None

    @staticmethod
    def _checks(hold, facts):
        found = []
        for name in hold["requires"]:
            row = facts["checks"].get(name)
            if not isinstance(row, dict) or type(row.get("passed")) is not bool or not isinstance(row.get("target"), dict):
                found.append(("check-unavailable", name))
            elif row["target"] != hold["target"]:
                found.append(("check-outdated", name))
            elif not row["passed"]:
                found.append(("check-failed", name))
            elif name == REVIEW:
                known = row.get("contributors")
                if not (named(row.get("by")) and isinstance(known, list) and known and all(map(named, known))):
                    found.append(("check-unavailable", name))
                elif person(row["by"]) in map(person, known):
                    found.append(("review-not-independent", row["by"]))
        return found

    def resume(self, facts, board, *, since):
        """Hand back each operation that nothing holds any more, once. The host calls this on every patrol.

        `facts` is what the host read after `since`, by operation, with the version that the steps were
        done on. `board` is the list as it was read then too.
        `ask` is what is left to put to a person, and `clarify` what `next` has to put in order first."""
        require(isinstance(facts, dict) and count(since) and since <= self.watch.clock(), "expected facts and when the reading began")
        tasks = validate(board)
        order = prerequisites(tasks)
        result = dict(resumed=[], ask=[], clarify=[], waiting={}, stop_check=[], done=[])
        with transaction(self.path) as db:
            for operation, one in self._load(db).items():
                hold = one["hold"]
                if not hold or self._over(one):
                    continue
                fact = facts.get(operation)
                step, waits, posts = None, [], {}
                if one["unusable"]:  # What it holds is not known, so nothing is compared with it.
                    waits, fact = self._missing(db, one), None
                elif not (isinstance(fact, dict) and fact.keys() == FACTS
                        and all(isinstance(fact[k], dict) for k in FACTS)):
                    waits, fact = [("facts-unavailable", operation)], None
                elif since <= one["at"]:  # It can lack what was done until then. The same moment tells nothing.
                    waits, fact = [("facts-outdated", operation)], None
                else:
                    step, unknown = self._progress(hold, fact)
                    if fact["target"] != hold["target"]:  # Whatever the steps are, the record is about another version.
                        waits = [("target-changed" if step or unknown else "done-elsewhere",
                                  json.dumps(fact["target"], ensure_ascii=False))]
                    if unknown:
                        waits.append(unknown)
                    elif step is None and not waits:  # By this attempt or by anyone else, such as the person who was asked.
                        self.watch._log(db, "settled", operation, dict(
                            attempt=one["attempt"], outcome="done", detail="全工程が実行済み", target=fact["target"]))
                        result["done"].append(dict(operation=operation, target=fact["target"]))
                        continue
                if one["running"]:
                    missing = self._missing(db, one)
                    if missing:
                        result["stop_check"].append(dict(operation=operation, attempt=one["attempt"],
                                                         reasons=[reason for reason, _ in missing]))
                    waits = [("result-unknown", f"{one['running']['step']}（{one['attempt']}回目）"),
                             *(w for w in waits if w[0] in ("done-elsewhere", "record-unusable"))]
                elif not one["unusable"]:
                    # The record is compared with what holds now here, and nowhere else.
                    refused, unread = self._permission(db, one), self._unread(db, since)
                    if fact:
                        posts = self._unmatched(db, one, fact["read"])
                    waits = [*self._listed(db, hold, board, tasks, order), *([refused] if refused else []),
                             *self._conflict(one, refused),
                             *waits, *(self._checks(hold, fact) if fact and step else []), *unread,
                             *(("post-unread", ref) for ref in posts)]
                    found = {reason for reason, _ in waits}
                    # What was not read yet can hold the answer, so nobody is asked before that.
                    due = self._due(one, found) if fact and not unread and not posts else None
                    if due == "clarify":
                        result["clarify"].append(dict(operation=operation, next=hold["next"], grounds=hold["grounds"]))
                    elif due:
                        result["ask"].append(dict({k: hold[k] for k in (
                            "operation", "target", "decider", "question", "grounds", "release", "next")}, number=self._question(one, found)["number"]))
                if waits:
                    asked = [row["asked"] for row in self._questions(one).values() if row["asked"]]
                    result["waiting"][operation] = dict(
                        next=hold["next"], asked=asked[-1] if asked else None, denied=one["denied"], posts=posts, reasons=[
                        dict(reason=reason, detail=detail, resume=RESUME[reason]) for reason, detail in waits])
                    continue
                data = dict(attempt=one["attempt"] + 1, step=step, target=hold["target"], next=hold["next"])
                self.watch._log(db, "resumed", operation, data)
                result["resumed"].append(dict(data, operation=operation))
        return result

    def _standing(self, db):
        """Each question that a person still has to answer, as far as the record tells, put to them or not.

        `unclear` is why that cannot be told for an operation. Nothing else about it is given then.
        The list and the present version of the target are not in the record. Only `resume` compares them."""
        # A post that was compared or removed is no answer that is still to be recorded.
        read = {row["ref"]: row["seen"] for row in db.execute("SELECT * FROM refs")
                if row["current"] is None or row["handled"] == row["seen"]}
        for operation, one in self._load(db).items():
            hold = one["hold"]
            if not hold or self._over(one):
                continue
            if one["unusable"]:
                yield dict(operation=operation, unclear="record-unusable")
                continue
            if one["running"]:
                continue
            found = {reason for reason, _ in (*self._missing(db, one), *self._conflict(one, self._permission(db, one)))}
            for rows in one["questions"].values():
                for question in rows.values():
                    question["asked"] = None  # Only in this copy. One that was put still waits for its answer.
            if self._due(one, found) != "ask":
                continue
            if self._unmatched(db, one, read):
                yield dict(operation=operation, unclear="post-unread")
                continue
            yield dict({k: hold[k] for k in ("operation", "target", "decider", "question", "grounds", "release")},
                       number=self._question(one, found)["number"], unclear=None)

    def view(self, board):
        """The list from `Watch.view` with only the held work taken. What needs it waits by the usual rules.
        It stays taken until it is done, because `resumed` has already handed it to a worker.

        `unrecorded` is work that waits for a decision which nobody made into a question."""
        board, tasks = deepcopy(board), validate(board)
        with transaction(self.path) as db:
            loaded = self._load(db)
            self._known_work(loaded)
            known = [one for one in loaded.values() if one["hold"] and not self._over(one)]
        held = {one["hold"]["task"]: one["hold"]["operation"] for one in known if one["hold"]["task"]}
        asked = {(one["hold"]["task"], *one["hold"]["adoption"].values()) for one in known if one["hold"]["adoption"]}
        unrecorded = [dict(task=name, decision=key) for name, task in tasks.items() if task["state"] == "open"
                      for key, version in task.get("sources", {}).items()
                      if key.startswith(DECISION) and (name, key, version) not in asked
                      and isinstance(board["observed"].get(key), dict) and board["observed"][key].get("reviewed") is False]
        behind = followers(tasks)
        for task in board["tasks"] or []:
            if task["id"] in held and task["state"] == "open":
                task["state"] = "reserved"
        return dict(board=board, unrecorded=unrecorded, held={
            name: dict(operation=operation, followers=behind.get(name, [])) for name, operation in held.items()})


def standing(path):
    """The questions of a record that is only read, and when all of its Issues had been read. None if one never was.

    Between them comes the latest time in the record. A clock behind it cannot tell how old the reading is."""
    path = Path(path).resolve()
    with path.open("rb") as stream:
        wal = 2 in stream.read(20)[18:]  # Either the write or the read version.
    # Even a read-only connection leaves two new files beside a closed WAL record.
    require(not wal or all(os.path.exists(f"{path}-{name}") for name in ("wal", "shm")),
            "closed WAL record is not supported")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3,
                                 isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        kept = db.execute("SELECT * FROM settings").fetchone()
        require(kept, "not a record of instructions")
        watch = object.__new__(Watch)  # Opening it the usual way writes to the record.
        watch.path, watch.authors = path, set(json.loads(kept["authors"]))
        checked = dict(db.execute("SELECT url,checked FROM sources").fetchall())
        read = [checked.get(url) for url in json.loads(kept["sources"])]
        latest = db.execute("SELECT max(at) FROM (SELECT at FROM log UNION ALL SELECT checked FROM sources)").fetchone()[0]
        return None if None in read or not read else min(read), latest, list(Pending(watch)._standing(db))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path, help="record of instruction_watch.py")
    parser.add_argument("--source", action="append", required=True, help="Issue URL")
    parser.add_argument("--author", action="append", required=True, help="account that can issue instructions")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--since", type=instant, help="with --resume: when the host began to read, before the patrol")
    only = parser.add_mutually_exclusive_group(required=True)
    only.add_argument("--hold", type=Path, help="operation to hold")
    only.add_argument("--answer", type=Path, help="answer that the host checked against its original")
    only.add_argument("--asked", nargs=3, metavar=("OPERATION", "NUMBER", "REFERENCE"), help="the question was put to the person")
    only.add_argument("--resume", type=Path, nargs=2, metavar=("FACTS", "BOARD"),
                      help="current facts by operation, and the work list")
    only.add_argument("--settle", nargs=4, metavar=("OPERATION", "ATTEMPT", "OUTCOME", "DETAIL"),
                      help=f"how a resumed operation ended: {', '.join(OUTCOMES)}")
    only.add_argument("--view", type=Path, help="work list from instruction_watch.py --view")
    args = parser.parse_args()
    try:
        require(ROOT not in args.record.resolve().parents, "keep the record outside the checkout")
        pending = Pending(Watch(args.record, args.source, args.author, mode=args.mode))
        if args.hold:
            result = dict(missing=[reason for reason, _ in pending.hold(read(args.hold))])
        elif args.answer:
            result = dict(recorded=pending.answer(read(args.answer)))
        elif args.asked:
            operation, number, reference = args.asked
            result = dict(asked=pending.asked(operation, int(number), reference) or operation)
        elif args.settle:
            operation, attempt, outcome, detail = args.settle
            result = dict(settled=pending.settle(operation, int(attempt), outcome, detail) or operation)
        elif args.view:
            result = pending.view(read(args.view))
        else:
            require(args.since is not None, "--resume needs --since")
            result = pending.resume(*map(read, args.resume), since=args.since)
    except INVALID as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
