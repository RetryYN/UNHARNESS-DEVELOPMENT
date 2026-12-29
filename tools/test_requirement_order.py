"""Roadmap and synthetic scheduling examples. No live tasks, external calls or approvals."""
import copy
import unittest

import design_views as views
from next_work import select, start_blockers
from process_plan import compile_plan
from requirement_order import COLUMNS, END, START, read_order, report


def example(features):
    """Synthetic priorities and prose, independent of the editable roadmap."""
    lines = [START, "|" + "|".join(COLUMNS) + "|", "|" + "---|" * len(COLUMNS)]
    for i, feature in enumerate(features):
        define, build = (1, 3) if i % 2 else (3, 1)
        lines.append(f"| {feature['id']} | P{define} | P{build} | deadline | route | question | risk | proof |")
    return "\n".join([*lines, END])


DOC = example(views.load()["changes"])
PROJECT = views.read(views.DESIGN / "examples/requirement-order.json")


def rows(**kwargs):
    return report(DOC, views.load(), **kwargs)


class RoadmapTest(unittest.TestCase):
    def check_inventory(self, document, known):
        listed = read_order(document)
        self.assertLessEqual(listed.keys(), known)
        self.assertEqual(set(listed), {f"F-{i:03}" for i in range(1, len(listed) + 1)})

    def test_roadmap_references_and_numbering(self):
        document = (views.ROOT / "ROADMAP.md").read_text(encoding="utf-8")
        self.check_inventory(document, {f["id"] for f in views.load()["changes"]})

    def test_development_phases_preserve_priorities_dependencies_and_acceptance(self):
        document = (views.ROOT / "ROADMAP.md").read_text(encoding="utf-8")
        data = views.load()
        all_rows = report(document, data, order="build")
        groups = [report(document, data, order="build", phase=i) for i in range(1, 5)]
        self.assertCountEqual([r for group in groups for r in group], all_rows)
        for group in groups:
            self.assertTrue(group)
            self.assertEqual(group, [r for r in all_rows if r in group])
        checks = {r["id"]: r for r in groups[1]}
        self.assertIn("F-009", checks["F-007"]["depends_on"])
        self.assertNotIn("F-009", checks)
        self.assertEqual([(c["id"], c["stage"]) for c in checks["F-010"]["cases"]], [("AT-13", "B")])

    def test_reject_invalid_phase_membership(self):
        document = (views.ROOT / "ROADMAP.md").read_text(encoding="utf-8")
        data = views.load()
        first = next(line for line in document.splitlines() if line.startswith("| 1 |") and "F-042" in line)
        for bad in ("", first + "\n" + first, first.replace("| 1 |", "| 5 |"),
                    first.replace("F-042", "F-999"), first.replace("F-042", "F-042・")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                report(document.replace(first, bad), data, phase=3)
        # Keep the inventory intact, but put F-007 before its prerequisite F-009.
        swapped = document.replace("F-007", "TEMP").replace("F-009", "F-007").replace("TEMP", "F-009")
        with self.assertRaises(ValueError):
            report(swapped, data, phase=1)
        with self.assertRaises(ValueError):
            report(document, data, phase=0)
        with self.assertRaises(ValueError):
            rows(phase=1)

    def test_catalog_can_grow_without_a_gap_in_the_proposal(self):
        features = [{"id": f"F-{i:03}"} for i in range(1, 5)]
        known = {f["id"] for f in features}
        self.check_inventory(example(features[:-1]), known)
        with self.assertRaises(AssertionError):
            self.check_inventory(example(features[::2]), known)
        with self.assertRaises(AssertionError):
            self.check_inventory(example(features), known - {"F-004"})

    def test_inventory(self):
        actual = rows()
        source = views.load()["changes"]
        self.assertEqual({f["id"] for f in source}, {r["id"] for r in actual})
        self.assertEqual({c["id"] for f in source for c in f["cases"]},
                         {c["id"] for r in actual for c in r["cases"]})
        self.assertTrue(all("expect" not in c for r in actual for c in r["cases"]))

    def test_order_is_separate(self):
        d, b = rows(), rows(order="build")
        self.assertEqual([r["define"] for r in d], sorted(r["define"] for r in b))
        self.assertEqual([r["build"] for r in b], sorted(r["build"] for r in d))
        self.assertTrue(any(r["define"] < r["build"] for r in d))
        self.assertTrue(any(r["define"] > r["build"] for r in d))

    def test_change_of_definition_order_does_not_change_execution(self):
        source = views.load()
        first, second = source["changes"][:2]
        key = first["id"]
        one = rows(focus=[key])[0]
        revised = DOC.replace(f"| {key} | P3 | P1 | deadline |", f"| {key} | P0 | P1 | revised |")
        two = report(revised, source, focus=[key])[0]
        self.assertEqual(two, dict(one, define=0, moment="revised"))
        self.assertEqual(report(revised, source)[0]["id"], key)
        self.assertEqual(rows()[0]["id"], second["id"])
        changed = revised.replace(f"| {key} | P0 | P1 |", f"| {key} | P0 | P4 |")
        self.assertEqual(report(changed, source, order="build")[-1], dict(two, build=4))

    def test_reverse_lookup_and_dependency_closure(self):
        self.assertEqual(rows(focus=["AT-51"]), rows(focus=["UH-42"]))
        self.assertEqual(rows(focus=["AT-51"])[0]["id"], "F-042")
        auth = rows(focus=["F-009"])[0]
        self.assertIn("F-012", auth["impact"])
        self.assertNotIn("F-015", auth["impact"])
        self.assertEqual(auth["depends_on"], [])
        self.assertIn("F-042", {r["id"] for r in rows(focus=["R-013"])})

    def test_example_is_a_plan_only(self):
        plan = compile_plan(PROJECT)
        self.assertEqual(plan["mode"], "plan-only")
        self.assertEqual({r["id"]: r["scope"] for r in rows(project=PROJECT)},
                         {f: item["scope"] for f, item in plan["features"].items()})
        self.assertEqual(plan["features"]["F-017"]["scope"], "dependency")
        self.assertEqual(plan["features"]["F-045"]["scope"], "requested")

    def test_reject_incomplete_or_unknown(self):
        first = DOC.splitlines()[3]
        key = first.split("|")[1].strip()
        blanks = [first.replace(value, "") for value in ("deadline", "route", "question", "risk", "proof")]
        for bad in ("", first+"\n"+first, first.replace("P3", "P7"), first.replace("P1", "P-1"),
                    first.replace(key, "unknown"), *blanks):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                report(DOC.replace(first, bad), views.load())
        with self.assertRaises(ValueError):
            rows(focus=["unknown"])


class DecisionExample(unittest.TestCase):
    """The input represents an already checked decision. This does not interpret GitHub comments."""
    def setUp(self):
        def task(key, priority, worker, sources, needs=()):
            return dict(id=key, title=key, owners=[worker], priority=priority,
                        state="open", registered="2026-12-28T10:11:09+09:00", sources=sources,
                        needs=list(needs))

        self.board = {
            "workers": ["ci", "process", "ui", "integration"],
            "observed": {"decision": {"version": "new", "reviewed": True},
                         "tree": {"version": "after-61", "reviewed": False}},
            "tasks": [
                task("fix-61", 0, "ci", {"decision": "new"}),
                task("fix-63", 0, "process", {"decision": "new"}),
                task("ui-16", 1, "ui", {}),
                task("other", 2, "ci", {}),
                task("old", 0, "process", {"decision": "old"}),
                task("skip-60", 0, "integration", {"skip-approval": "yes"}),
                task("merge-63", 0, "integration", {"tree": "after-61"}, ["merged-61", "review-63"]),
            ]
        }

    def test_parallel_repairs_and_independent_work(self):
        before = copy.deepcopy(self.board)
        result = select(self.board)
        self.assertEqual(set(result["assigned"].values()), {"fix-61", "fix-63", "ui-16"})
        self.assertEqual(result["excluded"]["old"][0]["reason"], "source-changed")
        self.assertEqual(result["excluded"]["skip-60"][0]["reason"], "source-unavailable")
        self.assertEqual(self.board, before)

    def test_adoption_lifts_only_the_matching_wait(self):
        self.board["observed"]["decision"]["reviewed"] = False
        self.assertEqual(set(select(self.board)["assigned"].values()), {"other", "ui-16"})
        self.board["observed"]["decision"]["reviewed"] = True
        self.assertTrue(start_blockers(self.board, "skip-60", "integration"))
        self.assertFalse(start_blockers(self.board, "fix-61", "ci"))

    def test_recheck_only_affected_tree(self):
        self.board["observed"]["tree"] = {"version": "before-61", "reviewed": True}
        reasons = {b["reason"] for b in start_blockers(self.board, "merge-63", "integration")}
        self.assertEqual(reasons, {"source-changed", "dependency-unknown"})
        self.assertFalse(start_blockers(self.board, "ui-16", "ui"))
        self.board["observed"]["tree"] = {"version": "after-61", "reviewed": False}
        reasons = {b["reason"] for b in start_blockers(self.board, "merge-63", "integration")}
        self.assertIn("source-unreviewed", reasons)

    def test_reserved_and_missing_information(self):
        self.board["tasks"][0]["state"] = "reserved"
        del self.board["observed"]["decision"]
        result = select(self.board)
        self.assertEqual(result["excluded"]["fix-61"][0]["reason"], "reserved")
        self.assertEqual(result["excluded"]["fix-63"][0]["reason"], "source-unavailable")
        self.assertEqual(result["assigned"]["ui"], "ui-16")


if __name__ == "__main__":
    unittest.main()
