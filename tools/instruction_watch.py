"""Carry confirmed Issue instructions into the next selection. No approval, reservation, launch or posting."""
import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import local

from design_views import ROOT, read, require
from next_work import prerequisites, select, validate
from process_plan import identifiers, text

sys.path.insert(0, str(ROOT / "unharness"))
from allowance import count
from issue_feed import pickup
from runtime import now_ms, transaction

SOURCE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/issues/([1-9][0-9]*)")
# An instruction can lift a pending decision. Checks and independent reviews use other keys.
DECISION = "decision:"
MODES = ("trial", "live")
# What moves the state of a reference.
EVENTS = ("noticed", "removed", "received", "dismissed", "conflicted")
# Covers a patrol or two at the same moment. A change that keeps coming can wait for the next patrol.
ATTEMPTS = 3
UNKNOWN = "不明"
NO_INSTRUCTION = "なし"
# Date, time with seconds and its fraction, then Z or an offset in hours and minutes.
EXACT = re.compile(r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})[Tt ](?:[0-9]{2}:[0-9]{2}:[0-9]{2}|[0-9]{6})"
                   r"(?:[.,]([0-9]+))?(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)")
INVALID = (KeyError, TypeError, ValueError, OSError, AttributeError, RecursionError,
           subprocess.SubprocessError)
RESUME = {
    "done": "再開なし",
    "reserved": "予約中の試行の受領か停止を照合した後",
    "state-unknown": "作業の状態を取得できた後",
    "outside-scope": "担当の枠が空いた後",
    "dependency": "前提の完了後",
    "dependency-unknown": "前提の状態を確認できた後",
    "feature-unplanned": "前提の機能の作業を一覧に加えた後",
    "feature-unavailable": "機能の正本を取得できた後",
    "source-unreviewed": "上流の審査か採否の受領後",
    "source-changed": "現行の版と照合し直した後",
    "source-unavailable": "上流を取得できた後",
    "no-free-worker": "担当の枠が空いた後",
    "conflicting": "食い違う照合結果を照合し直した後、または同じ作業への後の指示を受領した後",
    "unsettled": "次の巡回",
    "outdated": "作業一覧と着手状況を読み直して、次の巡回",
}
STOPPED = {"unsettled": "選定中に指示の変更が続いた", "outdated": "読み始めた後に、別の選定が先に完了した"}
READOPT = "台帳で受領か停止を照合した後。停止した場合は、採用の受領も改めて必要"


