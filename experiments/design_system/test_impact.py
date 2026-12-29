"""DS-5/6, AT-62/63. Optional local rehearsal. No production deployment or approval."""
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from evidence import read_events, sample_events
from prepare import inventory, preview, screen_inventory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "experiments" / folder) for folder in ("reuse", "pyramid")]
import test_measurements as meter
from observe import submit
from worktree_probe import _runner


class DesignImpact(unittest.TestCase):
    def test_offline_registry_and_observations(self):
        bindings = screen_inventory()
        rendered = preview()
        for screen, component in bindings.items():
            self.assertIn(f'<th scope="row">{screen}</th>', rendered)
            self.assertIn(component, rendered)
        self.assertNotIn("<script", rendered)
        self.assertNotIn("https:", rendered)
        summary = read_events(sample_events(bindings))
        self.assertEqual((summary["distinct"], summary["duplicates"], summary["failed"]),
                         (len(bindings), 1, 1))

    def test_incomplete_and_ambiguous_assignments(self):
        screens = "| SC-001 | Screen |"
        row = "| SC-001 | Sample 版 1 |"
        self.assertEqual(inventory(screens, row), {"SC-001": "Sample 版 1"})
        for rows in ("", row + "\n" + row, row.replace("SC-001", "SC-002"), row.replace(" 版 1", "")):
            with self.assertRaises(ValueError):
                inventory(screens, rows)

    def test_targets_and_missing_index(self):
        uncode = screen_inventory()
        self.assertEqual((len(uncode), len(set(uncode.values()))), (8, 5))
        # Second product is synthetic. Both products use exactly the same two pinned versions.
        products = {"uncode": uncode, "sample": {"list": "session-status 版 1", "cost": "usage-card 版 1"}}
        source = {(p, s, t): c for p, mapping in products.items() for s, c in mapping.items()
                  for t in ("light", "dark")}
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE idx(product, screen, theme, component, PRIMARY KEY(product,screen,theme))")
            db.executemany("INSERT INTO idx VALUES(?,?,?,?)", [(*r, c) for r, c in source.items()])
            affected = """SELECT product, screen, theme FROM idx
                          WHERE product='uncode' AND theme='light' OR component='session-status 版 1'"""
            theme = {r for r in source if r[0] == "uncode" and r[2] == "light"}
            component = {r for r, c in source.items() if c == "session-status 版 1"}
            self.assertEqual((len(source), len(theme), len(component)), (20, 8, 6))
            self.assertEqual(set(db.execute(affected)), theme | component)
            self.assertEqual(len(theme | component), 12)  # 14 checks, two shared inputs
            # Comparing counts alone misses a substitution, even when row count is unchanged.
            db.execute("UPDATE idx SET component='usage-card 版 1' WHERE screen='SC-003' AND theme='dark'")
            self.assertEqual((theme | component) - set(db.execute(affected)), {("uncode", "SC-003", "dark")})
            index = {(p, s, t): c for p, s, t, c in db.execute("SELECT * FROM idx")}
            selected = set(db.execute(affected)) if index == source else set(source)
            self.assertEqual(len(selected), 20)  # widen the check, not the release

    def test_selective_recovery(self):
        with TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as db:
            root = Path(tmp)
            tree = root / "main"
            tree.mkdir()
            git = _runner(root)
            git("init", "--template=", "-b", "main")
            versions = []
            for version in (1, 2):
                (tree / "theme").write_text("focus-" + str(version))
                git("add", "theme")
                git("commit", "-m", str(version))
                versions.append(git("rev-parse", "HEAD").strip())
            old, new = versions
            refs = ["refs/trial/" + s for s in ("uncode/light", "uncode/dark", "sample/light")]
            for ref in refs:
                git("update-ref", ref, old)
            db.execute("CREATE TABLE receipt(k UNIQUE, payload)")
            def deploy(operation, target):
                code, _ = submit(db, json.dumps([refs[0], operation]), target, "reject")
                if code == 201:
                    git("update-ref", refs[0], target, old)
                return code
            self.assertEqual(deploy("change", new), 201)
            self.assertEqual([git("show", r + ":theme") for r in refs], ["focus-2", "focus-1", "focus-1"])
            # A failed post-check requests restoration only for this theme.
            git("update-ref", refs[0], old, new)
            self.assertEqual(deploy("change", new), 200)
            self.assertEqual(deploy("change", old), 409)
            self.assertEqual([git("rev-parse", r).strip() for r in refs], [old] * 3)

    def test_intervention_and_regression(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(meter.SCHEMA)
            before = meter.Cohort(product="uncode", revision="old", condition="light/keyboard")
            after = before._replace(revision="new")
            def planned(cohort):
                return [meter.Fact(screen, "use", "opportunity", cohort=cohort)
                        for screen in ("SC-001", "SC-003")]
            for slot in planned(before) + planned(after):
                meter.register(db, slot)
            for slot in planned(before):
                meter.receive(db, slot, "used", 0, 0)
            self.assertEqual(meter.effect(db, before)[-2:], (0, 0))
            a, b = planned(after)
            for _ in range(2):
                meter.receive(db, a, "used", 1, 1)  # known defect reproduced on the same operation
            self.assertEqual(meter.effect(db, after)[-2:], (None, None))
            meter.receive(db, b, "used", 0, 0)
            self.assertEqual(meter.effect(db, after)[-2:], (.5, .5))
            meter.receive(db, a, "used", 0, 0)
            self.assertEqual(meter.effect(db, after)[-2:], (None, None))

    def test_reuse_requires_independent_inventory(self):
        # One attempt to reuse a pinned version per eligible screen/state, irrespective of result.
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(meter.SCHEMA)
            def count(cohort):
                return db.execute("""
                    WITH totals AS (
                      SELECT count(*) FILTER (WHERE status = 'used') reused,
                             count(*) FILTER (WHERE status NOT IN ('ineligible','unobserved')) eligible,
                             count(*) FILTER (WHERE status IS NULL OR status='unobserved') missing
                      FROM opportunity WHERE cohort=?)
                    SELECT reused,eligible,missing,CASE WHEN NOT missing THEN 1.0*reused/nullif(eligible,0) END
                    FROM totals""", (meter.encode(cohort),)).fetchone()
            cohort = meter.Cohort(product="uncode", condition="session-status 版 1")
            a, b, c, d = [meter.Fact(s, "use", "opportunity", cohort=cohort)
                          for s in ("list/wait", "detail/wait", "detail/error", "exclusive")]
            for slot in (a, b, c, d):
                meter.register(db, slot)
            for slot in (a, b, b):
                meter.receive(db, slot, "used", 0, 0)
            meter.receive(db, d, "ineligible")
            self.assertEqual(count(cohort), (2, 2, 1, None))
            other = a._replace(cohort=cohort._replace(revision="v3"))
            meter.register(db, other)
            meter.receive(db, other, "rejected")
            self.assertEqual(count(other.cohort), (0, 1, 0, 0))
            self.assertEqual(count(cohort._replace(revision="v4")), (0, 0, 0, None))
            meter.receive(db, c, "rejected")
            self.assertEqual(count(cohort), (2, 3, 0, 2 / 3))

    def test_exposure_does_not_authorize_reuse(self):
        a = dict(product="uncode", screen="SC-001", theme="light", component="session-status 版 1",
                 state="waiting", action="open", ok=True, intervention=False)
        b = dict(a, screen="SC-003", theme="dark", intervention=True)
        c = dict(a, product="sample", screen="list", intervention=None)
        rows = [a, a, b, c]
        summary = read_events(rows)
        self.assertEqual(summary["screensByComponent"], {"session-status 版 1": 3})
        self.assertEqual([summary[k] for k in ("duplicates", "interventions", "unknownIntervention")], [1, 1, 1])
        self.assertEqual(read_events(rows + [dict(a, ok=False)])["conflicts"], 1)
        # Same observations cannot tell whether the product contracts are compatible.
        scope = {(r["product"], r["screen"]) for r in rows}
        contracts = {k: "review-waiting" for k in scope}
        def propose(rework_minutes):
            if scope - contracts.keys() or rework_minutes is None:
                return "inspect"
            if len({contracts[k] for k in scope}) > 1:
                return "keep-specific"
            return "compare-settings" if rework_minutes else "reuse"
        self.assertEqual(propose(None), "inspect")
        self.assertEqual(propose(0), "reuse")
        self.assertEqual(propose(8), "compare-settings")
        contracts[("sample", "list")] = "customer-reply"
        self.assertEqual(propose(8), "keep-specific")
        del contracts[("sample", "list")]
        self.assertEqual(propose(8), "inspect")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--observations"]:
        print(json.dumps(read_events(json.loads(Path(sys.argv[2]).read_text())), ensure_ascii=False))
    else:
        unittest.main(verbosity=2)
