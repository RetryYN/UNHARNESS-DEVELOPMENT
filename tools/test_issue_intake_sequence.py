"""Repeated patrols against a synthetic GitHub, judged only from what the mock served."""
from collections import Counter
from hashlib import sha256
import json
from random import Random
import unittest

import issue_intake as feed

REPO = "example/project"
BASE, HEAD = "b"*40, "c"*40
CALLS = [(kind, turn) for turn in (0, 1) for kind in ("asc", "desc", "ref", "pulls")]


def url(n, pull=False):
    return f"https://github.com/{REPO}/{'pull' if pull else 'issues'}/{n}"


def paged(rows):
    return [rows[i:i+100] for i in range(0, len(rows), 100)] or [[]]


class Hub:
    """Rows are replaced, never edited in place, so each history entry stays an old response."""

    def __init__(self, size):
        self.rows, self.history, self.log, self.second = {}, [], [], 0
        for _ in range(size):
            self.new()

    def put(self, n, tick=1, **change):
        self.second += tick
        stamp = f"2026-12-28T{self.second//3600:02}:{self.second//60%60:02}:{self.second%60:02}Z"
        self.rows[n] = {**self.rows.get(n, {}), **change, "updated_at": stamp}
        self.history.append(dict(self.rows))
        self.log.append(f"#{n} {change or 'touch'} tick={tick}")
        return n

    def new(self, pull=False):
        n = len(self.rows) + 1
        row = dict(number=n, state="open", html_url=url(n, pull))
        row.update(dict(pull_request={}) if pull else dict(title=f"t{n}", body="", comments=0, user={"login": "owner"}))
        return self.put(n, **row)

    def numbers(self, pull=False, state=None):
        return [n for n, r in self.rows.items() if ("pull_request" in r) == pull and state in (None, r["state"])]

    def random_op(self, rng):
        op = rng.choice(("new", "edit", "close", "reopen", "comment", "comment", "open_pr", "push", "close_pr"))
        tick = rng.choice((0, 1, 1, 60))
        targets = dict(edit=self.numbers(), comment=self.numbers(), close=self.numbers(state="open"),
                       reopen=self.numbers(state="closed"), push=self.numbers(True, "open"),
                       close_pr=self.numbers(True, "open")).get(op)
        if op in ("new", "open_pr"):
            self.new(pull=op == "open_pr")
        elif targets:
            n = rng.choice(targets)
            if op == "edit":
                field = rng.choice(("title", "body"))
                self.put(n, tick, **{field: f"{field}{len(self.history)}"})
            elif op == "comment":
                self.put(n, tick, comments=self.rows[n]["comments"] + 1)
            elif op == "push":
                self.put(n, tick)
            else:
                self.put(n, tick, state="open" if op == "reopen" else "closed")


class Response:
    """One patrol. faults maps (endpoint, capture) to a dict of actions."""

    def __init__(self, hub, faults):
        self.hub, self.faults = hub, faults
        self.turns, self.served = Counter(), {}

    def __call__(self, path, paginate):
        prefix = f"repos/{REPO}/"
        order = "&sort=created&direction="
        kind = {(prefix + "issues?state=all" + order + "asc&per_page=100", True): "asc",
                (prefix + "issues?state=all" + order + "desc&per_page=1", False): "desc",
                (prefix + "git/ref/heads/main", False): "ref",
                (prefix + "pulls?state=open" + order + "asc&per_page=100", True): "pulls"}[path, paginate]
        key = kind, self.turns[kind]
        self.turns[kind] += 1
        fault = self.faults.get(key, {})
        if "drift" in fault:
            fault["drift"](self.hub)
        if fault.get("raise"):
            raise OSError("synthetic interruption")
        rows = self.hub.history[fault["stale"]] if "stale" in fault else self.hub.rows
        rows = [dict(rows[n]) for n in sorted(rows) if n not in fault.get("lose", ())]
        for row in rows:
            row.update(fault.get("bad", {}).get(row["number"], {}))
        if kind == "ref":
            result = {"object": {"sha": BASE}}
        elif kind == "desc":
            result = rows[-1:]
        else:
            if kind == "pulls":
                rows = [dict(number=r["number"], state="open", html_url=r["html_url"], draft=False,
                             updated_at=r["updated_at"], base={"ref": "main"},
                             head={"sha": HEAD, "ref": f"topic{r['number']}", "repo": {"full_name": REPO}})
                        for r in rows if "pull_request" in r and r["state"] == "open"]
            if fault.get("reverse"):
                rows.reverse()
            result = paged(rows)
            if fault.get("short") and len(result) > 1:
                result[1].insert(0, result[0].pop())  # Every row arrives, but the first page is short.
        self.served[key] = result
        return result


