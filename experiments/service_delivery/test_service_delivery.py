"""AT-68/69. Synthetic accounts, logical time and integer amounts. No provider or network."""
import json
import sqlite3
import sys
import unittest
from collections import defaultdict
from itertools import permutations
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pyramid"))
from observe import submit


class Scope(NamedTuple):
    tenant: str
    contract: str
    product: str


class Grant(NamedTuple):
    version: int
    enabled: bool
    until: int


MCP = Scope("A", "1", "MCP")
EDITOR = Scope("A", "2", "UNCODE")
OTHER = Scope("B", "1", "MCP")
ACTIVE, ENDED = Grant(1, True, 10), Grant(2, False, 10)


class Service:
    """Model the contract authority and the provisioned state as separate stores."""
    def __init__(self, db):
        self.db = db
        db.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")
        self.authority = {}
        self.provisioned = {}
        self.no_sales = set()

    def open_contract(self, scope):
        if scope.product in self.no_sales or scope in self.authority:
            return False
        self.authority[scope] = ACTIVE
        return True

    def sync(self, scope):
        # Notification contains a scope only. Always read the latest confirmed revision.
        current = self.authority.get(scope)
        if current is None:
            return "unknown"
        previous = self.provisioned.get(scope)
        if previous and (previous.version > current.version or
                         (previous.version == current.version and previous != current)):
            return "conflict"
        if previous != current:
            self.provisioned[scope] = current
            return "changed"
        return "same"

    def start(self, scope, key, *, at=1, target="local", consent=None, via=None):
        # A UI is an optional second entitlement, not the identity of the operation.
        if via and (scope.tenant != via.tenant or via.product != "UNCODE"):
            return [403, None]
        for grant in ([scope, via] if via else [scope]):
            current = self.authority.get(grant)
            if not current or current != self.provisioned.get(grant):
                return [503, None]
            if not current.enabled or at >= current.until:
                return [403, None]
        if target not in ("local", "cloud"):
            return [400, None]
        # No automatic cloud fallback. This trial assumes one authorized user and project.
        request = json.dumps([scope, "user", "project", key])
        if target == "cloud" and consent != (scope, key, target, "input-v1", 40):
            return [403, None]
        return submit(self.db, request, json.dumps([target, "input-v1"]), "reject")


def reconcile(expected, received):
    """Expected usage is independent of provider receipts. No collection or automatic refund."""
    records = defaultdict(set)
    by_id = defaultdict(set)
    for scope, job, tx, amount in received:
        records[scope, job].add((tx, amount))
        by_id[scope.tenant, tx].add((scope, job))
    discrepancies = {}
    for key in expected.keys() | records.keys():
        values = records[key]
        if key not in expected:
            discrepancies[key] = "unexpected"
        elif not values or expected[key] is None:
            discrepancies[key] = "unconfirmed"
        elif len(values) > 1 or any(len(by_id[key[0].tenant, tx]) != 1 for tx, _ in values):
            discrepancies[key] = "conflict"
        else:
            _, amount = next(iter(values))
            if amount is None:
                discrepancies[key] = "unconfirmed"
            elif amount != expected[key]:
                discrepancies[key] = "over" if amount > expected[key] else "under"
    return discrepancies


def dispose(scope, manifest, acknowledgement, blockers, delete_authorized):
    """An authorized export is a separate operation from ordinary product access."""
    if not manifest or acknowledgement != (scope, manifest):
        return "awaiting-receipt"
    if blockers is None or blockers:
        return "retained"
    return "delete" if delete_authorized else "awaiting-authority"


