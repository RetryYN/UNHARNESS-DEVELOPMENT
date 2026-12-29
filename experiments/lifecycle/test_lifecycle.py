"""Isolated product lifecycle experiments. No checkout, release target or service access."""
from collections import Counter
from hashlib import sha256
import json
import sqlite3
import unittest


def digest(data):
    return sha256(data).hexdigest()


ROOT = "out/site/cms/"
SOURCE = {ROOT + "code": b"tool-v1", ROOT + "test": b"check", ROOT + "config.sample": b"sample",
          ROOT + "db": b"private", "out/site/live": b"other product"}
EXPORT = ("code", "test", "config.sample")
ORIGINAL = {p: digest(SOURCE[ROOT + p]) for p in EXPORT}
REQUIRED = Counter(["test/domain", "test/line-endings"])
PARENT = ("parent", "test")
SECOND = ("second", "test")
OTHER = ("other", "test")


def extract():
    return {p: SOURCE[ROOT + p] for p in EXPORT}


def transfer(files, checks, *, accepted, remaining, preserved, active, old_writers):
    """Source declarations, independent CI observations and non-Git inventory are separate."""
    if {p: digest(b) for p, b in files.items()} != ORIGINAL:
        return "contents"
    checks = list(checks)
    if Counter(key for key, _ in checks) != REQUIRED or not all(ok is True for _, ok in checks):
        return "coverage"
    if remaining is None or remaining != preserved or active != [] or old_writers != []:
        return "old-use"
    if accepted != ("cms-maintainer", digest(package(files))):
        return "handoff"
    return "independent"


def package(files, data="data-1", schema=1, embedded=()):
    # Canonical bytes of this fixture, including data and component digests, not a source SHA.
    return json.dumps({"code": files["code"].hex(), "data": data, "schema": schema,
                       "embedded": sorted(embedded)}, sort_keys=True).encode()


def contents(bundle):
    return {digest(bundle), *json.loads(bundle)["embedded"]}


def outstanding(required, observations, withdrawn):
    """Missing readings include offline targets and recovery images, even after de-listing."""
    if not required:
        return {"inventory-unknown"}
    return {k for k in required | observations.keys()
            if observations.get(k) is None or contents(observations[k]) & withdrawn}


class Rollout:
    def __init__(self, initial):
        self.running = dict(initial)
        self.receipts = {}
        self.active = {}
        self.blocked = set()
        self.withdrawn = set()
        self.writes = Counter()
        self.incidents = []

    def resolve(self, target, pin):
        bundle = self.running[target]
        if digest(bundle) != pin or contents(bundle) & self.withdrawn or (target, pin) in self.blocked:
            return None
        return bytes.fromhex(json.loads(bundle)["code"])

    def apply(self, target, operation, bundle, *, tested, previous, readable=True, lost=False):
        h = digest(bundle)
        if h != tested or json.loads(bundle)["schema"] != 1:
            return "incompatible"
        if contents(bundle) & self.withdrawn or (target, h) in self.blocked:
            return "quarantined"
        if not readable:
            return "unknown"
        key = target, operation
        if key in self.receipts:
            if (h, previous) != self.receipts[key]:
                return "conflict"
            current = self.active[target] == operation and digest(self.running[target]) == h
            return "confirmed" if current else "superseded"
        if digest(self.running[target]) != previous:
            return "changed"
        self.running[target] = bundle
        self.active[target] = operation
        self.receipts[key] = h, previous  # the receiver keeps this even if the sender times out
        self.writes[target] += 1
        return "unknown" if lost else "deployed"

    def failed(self, target, operation, fallback):
        h, prior = self.receipts[target, operation]
        self.blocked.add((target, h))
        event = target, operation, h
        if event not in self.incidents:
            self.incidents.append(event)
        if self.active[target] != operation or digest(self.running[target]) != h:
            return "superseded"
        return self.apply(target, "restore/" + operation, fallback,
                          tested=prior, previous=h)


