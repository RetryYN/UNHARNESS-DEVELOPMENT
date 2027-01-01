"""Read-only, deterministic conversion of source records into OBSERVATIONS for supervisor_metrics.

Pass PLAN.json and SOURCES.json. No network, git or scoring decisions. A broken
record holds only the changes it touches, listed as reason codes per change.
Private identifiers are hashed. See the companion test for a complete input.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from design_views import read
from merge_evidence import ABNORMAL, WORKFLOWS
from process_plan import identifiers, text
from supervisor_metrics import fingerprint, judge, prerequisites

# Process order breaks ties between events at the same source instant.
ORDER = ("reserved", "started", "intervention", "failed", "rejected", "revoked",
         "repair_started", "checked", "reviewed", "completed", "received")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
SECOND = 1_000_000  # GitHub drops the fraction, so its true time is up to a second later.


class Held(ValueError):
    pass


def check(condition, code):
    if not condition:
        raise Held(code)


def micros(value):
    try:
        # fromisoformat silently truncates digits beyond microseconds.
        check(not re.search(r"[.,]\d{6}\d*[1-9]", value), "unsupported-precision")
        when = datetime.fromisoformat(re.sub("Z$", "+00:00", value))
        check(when.tzinfo is not None, "invalid-time")
    except Held:
        raise
    except (ValueError, TypeError):
        raise Held("invalid-time") from None
    return (when - EPOCH) // timedelta(microseconds=1)


def identifier(value):
    return text(value) or type(value) is int


def ident(value):
    check(identifier(value), "invalid-record")
    return str(value)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


class Change:
    def __init__(self, item, begin, end, offset):
        self.item, self.begin, self.end = item, begin, end
        # A GitHub time is a range on the local axis: the measured offset plus the dropped fraction.
        # Its earliest end stands for it, which is safe only because decisive() rejects overlaps.
        self.shift, self.width = offset[1], SECOND - 1 + offset[1] - offset[0]
        self.reasons, self.events, self.spans, self.waits = set(), [], [], []
        self.worker = self.booked = self.first = self.done = self.received = self.thread = self.ack = None
        self.others = []  # Workers occupied by this change in another role.
        self.trees, self.reviewers = {}, {}
        self.checks, self.verdicts = [], []
        self.pr_intervals, self.main_intervals = [], []
        self.decisions, self.limits, self.requests, self.remotes = [], [], [], []

    def each(self, rows, handle):
        """One bad record holds the change, but the remaining records stay usable."""
        if not isinstance(rows, list):
            self.reasons.add("invalid-record")
            return
        for row in rows:
            try:
                for key in ("request", "target"):
                    check(row.get(key, self.item[key]) == self.item[key], key + "-mismatch")
                handle(row)
            except Held as exc:
                self.reasons.add(str(exc))
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                self.reasons.add("invalid-record")

    def inside(self, first, last):
        # The scorer works in milliseconds and excludes the one that fixed the plan.
        check(self.begin // 1000 < first // 1000 and last <= self.end, "invalid-clock")
        return first

    def clock(self, value):
        when = micros(value)
        return self.inside(when, when)

    def remote(self, value):
        when = micros(value) - self.shift
        self.remotes.append(self.inside(when, when + self.width))
        return when

    def decisive(self):
        """One rule for every pair: hold the change unless its order is certain."""
        if any(first <= at <= first + self.width for at in self.decisions + self.limits for first in self.remotes):
            self.reasons.add("unordered-clocks")
        if len(set(self.decisions)) < len(self.decisions):
            self.reasons.add("unordered-records")

    def version(self, row):
        head, tree = row["head"], row["tree"]
        check(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{40}", v) for v in (head, tree)),
              "invalid-record")
        check(self.trees.setdefault(head, tree) == tree, "version-mismatch")
        return dict(head=head, tree=tree)

    def emit(self, kind, at, source, origin=None, **extra):
        event = dict(kind=kind, at=at, ref=digest(self.item["id"], kind, source), **extra)
        # The origin decides the attempt: a late result belongs to the one that requested it.
        self.events.append((event, at if origin is None else origin))


def used(source):
    """Every source identifier, also in a record that is held for another reason."""
    if not isinstance(source, dict):
        return
    for field, kind, name in (("runs", "run", "run"), ("inputs", "input", "ref"), ("reviews", "review", "ref"),
                              ("checks", "job", "job"), ("main_checks", "job", "job"), ("booking", "booking", "ref"),
                              ("merge", "merge", "ref"), ("receipt", "receipt", "ref")):
        rows = source.get(field)
        for row in rows if isinstance(rows, list) else [rows]:
            if isinstance(row, dict) and identifier(row.get(name)):
                yield kind, str(row[name])
    rows = source.get("runs")
    if isinstance(rows, list):
        seen = set()
        for row in rows:
            if isinstance(row, dict) and row.get("role") == "author" and identifier(row.get("thread")):
                thread = str(row["thread"])
                if thread not in seen:
                    seen.add(thread)
                    yield "thread", thread


def booking(change, row):
    at, ref = change.clock(row["at"]), ident(row["ref"])
    change.worker, change.booked = ident(row["worker"]), at
    change.emit("reserved", at, ref)


def run(change, row, attempts):
    role, purpose = row["role"], row["purpose"]
    check(role in ("author", "reviewer", "recipient")
          and purpose in (("start", "repair", "ack") if role == "author" else ("start", "repair")), "invalid-record")
    ref = ident(row["run"])
    thread = ident(row["thread"])
    worker = ident(row["worker"])
    check(row.get("started") is not None, "missing-start-record")
    started = change.clock(row["started"])
    requested, observed = micros(row["requested"]), micros(row["observed"])
    completed = None if row["completed"] is None else change.clock(row["completed"])
    check(requested <= started <= observed and (completed is None or started <= completed),
          "reversed-time")
    # An interrupted run may hide a human stop, so only a clean or still running one passes.
    if row["status"] not in (("running", "in_progress") if completed is None else ("completed",)):
        change.reasons.add("run-not-completed")
    if role == "author":
        check(worker == change.worker, "worker-mismatch")
        if change.thread is None:
            change.thread = thread
        elif thread != change.thread:
            change.reasons.add("thread-mismatch")
        if purpose == "ack":
            # The author only answered the request. Never count this as a start, a repair or active time.
            check(change.ack is None, "duplicate-ack")
            check(completed is not None, "run-not-completed")
            change.ack = started, completed, change.clock(row["confirmed"])
            return
        change.spans.append((started, change.end if completed is None else completed))
        attempts.append((started, ref, purpose, observed))
        change.decisions.append(started)
    elif role == "reviewer":
        check(worker != change.worker, "worker-mismatch")
        change.reviewers[ref] = started, change.end if completed is None else completed
    if role != "author":
        change.others.append((worker, started, change.end if completed is None else completed))


def human_input(change, row):
    ref, origin = ident(row["ref"]), row["origin"]
    at = micros(row["at"])
    check(origin in ("assignment", "system", "human"), "unknown-input")
    if origin == "human":
        change.emit("intervention", change.inside(at, at), ref)


def in_flight(intervals, tree, at):
    # No attempt ID orders overlapping runs. An earlier green result cannot
    # establish that the required job was finished at this decision point.
    # A finish within the same GitHub second may still be later.
    return any(tested == tree and start <= at and (end is None or at <= end)
               for tested, start, end in intervals)


def jobs(change, rows, intervals):
    """Yield each finished required job in completion order, with the current results."""
    parsed = []

    def handle(row):
        name, job = row["name"], ident(row["job"])
        check(name in WORKFLOWS, "unknown-check")
        version = change.version(row)
        started = change.remote(row["started"])
        if row["completed"] is None and row["conclusion"] is None:
            intervals.append((version["tree"], started, None))
            return
        completed = change.remote(row["completed"])
        check(started <= completed, "reversed-time")
        check(row["conclusion"] in ("success", *ABNORMAL), "invalid-record")
        intervals.append((version["tree"], started, completed))
        parsed.append((completed, job, name, started, row["conclusion"], version))

    change.each(rows, handle)
    latest = {}
    for completed, job, name, started, conclusion, version in sorted(parsed, key=lambda r: r[:2]):
        results = latest.setdefault(version["head"], {})
        results[name] = conclusion, job, started
        yield completed, job, name, started, conclusion, version, results


def passed(results):
    return all(results.get(name, ("",))[0] == "success" for name in WORKFLOWS)


def review(change, row):
    ref, result = ident(row["ref"]), row["result"]
    requested, at = change.clock(row["requested"]), change.clock(row["at"])
    check(requested <= at, "reversed-time")
    check(text(row["family"]) and result in ("pass", "reject", "withdrawn"), "invalid-record")
    version = change.version(row)
    ran = change.reviewers.get(ident(row["run"]))
    check(ran is not None and ran[0] <= at <= ran[1], "review-run-mismatch")
    change.decisions.append(at)
    change.requests.append(requested)
    expires = None
    if result == "pass":
        expires = micros(row["expires"])
        change.limits.append(expires)
    change.verdicts.append((at, result, row["family"], version["tree"],
                            row.get("independent") is True, expires))
    if result == "pass":
        change.emit("reviewed", at, ref, requested, **version, requested_ms=requested,
                    independent=row["independent"] is True, expires=expires)
    elif result == "reject":
        change.emit("rejected", at, ref, requested, **version, requested_ms=requested)
    else:
        change.emit("revoked", at, ref, requested, **version)


def approved(change, at, tree):
    """Both required jobs and an independent approval must already hold at the merge."""
    jobs_then, verdicts = {}, {}
    for completed, name, tested, conclusion in change.checks:
        if completed <= at and tested == tree:
            jobs_then[name] = conclusion
    # The latest verdict of each family counts. decisive() holds a tie.
    for when, result, family, reviewed, independent, expires in sorted(change.verdicts, key=lambda v: v[0]):
        if when <= at and reviewed == tree:
            verdicts[family] = result, independent, expires
    return (not in_flight(change.pr_intervals, tree, at)
            and all(jobs_then.get(name) == "success" for name in WORKFLOWS)
            and not any(result == "reject" for result, _, _ in verdicts.values())
            and any(result == "pass" and independent and expires > at
                    for result, independent, expires in verdicts.values()))


def delivery(change, source):
    merge, main = source.get("merge"), []
    if merge is not None:
        def merged(row):
            main.append((change.remote(row["at"]), ident(row["ref"]), change.version(row)))

        change.each([merge], merged)
    rows = source["main_checks"]
    if not main:
        check(merge is not None or rows == [], "unmerged-main-check")
    else:
        at, ref, version = main[0]
        if not approved(change, at, version["tree"]):
            change.reasons.add("merged-before-approval")
        failures = False
        # Main checks run on the merge commit, so they are bound to the merged tree.
        for completed, job, _, started, conclusion, tested, results in jobs(change, rows, change.main_intervals):
            if conclusion != "success":
                failures = True
                change.emit("failed", completed, job, started, **version)
            elif passed(results) and change.done is None:
                # A later success cannot move the completion. A later failure still reaches the scorer.
                change.done = completed
        # Two times in the same GitHub second have no order. This covers unfinished jobs as well.
        if any(tree != version["tree"] or started <= at for tree, started, _ in change.main_intervals):
            change.reasons.add("main-check-mismatch")
        if change.done is not None:
            change.emit("completed", change.done, ref, **version, merged_ms=at)
        elif not failures:
            change.reasons.add("missing-main-checks")
    if source.get("receipt") is not None:
        def received(row):
            at, ref = change.clock(row["at"]), ident(row["ref"])
            change.decisions.append(at)
            check(row["recipient"] == change.item["recipient"], "recipient-mismatch")
            if change.done is not None and change.done > at:
                change.reasons.add("reversed-time")
            version = change.version(row)
            if in_flight(change.main_intervals, version["tree"], at):
                change.reasons.add("received-before-main-checks")
            change.received = at
            change.emit("received", at, ref, **version, recipient=change.item["recipient"])

        change.each([source["receipt"]], received)


def convert(change, source):
    attempts = []
    change.each([source["booking"]], lambda row: booking(change, row))
    change.each(source["runs"], lambda row: run(change, row, attempts))
    change.each(source["inputs"], lambda row: human_input(change, row))
    for completed, job, name, started, conclusion, version, results in jobs(change, source["checks"], change.pr_intervals):
        change.checks.append((completed, name, version["tree"], conclusion))
        if conclusion != "success":
            change.emit("failed", completed, job, started, **version)
        elif passed(results):
            change.emit("checked", completed, [results[n][1] for n in WORKFLOWS],
                        min(results[n][2] for n in WORKFLOWS), **version)
    change.each(source["reviews"], lambda row: review(change, row))
    delivery(change, source)

    change.decisive()
    phases(change, sorted(attempts))


def phases(change, attempts):
    """The first run starts the work. A later one is a repair only after a failure of the current attempt."""
    if not attempts or attempts[0][2] != "start":
        raise Held("missing-start-record")
    if any(purpose == "start" for _, _, purpose, _ in attempts[1:]):
        change.reasons.add("duplicate-start")
    first = change.first = attempts[0][0]
    if change.booked is not None and first < change.booked:
        change.reasons.add("reversed-time")
    if change.ack is not None:
        # The ledger issues the confirmation after the answer. Work may begin only after that.
        answered, ended, confirmed = change.ack
        if change.booked is not None and answered < change.booked or not ended < confirmed < first:
            change.reasons.add("reversed-time")
    requests = change.requests + [start for _, start, _ in change.pr_intervals]
    if any(at < first for at in requests):
        change.reasons.add("evidence-before-work")
    if {at for at, *_ in attempts} & set(requests):
        change.reasons.add("unordered-records")
    failures = [(origin, e["at"]) for e, origin in change.events if e["kind"] in ("failed", "rejected")]
    starts, due = [], change.booked
    for at, ref, purpose, observed in attempts:
        if starts:
            due = min((failed for origin, failed in failures if origin >= starts[-1][0]), default=None)
            if due is None or due >= at:
                if purpose == "repair" and len(starts) == 1:
                    change.reasons.add("unexpected-repair")
                continue
        change.emit("repair_started" if starts else "started", at, ref, observed_ms=observed)
        starts.append((at, change.events[-1][0]["ref"]))
        if due is not None:
            change.waits.append((due, at))
    due = min((failed for origin, failed in failures if origin >= starts[-1][0]), default=None)
    if due is not None:
        change.waits.append((due, change.end))
    for event, origin in change.events:
        if event["kind"] not in ("reserved", "intervention") and origin >= first:
            event["phase_ref"] = [ref for at, ref in starts if at <= origin][-1]


def scored(change):
    """Order by source time before converting to the scorer's unit."""
    rows = sorted((e for e, _ in change.events), key=lambda e: (e["at"], ORDER.index(e["kind"]), e["ref"]))
    for event in rows:
        for field in ("at", "requested_ms", "observed_ms", "merged_ms", "expires"):
            if field in event:
                event[field] //= 1000
    # A source listed twice is one event. A later addition to one of two copies would make them differ.
    return [event for n, event in enumerate(rows) if event not in rows[:n]]