class Delivery(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        self.service = Service(db)

    def activate(self, scope):
        self.assertTrue(self.service.open_contract(scope))
        self.assertEqual(self.service.sync(scope), "changed")

    def test_68_payment_reordering_after_termination(self):
        # Freeze the authority after cancellation, then deliver four delayed notices.
        notices = ["paid", "paid-retry", "renewed", "ended"]
        naive = restored = 0
        for order in permutations(notices):
            s = self.service
            s.authority[MCP] = ENDED
            s.provisioned[MCP] = ACTIVE
            naive_access = newly_granted = False
            for notice in order:
                naive_access = notice != "ended"
                s.sync(MCP)  # The event type itself never grants access.
                newly_granted |= s.start(MCP, "job")[0] in (200, 201)
            naive += naive_access
            restored += newly_granted
        self.assertEqual((naive, restored), (18, 0))
        self.assertEqual(s.db.execute("SELECT count(*) FROM receipt").fetchone(), (0,))

    def test_68_paid_but_not_provisioned_and_missing_notice(self):
        s = self.service
        self.assertTrue(s.open_contract(MCP))
        self.assertEqual(s.start(MCP, "job"), [503, None])
        # Reconcile from the account roster, including contracts with no notifications.
        self.assertEqual([s.sync(k) for k in s.authority], ["changed"])
        self.assertEqual(s.start(MCP, "job"), [201, 1])
        self.assertEqual(s.sync(MCP), "same")
        self.assertEqual(s.start(MCP, "job"), [200, 1])
        self.assertEqual(s.start(MCP, "job", at=10), [403, None])

    def test_68_partial_outage_and_revocation(self):
        s = self.service
        for scope in (MCP, EDITOR, OTHER):
            self.activate(scope)
        self.assertEqual(s.start(MCP, "x", via=EDITOR), [201, 1])
        self.assertEqual(s.start(OTHER, "x", via=EDITOR), [403, None])
        s.authority[EDITOR] = None
        self.assertEqual(s.sync(EDITOR), "unknown")
        self.assertEqual(s.start(MCP, "x", via=EDITOR), [503, None])
        self.assertEqual(s.start(MCP, "x"), [200, 1])
        self.assertEqual(s.start(OTHER, "x"), [201, 2])
        s.authority[EDITOR] = ENDED
        self.assertEqual(s.sync(EDITOR), "changed")
        self.assertEqual(s.start(MCP, "x", via=EDITOR), [403, None])
        s.authority[EDITOR] = ACTIVE
        self.assertEqual(s.sync(EDITOR), "conflict")
        self.assertEqual(s.start(MCP, "x", via=EDITOR), [503, None])
        self.assertEqual(s.start(MCP, "x"), [200, 1])

    def test_68_cloud_meter_reconciliation(self):
        s = self.service
        self.activate(MCP)
        self.activate(OTHER)
        self.assertEqual(s.start(MCP, "local"), [201, 1])
        consent = MCP, "compute", "cloud", "input-v1", 40
        self.assertEqual(s.start(MCP, "compute", target="cloud"), [403, None])
        self.assertEqual(s.start(OTHER, "compute", target="cloud", consent=consent), [403, None])
        for code in (201, 200):
            self.assertEqual(s.start(MCP, "compute", target="cloud", consent=consent), [code, 2])
        self.assertEqual(s.start(MCP, "compute"), [409, None])
        a, b = (MCP, 2), (OTHER, 2)
        expected = {a: 20, b: 30}
        exact = [(*a, "p", 20), (*b, "q", 30)]
        self.assertEqual(reconcile(expected, [*exact, exact[0]]), {})
        self.assertEqual(reconcile(expected, [(*a, "p", 30), (*b, "q", 20)]),
                         {a: "over", b: "under"})
        self.assertEqual(reconcile(expected, exact[:1]), {b: "unconfirmed"})
        self.assertEqual(reconcile(expected, [exact[0], (*b, "q", None)]), {b: "unconfirmed"})
        self.assertEqual(reconcile(expected, [*exact, (*a, "r", 20)]), {a: "conflict"})
        self.assertEqual(reconcile(expected, [*exact, (*a, "p", 30)]), {a: "conflict"})
        self.assertEqual(reconcile({a: 0}, [(*a, "p", 0)]), {})
        self.assertEqual(reconcile({a: None}, [(*a, "p", 0)]), {a: "unconfirmed"})
        self.assertEqual(reconcile(expected, [*exact, (MCP, 1, "s", 10)]),
                         {(MCP, 1): "unexpected"})

    def test_68_receipt_after_renewal(self):
        replacement = Scope("A", "3", "MCP")
        # Rebuild this export from the original operation, not from receipt time.
        original = (MCP, 2, "tx", 20)
        expected = {(MCP, 2): 20}
        observed = [(9, original), (11, original)]  # Renewal is at tick 10.
        occurred = {(MCP, 2): 9}  # Recorded by the original execution.
        naive = {(row[2], arrival) for arrival, row in observed}
        fixed = {(row[2], occurred[row[:2]]) for _, row in observed}
        self.assertEqual((len(naive), len(fixed)), (2, 1))
        self.assertEqual(reconcile(expected, [row for _, row in observed]), {})
        changed = (replacement, 2, "tx", 20)
        self.assertEqual(reconcile(expected, [original, changed]),
                         {(MCP, 2): "conflict", (replacement, 2): "unexpected"})

    def test_69_stop_sales_then_expire_then_migrate(self):
        s = self.service
        self.activate(MCP)
        self.activate(EDITOR)
        s.no_sales.add("MCP")
        s.authority[EDITOR] = Grant(2, True, 20)
        s.sync(EDITOR)
        self.assertFalse(s.open_contract(OTHER))
        self.assertEqual(s.start(MCP, "last", at=9), [201, 1])
        self.assertEqual(s.start(MCP, "last", at=10), [403, None])
        self.assertEqual(s.start(MCP, "last", at=10, via=EDITOR), [403, None])
        export = ("version-1", "bundle-2")
        for wrong in (None, (OTHER, export), (MCP, ("version-1", "bundle-1"))):
            self.assertEqual(dispose(MCP, export, wrong, set(), True), "awaiting-receipt")
        for why in ("active-run", "settlement", "retention", "sole-copy", "unknown-owner"):
            self.assertEqual(dispose(MCP, export, (MCP, export), {why}, True), "retained")
        self.assertEqual(dispose(MCP, export, (MCP, export), None, True), "retained")
        self.assertEqual(dispose(MCP, export, (MCP, export), set(), False), "awaiting-authority")
        self.assertEqual(dispose(MCP, export, (MCP, export), set(), True), "delete")

    def test_69_backup_does_not_resurrect_data_or_grant(self):
        s = self.service
        self.activate(MCP)
        self.activate(OTHER)
        old = {MCP: "payload-A", OTHER: "payload-B"}
        revoked = {MCP}  # Outside the old copy, available before restoring customer access.
        s.authority[MCP] = ENDED
        self.assertEqual(s.start(MCP, "restored"), [503, None])
        self.assertEqual(s.sync(MCP), "changed")
        self.assertEqual(s.start(MCP, "restored"), [403, None])
        self.assertEqual(s.start(OTHER, "restored"), [201, 1])
        self.assertIn(MCP, old.copy())
        restored = {key: data for key, data in old.items() if key not in revoked}
        self.assertEqual(restored, {OTHER: "payload-B"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