def effect(incident, repair, opportunities, observations):
    # Rows are (target, incident operation, running digest, opportunity, used, recurred).
    target, operation, _ = incident
    seen = {}
    for t, op, h, opportunity, used, recurred in observations:
        if (t, op, h) == (target, operation, repair):
            if opportunity in seen and seen[opportunity] != (used, recurred):
                return None
            seen[opportunity] = used, recurred
    if seen.keys() != opportunities:
        return None
    outcomes = [r for used, r in seen.values() if used]
    return None if not outcomes or None in outcomes else (sum(outcomes), len(outcomes))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.files = extract()
        self.old = package(self.files)
        self.v2 = package(dict(self.files, code=b"tool-v2"))
        self.fixed = package(dict(self.files, code=b"tool-v3"))
        self.fleet = Rollout({PARENT: self.old, SECOND: self.old, OTHER: b"independent"})
        self.ci = [(name, True) for name in REQUIRED]
        self.proof = dict(accepted=("cms-maintainer", digest(self.old)), active=[], old_writers=[],
                          remaining={"asset": "v1"}, preserved={"asset": "v1"})

    def send(self, target, op, bundle, **flags):
        return self.fleet.apply(target, op, bundle, tested=digest(bundle),
                                previous=digest(self.old), **flags)

    def test_66_handoff_and_originals(self):
        for change, result in [
            ({"accepted": None}, "handoff"), ({"remaining": None}, "old-use"),
            ({"accepted": ("cms-maintainer", digest(self.v2))}, "handoff"),
            ({"active": None}, "old-use"),
            ({"preserved": {"asset": "v0"}}, "old-use"), ({"active": ["job"]}, "old-use"),
            ({"old_writers": ["old checkout"]}, "old-use")
        ]:
            self.assertEqual(transfer(self.files, self.ci, **{**self.proof, **change}), result)
        self.assertEqual(transfer(dict(self.files, db=b"private"), self.ci, **self.proof), "contents")

    def test_66_ci_after_move(self):
        for wrong in ([], [self.ci[0], ("other", True)], self.ci[:1] * 2,
                      [self.ci[0], ("test/line-endings", False)]):
            self.assertEqual(transfer(self.files, wrong, **self.proof), "coverage")

    def test_66_to_67_round_trip(self):
        self.assertEqual(transfer(self.files, self.ci, **self.proof), "independent")
        f = self.fleet
        self.assertEqual(f.resolve(PARENT, digest(self.old)), SOURCE[ROOT + "code"])
        self.assertEqual(self.send(PARENT, "r1", self.v2, lost=True), "unknown")
        self.assertEqual(self.send(PARENT, "r1", self.v2, readable=False), "unknown")
        self.assertEqual(self.send(PARENT, "r1", self.v2), "confirmed")
        self.assertEqual(f.writes[PARENT], 1)
        self.assertEqual(f.resolve(PARENT, digest(self.v2)), b"tool-v2")
        self.assertIsNone(f.resolve(PARENT, digest(self.old)))
        self.assertEqual(f.resolve(SECOND, digest(self.old)), b"tool-v1")
        self.assertEqual(self.send(SECOND, "r1", self.v2), "deployed")
        self.assertEqual(f.failed(SECOND, "r1", self.old), "deployed")
        self.assertEqual(f.running, {PARENT: self.v2, SECOND: self.old, OTHER: b"independent"})
        for op in ("r1", "different"):
            self.assertEqual(self.send(SECOND, op, self.v2), "quarantined")
        self.assertEqual(self.send(SECOND, "r2", self.fixed), "deployed")
        self.assertEqual(f.failed(SECOND, "r1", self.old), "superseded")
        self.assertEqual(f.running[SECOND], self.fixed)
        self.assertEqual(f.writes, {PARENT: 1, SECOND: 3})
        self.assertEqual(len(f.incidents), 1)
        issue, repaired = f.incidents[0], digest(self.fixed)
        rows = [(SECOND, "r1", repaired, 1, False, False), (PARENT, "r1", repaired, 2, True, False),
                (SECOND, "r1", digest(self.v2), 3, True, False)]
        self.assertIsNone(effect(issue, repaired, {1}, rows))
        used = (SECOND, "r1", repaired, 4, True, False)
        self.assertIsNone(effect(issue, repaired, {1, 4, 5}, rows + [used]))
        self.assertEqual(effect(issue, repaired, {1, 4}, rows + [used, used]), (0, 1))
        self.assertIsNone(effect(issue, repaired, {1, 4}, rows + [used, (*used[:-1], True)]))

        # Withdraw v2 everywhere after locating a shared defect. A backup embeds it.
        f.withdrawn.add(digest(self.v2))
        image = package(self.files, embedded=[digest(self.v2)])
        slots = {"parent", "second", "offline", "backup"}
        reads = {"parent": f.running[PARENT], "second": f.running[SECOND], "backup": image}
        self.assertEqual(outstanding(slots, reads, f.withdrawn), {"parent", "offline", "backup"})
        self.assertIsNone(f.resolve(PARENT, digest(self.v2)))
        self.assertTrue(outstanding(set(), {}, f.withdrawn))
        self.assertEqual(self.send(SECOND, "restore-image", image), "quarantined")
        self.assertEqual(f.failed(PARENT, "r1", self.old), "deployed")
        reads.update(parent=f.running[PARENT], backup=self.fixed)
        self.assertEqual(outstanding(slots, reads, f.withdrawn), {"offline"})
        reads["offline"] = self.fixed
        self.assertFalse(outstanding(slots, reads, f.withdrawn))

    def test_67_operation_key_control(self):
        # Project the exact AT-25 lookup for product b after the rollback to old.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE restored(operation,product,target,PRIMARY KEY(operation,product))")
        db.execute("INSERT INTO restored VALUES ('r1','b',?)", (digest(self.v2),))

        def may_write(operation):
            return db.execute("SELECT target FROM restored WHERE operation=? AND product=?",
                              (operation, "b")).fetchone() is None

        self.assertFalse(may_write("r1"))
        self.assertTrue(may_write("different"))

    def test_67_data_and_compatibility(self):
        f = self.fleet
        changed = package(self.files, data="data-2")
        self.assertEqual(f.apply(PARENT, "data", changed, tested=digest(self.old),
                                 previous=digest(self.old)), "incompatible")
        self.assertEqual(self.send(PARENT, "schema", package(self.files, schema=2)), "incompatible")
        self.assertFalse(f.writes)
        self.assertEqual(self.send(PARENT, "one", self.v2), "deployed")
        self.assertEqual(self.send(PARENT, "one", self.fixed), "conflict")
        self.assertEqual(self.send(PARENT, "two", self.fixed), "changed")
        self.assertEqual(f.writes[PARENT], 1)

    def test_67_late_failure_for_same_bytes(self):
        f = self.fleet
        self.send(PARENT, "first", self.v2)
        f.apply(PARENT, "back", self.old, tested=digest(self.old), previous=digest(self.v2))
        self.send(PARENT, "second", self.v2)
        self.assertEqual(self.send(PARENT, "first", self.v2), "superseded")
        self.assertEqual(f.failed(PARENT, "first", self.old), "superseded")
        self.assertEqual(f.active[PARENT], "second")
        self.assertEqual(f.writes[PARENT], 3)
        self.assertIsNone(f.resolve(PARENT, digest(self.v2)))

    def test_67_never_restore_withdrawn_bytes(self):
        f = self.fleet
        self.send(PARENT, "one", self.v2)
        self.assertEqual(f.failed(PARENT, "one", self.fixed), "incompatible")
        f.withdrawn.add(digest(self.old))
        self.assertEqual(f.failed(PARENT, "one", self.old), "quarantined")
        self.assertEqual(f.running[PARENT], self.v2)
        self.assertEqual(len(f.incidents), 1)