def signature(row):
    """What a patrol is meant to notice about one number, computed without the product."""
    if "pull_request" in row:
        return "pr", row["state"], row["updated_at"] if row["state"] == "open" else None
    if row["title"] == "" or row["body"] == 1 or row["updated_at"] == "???":
        return "bad",
    return "issue", row["state"], row["updated_at"], row["title"], row["body"], row["comments"], row["user"]["login"]


def consistent_view(served):
    """The listing both captures agree on, or None where the design says the scan is unconfirmed.

    A pull request whose two sources disagree only on its update time is held alone, so its number is returned too."""
    if set(served) != set(CALLS):
        return None
    views = []
    for turn in (0, 1):
        listing, pulls = served["asc", turn], served["pulls", turn]
        if any(len(page) != 100 for pages in (listing, pulls) for page in pages[:-1]):
            return None
        rows = {r["number"]: r for page in listing for r in page}
        if not rows or served["desc", turn][0]["number"] != max(rows):
            return None
        view = {n: signature(r) for n, r in rows.items()}
        opened = {n: s[2] for n, s in view.items() if s[:2] == ("pr", "open")}
        actual = {r["number"]: r["updated_at"] for page in pulls for r in page}
        if opened.keys() != actual.keys():
            return None
        views.append((view, actual, {n for n in opened if opened[n] != actual[n]}))
    return (views[0][0], views[0][2]) if views[0] == views[1] else None


def entry(n, seen):
    _, state, updated, title, body, comments, login = seen
    return dict(url=url(n), state=state, updated=updated,
                digest=sha256(json.dumps([title, body, comments, login]).encode()).hexdigest())


class Patrol:
    """The documented use: keep the checkpoint only of a successful run, and compare the next run with it."""

    def __init__(self, test, size):
        self.test, self.hub = test, Hub(size)
        self.saved, self.confirmed, self.last = "{}", {}, 0

    def run(self, faults=None):
        response = Response(self.hub, faults or {})
        previous = json.loads(self.saved)
        self.hub.log.append("patrol " + repr({k: sorted(v) for k, v in response.faults.items()}))
        try:
            snapshot = feed.collect(REPO, response, partial=True)
            result = feed.intake(snapshot, previous)
        except feed.INVALID:
            snapshot, result = {}, None
        success = bool(result and result["status"] == "ok" and "pulls" in snapshot
                       and not snapshot["missing_pulls"] and not snapshot["invalid_pulls"])
        agreed = consistent_view(response.served)
        ok = False
        if agreed is not None:
            view, disputed = agreed
            self.test.assertEqual({p["number"] for p in snapshot["pulls"] if p.get("mismatch")}, disputed)
            issues = {n: s for n, s in view.items() if s[0] == "issue"}
            held = {n for n, s in view.items() if s[0] == "bad"}
            held |= {n for n, s in issues.items() if n in self.confirmed and s[2] < self.confirmed[n][2]}
            gaps = set(range(1, max(self.last, *view) + 1)) - view.keys()
            ok = not held and not gaps
            events = []
            for n in sorted(issues.keys() - held):
                before, seen = self.confirmed.get(n), issues[n]
                if before != seen:
                    event = "new" if not before else "updated"
                    if before and (before[1], seen[1]) == ("closed", "open"):
                        event = "reopened"
                    events.append((n, event, seen[1], seen[2]))
            self.test.assertIsNotNone(result, "a readable listing returned no detection")
            self.test.assertEqual([(r["number"], r["event"], r["state"], r["updated"])
                                   for r in result["detected"]], events)
            self.test.assertCountEqual(result["invalid_issues"], held)
            self.test.assertEqual(result["unknown_gaps"], sorted(gaps))
            for n in held & self.confirmed.keys():
                self.test.assertEqual(result["checkpoint"]["issues"].get(str(n)), entry(n, self.confirmed[n]))
        self.test.assertEqual(success, ok, "success of the run")
        if success:
            self.saved = json.dumps(result["checkpoint"])
            self.confirmed, self.last = issues, max(self.last, *view)
            self.test.assertEqual(result["checkpoint"]["issues"],
                                  {str(n): entry(n, s) for n, s in issues.items()})
        return success, None if result is None else [(r["number"], r["event"]) for r in result["detected"]]


