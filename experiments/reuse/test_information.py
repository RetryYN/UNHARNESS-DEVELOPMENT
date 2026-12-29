"""Offline checks on synthetic local projects. The policy and evidence are test inputs."""
import json
import sqlite3
import subprocess
import sys
import unittest
from ast import literal_eval
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

import casbin
from ast_grep_py import SgRoot
from jsonschema import Draft202012Validator as Schema
from sqlglot import exp, parse_one

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "modules/design_cycle"), str(ROOT / "tools")]
import design_views
from engine import decide, load_cartridge
from incident_lookup import lookup
from routes import blockers, select_entry
from worktree_probe import _runner


def permissions():
    model = casbin.Model()
    model.load_model_from_text("""[request_definition]
r = sub, dom, obj, act
[policy_definition]
p = sub, dom, obj, act
[policy_effect]
e = some(where (p.eft == allow))
[matchers]
m = r.sub == p.sub && r.dom == p.dom && r.obj == p.obj && r.act == p.act
""")
    return casbin.Enforcer(model)


class InformationTrial(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = _runner(self.root)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.auth = permissions()

    def init(self, name="main"):
        (self.root / name).mkdir()
        self.git("init", "--template=", "-b", "main", at=name)

    def save(self, entries, name="main"):
        for path, content in entries.items():
            (self.root / name / path).write_text(content, encoding="utf-8")
        self.git("add", "--", *entries, at=name)
        self.git("commit", "-m", "trial", at=name)
        return self.git("rev-parse", "HEAD", at=name).strip()

    def test_05_two_repositories_one_claim_and_rebuilt_view(self):
        for key in ("main", "client"):
            self.init(key)
            initial = self.save({"change": "old"}, key)
            self.auth.add_policy("worker", key, "change", "edit")
            self.assertTrue(self.auth.enforce("worker", key, "change", "edit"))
            current = self.save({"change": key}, key)
            self.git("update-ref", "refs/trial/checked", current, at=key)
            accepted = current if key == "main" else initial
            self.git("update-ref", "refs/trial/accepted", accepted, at=key)
        barrier = Barrier(2)

        def claim(oid):
            barrier.wait(timeout=5)
            try:
                self.git("update-ref", "refs/trial/claim", oid, "", at="client")
                return True
            except subprocess.CalledProcessError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim, (initial, current))), 1)
        winner = self.git("rev-parse", "refs/trial/claim", at="client").strip()
        self.assertIn(winner, (initial, current))
        # A syntactically valid change outside the delegated path.
        if self.auth.enforce("worker", "main", "shared", "edit"):
            self.save({"shared": "unrelated"})
        self.assertFalse((self.root / "main/shared").exists())

        def pending():
            return {k for k in ("main", "client") if len(set(self.git(
                "rev-parse", "HEAD", "refs/trial/accepted", "refs/trial/checked", at=k).splitlines())) != 1}

        view = pending()
        self.assertEqual(view, {"client"})
        view.clear()
        self.assertEqual(pending(), {"client"})
        self.git("update-ref", "refs/trial/accepted", current, initial, at="client")
        self.assertEqual(pending(), set())

    def test_26_registry_state_and_theme(self):
        screens = design_views.load_scoped(["F-021"])[0]["links"]["screens"]
        screen = "SC-004"  # Original two-theme fixture. Full registry in ../design_system.
        self.assertIn(screen, screens)
        # "required" checks registration, "contains" checks the state set independently.
        validator = Schema({"required": ["input"], "properties": {"input": {
            "required": ["version", "states"], "properties": {"version": {"const": 2},
            "states": {"type": "array", "contains": {"const": "warning"}}}}}})
        full = {"input": {"version": 2, "states": ["normal", "warning"]}}
        for data, error in [({}, "required"), ({"input": {"version": 2, "states": ["normal"]}}, "contains"),
                            ({"input": dict(full["input"], version=1)}, "const"), (full, None)]:
            self.assertEqual([e.validator for e in validator.iter_errors(data)], [error] if error else [])
        self.init()
        a, b = (f"{screen}-{theme}.json" for theme in ("day", "night"))
        original = json.dumps(dict(full, video=True))
        base = self.save({a: original, b: original})
        self.save({a: json.dumps(full)})
        self.assertEqual(self.git("diff", "--name-only", base).splitlines(), [a])
        validator.validate(json.loads(self.git("show", "HEAD:" + a)))
        self.git("restore", "--source", base, "--", a)
        self.assertEqual(self.git("diff", base), "")

    def test_11_29_48_nine_runs_out_of_order_gap_and_revocation(self):
        self.db.execute("CREATE TABLE event(tenant, project, run, seq, state, PRIMARY KEY(tenant,project,run,seq))")
        keys = [("A", p, i) for p in ("alpha", "beta", "gamma") for i in range(3)]
        for _, project, _ in keys:
            self.auth.add_policy("report", "A", project, "read")
            self.auth.add_policy("owner", "A", project, "reply")
        self.db.executemany("INSERT INTO event VALUES (?,?,?,?,?)",
                            [(*key, 1, "waiting" if key == keys[0] else "running") for key in keys] +
                            [(*keys[0], 2, "disconnected"), (*keys[0], 3, "waiting"),
                             ("B", "alpha", 0, 1, "private")])

        def report():
            rows = self.db.execute("""SELECT tenant, project, run, seq, state FROM (
                SELECT *, row_number() OVER (PARTITION BY tenant,project,run ORDER BY seq DESC) AS rn
                FROM event) WHERE rn=1 ORDER BY run DESC""")
            return {(t, p, r): (n, s) for t, p, r, n, s in rows
                    if self.auth.enforce("report", t, p, "read")}

        view = report()
        self.assertEqual(set(view), set(keys))
        # Sequence 3 arrived before 2. Read history instead of inferring a stall.
        cursor = {key: 1 for key in keys}
        gaps = [key for key, (seq, _) in view.items() if seq > cursor[key] + 1]
        self.assertEqual(gaps, keys[:1])
        missing, = gaps
        history = self.db.execute("""SELECT seq, state FROM event
            WHERE (tenant,project,run)=(?,?,?) AND seq>? ORDER BY seq""", (*missing, cursor[missing])).fetchall()
        self.assertEqual(history, [(2, "disconnected"), (3, "waiting")])
        self.assertEqual(view[keys[0]], history[-1])
        def reply(actor, seq):
            if not self.auth.enforce(actor, *missing[:2], "reply"):
                return 0
            return self.db.execute("""INSERT INTO event
                SELECT tenant,project,run,seq+1,? FROM event
                WHERE (tenant,project,run)=(?,?,?) AND seq=? AND state='waiting'
                AND seq=(SELECT max(seq) FROM event WHERE (tenant,project,run)=(?,?,?))""",
                (actor, *missing, seq, *missing)).rowcount

        def latest(actor, key):
            if self.auth.enforce(actor, *key[:2], "read"):
                return self.db.execute("""SELECT seq,state FROM event
                    WHERE (tenant,project,run)=(?,?,?) ORDER BY seq DESC LIMIT 1""", key).fetchone()

        other = ("B", "alpha", 0)
        self.auth.add_policy("other", *other[:2], "read")
        self.assertIsNone(latest("report", other))
        self.auth.remove_policy("report", *missing[:2], "read")
        self.assertEqual(set(report()), set(keys[3:]))
        self.assertIn(missing, view)  # Revocation alone does not clear an old aggregate.
        self.assertIsNone(latest("report", missing))
        self.assertIsNone(latest("report", ("A", "alpha", 999)))
        self.assertEqual(latest("other", other), (1, "private"))

        # No aggregate lookup in the reply path. Simulate one revoked device.
        self.auth.add_policy("phone", *missing[:2], "reply")
        self.auth.remove_policy("phone", *missing[:2], "reply")
        self.assertEqual([reply("report", 3), reply("phone", 3), reply("owner", 1)], [0, 0, 0])
        self.assertEqual([reply("owner", 3), reply("owner", 3)], [1, 0])
        self.auth.add_policy("report", *missing[:2], "read")
        self.assertEqual(report()[missing], (4, "owner"))
        self.assertEqual(sum(s == "running" for n, s in report().values()), 8)

    def test_49_54_replay_redaction_and_usage_denominator(self):
        self.init()
        valid = "import sys\nprint(int(sys.argv[1]) >= 0)"
        bad = self.save({"a.py": valid.replace(">=", ">"), "b.py": valid})
        fixed = self.save({"a.py": valid})
        self.git("worktree", "add", "--detach", str(self.root / "before"), bad)
        self.auth.add_policy("support", "A", "a", "read")
        cases = [{"tenant": t, "product": "a", "case": 1, "text": "private", "signal": "invalid", "sha": bad}
                 for t in ("A", "B")]
        safe = [{k: row[k] for k in ("product", "case", "signal", "sha")} for row in cases
                if self.auth.enforce("support", row["tenant"], row["product"], "read")]
        self.assertEqual(safe, [{"product": "a", "case": 1, "signal": "invalid", "sha": bad}])
        self.assertEqual(self.git("rev-parse", "HEAD", at="before").strip(), safe[0]["sha"])
        lead = lookup([safe[0]["signal"]], ["invalid", "retry"])
        self.assertEqual(lead["forward"][0]["status"], "partial")
        self.assertEqual(lead["reverse"][0]["status"], "uncovered")
        self.assertEqual(self.git("diff", "--name-only", bad, fixed).splitlines(), ["a.py"])

        def replay(where, value):
            return [subprocess.check_output([sys.executable, "-I", "-B", product + ".py", str(value)],
                    cwd=self.root / where, text=True, timeout=5).strip() for product in (safe[0]["product"], "b")]

        self.assertEqual(replay("before", 0), ["False", "True"])
        self.assertEqual(replay("before", 1), ["True", "True"])
        self.assertEqual(replay("main", 0), ["True", "True"])
        self.db.execute("CREATE TABLE use_log(sha,run,status,intervention)")
        self.db.executemany("INSERT INTO use_log VALUES (?,?,?,?)", [
            (bad, 1, "used", 1), (fixed, 2, "used", 0), (fixed, 3, "used", 1), (fixed, 3, "used", 1),
            (fixed, 4, "unobserved", None), (fixed, 5, "not_shown", None), (fixed, 6, "rejected", None)])
        rate = """SELECT 1.0*count(DISTINCT run) FILTER(WHERE intervention=1)/count(DISTINCT run)
                  FROM use_log WHERE sha=? AND status='used'"""
        self.assertEqual(self.db.execute(rate, (fixed,)).fetchone(), (0.5,))
        self.assertEqual(self.db.execute(rate, ("absent",)).fetchone(), (None,))

    def test_51_55_scoped_revisions_and_missing_links(self):
        self.init()
        request = design_views.load_scoped(["F-042"])[0]
        screens = ["left", "right"]  # Two synthetic targets of one design request.
        action = design_views.packet({"changes": [request]}, "AT-51")["action"]
        original = json.dumps(request, ensure_ascii=False)
        base = self.save({s: original for s in screens})
        request["cases"][0]["expect"] += "（改訂）"
        design_views.validate_features([request], scoped=True)
        self.assertEqual(design_views.packet({"changes": [request]}, "AT-51")["action"], action)
        revised = json.dumps(request, ensure_ascii=False)
        local = self.save({screens[0]: revised, "proposal": "not approved"})
        both = self.save({screens[1]: revised})
        self.assertEqual(self.git("show", base + ":" + screens[0]).rstrip(), original)
        # Fit the existing per-target evidence counter to a different kind of data.
        pack = load_cartridge("unharness")
        pack["rules"] = [{"kind": "review", "label": "review", "keys": ["accepted"], "minimum": 1}]

        def targets(ref):
            return {s: s + "/" + self.git("rev-parse", ref + ":" + s).strip() for s in screens}

        def holds(ref, receipts):
            return {s for s, target in targets(ref).items()
                    if decide(pack, target, 1, receipts)["status"] == "hold"}

        old = [{"target": t, "revision": 1, "kind": "review", "key": "accepted"} for t in targets(base).values()]
        self.assertEqual(holds(local, old), set(screens[:1]))
        self.assertEqual(holds(both, old), set(screens))
        partial = old + [dict(old[0], target=targets(both)[screens[0]])]
        self.assertEqual(holds(both, partial), set(screens[1:]))
        # An incomplete candidate list is self-consistent but misses an actual edit.
        indexed = {screens[0]}
        differences = set(self.git("diff", "--name-only", base, both).splitlines())
        self.assertEqual(differences - indexed, {screens[1], "proposal"})
        self.assertEqual(differences.intersection(screens) - indexed, holds(both, partial))

        # Remove an edge and its now unreachable node. The remaining graph still validates.
        sparse = [f for f in design_views.load_scoped(["F-039"]) if f["id"] != "F-018"]
        sparse[0]["depends_on"].remove("F-018")
        design_views.validate_features(sparse, scoped=True)
        def cases(features):
            return {(f["id"], c["id"]) for f in features for c in f["cases"]}
        expected = cases(design_views.load_scoped(["F-039"]))
        self.assertEqual(expected - cases(sparse), {("F-018", "AT-23")})

    def test_53_40_dynamic_target_and_unobserved_alternative(self):
        self.init()
        src = '''import sqlite3, sys
from sqlite3 import connect as open_db
def first():
    return sqlite3.connect("main.db")
def second():
    return sqlite3.connect(sys.argv[2])
def fallback():
    return open_db("backup.db")
db = {"a":first,"b":second,"c":fallback}[sys.argv[1]]()
db.execute("SELECT name FROM sqlite_schema").fetchall()
print(db.execute("PRAGMA database_list").fetchone()[2])
'''
        rev = self.save({"app.py": src})
        source = self.git("show", rev + ":app.py")
        tree = SgRoot(source, "python").root()
        static = {}
        for call in tree.find_all(pattern="sqlite3.connect($FILE)"):
            route = next(a.field("name").text() for a in call.ancestors() if a.kind() == "function_definition")
            arg = call.get_match("FILE")
            static[route] = literal_eval(arg.text()) if arg.kind() == "string" else None
        self.assertEqual(static, {"first": "main.db", "second": None})  # Alias absent.
        sql = tree.find(pattern="db.execute($SQL)").get_match("SQL")
        tables = [t.name for t in parse_one(literal_eval(sql.text()), read="sqlite").find_all(exp.Table)]
        self.assertEqual(tables, ["sqlite_schema"])

        def observed(route, database):
            path = subprocess.check_output([sys.executable, "-I", "-B", "app.py", route, database],
                                           cwd=self.root / "main", text=True, timeout=5)
            return Path(path.strip()).name

        declared = {"first", "second", "fallback", "obsolete"}
        logs = [("old", "fallback", "backup.db"), (rev, "first", observed("a", ""))]
        live = {route: path for sha, route, path in logs if sha == rev}
        self.assertEqual(declared - live.keys(), {"second", "fallback", "obsolete"})
        for database, shared in [("main.db", True), ("independent.db", False)]:
            live["second"] = observed("b", database)
            paths = {k: {k, v} for k, v in live.items()}
            self.assertEqual(select_entry(paths, ["first"]), "second")
            self.assertEqual(select_entry(paths, ["second"]), "first")
            self.assertIsNone(select_entry(paths, ["first", "second"]))
            cuts = blockers(paths)
            self.assertEqual(("main.db",) in cuts, shared)
            self.assertIn(("first", "second"), cuts)
        self.assertNotIn("fallback", live)
        # One newly observed route invalidates the prior two-route cut.
        live["fallback"] = observed("c", "")
        self.assertEqual(live["fallback"], "backup.db")
        self.assertNotIn(("first", "second"), blockers({k: {k, v} for k, v in live.items()}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
