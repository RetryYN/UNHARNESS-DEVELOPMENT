"""AT-15. Run two projects against a temporary standalone install, using only MCP."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from observe_runtime import ROOT
from reconnect import LEGACY, META, Wire

sys.path.insert(0, str(ROOT / "unharness"))
import runtime
from process_plan import compile_plan
from project_manifest import target

# No original checkout on sys.path, project code, settings, model clients, or
# inherited credentials. Observe actual child PIDs after Popen succeeds.
BUNDLE = {
    "unharness": "runtime.py mcp_stdio.py mcp_project.py provider_tools.py project_manifest.py",
    "experiments/process_review": "review.py route.py",
    "experiments/research_quality": "evidence.py",
    "tools": "process_plan.py process_review.py process_route.py design_views.py design_relations.py design_tables.py",
    "docs/design": "process.json",
}
OBSERVE = """
import runpy, subprocess, sys
from pathlib import Path
log, program = sys.argv[1:3]
sys.path.insert(0, str(Path(program).parent))
sys.argv = sys.argv[2:]
def started(code, offset, value):
    child = sys._getframe(1).f_locals["self"]
    if str(Path(program).with_name("project_manifest.py")) in child.args:
        with open(log, "a") as f:
            print(child.pid, file=f)
mon = sys.monitoring
mon.use_tool_id(3, "manifest checks")
mon.register_callback(3, mon.events.PY_RETURN, started)
mon.set_local_events(3, subprocess.Popen.__init__.__code__, mon.events.PY_RETURN)
runpy.run_path(program, run_name="__main__")
"""


class ProjectTrial(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / "installed"
        for directory, files in BUNDLE.items():
            dest = self.bundle / directory
            dest.mkdir(parents=True)
            for name in files.split():
                shutil.copyfile(ROOT / directory / name, dest / name)
        (self.root / "home").mkdir()
        self.db = self.root / "host.db"
        self.log = self.root / "pids"
        self.log.touch()
        self.control = runtime.Control(self.db)

    def issue(self, project, data):
        directory = self.root / project
        directory.mkdir()
        (directory / "manifest.json").write_bytes(data)
        plan = compile_plan(dict(project=project, reason="manifest syntax", profile="Micro", risks=[]),
                            catalog=json.loads((self.bundle / "docs/design/process.json").read_text()))
        t = runtime.Ticket("client", "harness", project, "reader", "same-op", "run", runtime.revision(plan),
                           target(directory), "test", "v1", "reservation", "pool")
        rows = [dict(id="first", run=t.run, plan=t.plan, step=k, start=3*i, delivered=3*i+1, received=3*i+2)
                for i, k in enumerate(("scope", "spec", "red", "build"))]
        self.control.register(t)
        self.control.publish(t, plan, dict(run=t.run, plan=t.plan, target="test", as_of=20,
                                           covered=list(plan["steps"]), attempts=rows))
        self.control.limit(t, 1)
        self.control.grant(t, enabled=True, expires=runtime.now_ms() + 120000)
        return t

    @contextmanager
    def peer(self, t, *, legacy=False):
        python = sys.executable if legacy else os.environ["MCP_V2_PYTHON"]
        program = self.bundle / "unharness/mcp_project.py"
        cmd = [python, "-I", "-B", "-c", OBSERVE, self.log, program, self.db,
               self.root / t.project, t.tenant, t.contract, t.project, t.actor,
               "initialize" if legacy else "per-request"]
        with subprocess.Popen(cmd, cwd=self.root, env={"HOME": str(self.root / "home")},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            try:
                wire = Wire(proc)
                if legacy:
                    self.assertEqual(wire.hello(), LEGACY)
                yield wire
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=15), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def launches(self, count):
        pids = self.log.read_text().splitlines()
        self.assertEqual(len(pids), count)
        with runtime.transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], count)

    def test_isolated_projects_and_replay(self):
        valid = b'{"private":"opaque-value"}'
        a, b = self.issue("alpha", valid), self.issue("beta", b'{"private":')
        with self.peer(a) as first, self.peer(b, legacy=True) as second:
            passed = first.call(a.operation, _meta=META)
            self.assertEqual(passed["state"], "finished", passed)
            self.assertEqual(passed["target"], "utf8-json-object-v1:" + hashlib.sha256(valid).hexdigest())
            self.assertEqual(passed["verdict"], "pass")
            self.assertEqual(passed["evidence"], {"check": "utf8-json-object-v1", "exit_code": 0})
            self.assertEqual(passed["unverified"], ["project_schema", "project_behavior"])
            self.assertNotIn("opaque-value", json.dumps(passed))
            self.assertNotIn(str(self.root), json.dumps(passed))
            self.assertEqual(second.call(b.operation, "status"), {"state": "not_found"})
            failed = second.call(b.operation)
            self.assertEqual(failed["target"], b.target)
            self.assertEqual(failed["verdict"], "fail")
            self.assertEqual(failed["evidence"]["exit_code"], 10)
            for report in passed, failed:
                self.assertEqual(report["usage"], {"unit": "launch", "quantity": 1})
        (self.root / a.project / "manifest.json").write_bytes(b"{}")
        with self.peer(a, legacy=True) as old, self.peer(b) as new:
            for action in ("status", "dispatch"):
                self.assertEqual(old.call(a.operation, action), passed)
                self.assertEqual(new.call(b.operation, action, _meta=META), failed)
            self.control.set_history(a, readable=False)
            for action in ("status", "dispatch"):
                self.assertEqual(old.call(a.operation, action), {"state": "not_found"})
                self.assertEqual(new.call(b.operation, action, _meta=META), failed)
        self.launches(2)

    def test_input_substitution_and_withdrawal(self):
        t = self.issue("project", b"{}")
        path = self.root / t.project / "manifest.json"
        with self.peer(t) as wire:
            for field in ("directory", "command", "project", "target"):
                args = {"operation": t.operation, field: "untrusted"}
                result = wire.request("tools/call", dict(name="dispatch", arguments=args, _meta=META))
                self.assertEqual(result["error"]["code"], -32602)
            for data in (b"[]", None):
                if data is None:
                    other = self.root / "other.json"
                    other.write_bytes(b"{}")
                    path.unlink()
                    path.symlink_to(other)
                else:
                    path.write_bytes(data)
                self.assertEqual(wire.call(t.operation, _meta=META), {"state": "held", "reason": "target_changed"})
            self.control.revoke(t)
            self.assertEqual(wire.call(t.operation, _meta=META), {"state": "held", "reason": "authority"})
        self.launches(0)

    def test_inconclusive_is_not_failure(self):
        t = self.issue("integer", b'{"v":' + b"1" * 5000 + b"}")
        with self.peer(t) as wire:
            result = wire.call(t.operation, _meta=META)
            self.assertEqual(result["verdict"], "unverified")
            self.assertIn(result["evidence"]["check"], result["unverified"])
            self.assertEqual(result["usage"], {"unit": "launch", "quantity": 1})
            self.assertEqual(wire.call(t.operation, "status", _meta=META), result)
        self.launches(1)

    def test_missing_process_catalog(self):
        t = self.issue("incomplete", b"{}")
        (self.bundle / "docs/design/process.json").unlink()
        with self.peer(t) as wire:
            self.assertEqual(wire.call(t.operation, _meta=META), {"state": "reconcile"})
            self.assertEqual(wire.call(t.operation, "status", _meta=META), {"state": "not_found"})
        self.launches(0)


if __name__ == "__main__":
    if not os.environ.get("MCP_V2_PYTHON"):
        raise SystemExit("Set MCP_V2_PYTHON to the separate SDK 2 interpreter. See protocol.md.")
    unittest.main()