def instant(value):
    """Milliseconds since the epoch, rounded down, for times of any precision."""
    result = datetime.fromisoformat(value)
    require(result.tzinfo is not None, "missing timezone")
    return (result - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


def floor_instant(value):
    """The millisecond a time lies in, and whether it is later than the start of that millisecond.

    fromisoformat alone drops digits and reads a fraction of a minute or of an offset as something else."""
    found = EXACT.fullmatch(value)
    require(found, "uncertain time")
    return instant(value), bool((found[1] or "")[3:].strip("0"))


def exact_instant(value):
    """For telling which Issue text is newer. Only a form whose milliseconds are certain is taken."""
    at, finer = floor_instant(value)
    require(not finer, "not an exact millisecond")
    return at


def github(url):
    """Read one Issue and every comment page. A failed page fails the whole read."""
    repo, number = SOURCE.fullmatch(url).groups()
    path = f"repos/{repo}/issues/{number}"

    def api(*args):
        return json.loads(subprocess.run(["gh", "api", *args], check=True, capture_output=True,
                                         timeout=120).stdout)

    issue = api(path)
    pages = api("--paginate", "--slurp", path + "/comments?per_page=100")
    return issue, [row for page in pages for row in page]


def entries(url, issue, comments):
    """Reuse the feed's binding and version checks, and refuse a list that is not complete."""
    versions = pickup(url, issue, comments)["unread"]
    rows = {url: issue, **{f"{url}#issuecomment-{row['id']}": row for row in comments}}
    require(rows.keys() == versions.keys() and issue["comments"] == len(rows) - 1, "incomplete comment list")
    return {ref: dict(reference=ref, version=versions[ref], author=row["user"]["login"],
                      issued=exact_instant(row["created_at"]),
                      updated=exact_instant(row.get("updated_at") or row["created_at"]),
                      body=row.get("body") or "") for ref, row in rows.items()}


def position(row):
    """When the instruction was issued. An edit to an old comment does not outrank a newer one."""
    return row["issued"], int((re.search(r"#issuecomment-(\d+)$", row["ref"]) or (0, 0))[1])


def named(change):
    """Every priority and decision that an answer speaks for."""
    return {*((task, None) for task in change.get("priority", ())),
            *((task, key) for key, value in change.get("adopts", {}).items()
              for task in [*value["tasks"], *value["withdraw"]])}


def answer(order):
    """The host's answer in one form, so that two of them can be compared."""
    if "dismiss" in order:
        return {"dismiss": order["dismiss"]}
    adopts = {}
    for key, value in order["adopts"].items():
        tasks, withdraw = value["tasks"], value.get("withdraw", [])
        if value["version"] is None:
            tasks, withdraw = [], [*tasks, *withdraw]
        adopts[key] = dict(version=value["version"] if tasks else None, tasks=sorted(tasks), withdraw=sorted(withdraw))
    return dict(scope=order["scope"], priority=order["priority"], adopts=adopts)


def check_order(order, item, tasks, old, numbers, adopted=()):
    """The host names the reference, the tasks and the scope. Nothing is taken from the text.

    `numbers` are the observations of the present text. Work named by the receipt in force, `old`,
    can be stated again after it left the list. A decision in `adopted`, by any answer, can be
    withdrawn then too, because the work can come back."""
    bound = ("reference", "version", "observation")
    require(isinstance(order, dict) and type(order["observation"]) is int, "expected an answer to one observation")
    require(item["current"] == item["version"] and order["observation"] >= numbers[0], "changed since it was read")
    require([order[k] for k in bound[:2]] == [item[k] for k in bound[:2]] and order["observation"] in numbers,
            "confirmation is for another reference, version or observation")
    if "dismiss" in order:
        require(order.keys() == {*bound, "dismiss"} and text(order["dismiss"]), "dismissal")
        return
    require(order.keys() == {*bound, "scope", "priority", "adopts"} and text(order["scope"]),
            "expected scope, priority and adopts")
    old = old or {}
    before, withdrawn = named(old), set()
    for key, value in order["adopts"].items():
        require(key.startswith(DECISION), f"{key}: not a pending decision")
        require({"version", "tasks"} <= value.keys() <= {"version", "tasks", "withdraw"},
                f"{key}: expected version, tasks and withdraw")
        lists = value["tasks"], value.get("withdraw", [])
        for names, label in zip(lists, ("tasks", "withdraw")):
            identifiers(names, f"{key} {label}")  # Before they are joined, which would split a text into tasks.
        both = [*lists[0], *lists[1]]
        identifiers(both, f"{key} tasks and withdraw")
        require(both, f"{key}: expected at least one task")
        # A version is checked below against each task that it adopts.
        require(value["version"] is None or value["tasks"], f"{key}: a version without a task to adopt")
        for task in both:
            withdraws = value["version"] is None or task not in value["tasks"]
            known = (task, key) in before or withdraws and (task, key) in adopted
            require(task in tasks or known, f"{task}: unknown task")
            wanted = tasks.get(task, {}).get("sources", {}).get(key)
            if withdraws:
                require(wanted or known, f"{task}: not waiting for this decision")
                withdrawn.add(task)
                continue
            if wanted is None and task in old.get("adopts", {}).get(key, {"tasks": []})["tasks"]:
                wanted = old["adopts"][key]["version"]
            require(wanted and value["version"] == wanted, f"{task}: not waiting for this version")
    for key, value in order["priority"].items():
        # Refusing the priority of withdrawn work would refuse the withdrawal with it.
        require(key in tasks or (key, None) in before or key in withdrawn, f"{key}: unknown task")
        require(type(value) is int and value >= 0, f"{key}: invalid priority")


def follow(states, row):
    """Carry one row of the log into what is known of its reference.

    `numbers` are the observations of the present text, and `told` the answers recorded for it, each
    with the observation from which the same answer says something new. `adopted` is what any recorded
    answer has adopted. It outlasts the conflict and the text."""
    kind, data = row["kind"], row["data"]
    one = dict(states.get(row["ref"]) or dict(ref=row["ref"], change=None, receipt=None, answers=[], past=set(),
                                              adopted=set()))
    if kind in ("received", "conflicted"):
        one["adopted"] = one["adopted"] | {
            (task, key) for given in data.get("answers", [data])
            for key, value in given.get("adopts", {}).items() for task in value["tasks"]}
    if kind in ("noticed", "removed"):
        one.update(data or {}, state="edited" if kind == "noticed" else "removed", numbers=[row["seq"]], told=[])
    elif kind == "conflicted":
        one.update(state="conflicting", answers=data["answers"], numbers=[*one["numbers"], row["seq"]],
                   told=[*one["told"], *((a, row["seq"]) for a in data["answers"])])
    else:
        last = {k: data[k] for k in ("dismiss", "scope", "priority", "adopts") if k in data}
        one.update(state=None, answers=[], last=last, told=[*one["told"], (last, data["observation"] + 1)])
        if kind == "received":
            one.update(change=one["last"], receipt=row["seq"], past=one["past"] | {
                (task, key, value["version"]) for key, value in data["adopts"].items() for task in value["tasks"]})
    states[row["ref"]] = one


def effects(states):
    """Replay in the order issued, so a late or repeated notice cannot restore an older order.

    `held` is what conflicting answers speak for, until a later instruction speaks for it."""
    priority, adopts, held = {}, {}, {}
    for one in sorted((v for v in states.values() if v["change"] or v["answers"]), key=position):
        ref, change = one["ref"], one["change"] or {"priority": {}, "adopts": {}}
        priority.update({task: (value, ref) for task, value in change["priority"].items()})
        for key, value in change["adopts"].items():
            adopts.update({(task, key): (value["version"], ref) for task in value["tasks"]})
            adopts.update({(task, key): (None, ref) for task in value["withdraw"]})
        for what in named(change):
            held.pop(what, None)
        held.update({what: ref for data in one["answers"] for what in named(data)})
    return priority, adopts, held


def in_force(what, states, found):
    """The value and the receipt that now speak for this, or nothing while the latest observation is unchecked."""
    priority, adopts, held = found
    value, ref = (priority.get(what[0]) if what[1] is None else adopts.get(what)) or (None, None)
    return (value, states[ref]["receipt"]) if ref and not states[ref]["state"] and what not in held else (None, None)


def owner(task, states, found, listed):
    """The one receipt that the task goes by, or None if no instruction speaks for it.

    `listed` is the decisions each task waited for at that time. One it no longer waits for shows nothing."""
    priority, adopts, held = found
    if task not in priority and not any(name == task for name, _ in {*adopts, *held}):
        return None
    if task not in listed or any(name == task for name, _ in held):
        return UNKNOWN
    waits = listed[task]
    basis = [in_force((task, key), states, found) for key in waits] or [in_force((task, None), states, found)]
    receipts = {receipt for _, receipt in basis}
    agreed = not waits or [version for version, _ in basis] == list(waits.values())
    return receipts.pop() if agreed and len(receipts) == 1 and None not in receipts else UNKNOWN


def applied(row, states, found, data):
    """Whether everything of a receipt that still stands for unfinished work is in this selection."""
    if states[row["ref"]]["receipt"] != row["seq"] or states[row["ref"]]["state"]:
        return False
    (priority, adopts, held), plan = found, data["after"]
    standing = [w for w in named(row["data"]) if w[0] in data["consider"] and w not in held
                and (priority[w[0]] if w[1] is None else adopts[w])[1] == row["ref"]]
    return bool(standing) and all(
        plan["priority"][task] == priority[task][0] if key is None else adopts[task, key][0] is None
        or task not in plan["decisions"].get(key, {"missing": []})["missing"]
        and all(r["detail"] != key for r in plan["held"].get(task, [])) for task, key in standing)


def followers(tasks):
    """Unfinished work that each task holds up, directly or further on."""
    needs, _ = prerequisites(tasks)
    result = {}
    for key in tasks:
        found, pending = set(), [key]
        while pending:
            current = pending.pop()
            for other, parents in needs.items():
                if current in parents and other not in found and tasks[other]["state"] != "done":
                    found.add(other)
                    pending.append(other)
        result[key] = sorted(found - {key})
    return result


class Watch:
    """One file per project, owned by the host. Comment text is data until the host confirms it.

    Observation: each change or removal seen gets a new number, even if an earlier text comes back.
    Receipt: the host's confirmation of one observation. At most one per observation. A different
    answer to the same text never replaces it. All are recorded and the host is asked again.
    Effect: priorities and decisions, replayed from the receipts.
    Turn: `begin()` before reading the work list and the running work, and pass the number on. A
    selection is recorded only if it began after the last recorded one had read its input."""
    def __init__(self, path, sources, authors, *, mode, since=None, clock=now_ms):
        require(sources and all(SOURCE.fullmatch(url) for url in sources), "expected pinned Issues")
        require(authors and all(map(text, authors)), "expected the authors who can issue instructions")
        require(mode in MODES, "expected trial or live")
        self.path, self.sources, self.clock = path, list(sources), clock
        self.authors, self.since = {a.casefold() for a in authors}, since
        self._auth_ctx = local()
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                mode TEXT, sources TEXT, authors TEXT)""")
            db.execute("INSERT OR IGNORE INTO settings VALUES(1,?,'[]','[]')", (mode,))
            kept = db.execute("SELECT * FROM settings").fetchone()
            require(kept["mode"] == mode, "keep trial and live records apart")
            # Leaving one out would keep its instructions in force with no one reading them.
            known = {k: set(json.loads(kept[k])) for k in ("sources", "authors")}
            left = sorted(known["sources"] - set(sources) | known["authors"] - self.authors)
            require(not left, f"{'、'.join(left)}: already in this record. Name it, or start another record")
            db.execute("UPDATE settings SET sources=?, authors=?",
                       (json.dumps(sorted({*sources})), json.dumps(sorted(self.authors))))
            # `last` is the latest number given out. `loaded` is when the last recorded selection had its input.
            db.execute("""CREATE TABLE IF NOT EXISTS turns(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                last INTEGER, loaded INTEGER)""")
            db.execute("INSERT OR IGNORE INTO turns VALUES(1,0,0)")
            # `checked` moves only with a complete read.
            db.execute("CREATE TABLE IF NOT EXISTS sources(url TEXT PRIMARY KEY, checked INTEGER)")
            # `seen` is the latest observation and `handled` the one that the host handled.
            db.execute("""CREATE TABLE IF NOT EXISTS refs(ref TEXT PRIMARY KEY, url TEXT, current TEXT,
                updated INTEGER, seen INTEGER, handled INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS log(seq INTEGER PRIMARY KEY, at INTEGER, kind TEXT,
                ref TEXT, data TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS log_kind_ref ON log(kind, ref)")

    def begin(self):
        """Take a number before reading the work list and the running work. Input read earlier cannot be told apart."""
        with transaction(self.path) as db:
            db.execute("UPDATE turns SET last=last+1")
            return db.execute("SELECT last FROM turns").fetchone()[0]

    def _loaded(self, begun):
        """The number at which the input of this turn was at hand."""
        loaded = self.begin()
        require(type(begun) is int and 0 < begun < loaded, "expected a number from begin()")
        return loaded

    def _outdated(self, db, begun):
        """Another selection may have read later input than this turn. Its result must not be replaced."""
        return begun < db.execute("SELECT loaded FROM turns").fetchone()[0]

    def _log(self, db, kind, ref, data=None):
        last = db.execute("SELECT max(at) FROM log WHERE kind!='authorized'").fetchone()[0] or 0
        return db.execute("INSERT INTO log(at,kind,ref,data) VALUES(?,?,?,?)",
                          (max(last, self.clock()), kind, ref, json.dumps(data, ensure_ascii=False))).lastrowid

    def _sweep(self, url, issue, comments):
        items = entries(url, issue, comments)
        with transaction(self.path) as db:
            known = {r["ref"]: r for r in db.execute("SELECT * FROM refs WHERE url=?", (url,))}
            mark = db.execute("SELECT * FROM sources WHERE url=?", (url,)).fetchone()
            require(all(ref not in known or item["updated"] >= known[ref]["updated"]
                        for ref, item in items.items()), "older than the last read")
            skipped = 0
            for ref, item in items.items():
                old = known.get(ref)
                if old and old["current"] == item["version"]:
                    item["observation"] = old["seen"]
                    # The same text can have been saved again. A copy from before that is an old one.
                    db.execute("UPDATE refs SET updated=? WHERE ref=?", (item["updated"], ref))
                    continue
                # Only the first read can start from a given time. Later gaps always surface.
                skip = not mark and self.since is not None and item["updated"] < self.since
                skipped += skip
                item["observation"] = 0 if skip else self._log(
                    db, "noticed", ref, {k: item[k] for k in ("version", "issued", "author")})
                db.execute("""INSERT INTO refs VALUES(?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE
                    SET current=excluded.current, updated=excluded.updated, seen=excluded.seen""",
                           (ref, url, item["version"], item["updated"], item["observation"], 0 if skip else None))
            for ref in known.keys() - items.keys():
                if known[ref]["current"] is not None:
                    db.execute("UPDATE refs SET current=NULL, seen=? WHERE ref=?", (self._log(db, "removed", ref), ref))
            if not mark:
                self._log(db, "baseline", url, {"since": self.since, "skipped": skipped})
            db.execute("INSERT OR REPLACE INTO sources VALUES(?,?)", (url, self.clock()))
        return items

    def _list(self, db, tasks):
        """Keep the decisions that each task waits for, so a report does not follow later changes of the list."""
        waits = {name: {k: v for k, v in task.get("sources", {}).items() if k.startswith(DECISION)}
                 for name, task in tasks.items()}
        last = db.execute("SELECT data FROM log WHERE kind='listed' ORDER BY seq DESC LIMIT 1").fetchone()
        if not last or json.loads(last[0]) != waits:
            self._log(db, "listed", None, waits)

    def _receive(self, item, order, tasks):
        """Return 'received' or 'dismissed' when recorded, or None for a repeat or conflict."""
        ref = item["reference"]
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM refs WHERE ref=?", (ref,)).fetchone()
            states, seen = self._states(db), row["seen"]
            known = states.get(ref)
            require(known, "skipped by the first read")
            change = known["change"]
            adopted = set().union(*(one["adopted"] for one in states.values()))
            check_order(order, dict(item, current=row["current"]), tasks, change, known["numbers"], adopted)
            new = answer(order)
            if any(new == old and order["observation"] < until for old, until in known["told"]):
                return None
            # A conflict moves the number but not the text. An answer that nobody has weighed yet still
            # counts, even after a new check, because it can withdraw work that would otherwise go on.
            if row["handled"] == seen or order["observation"] < seen:
                # A new observation number, so none of the answers can settle it by being sent again.
                again = self._log(db, "conflicted", ref, dict(answers=[*(known["answers"] or [known["last"]]), new]))
                db.execute("UPDATE refs SET seen=? WHERE ref=?", (again, ref))
                return None
            if "dismiss" in new:
                # Dropping a withdrawal or a priority would bring back what it had replaced.
                require(not change, "already received: state its priorities and decisions again")
            else:
                # Work that left the list can come back, so it counts too.
                left = sorted((task, key or "priority") for task, key in named(change or {}) - named(new))
                require(not left, f"{'、'.join(f'{task} ({key})' for task, key in left)}: state it again")
            kind = "dismissed" if "dismiss" in new else "received"
            require(item["author"].casefold() in self.authors, "author not allowed")
            auth_data = dict(author=item["author"], version=item["version"], observation=seen, allowed=True)
            old_auth = db.execute("SELECT data FROM log WHERE kind='authorized' AND ref=?", (ref,)).fetchall()
            if not any(json.loads(r["data"]) == auth_data for r in old_auth):
                self._log(db, "authorized", ref, auth_data)
            db.execute("UPDATE refs SET handled=? WHERE ref=?", (seen, ref))
            self._log(db, kind, ref,
                      dict(new, version=item["version"], observation=seen, issued=item["issued"]))
        return kind

    def _events(self, db):
        return [dict(r, data=json.loads(r["data"])) for r in db.execute(
            f"SELECT * FROM log WHERE kind IN ({','.join('?' * len(EVENTS))}) ORDER BY seq", EVENTS)]

    def _states(self, db):
        states = {}
        for row in self._events(db):
            follow(states, row)
        return states

    def _generation(self, db):
        """Moves with every observation and receipt, so a list made before one can be told apart."""
        return db.execute(f"SELECT max(seq) FROM log WHERE kind IN ({','.join('?' * len(EVENTS))})", EVENTS).fetchone()[0]

    def _apply(self, board, running):
        with transaction(self.path) as db:
            generation, states = self._generation(db), self._states(db)
            refs = {r["ref"]: dict(states.get(r["ref"], {}), **{k: r[k] for k in ("current", "seen", "handled")})
                    for r in db.execute("SELECT * FROM refs ORDER BY ref")}
        priority, adopts, held = found = effects(states)
        board = deepcopy(board)
        rows = [t for t in board["tasks"] or [] if t["state"] != "done"]
        why = {}
        for what, ref in held.items():
            if what[0] not in running:
                why[what[0]] = dict(reason="conflicting", detail=ref, resume=RESUME["conflicting"])
        for task in rows:
            # An expired lease does not show that the work stopped, so the host's word keeps it taken.
            if task["state"] == "open" and (task["id"] in running or task["id"] in why):
                task["state"] = "reserved"
        for task in board["tasks"] or []:
            task["priority"] = priority.get(task["id"], (task["priority"],))[0]
        waits = [(t["id"], key, wanted) for t in rows for key, wanted in t.get("sources", {}).items()]
        # A withdrawal ends no reservation. The host stops the work through the ledger.
        past = set().union(*(one["past"] for one in states.values()))
        started = {(name, key) for name, key, wanted in waits if name in running and (name, key, wanted) in past}
        valid = {(name, key) for name, key, wanted in waits
                 if in_force((name, key), states, found)[0] == wanted}
        why.update({name: dict(resume=READOPT) for name, _ in started - valid})
        unconfirmed = sorted((v for v in states.values() if v["state"] and (v["change"] or v["answers"])), key=position)
        notes = dict(decisions={}, unconfirmed=[
            dict(reference=one["ref"], state=one["state"],
                 priority=sorted(name for name, (_, ref) in priority.items() if ref == one["ref"]),
                 **({"answers": one["answers"]} if one["answers"] else {})) for one in unconfirmed],
            stop_check=[dict(task=name, decision=key, reference=adopts[name, key][1])
                        for name, key, _ in waits if (name, key) in started and adopts[name, key][0] is None])
        for key, current in board["observed"].items():
            if not key.startswith(DECISION) or not isinstance(current, dict) or type(current.get("reviewed")) is not bool:
                continue  # An unread source stays unavailable.
            chosen = [name for name, other, _ in waits if other == key and (name, key) in adopts]
            going = [name for name in chosen if (name, key) in started]
            ready = [name for name in chosen if (name, key) in valid]
            missing = [name for name, other, _ in waits if other == key and name not in {*going, *ready}]
            # One entry serves every task that waits for this key, so it opens for all of them or none.
            current["reviewed"] = bool(chosen) and not missing
            if chosen and missing:
                notes["decisions"][key] = dict(missing=missing, running=going, resume=(
                    f"残りの作業（{'、'.join(missing)}）を受領で指定した後。"
                    "先に進める作業があれば、未着手の側でキーを作業ごとに分ける"))
        return board, notes, generation, why, refs

    def view(self, board, running=(), *, begun):
        """The host's list with the received instructions applied. The input is never changed.

        Only `priority`, `observed` and `state` differ. `sources` is part of the
        version that running work is bound to. `running` names the tasks that the ledger shows as started,
        until the host has checked that each one was received or stopped. They are listed as reserved, so
        nobody else can take them, and so is work that conflicting answers speak for. A reservation
        alone, or a call without it, counts as not started.

        `board` is None if a selection with later input was recorded. Whoever applies it has to refuse
        one whose `begun` is below the `loaded` of the one applied before."""
        loaded = self._loaded(begun)
        applied = self._apply(board, running)[0]
        with transaction(self.path) as db:
            result = dict(begun=begun, loaded=loaded, board=applied)
            if self._outdated(db, begun):
                result.update(board=None, reason="outdated", detail=STOPPED["outdated"], resume=RESUME["outdated"])
        return result

    def replan(self, board, free=None, *, begun, trigger="patrol", running=()):
        """Select again and record the change. The host still books and starts through its ledger."""
        return self._plan(board, free, trigger, running, begun, self._loaded(begun))[0]

    def _plan(self, board, free, trigger, running, begun, loaded):
        """The selection, and every reference as it was at the state that the selection shows."""
        for _ in range(ATTEMPTS):
            applied, notes, generation, why, refs = self._apply(board, running)
            found, tasks = select(applied, free), validate(applied)
            plan = dict(outcome=found["outcome"], priority={k: t["priority"] for k, t in tasks.items()},
                        assigned=found["assigned"], held=self._held(found, tasks, notes["decisions"], why), **notes)
            # For the host to weigh when it sets a priority. These never change the order by themselves.
            behind, ahead, now = followers(tasks), {r["id"]: r["ahead_by"] for r in found["ready"]}, self.clock()
            consider = {k: dict(waiting_ms=max(0, now - instant(t["registered"])), followers=behind[k],
                                ahead_by=ahead.get(k)) for k, t in tasks.items() if t["state"] != "done"}
            with transaction(self.path) as db:
                if self._generation(db) != generation:
                    continue  # Another patrol changed the instructions after this list was made.
                if self._outdated(db, begun):
                    stopped = "outdated"
                    break
                if board["tasks"] is not None:
                    self._list(db, tasks)
                last = db.execute("SELECT seq,data FROM log WHERE kind='planned' ORDER BY seq DESC LIMIT 1").fetchone()
                before = json.loads(last["data"])["after"] if last else None
                # Read from the record, so a stop between the receipt and this step loses nothing.
                received = [r[0] for r in db.execute("SELECT ref FROM log WHERE kind='received' AND seq>? ORDER BY seq",
                                                     (last["seq"] if last else 0,))]
                if received or before != plan:
                    self._log(db, "planned", None, dict(trigger=trigger, refs=received, before=before, after=plan,
                                                        consider=consider))
                # Also when nothing changed. What this selection read is still later than an older turn's.
                db.execute("UPDATE turns SET loaded=?", (loaded,))
            return dict(plan, idle=found["idle"], consider=consider, changed=before != plan), refs
        else:
            stopped = "unsettled"
        # The list is already out of date, so none of it is assigned or recorded.
        wait = dict(reason=stopped, detail=STOPPED[stopped], resume=RESUME[stopped])
        plan["held"].update({r["id"]: [wait] for r in found["ready"]})
        return dict(plan, outcome=stopped, assigned={}, idle=[*found["assigned"], *found["idle"]],
                    consider=consider, changed=False), refs

    @staticmethod
    def _held(found, tasks, decisions, why):
        held = {key: [dict(r, resume=decisions[r["detail"]]["resume"] if r["reason"] == "source-unreviewed"
                           and r["detail"] in decisions else RESUME[r["reason"]]) for r in rows]
                for key, rows in found["excluded"].items() if rows[0]["reason"] != "done"}
        held.update({key: [dict(held[key][0], **why[key])] for key in why.keys() & held.keys()
                     if tasks[key]["state"] == "reserved"})
        placed = set(found["assigned"].values())
        held.update({r["id"]: [dict(reason="no-free-worker", detail="、".join(tasks[r["id"]]["owners"]),
                                    resume=RESUME["no-free-worker"])]
                     for r in found["ready"] if r["id"] not in placed})
        return held

    def _authorize(self, item, allowed):
        """Record one authority check per observation, version, author and verdict."""
        obs = item["observation"]
        if obs <= 0:
            return
        ref, author, version, ok = item["reference"], item["author"], item["version"], bool(allowed)
        data = dict(author=author, version=version, observation=obs, allowed=ok)
        key = (ref, author, version, obs, ok)
        batch = getattr(self._auth_ctx, "batch", None)
        if batch is not None:
            db, refs_state, auth_seen, floor_at = batch
            if refs_state.get(ref) != (version, obs) or key in auth_seen:
                return
            db.execute("INSERT INTO log(at,kind,ref,data) VALUES(?,?,?,?)",
                       (max(floor_at, self.clock()), "authorized", ref, json.dumps(data, ensure_ascii=False)))
            auth_seen.add(key)
            return
        with transaction(self.path) as db:
            row = db.execute("SELECT current,seen FROM refs WHERE ref=?", (ref,)).fetchone()
            if not row or row["current"] != version or row["seen"] != obs:
                return
            old = db.execute("SELECT data FROM log WHERE kind='authorized' AND ref=? ORDER BY seq DESC",
                             (ref,)).fetchall()
            if any(json.loads(r["data"]) == data for r in old):
                return
            self._log(db, "authorized", ref, data)

    def patrol(self, fetch, confirm, board, free=None, *, begun, trigger="patrol", running=(), again=()):
        """Read every source, hand unhandled entries to the host, then select.

        `confirm(item)` gets untrusted text from a listed account, which alone does not show who
        decided. It returns None to keep it as a candidate, a dismissal, or the change with the tasks
        and scope that the host checked against that exact reference, version and observation.
        `again` names references with an answer at hand, to compare it with one already recorded."""
        tasks, loaded = validate(board), self._loaded(begun)
        result, refused = dict(unavailable={}, received=[], dismissed=[], waiting={}, unverified=[]), {}
        asked = set()  # From an account outside the list, named by `again` with nothing left to handle.
        for url in self.sources:
            try:
                items = self._sweep(url, *fetch(url))
            except INVALID as exc:
                result["unavailable"][url] = f"{type(exc).__name__}: {exc}"
                continue
            ordered = sorted(items.items(), key=lambda x: (x[1]["issued"], x[0]))
            auth_failed = {}
            try:
                with transaction(self.path) as db:
                    rows = db.execute("SELECT ref,current,seen,handled FROM refs WHERE url=?", (url,)).fetchall()
                    handled = {r["ref"]: r["handled"] for r in rows}
                    refs_state = {r["ref"]: (r["current"], r["seen"]) for r in rows}
                    auth_seen = {
                        (r["ref"], d["author"], d["version"], d["observation"], d["allowed"])
                        for r in db.execute(
                            "SELECT l.ref, l.data FROM log l JOIN refs r ON r.ref=l.ref"
                            " WHERE l.kind='authorized' AND r.url=?",
                            (url,),
                        )
                        for d in (json.loads(r["data"]),)
                    }
                    floor_at = db.execute("SELECT max(at) FROM log WHERE kind!='authorized'").fetchone()[0] or 0
                    self._auth_ctx.batch = (db, refs_state, auth_seen, floor_at)
                    try:
                        for ref, item in ordered:
                            repeat = handled[ref] == item["observation"]
                            if repeat and ref not in again:
                                continue
                            allowed = item["author"].casefold() in self.authors
                            key = (ref, item["author"], item["version"], item["observation"], bool(allowed))
                            had = key in auth_seen
                            db.execute("SAVEPOINT auth_step")
                            try:
                                self._authorize(item, allowed)
                            except (*INVALID, sqlite3.Error) as exc:
                                try:
                                    db.execute("ROLLBACK TO auth_step")
                                    db.execute("RELEASE auth_step")
                                except sqlite3.Error:
                                    pass
                                if not had:
                                    auth_seen.discard(key)
                                auth_failed[ref] = (item, allowed, repeat, f"{type(exc).__name__}: {exc}")
                            else:
                                db.execute("RELEASE auth_step")
                    finally:
                        self._auth_ctx.batch = None
            except sqlite3.Error as exc:
                try:
                    with transaction(self.path) as db:
                        handled = dict(db.execute("SELECT ref,handled FROM refs WHERE url=?", (url,)).fetchall())
                except sqlite3.Error as read_exc:
                    result["unavailable"][url] = f"{type(read_exc).__name__}: {read_exc}"
                    continue
                auth_failed = {}
                for ref, item in ordered:
                    repeat = handled[ref] == item["observation"]
                    if repeat and ref not in again:
                        continue
                    allowed = item["author"].casefold() in self.authors
                    try:
                        self._authorize(item, allowed)
                    except (*INVALID, sqlite3.Error) as item_exc:
                        auth_failed[ref] = (item, allowed, repeat, f"{type(item_exc).__name__}: {item_exc}")
            for ref, item in ordered:
                repeat = handled[ref] == item["observation"]
                if repeat and ref not in again:
                    continue
                if ref in auth_failed:
                    failed_item, allowed, was_repeat, reason = auth_failed[ref]
                    if not allowed:
                        if was_repeat:
                            asked.add(ref)
                        result["unavailable"][ref] = reason
                    else:
                        refused[ref] = dict(author=failed_item["author"], issued=failed_item["issued"], reason=reason)
                    continue
                allowed = item["author"].casefold() in self.authors
                if not allowed:
                    asked.update([ref] if repeat else [])
                    continue
                try:
                    order = confirm(dict(item))
                    require(order is None or board["tasks"] is not None, "not taken without the work list")
                    if order is not None and (kind := self._receive(item, order, tasks)):
                        result[kind].append(ref)
                except INVALID as exc:
                    refused[ref] = dict(author=item["author"], issued=item["issued"], reason=f"{type(exc).__name__}: {exc}")
        plan, refs = self._plan(board, free, trigger, running, begun, loaded)
        # Another patrol can have moved any of them meanwhile. The next check has to name the observation
        # that the plan shows, so nothing is kept from the time when each Issue was read.
        for ref, one in sorted(refs.items(), key=lambda x: x[1].get("issued", 0)):
            left = refused.get(ref)
            unhandled = one["current"] is not None and one["handled"] != one["seen"]
            listed = unhandled and one["author"].casefold() in self.authors
            if unhandled and not listed or ref in asked and one["current"] is not None:
                result["unverified"].append(ref)
            if not left and listed:
                left = dict(author=one["author"], issued=one["issued"],
                            reason="conflicting" if one["state"] == "conflicting" else "not confirmed")
            if left:
                result["waiting"][ref] = dict(left, version=one["current"], observation=one["seen"])
        return dict(result, plan=plan)

    def started(self, operation, task, worker, at):
        """Copy an actual start from the execution ledger. A selection alone is never a start."""
        require(all(map(text, (operation, task, worker))) and count(at), "incomplete start")
        data = dict(task=task, worker=worker, started=at)
        with transaction(self.path) as db:
            old = db.execute("SELECT data FROM log WHERE kind='started' AND ref=?", (operation,)).fetchone()
            require(not old or json.loads(old[0]) == data, "changed start")
            if not old:
                self._log(db, "started", operation, data)

    def intervened(self, ref, reason):
        """Record a person repeating, reassigning or restoring something by hand."""
        require(text(ref) and text(reason), "expected a reference and a reason")
        with transaction(self.path) as db:
            self._log(db, "intervened", ref, {"reason": reason})

    def report(self):
        """Times in ms for each received instruction. A step that was not observed stays null.

        One start counts for one receipt. One that cannot be tied to a single receipt is in `unlinked`
        (`不明` when ambiguous, `なし` when no instruction was in force)."""
        with transaction(self.path) as db:
            mode = db.execute("SELECT mode FROM settings").fetchone()[0]
            rows = [dict(r, data=json.loads(r["data"])) for r in db.execute("SELECT * FROM log ORDER BY seq")]
            checked = dict(db.execute("SELECT url,checked FROM sources").fetchall())
        states, starts, unlinked = {}, [], []
        views = [(0, -1, {}, effects({}), {})]
        for row in rows:
            if row["kind"] in EVENTS:
                follow(states, row)
                views.append((row["seq"], row["at"], dict(states), effects(states), views[-1][4]))
            elif row["kind"] == "listed":
                views.append((row["seq"], row["at"], *views[-1][2:4], row["data"]))
            elif row["kind"] == "started":
                # A start belongs to the one receipt in force when it was made, not when it was copied.
                starts.append((row["data"]["task"], row["data"]["started"], row["ref"]))
        work = {row["seq"]: {task: dict(assigned=None, started=None, started_display=UNKNOWN, receipt_to_start_ms=None,
                                        starts=[])
                             for task, _ in sorted(named(row["data"]), key=str)}
                for row in rows if row["kind"] == "received"}
        at_receipt = {row["seq"]: row["at"] for row in rows if row["kind"] == "received"}
        for task, at, operation in sorted(starts, key=lambda x: x[1]):
            # Nothing tells the order within one millisecond, so each state in it has to agree.
            near = [v[2:] for v in views if v[1] < at][-1:] + [v[2:] for v in views if v[1] == at]
            owners = {owner(task, *view) for view in near}
            seq = owners.pop() if len(owners) == 1 else UNKNOWN
            if seq in (None, UNKNOWN):
                unlinked.append(dict(operation=operation, task=task, started=at,
                                     instruction=NO_INSTRUCTION if seq is None else UNKNOWN))
            else:
                entry = work[seq][task]
                entry["starts"].append(dict(operation=operation, started=at, receipt_to_start_ms=at - at_receipt[seq]))
                if entry["started"] is None:
                    entry.update(started=at, started_display=str(at), receipt_to_start_ms=at - at_receipt[seq])
        switched = {}
        for row in rows:
            if row["kind"] != "planned":
                continue
            view = [v[2:] for v in views if v[0] < row["seq"]][-1]
            for task in row["data"]["after"]["assigned"].values():
                seq = owner(task, *view)
                if seq not in (None, UNKNOWN) and work[seq][task]["assigned"] is None:
                    work[seq][task]["assigned"] = row["at"]
            for one in rows:
                if one["kind"] == "received" and one["seq"] < row["seq"] and one["seq"] not in switched \
                        and applied(one, *view[:2], row["data"]):
                    switched[one["seq"]] = row["at"]
        # Each step done by a person belongs to the receipt it followed, or to the first one.
        receipts, steps = {}, {}
        for row in rows:
            if row["kind"] == "received":
                receipts.setdefault(row["ref"], []).append(row["seq"])
        for row in rows:
            if row["kind"] == "intervened" and row["ref"] in receipts:
                seqs = receipts[row["ref"]]
                first = max((q for q in seqs if q < row["seq"]), default=seqs[0])
                steps[first] = steps.get(first, 0) + 1
        authorizations = [dict(reference=r["ref"], author=r["data"]["author"], version=r["data"]["version"],
                               observation=r["data"]["observation"], allowed=r["data"]["allowed"], checked=r["at"])
                          for r in rows if r["kind"] == "authorized"]
        result = []
        for row in rows:
            if row["kind"] != "received":
                continue
            data = row["data"]
            noticed_row = [r for r in rows if r["kind"] == "noticed" and r["ref"] == row["ref"]
                           and r["seq"] <= data["observation"]][-1]
            auth_rows = [r for r in rows if r["kind"] == "authorized" and r["ref"] == row["ref"]
                         and r["seq"] <= row["seq"] and r["data"]["observation"] == data["observation"]
                         and r["data"]["version"] == data["version"] and r["data"]["allowed"] is True]
            auth = auth_rows[-1] if auth_rows else None
            result.append(dict(reference=row["ref"], version=data["version"], scope=data["scope"],
                               author=auth["data"]["author"] if auth else noticed_row["data"]["author"],
                               issued=data["issued"], noticed=noticed_row["at"],
                               authorized=auth["at"] if auth else None, received=row["at"],
                               switched=switched.get(row["seq"]), issue_to_receipt_ms=row["at"] - data["issued"],
                               tasks=work[row["seq"]], interventions=steps.get(row["seq"], 0)))
        return dict(mode=mode, checked=checked, instructions=result, authorizations=authorizations, unlinked=unlinked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path, help="host-owned file outside the checkout")
    parser.add_argument("board", type=Path, help="work list used by next_work.py")
    parser.add_argument("--source", action="append", required=True, help="Issue URL")
    parser.add_argument("--author", action="append", required=True, help="account that can issue instructions")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--since", type=instant, help="on the first read only, skip entries last changed before this")
    parser.add_argument("--free", action="append", help="worker that can take work now (default: all)")
    parser.add_argument("--running", action="append", default=[],
                        help="started task whose receipt or stop is not checked yet (default: none)")
    parser.add_argument("--begun", type=int, help="number from --begin, taken before the host read the board and "
                        "the running work (default: taken here, before the files are read)")
    parser.add_argument("--confirmed", type=Path, help="changes the host verified, by reference")
    parser.add_argument("--trigger", default="patrol", help="what caused this check, such as a finished task")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--begin", action="store_true", help="print the number for --begun, then stop")
    only.add_argument("--started", nargs=4, metavar=("OPERATION", "TASK", "WORKER", "TIME"),
                      help="copy an actual start from the execution ledger, then stop")
    only.add_argument("--intervened", nargs=2, metavar=("REFERENCE", "REASON"),
                      help="record a step done by a person, then stop")
    only.add_argument("--view", action="store_true",
                      help="print the work list with the received instructions applied, without reading Issues")
    only.add_argument("--report", action="store_true", help="print the recorded times without reading Issues")
    args = parser.parse_args()
    try:
        require(ROOT not in args.record.resolve().parents, "keep the record outside the checkout")
        watch = Watch(args.record, args.source, args.author, mode=args.mode, since=args.since)
        begun = watch.begin() if args.begun is None else args.begun
        if args.started:
            watch.started(*args.started[:3], instant(args.started[3]))
        elif args.intervened:
            watch.intervened(*args.intervened)
        if args.begin:
            result = dict(begun=begun)
        elif args.started or args.intervened or args.report:
            result = watch.report()
        elif args.view:
            result = watch.view(read(args.board), args.running, begun=begun)
        else:
            confirmed = read(args.confirmed) if args.confirmed else {}
            # The text is not printed. The host opens the reference and checks who decided what.
            result = watch.patrol(github, lambda item: confirmed.get(item["reference"]), read(args.board),
                                  args.free, begun=begun, trigger=args.trigger, running=args.running, again=confirmed)
    except INVALID as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    stopped = result.get("plan", result).get("outcome", result.get("reason")) in STOPPED
    raise SystemExit(1 if result.get("unavailable") or stopped else 0)


if __name__ == "__main__":
    main()
