"""Local, synthetic AT-27/28/32 comparisons. No credentials or remote runtime."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from allowance import Ledger, Policy, Window
from benchmarks import Suite
from continuation import Route
from placement import Candidate, Need, Task, place
from check_selection import audit, check
from crosswalk import ROOT, named_owner, refs, trace


WEEK = Window("tenant", "plan", "account", "shared", "week", 0, 700, "point")
MONTH = replace(WEEK, kind="month", end=3000)
EVAL = replace(WEEK, pool="evaluation")
GENERAL = replace(WEEK, pool="general")
ROUTE = Route("openai", "fixed", "stub", "offline", "v1")
SUITE = Suite("implementation", "tasks", "fixed", "rubric", ("case",), ("case",), "point")


def book(ledger, op, n, *windows, purpose="work"):
    task = Task("tenant", "plan", "example", op, "rev", purpose, SUITE, 1)
    needs = tuple(Need(w, n) for w in windows)
    candidate = Candidate(task, ROUTE, None, needs, 90)
    return place(ledger, task, [candidate], 10, reserve=True, pin=ROUTE.key())["state"]


def configure(db, limit):
    ledger = Ledger(db)
    ledger.configure(WEEK, Policy(cap=10))
    ledger.configure(MONTH, Policy(cap=limit))
    ledger.configure(EVAL, Policy(cap=3))
    ledger.configure(GENERAL, Policy(cap=7))
    return ledger


def compare(root):
    for guarded in (False, True):
        db = configure(root / f"split-{guarded}.db", 10)
        regular = (WEEK, MONTH, GENERAL) if guarded else (WEEK, MONTH)
        statuses = [book(db, "first", 7, *regular), book(db, "next", 3, *regular),
                    book(db, "check", 3, WEEK, MONTH, EVAL, purpose="benchmark")]
        print("general cap", guarded, statuses, "weekly held", db.balance(WEEK, 11).unreflected)
    for supplied in (False, True):
        db = configure(root / f"month-{supplied}.db", 0)
        windows = (WEEK, MONTH) if supplied else (WEEK,)
        print("month supplied", supplied, book(db, "job", 1, *windows),
              "weekly held", db.balance(WEEK, 11).unreflected)


class Comparison(unittest.TestCase):
    def test_reading_lists_and_current_selection(self):
        owners, links = trace()
        self.assertTrue(links)
        self.assertLess(set(links), set(owners))
        self.assertTrue(all(locations for locations in links.values()))
        groups, cases, examples = check()
        self.assertTrue(0 < groups <= cases <= len(owners))
        self.assertGreater(examples, 0)

    def test_missing_acceptance_row_and_changed_owner_are_rejected(self):
        features = [json.loads(p.read_bytes()) for p in (ROOT / "docs/design/features").glob("F-*.json")]
        requirements = (ROOT / "REQUIREMENTS.md").read_text(encoding="utf-8")
        acceptance = (ROOT / "ACCEPTANCE.md").read_text(encoding="utf-8")
        examples = (ROOT / "experiments/independent/coverage.md").read_text(encoding="utf-8")
        row = next(line for line in acceptance.splitlines() if line.startswith("| AT-20 |"))
        for replacement in ("", row + "\n" + row, row.replace("UH-16", "UH-17")):
            self.assertNotEqual(row, replacement)
            with self.assertRaises(ValueError):
                audit(requirements, acceptance.replace(row, replacement), features, examples)
        changed = examples.replace("AT-09・11・69", "AT-09・11・70")
        self.assertNotEqual(examples, changed)
        with self.assertRaises(ValueError):
            audit(requirements, acceptance, features, changed)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = configure(Path(temp.name) / "ledger.db", 10)

    def test_ids_and_wrong_owner(self):
        self.assertEqual(refs("権限はF-009・003とNF-004", "F"), {9, 3})
        self.assertEqual(refs("AT-31〜33", "AT"), {31, 32, 33})
        with self.assertRaises(ValueError):
            named_owner({22}, {32}, {32: 25})

    def test_separate_cap_both_orders(self):
        for i, order in enumerate((("work", "benchmark"), ("benchmark", "work"))):
            with self.subTest(first=order[0]):
                db = configure(self.db.path.with_name(f"split-{i}.db"), 10)
                for purpose in order:
                    n, extra = (7, GENERAL) if purpose == "work" else (3, EVAL)
                    self.assertEqual(book(db, purpose, n, WEEK, MONTH, extra,
                                          purpose=purpose), "reserved")
                    if purpose == "work":
                        self.assertEqual(book(db, "other", 3, WEEK, MONTH, GENERAL), "waiting")
                self.assertEqual(db.balance(WEEK, 11).unreflected, 10)

    def test_month_lowered_after_reservation(self):
        self.assertEqual(book(self.db, "active", 6, WEEK, MONTH), "reserved")
        self.db.configure(MONTH, Policy(cap=5))
        self.assertEqual(book(self.db, "active", 6, WEEK, MONTH), "existing")
        self.assertEqual(book(self.db, "later", 1, WEEK, MONTH), "waiting")
        for w in (WEEK, MONTH):
            self.assertEqual(self.db.balance(w, 11).unreflected, 6)


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        compare(Path(temp))
    unittest.main()
