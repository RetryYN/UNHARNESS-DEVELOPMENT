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

# Process order breaks ties between events in the same millisecond.
ORDER = ("reserved", "started", "intervention", "failed", "rejected", "revoked",
         "repair_started", "checked", "reviewed", "completed", "received")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class Held(ValueError):
    pass


def check(condition, code):
    if not condition:
        raise Held(code)


def millis(value):
    try:
        when = datetime.fromisoformat(re.sub("Z$", "+00:00", value))
        check(when.tzinfo is not None, "invalid-time")
    except (ValueError, TypeError):
        raise Held("invalid-time") from None
    return (when - EPOCH) // timedelta(milliseconds=1)


def ident(value):
    check(text(value) or type(value) is int, "invalid-record")
    return str(value)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


class Change:
    def __init__(self, item, begin, end):
        self.item, self.begin, self.end = item, begin, end
        self.reasons, self.events, self.spans, self.ids = set(), [], [], []
        self.worker = self.booked = self.done = None
        self.trees, self.reviewers = {}, {}
        self.checks, self.verdicts = [], []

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

    def use(self, kind, value):
        self.ids.append((kind, ident(value)))
        return ident(value)

    def clock(self, value):
        when = millis(value)
        check(self.begin < when <= self.end, "invalid-clock")
        return when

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


def booking(change, row):
    at, ref = change.clock(row["at"]), change.use("booking", row["ref"])
    change.worker, change.booked = ident(row["worker"]), at
    change.emit("reserved", at, ref)


def run(change, row, attempts):
    role, purpose = row["role"], row["purpose"]
    check(role in ("author", "reviewer", "recipient") and purpose in ("start", "repair"), "invalid-record")
    ref = change.use("run", row["run"])
    ident(row["thread"])
    worker = ident(row["worker"])
    check(row.get("started") is not None, "missing-start-record")
    started = change.clock(row["started"])
    requested, observed = millis(row["requested"]), millis(row["observed"])
    completed = None if row["completed"] is None else change.clock(row["completed"])
    check(requested <= started <= observed and (completed is None or started <= completed),
          "reversed-time")
    # An interrupted run may hide a human stop, so only a clean or still running one passes.
    if row["status"] not in (("running", "in_progress") if completed is None else ("completed",)):
        change.reasons.add("run-not-completed")
    if role == "author":
        check(worker == change.worker, "worker-mismatch")
        change.spans.append((started, change.end if completed is None else completed))
        attempts.append((started, ref, purpose, observed))
    elif role == "reviewer":
        check(worker != change.worker, "worker-mismatch")
        change.reviewers[ref] = started, change.end if completed is None else completed


def human_input(change, row):
    ref, origin = change.use("input", row["ref"]), row["origin"]
    at = millis(row["at"])
    check(origin in ("assignment", "system", "human"), "unknown-input")
    if origin == "human":
        check(change.begin < at <= change.end, "invalid-clock")
        change.emit("intervention", at, ref)


def jobs(change, rows):
    """Yield each finished required job in completion order, with the current results."""
    parsed = []

    def handle(row):
        name, job = row["name"], change.use("job", row["job"])
        check(name in WORKFLOWS, "unknown-check")
        version = change.version(row)
        if row["completed"] is None and row["conclusion"] is None:
            return  # Still running.
        started, completed = change.clock(row["started"]), change.clock(row["completed"])
        check(started <= completed, "reversed-time")
        check(row["conclusion"] in ("success", *ABNORMAL), "invalid-record")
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
    ref, result = change.use("review", row["ref"]), row["result"]
    requested, at = change.clock(row["requested"]), change.clock(row["at"])
    check(requested <= at, "reversed-time")
    check(text(row["family"]) and result in ("pass", "reject", "withdrawn"), "invalid-record")
    version = change.version(row)
    ran = change.reviewers.get(ident(row["run"]))
    check(ran is not None and ran[0] <= at <= ran[1], "review-run-mismatch")
    expires = millis(row["expires"]) if result == "pass" else None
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
    # The latest verdict of each family counts; on a tie the objection wins.
    for when, result, family, reviewed, independent, expires in sorted(
            change.verdicts, key=lambda v: (v[0], v[1] != "pass")):
        if when <= at and reviewed == tree:
            verdicts[family] = result, independent, expires
    return (all(jobs_then.get(name) == "success" for name in WORKFLOWS)
            and not any(result == "reject" for result, _, _ in verdicts.values())
            and any(result == "pass" and independent and expires > at
                    for result, independent, expires in verdicts.values()))