def occupied(rows, begin, end):
    """Workers on work outside the plan. An open end lasts until the end of the record."""
    check(isinstance(rows, list), "invalid-sources")
    result = []
    for row in rows:
        start = micros(row["started"])
        stop = end if row["completed"] is None else micros(row["completed"])
        check(start <= stop, "invalid-sources")
        result.append((ident(row["worker"]), max(start, begin), min(stop, end)))
    return [(worker, start, stop) for worker, start, stop in result if start < stop]


def assignable(c, receipts, needs, at):
    """Could this idle change be assigned? None if the records cannot tell.

    A late booking is the supervisor's own delay, so it never decides this when the
    plan declares dependencies. Otherwise only the booking shows the work was ready.
    """
    if needs is None:
        return True if c.booked <= at else None
    known = [receipts[key] for key in needs if key in receipts]
    if any(received is None or received > at for received in known):
        return False
    return True if len(known) == len(needs) else None


def windows(changes, begin, end, after, busy, receipts):
    """Work can be assigned until it starts and from a failure until its repair, not during CI or review.

    A held change appears only while actually observed running, never as idle.
    Idle work that could not be assigned is blocked. If its order cannot be confirmed, it is unsure,
    unless its worker was observed on other work. Without declared prerequisites it is left out.
    """
    busy = busy + [row for c in changes.values() for row in c.others]
    workers = {c.worker for c in changes.values()}
    edges = {begin, end}
    limits = {t for worker, *span in busy if worker in workers for t in span}
    limits.update(receipts[key] for needs in after.values() for key in needs if receipts.get(key) is not None)
    for c in changes.values():
        edges.update(t for span in c.spans + c.waits for t in span)
        edges.update(t for t in (c.booked, c.done) if t is not None)
    limits -= edges
    edges = sorted(edges | limits)
    result = []
    for left, right in zip(edges, edges[1:]):
        if left // 1000 == right // 1000:
            continue
        matched, running, blocked, unsure = {}, set(), {}, []
        for key, c in changes.items():
            if c.booked is None or c.done is not None and c.done <= left:
                continue
            if c.booked <= left and any(a <= left and right <= b for a, b in c.spans):
                matched[key] = c.worker
                running.add(key)
            elif c.reasons:
                continue
            elif left < c.first or any(a <= left and right <= b for a, b in c.waits):
                ready = assignable(c, receipts, after.get(key), left)
                if ready is None:
                    unsure.append(key)
                elif ready:
                    matched[key] = c.worker
                else:
                    blocked[key] = "dependency"
        elsewhere = {worker for worker, a, b in busy if a <= left and right <= b}
        # One worker takes one change: the running one, else the earliest booking.
        eligible = {}
        for key in sorted(matched, key=lambda k: (k not in running, changes[k].booked, k)):
            worker = digest(matched[key])
            if worker not in eligible.values() and (key in running or matched[key] not in elsewhere):
                eligible[key] = worker
            elif key not in running:
                blocked[key] = "worker"
        occupants = elsewhere | {changes[key].worker for key in running}
        for key in unsure:
            worker = changes[key].worker
            if worker in occupants or key not in after and digest(worker) in eligible.values():
                blocked[key] = "worker"
        unsure = sorted(key for key in unsure if key in after and key not in blocked)
        row = dict(begin=left // 1000, end=right // 1000, eligible=eligible,
                   running=sorted(running & eligible.keys()))
        row.update(dict(blocked=blocked) if blocked else {})
        row.update(dict(unsure=unsure) if unsure else {})
        if left in limits and result and result[-1] | dict(begin=row["begin"], end=row["end"]) == row:
            result[-1]["end"] = row["end"]  # A limit without any effect does not split the interval.
        else:
            result.append(row)
    return result