def both(kind, **action):
    return {(kind, turn): action for turn in (0, 1)}


def every(**action):
    return {key: action for key in CALLS}


class Sequence(unittest.TestCase):
    def patrol(self, size=101):
        patrol = Patrol(self, size)
        self.assertTrue(patrol.run()[0])
        return patrol, patrol.hub

    def settle(self, patrol, expected):
        self.assertEqual(patrol.run(), (True, expected))
        self.assertEqual(patrol.run(), (True, []))

    def test_interruption_at_each_read_keeps_the_checkpoint(self):
        for key in CALLS:
            with self.subTest(call=key):
                patrol, hub = self.patrol()
                hub.put(100, state="closed")
                self.assertEqual(patrol.run(), (True, [(100, "updated")]))
                saved = patrol.saved
                hub.put(100, state="open")
                hub.put(101, comments=1)
                hub.new(pull=True)
                hub.new()
                self.assertFalse(patrol.run({key: {"raise": True}})[0])
                self.assertEqual(patrol.saved, saved)
                self.settle(patrol, [(100, "reopened"), (101, "updated"), (103, "new")])

    def test_change_between_reads_is_refused_then_detected(self):
        changes = (lambda hub: hub.put(1, comments=1), Hub.new, lambda hub: hub.new(pull=True))
        for key in (("desc", 0), ("ref", 0), ("pulls", 0), ("asc", 1)):
            for i, change in enumerate(changes):
                if key == ("desc", 0) and change is not Hub.new:
                    continue  # The tail read alone cannot see it; the second capture does.
                with self.subTest(call=key, change=i):
                    patrol, hub = self.patrol(3)
                    self.assertFalse(patrol.run({key: {"drift": change}})[0])
                    self.settle(patrol, [[(1, "updated")], [(4, "new")], []][i])
                    with self.assertRaises(ValueError):
                        feed.collect(REPO, Response(hub, {key: {"drift": change}}))

    def test_change_within_the_same_second_is_detected_once(self):
        patrol, hub = self.patrol(4)
        hub.put(1, 0, title="edited")
        hub.put(2, 0, body="edited")
        hub.put(3, 0, comments=1)
        hub.put(4, 0, state="closed")
        self.settle(patrol, [(n, "updated") for n in range(1, 5)])
        hub.put(4, 0, state="open")
        self.settle(patrol, [(4, "reopened")])

    def test_old_response_never_replaces_a_newer_checkpoint(self):
        patrol, hub = self.patrol()
        first = len(hub.history) - 1
        hub.put(1, title="second")
        middle = len(hub.history) - 1
        hub.put(101, title="third")
        hub.new()
        self.assertFalse(patrol.run({("asc", 1): {"stale": first}})[0])
        # A replay that both captures agree on, newer than the checkpoint, cannot be told apart from now.
        self.assertEqual(patrol.run(every(stale=middle)), (True, [(1, "updated")]))
        self.assertEqual(patrol.run(every(stale=first)), (False, []))
        self.settle(patrol, [(101, "updated"), (102, "new")])
        self.assertEqual(patrol.run(every(stale=middle)), (False, []))
        self.settle(patrol, [])

    def test_short_page_or_missing_tail_is_refused(self):
        patrol, hub = self.patrol()
        hub.put(2, comments=1)
        for turn in ((0,), (1,), (0, 1)):
            with self.subTest(turn=turn):
                self.assertFalse(patrol.run({("asc", t): {"short": True} for t in turn})[0])
        hub.new()  # Newer than the checkpoint, so no saved number would reveal the lost tail.
        self.assertEqual(patrol.run(both("asc", lose={102})), (False, None))
        self.settle(patrol, [(2, "updated"), (102, "new")])

    def test_bad_row_and_gap_hold_only_their_numbers(self):
        for bad in (dict(title=""), dict(body=1), dict(updated_at="???")):
            with self.subTest(bad=bad):
                patrol, hub = self.patrol()
                for n in (1, 2, 101):
                    hub.put(n, comments=1)
                hub.new()
                faults = {key: {"bad": {2: bad}, "lose": {50}, "reverse": True} for key in CALLS}
                expected = [(1, "updated"), (101, "updated"), (102, "new")]
                saved = patrol.saved
                self.assertEqual(patrol.run(faults), (False, expected))
                self.assertEqual(patrol.saved, saved)
                self.settle(patrol, [(1, "updated"), (2, "updated"), (101, "updated"), (102, "new")])

    def test_missed_notifications_across_pages(self):
        patrol, hub = self.patrol(98)
        hub.put(1, state="closed")
        self.assertEqual(patrol.run(), (True, [(1, "updated")]))
        hub.put(1, state="open")
        hub.put(2, state="closed")
        hub.put(2, state="open")  # Both between two patrols: only the difference remains.
        for _ in range(105):
            hub.new()
        for n in hub.numbers()[2:]:
            hub.put(n, comments=1)
        self.settle(patrol, [(1, "reopened")] + [(n, "updated") for n in range(2, 99)]
                    + [(n, "new") for n in range(99, 204)])

    def test_seeded_sequences(self):
        seen = Counter()
        for seed in range(400):
            rng = Random(seed)
            patrol = Patrol(self, rng.choice((99, 100, 101)) if seed % 12 == 0 else rng.randint(1, 8))
            try:
                for _ in range(8):
                    for _ in range(rng.choice((0, 1, 2, 4, 15))):  # 15: notifications missed for a while.
                        patrol.hub.random_op(rng)
                    success, detected = patrol.run(self.faults(rng, patrol.hub, seen))
                    seen["success" if success else "refused"] += 1
                    seen["reopened"] += any(event == "reopened" for _, event in detected or [])
                self.assertTrue(patrol.run()[0])
                truth = {n: signature(patrol.hub.rows[n]) for n in patrol.hub.numbers()}
                self.assertEqual(patrol.confirmed, truth)
                self.assertEqual(patrol.run(), (True, []))
            except Exception as error:
                steps = "\n".join(patrol.hub.log)
                raise AssertionError(f"seed={seed}: {error!r}\n{steps}") from error
        for name in ("success", "refused", "reopened", "raise", "short", "lose", "drift", "stale", "reverse", "bad"):
            self.assertGreater(seen[name], 10, name)

    def faults(self, rng, hub, seen):
        faults = {}
        for _ in range(rng.choice((0, 0, 0, 1, 1, 2))):
            kind = rng.choice(("raise", "short", "lose", "drift", "stale", "reverse", "bad"))
            keys = rng.choice(([rng.choice(CALLS)], CALLS, [("asc", 0), ("asc", 1)]))
            if kind in ("raise", "drift"):
                keys = [rng.choice(CALLS)]
            value = True
            if kind == "lose":
                value = {rng.choice(list(hub.rows))}
            elif kind == "stale":
                value, keys = max(0, len(hub.history) - rng.randint(2, 12)), rng.choice((keys, CALLS))
            elif kind == "drift":
                op = Random(rng.random())
                value = lambda target, op=op: target.random_op(op)
            elif kind == "bad":
                value = {rng.choice(hub.numbers() or [0]): rng.choice((dict(title=""), dict(updated_at="???")))}
            seen[kind] += 1
            for key in keys:
                faults.setdefault(key, {})[kind] = value
        return faults


if __name__ == "__main__":
    unittest.main()