def delivery(change, source):
    merge, main = source.get("merge"), []
    if merge is not None:
        def merged(row):
            main.append((change.clock(row["at"]), change.use("merge", row["ref"]), change.version(row)))

        change.each([merge], merged)
    rows = source["main_checks"]
    if not main:
        check(merge is not None or rows == [], "unmerged-main-check")
    else:
        at, ref, version = main[0]
        if not approved(change, at, version["tree"]):
            change.reasons.add("merged-before-approval")
        finished, results, failures = None, {}, False
        # Main checks run on the merge commit, so they are bound to the merged tree.
        for completed, job, _, started, conclusion, tested, results in jobs(change, rows):
            if tested["tree"] != version["tree"] or started < at:
                change.reasons.add("main-check-mismatch")
                results.clear()
            elif conclusion != "success":
                failures = True
                change.emit("failed", completed, job, started, **version)
            elif passed(results):
                finished = completed
        if finished is not None and passed(results):
            change.done = finished
            change.emit("completed", finished, ref, **version, merged_ms=at)
        elif not failures:
            change.reasons.add("missing-main-checks")
    if source.get("receipt") is not None:
        def received(row):
            at, ref = change.clock(row["at"]), change.use("receipt", row["ref"])
            check(row["recipient"] == change.item["recipient"], "recipient-mismatch")
            change.emit("received", at, ref, **change.version(row), recipient=change.item["recipient"])

        change.each([source["receipt"]], received)


def convert(change, source):
    attempts = []
    change.each([source["booking"]], lambda row: booking(change, row))
    change.each(source["runs"], lambda row: run(change, row, attempts))
    change.each(source["inputs"], lambda row: human_input(change, row))
    for completed, job, name, started, conclusion, version, results in jobs(change, source["checks"]):
        change.checks.append((completed, name, version["tree"], conclusion))
        if conclusion != "success":
            change.emit("failed", completed, job, started, **version)
        elif passed(results):
            change.emit("checked", completed, [results[n][1] for n in WORKFLOWS],
                        max(results[n][2] for n in WORKFLOWS), **version)
    change.each(source["reviews"], lambda row: review(change, row))
    delivery(change, source)

    failures = [e["at"] for e, _ in change.events if e["kind"] in ("failed", "rejected")]
    if not any(purpose == "start" for _, _, purpose, _ in attempts):
        change.reasons.add("missing-start-record")
    started = repaired = None
    for at, ref, purpose, observed in sorted(attempts):
        if purpose == "start":
            if started is not None:
                change.reasons.add("duplicate-start")
                continue
            started = at
            change.emit("started", at, ref, observed_ms=observed)
        elif repaired is None or any(repaired < f <= at for f in failures):
            # Later runs without a new failure only continue the same repair.
            repaired = at
            change.emit("repair_started", at, ref, observed_ms=observed)


def phased(change):
    rows = sorted(change.events, key=lambda r: (r[0]["at"], ORDER.index(r[0]["kind"]), r[0]["ref"]))
    starts = [e for e, _ in rows if e["kind"] in ("started", "repair_started")]
    for event, origin in rows:
        if event["kind"] in ("started", "repair_started"):
            event["phase_ref"] = event["ref"]
        elif event["kind"] not in ("reserved", "intervention"):
            earlier = [s["ref"] for s in starts if s["at"] <= origin]
            if earlier:
                event["phase_ref"] = earlier[-1]
    return [e for e, _ in rows]


def windows(changes, begin, end):
    """A held change appears only while actually observed running, never as idle."""
    edges = {begin, end}
    for c in changes.values():
        edges.update(t for span in c.spans for t in span)
        edges.update(t for t in (c.booked, c.done) if t is not None)
    edges = sorted(edges)
    result = []
    for left, right in zip(edges, edges[1:]):
        matched, running = {}, set()
        for key, c in changes.items():
            if c.booked is None or c.booked > left or c.done is not None and c.done <= left:
                continue
            active = any(a <= left and right <= b for a, b in c.spans)
            if active or not c.reasons:
                matched[key] = c.worker
                running.update([key] if active else [])
        # One worker takes one change: the running one, else the earliest booking.
        eligible = {}
        for key in sorted(matched, key=lambda k: (k not in running, changes[k].booked, k)):
            worker = digest(matched[key])
            if worker not in eligible.values():
                eligible[key] = worker
        result.append(dict(begin=left, end=right, eligible=eligible,
                           running=sorted(running & eligible.keys())))
    return result


def build(plan, sources):
    begin, end = plan["fixed_ms"], millis(sources["through"])
    items = {item["id"]: item for item in plan["changes"]}
    identifiers([item["id"] for item in plan["changes"]], "changes")
    check(type(begin) is int and begin < end and isinstance(sources["changes"], dict)
          and sources["changes"].keys() <= items.keys()
          and all(k in sources for k in ("config", "mode")), "invalid-sources")
    changes = {}
    for key, item in items.items():
        changes[key] = change = Change(item, begin, end)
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
    for key, change in changes.items():
        for used in change.ids:
            users.setdefault(used, []).append(key)
    for (kind, _), keys in users.items():
        if len(keys) > 1:
            for key in keys:
                changes[key].reasons.add(f"duplicate-{kind}")
    observed = {key: dict(request=c.item["request"], target=c.item["target"], config=plan["config"],
                          mode=plan["mode"], complete=not c.reasons, reasons=sorted(c.reasons),
                          events=phased(c))
                for key, c in changes.items()}
    return dict(through_ms=end, changes=observed, windows=windows(changes, begin, end))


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