def build(plan, sources):
    check(type(plan["fixed_ms"]) is int, "invalid-sources")
    begin, end = plan["fixed_ms"] * 1000, micros(sources["through"])
    items = {item["id"]: item for item in plan["changes"]}
    identifiers([item["id"] for item in plan["changes"]], "changes")
    check(begin // 1000 < end // 1000 and isinstance(sources["changes"], dict)
          and sources["changes"].keys() <= items.keys()
          and all(k in sources for k in ("config", "mode")), "invalid-sources")
    after, busy = prerequisites(plan["changes"]), occupied(sources.get("busy", []), begin, end)
    offset = sources["github_offset_us"]
    check(isinstance(offset, list) and len(offset) == 2 and all(type(v) is int for v in offset)
          and offset[0] <= offset[1], "invalid-sources")
    changes = {}
    for key, item in items.items():
        changes[key] = change = Change(item, begin, end, offset)
        source = sources["changes"].get(key)
        try:
            check(source is not None, "missing-record")
            for name in ("config", "mode"):
                check(sources[name] == plan[name], name + "-mismatch")
            for name in ("request", "target"):
                check(source[name] == item[name], name + "-mismatch")
        except Held as exc:
            change.reasons.add(str(exc))
        except (KeyError, TypeError):
            change.reasons.add("invalid-record")
        if source is not None:
            try:
                if source["sources_complete"] is not True:
                    change.reasons.add("sources-incomplete")
                convert(change, source)
            except Held as exc:
                change.reasons.add(str(exc))
            except (KeyError, TypeError, AttributeError):
                change.reasons.add("invalid-record")
    # A reused source identifier cannot be attributed, so every user of it is held.
    users = {}
    for key in changes:
        for identity in used(sources["changes"].get(key)):
            users.setdefault(identity, []).append(key)
    # The scorer requires the planned order of starts, but sees only milliseconds.
    for key, change in changes.items():
        for event, _ in change.events:
            if event["kind"] == "started":
                users.setdefault(("start", event["at"] // 1000), []).append(key)
    for (kind, _), keys in users.items():
        if len(keys) > 1:
            for key in keys:
                changes[key].reasons.add(f"duplicate-{kind}")
    observed = {key: dict(request=c.item["request"], target=c.item["target"], config=plan["config"],
                          mode=plan["mode"], complete=not c.reasons, reasons=sorted(c.reasons),
                          events=scored(c))
                for key, c in changes.items()}
    results = judge(plan, observed, end // 1000)[0]
    # The scorer confirms a receipt, and only the source has its exact time.
    receipts = {key: None if row["received_ms"] is None else changes[key].received
                for key, row in results.items() if "received_ms" in row}
    for key, needs in after.items():
        # The scorer cannot order two events within one millisecond.
        ends = [receipts[need] for need in needs if receipts.get(need) is not None]
        if changes[key].first is not None and any(changes[key].first < at for at in ends):
            observed[key]["started_early"] = True
    result = dict(through_ms=end // 1000, changes=observed,
                  windows=windows(changes, begin, end, after, busy, receipts))
    return result | dict(receipts=fingerprint(plan, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("sources", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(build(read(args.plan), read(args.sources)), sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        parser.error("incomplete or invalid source records")


if __name__ == "__main__":
    main()
