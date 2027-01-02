"""Two synthetic repositories behind one MCP connection. The SDK is replaced by a stub that keeps its handlers."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import mcp_project
import mcp_stdio
import project_manifest as manifest
import runtime as rt
from process_plan import compile_plan
from test_project_manifest import set_junction

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "docs/design/process.json").read_text(encoding="utf-8"))
META = {mcp_stdio.VERSION: mcp_stdio.PROTOCOL, mcp_stdio.CAPABILITIES: {}}
ELSEWHERE = {"state": "held", "reason": "repository"}


class MCPError(Exception):
    pass


class Connection:
    """Run the real adapter and its handlers, without the optional SDK or its wire format."""
    def __init__(self, receiver, **options):
        handlers = {}

        class Server:
            def __init__(self, name, *, version, on_list_tools, on_call_tool):
                handlers.update(list=on_list_tools, call=on_call_tool)

        def module(name, **names):
            result = ModuleType(name)
            result.__dict__.update(names)
            return result

        types = module("mcp.types", **{name: SimpleNamespace for name in
                                       ("ListToolsResult", "Tool", "CallToolResult", "TextContent")})
        fakes = {"anyio": module("anyio", to_thread=SimpleNamespace(run_sync=asyncio.to_thread)),
                 "mcp": module("mcp", MCPError=MCPError, types=types), "mcp.types": types,
                 "mcp.server": module("mcp.server", Server=Server),
                 "mcp.server.stdio": module("mcp.server.stdio", stdio_server=None)}

        def run(function):
            # Server construction precedes any stream. Stop there and keep the handlers.
            try:
                function().send(None)
            except TypeError:
                pass

        fakes["anyio"].run = run
        with patch.dict(sys.modules, fakes), patch.object(mcp_stdio, "version", return_value="2.0.0"):
            mcp_stdio.serve(receiver, **options)
        self.handlers = handlers

    def request(self, kind, **params):
        context = SimpleNamespace(params=dict(params, _meta=META), protocol_version=mcp_stdio.PROTOCOL)
        return asyncio.run(self.handlers[kind](context, None))

    def call(self, name, **arguments):
        result = self.request("call", name=name, arguments=arguments)
        assert json.loads(result.content[0].text) == result.structured_content
        return result.structured_content

    def tools(self):
        return {t.name: t.input_schema for t in self.request("list").tools}


class RepositoryCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.entries = []
        for project in ("alpha", "beta"):
            self.add(project)
        self.alpha, self.beta = (self.issue(project) for project in ("alpha", "beta"))

    def add(self, project):
        (self.root / project).mkdir()
        self.write(project, b"{}")
        entry = dict(db=str(self.root / (project + ".db")), directory=str(self.root / project),
                     tenant="client", contract="harness", project=project, actor="worker")
        rt.Control(entry["db"])
        mcp_project.bind_repository(entry["db"], "client", "harness", project, entry["directory"])
        self.entries.append(entry)

    def write(self, project, data):
        (self.root / project / "manifest.json").write_bytes(data)

    def control(self, project):
        return rt.Control(self.root / (project + ".db"))

    def issue(self, project, operation="same-op", run="run", publish=True):
        plan = compile_plan(dict(project=project, reason="manifest", profile="Micro", risks=[]), catalog=CATALOG)
        t = rt.Ticket("client", "harness", project, "worker", operation, run, rt.revision(plan),
                      manifest.target(self.root / project), "test", "v1", "lease-" + operation, "pool")
        rows = [dict(id="first", run=run, plan=t.plan, step=step, start=3*i, delivered=3*i+1, received=3*i+2)
                for i, step in enumerate(("scope", "spec", "red", "build"))]
        control = self.control(project)
        control.register(t)
        if publish:
            control.publish(t, plan, dict(run=run, plan=t.plan, target="test", as_of=20,
                                          covered=list(plan["steps"]), attempts=rows))
        control.limit(t, 5)
        self.grant(t)
        return t

    def grant(self, t):
        self.control(t.project).grant(t, enabled=True, expires=rt.now_ms() + 120000)

    def connect(self, entries=None):
        return Connection(mcp_project.Repositories(self.entries if entries is None else entries),
                          specs=mcp_project.Repositories.TOOLS)

    def launches(self, project):
        with closing(sqlite3.connect(self.root / (project + ".db"))) as db:
            return db.execute("SELECT op,state,code FROM launches ORDER BY op").fetchall()

    def groups(self, wire, repository):
        listed = wire.call("operations", repository=repository)
        self.assertEqual((listed["state"], listed["repository"]), ("listed", repository), listed)
        return {name: [row["operation"] for row in listed[name]]
                for name in ("unprocessed", "confirmed", "unresolved")}


class TwoRepositories(RepositoryCase):
    def test_same_operation_id_stays_in_the_named_repository(self):
        wire = self.connect()
        first = wire.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((first["state"], first["verdict"], first["repository"]), ("finished", "pass", "alpha"))
        self.assertEqual(wire.call("status", repository="beta", operation="same-op"),
                         {"state": "not_found", "repository": "beta"})
        self.assertEqual(self.launches("beta"), [])
        for name in ("dispatch", "status"):
            self.assertEqual(wire.call(name, repository="gamma", operation="same-op"),
                             dict(ELSEWHERE, repository="gamma"))
        self.assertEqual(wire.call("operations", repository="gamma"), dict(ELSEWHERE, repository="gamma"))
        self.assertEqual(len(self.launches("alpha")), 1)

    def test_swapped_or_unrecorded_location_is_refused_without_changes(self):
        # Equal content gives both repositories the same target digest.
        self.assertEqual(self.alpha.target, self.beta.target)
        swapped = [dict(a, directory=b["directory"]) for a, b in zip(self.entries, reversed(self.entries))]
        with closing(sqlite3.connect(self.entries[1]["db"])) as db, db:
            db.execute("DELETE FROM repository_bindings")
        for entries, repository in ((swapped, "alpha"), (self.entries, "beta")):
            with self.subTest(repository=repository), patch.object(rt.subprocess, "Popen") as spawn:
                wire = self.connect(entries)
                before = (self.root / (repository + ".db")).read_bytes()
                for name in ("dispatch", "status"):
                    self.assertEqual(wire.call(name, repository=repository, operation="same-op"),
                                     dict(ELSEWHERE, repository=repository))
                self.assertEqual(wire.call("operations", repository=repository),
                                 dict(ELSEWHERE, repository=repository))
                self.assertEqual((self.root / (repository + ".db")).read_bytes(), before)
                spawn.assert_not_called()

    def test_recorded_location_also_guards_a_single_repository_connection(self):
        ids = ("client", "harness", "alpha", "worker")
        crossed = mcp_project.ProjectReceiver(self.entries[0]["db"], *ids, directory=self.root / "beta")
        self.assertEqual(crossed.dispatch("same-op"), ELSEWHERE)
        self.assertEqual(crossed.status("unknown"), {"state": "not_found"})
        self.assertEqual(self.launches("alpha"), [])
        with self.assertRaises(ValueError):
            mcp_project.bind_repository(self.entries[0]["db"], *ids[:3], self.root / "beta")
        mcp_project.bind_repository(self.entries[0]["db"], *ids[:3], self.root / "alpha")
        right = mcp_project.ProjectReceiver(self.entries[0]["db"], *ids, directory=self.root / "alpha")
        self.assertEqual(right.dispatch("same-op")["state"], "finished")

    def test_platform_without_pinned_reads_refuses_without_claiming(self):
        limited = SimpleNamespace(**{k: v for k, v in vars(os).items() if k != "O_DIRECTORY"} | {"name": "other"})
        wire = self.connect()
        with patch.object(manifest, "os", limited):
            self.assertEqual(manifest.check(self.root / "alpha", self.alpha.target), manifest.UNVERIFIED)
            self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op"),
                             {"state": "held", "reason": "target_changed", "repository": "alpha"})
            row, = wire.call("operations", repository="alpha")["unprocessed"]
            self.assertFalse(row["current"])
        self.assertEqual(self.launches("alpha"), [])
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["state"], "finished")

    def test_ambiguous_configuration_is_rejected(self):
        a, b = self.entries
        for entries in ([], {}, [a, a], [a, dict(b, directory=a["directory"])], [a, dict(b, project="alpha")],
                        [dict(a, directory="alpha")], [dict(a, db="alpha.db")], [dict(a, actor="")],
                        [dict(a, actor=1)], [dict(a, command="x")], [{k: a[k] for k in a if k != "actor"}]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                mcp_project.Repositories(entries)

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_one_windows_directory_has_one_location(self):
        a, b = self.entries
        alpha = self.root / "alpha"
        link = self.root / "link"
        link.mkdir()
        set_junction(link, alpha)
        for spelling in (str(alpha).upper(), str(alpha).replace("\\", "/"), str(alpha) + "\\", str(alpha) + ".", str(link)):
            with self.subTest(spelling=spelling), self.assertRaisesRegex(ValueError, "ambiguous"):
                mcp_project.Repositories([a, dict(b, directory=spelling)])
        ids = ("client", "harness", "alpha")
        for form in ("\\\\?\\" + str(alpha), "//?/" + str(alpha), "\\\\localhost\\share\\alpha"):
            with self.subTest(form=form):
                for refused in (lambda: mcp_project.Repositories([a, dict(b, directory=form)]),
                                lambda: mcp_project.bind_repository(a["db"], *ids, form)):
                    with self.assertRaisesRegex(ValueError, "unsupported"):
                        refused()
                single = mcp_project.ProjectReceiver(a["db"], *ids, "worker", directory=form)
                self.assertEqual([single.dispatch("same-op"), single.status("same-op"), single.operations()],
                                 [ELSEWHERE] * 3)
        self.assertEqual(self.launches("alpha"), [])

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_redirected_project_is_held_without_claiming(self):
        project, away = self.root / "alpha", self.root / "away"
        receiver = self.connect()
        project.rename(away)
        project.mkdir()
        set_junction(project, away)
        # Checks the location rule too: the junction resolves to another directory.
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op")["state"], "held")
        project.rmdir()
        away.rename(project)
        (project / "manifest.json").unlink()
        (project / "manifest.json").mkdir()
        set_junction(project / "manifest.json", self.root / "beta")
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op"),
                         {"state": "held", "reason": "target_changed", "repository": "alpha"})
        self.assertEqual(self.launches("alpha"), [])
        (project / "manifest.json").rmdir()
        self.write("alpha", b"{}")
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_long_path_outside_ascii_completes(self):
        top = "\\\\?\\" + str(self.root / ("案件-é-" + "長" * 100))
        directory = os.path.join(top, "x" * 100, "y" * 100)
        os.makedirs(directory)
        self.addCleanup(shutil.rmtree, top)
        shutil.copyfile(self.root / "alpha/manifest.json", os.path.join(directory, "manifest.json"))
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("DELETE FROM repository_bindings")
        entry = dict(self.entries[0], directory=directory[4:])
        mcp_project.bind_repository(entry["db"], "client", "harness", "alpha", entry["directory"])
        result = self.connect([entry]).call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((result["state"], result["verdict"]), ("finished", "pass"), result)

    def test_refused_location_is_never_read(self):
        crossed = mcp_project.ProjectReceiver(self.entries[0]["db"], "client", "harness", "alpha", "worker",
                                              directory=self.root / "beta")
        with patch.object(manifest, "target") as read:
            self.assertEqual([crossed.operations(), crossed.status("same-op"), crossed.dispatch("same-op")],
                             [ELSEWHERE] * 3)
            read.assert_not_called()

    def test_check_without_a_verdict_is_unresolved(self):
        popen = subprocess.Popen

        def replaced(*args, **options):
            # Only the child sees the other input; the host finds the registered one again.
            self.write("alpha", b"[]")
            child = popen(*args, **options)
            child.wait(30)
            self.write("alpha", registered)
            return child

        registered = (self.root / "alpha/manifest.json").read_bytes()
        wire = self.connect()
        with patch.object(rt.subprocess, "Popen", replaced):
            result = wire.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((result["state"], result["verdict"]), ("finished", "unverified"))
        self.assertEqual(self.groups(wire, "alpha")["unresolved"], ["same-op"])
        # Neither side can be read: two unknown inputs are not the same input.
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE tasks SET ticket='{'")
        (self.root / "alpha/manifest.json").unlink()
        row, = wire.call("operations", repository="alpha")["unresolved"]
        self.assertIs(row["current"], False)

    def test_new_connection_separates_unprocessed_and_confirmed_work(self):
        self.issue("alpha", "later", run="second")
        self.control("alpha").set_history(self.issue("alpha", "hidden", run="third"), readable=False)
        for operation in ("not-mine", "same-op"):
            self.control("alpha").register(replace(self.alpha, actor="someone-else", operation=operation,
                                                   reservation="other"))
        first = self.connect()
        receipt = first.call("dispatch", repository="alpha", operation="same-op")
        del first
        second = self.connect()
        before = self.launches("alpha")
        self.assertEqual(self.groups(second, "alpha"),
                         {"unprocessed": ["later"], "confirmed": ["same-op"], "unresolved": []})
        self.assertEqual(self.groups(second, "beta"),
                         {"unprocessed": ["same-op"], "confirmed": [], "unresolved": []})
        self.assertEqual(self.launches("alpha"), before)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(second.call("dispatch", repository="alpha", operation="same-op"), receipt)
            spawn.assert_not_called()
        self.assertEqual(second.call("dispatch", repository="alpha", operation="later")["state"], "finished")
        self.assertEqual(self.groups(second, "alpha"),
                         {"unprocessed": [], "confirmed": ["later", "same-op"], "unresolved": []})

    def test_lost_receiver_is_unresolved_and_never_relaunched(self):
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'running',1,NULL,NULL)",
                       (self.alpha.namespace, "worker", "same-op", "pool", self.alpha.reservation))
        wire = self.connect()
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["state"], "running")
            spawn.assert_not_called()
        self.assertEqual(self.groups(wire, "alpha")["unresolved"], ["same-op"])
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["state"], "finished")

    def test_changed_input_marks_old_work_as_not_current(self):
        wire = self.connect()
        wire.call("dispatch", repository="alpha", operation="same-op")
        self.write("alpha", b'{"next":')
        self.issue("alpha", "next", run="second")
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="next")["verdict"], "fail")
        rows = wire.call("operations", repository="alpha")["confirmed"]
        self.assertEqual([(r["operation"], r["verdict"], r["current"]) for r in rows],
                         [("next", "fail", True), ("same-op", "pass", False)])

    def test_damaged_registration_does_not_hide_other_work(self):
        self.issue("alpha", "later", run="second")
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE tasks SET ticket='{' WHERE op='later'")
        self.assertEqual(self.groups(self.connect(), "alpha"),
                         {"unprocessed": ["same-op"], "confirmed": [], "unresolved": ["later"]})

    def test_hidden_work_stays_hidden_when_its_registration_is_damaged(self):
        self.control("alpha").set_history(self.issue("alpha", "hidden", run="second"), readable=False)
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE tasks SET ticket='{' WHERE op='hidden'")
        wire = self.connect()
        self.assertEqual(wire.call("status", repository="alpha", operation="hidden")["state"], "not_found")
        self.assertEqual(self.groups(wire, "alpha"), {"unprocessed": ["same-op"], "confirmed": [], "unresolved": []})

    def test_revocation_and_ledger_failure_stay_on_one_side(self):
        wire = self.connect()
        self.control("alpha").revoke(self.alpha)
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op"),
                         {"state": "held", "reason": "authority", "repository": "alpha"})
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["state"], "finished")
        ledger, away = self.root / "alpha.db", self.root / "away.db"
        ledger.rename(away)
        ledger.mkdir()
        for name, extra in (("dispatch", {"operation": "same-op"}), ("operations", {})):
            self.assertEqual(wire.call(name, repository="alpha", **extra),
                             {"state": "reconcile", "repository": "alpha"})
        self.assertEqual(self.groups(wire, "beta")["confirmed"], ["same-op"])
        ledger.rmdir()
        away.rename(ledger)
        self.grant(self.alpha)
        beta = self.launches("beta")
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["state"], "finished")
        self.assertEqual((len(self.launches("alpha")), self.launches("beta")), (1, beta))

    def test_running_check_does_not_block_the_other_repository(self):
        repositories = mcp_project.Repositories(self.entries)
        wire = Connection(repositories, specs=repositories.TOOLS)
        alpha = repositories.receivers["alpha"]
        entered, release, results = threading.Event(), threading.Event(), []
        wait = alpha._wait

        def slow(child, ticket):
            entered.set()
            release.wait(20)
            return wait(child, ticket)

        with patch.object(alpha, "_wait", side_effect=slow):
            thread = threading.Thread(target=lambda: results.append(
                wire.call("dispatch", repository="alpha", operation="same-op")))
            thread.start()
            try:
                self.assertTrue(entered.wait(20))
                other = self.connect()
                self.assertEqual(self.groups(other, "alpha")["unresolved"], ["same-op"])
                with patch.object(rt.subprocess, "Popen", wraps=subprocess.Popen) as spawn:
                    self.assertEqual(other.call("dispatch", repository="alpha", operation="same-op")["state"],
                                     "running")
                    spawn.assert_not_called()
                    self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["state"],
                                     "finished")
            finally:
                release.set()
                thread.join(20)
        self.assertEqual((results[0]["state"], results[0]["repository"]), ("finished", "alpha"))

    def test_late_result_from_replaced_worker_keeps_the_new_result(self):
        repositories = mcp_project.Repositories(self.entries)
        old = Connection(repositories, specs=repositories.TOOLS)
        receiver, newer = repositories.receivers["alpha"], []
        wait = receiver._wait

        def replaced(child, ticket):
            result = wait(child, ticket)
            # The child ended, but its receiver reports only after a replacement has finished.
            self.issue("alpha", "replacement", publish=False)
            newer.append(self.connect().call("dispatch", repository="alpha", operation="replacement"))
            return result

        with patch.object(receiver, "_wait", side_effect=replaced):
            late = old.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((late["state"], late["verdict"]), ("historical", "unverified"))
        self.assertEqual(newer[0]["state"], "finished")
        wire = self.connect()
        self.assertEqual(wire.call("status", repository="alpha", operation="replacement"), newer[0])
        self.assertEqual(self.groups(wire, "alpha"),
                         {"unprocessed": [], "confirmed": ["replacement"], "unresolved": ["same-op"]})


class Adapter(RepositoryCase):
    def test_calls_need_exactly_the_listed_text_fields(self):
        wire = self.connect()
        self.assertEqual({name: schema["required"] for name, schema in wire.tools().items()},
                         {"dispatch": ["repository", "operation"], "status": ["repository", "operation"],
                          "operations": ["repository"]})
        good = dict(repository="alpha", operation="same-op")
        for name, arguments in (("dispatch", {"operation": "same-op"}), ("dispatch", dict(good, directory="x")),
                                ("status", dict(good, repository=1)), ("status", dict(good, repository="alpha ")),
                                ("operations", good), ("operations", {}), ("receivers", {}), ("dispatch", None)):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(MCPError):
                wire.request("call", name=name, arguments=arguments)
        self.assertEqual(self.launches("alpha"), [])

    def test_single_repository_connection_is_unchanged(self):
        # A ledger that never recorded a location, as every existing one.
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("DROP TABLE repository_bindings")
        wire = Connection(mcp_project.ProjectReceiver(
            self.entries[0]["db"], "client", "harness", "alpha", "worker", directory=self.root / "alpha"))
        self.assertEqual({name: schema["required"] for name, schema in wire.tools().items()},
                         {"dispatch": ["operation"], "status": ["operation"]})
        self.assertEqual(wire.call("status", operation="same-op"), {"state": "not_found"})
        result = wire.call("dispatch", operation="same-op")
        self.assertEqual(set(result), {"state", "started", "finished", "code", "run", "target", "verdict", "evidence",
                                       "unverified", "usage"})
        self.assertEqual(wire.call("status", operation="same-op"), result)
        for name, arguments in (("operations", {}), ("dispatch", {"operation": ""}),
                                ("dispatch", {"operation": "same-op", "repository": "alpha"})):
            with self.subTest(name=name), self.assertRaisesRegex(MCPError, "Expected one operation ID"):
                wire.request("call", name=name, arguments=arguments)

    def test_command_line_serves_the_listed_repositories(self):
        # A stub package records what the installed entry point would serve.
        (self.root / "bin").mkdir()
        (self.root / "bin/mcp_stdio.py").write_text(
            "def serve(receiver, specs):\n"
            "    print(sorted(receiver.receivers), [s['name'] for s in specs],\n"
            "          receiver.status('beta', 'same-op')['state'])\n", encoding="utf-8")
        config = self.root / "repositories.json"
        config.write_text(json.dumps(self.entries), encoding="utf-8")
        code = ("import runpy, sys; sys.path[:0] = sys.argv[1:3]; program = sys.argv[3]; "
                "sys.argv = sys.argv[3:]; runpy.run_path(program, run_name='__main__')")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.root / "bin"), str(ROOT / "unharness"),
                                 str(ROOT / "unharness/mcp_project.py"), "--repositories", str(config)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout.strip()),
                         (0, "['alpha', 'beta'] ['dispatch', 'status', 'operations'] not_found"), result.stderr)


class RepositoryDependencies(RepositoryCase):
    """Host-owned cross-repository dependency gate (tests that fail before the change)."""

    def with_deps(self, mapping):
        entries = []
        for entry in self.entries:
            item = dict(entry)
            if entry["project"] in mapping:
                item["depends_on"] = mapping[entry["project"]]
            entries.append(item)
        return entries

    def test_invalid_depends_on_configuration_is_rejected(self):
        a, b = self.entries
        self.add("gamma")
        c = self.entries[2]
        dep = lambda repo, op="same-op": {"repository": repo, "operation": op}
        bad_configs = (
            [a, dict(b, depends_on=None)],
            [a, dict(b, depends_on="alpha")],
            [a, dict(b, depends_on=dep("alpha"))],
            [a, dict(b, depends_on=[1])],
            [a, dict(b, depends_on=[{"repository": "alpha"}])],
            [a, dict(b, depends_on=[{"repository": "alpha", "operation": "same-op", "extra": "x"}])],
            [a, dict(b, depends_on=[dep("", "same-op")])],
            [a, dict(b, depends_on=[dep("alpha", "")])],
            [a, dict(b, depends_on=[dep("alpha ", "same-op")])],
            [a, dict(b, depends_on=[dep("alpha", "same-op"), dep("alpha", "same-op")])],
            [a, dict(b, depends_on=[dep("beta")])],  # self dependency
            [a, dict(b, depends_on=[dep("missing")])],  # unregistered repository
            [dict(a, depends_on=[dep("beta")]), dict(b, depends_on=[dep("alpha")])],  # 2-repo cycle
            [dict(a, depends_on=[dep("beta")]), dict(b, depends_on=[dep("gamma")]),
             dict(c, depends_on=[dep("alpha")])],  # 3-repo cycle
        )
        for entries in bad_configs:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                mcp_project.Repositories(entries)
        # Public MCP tool schema does not expose depends_on to callers.
        wire = self.connect(self.with_deps({"beta": [dep("alpha")]}))
        self.assertEqual({name: schema["required"] for name, schema in wire.tools().items()},
                         {"dispatch": ["repository", "operation"], "status": ["repository", "operation"],
                          "operations": ["repository"]})
        with self.assertRaises(MCPError):
            wire.request("call", name="dispatch",
                         arguments={"repository": "beta", "operation": "same-op", "depends_on": []})

    def test_dependency_gate_holds_without_consuming_id_and_resumes_after_pass(self):
        entries = self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]})
        wire = self.connect(entries)
        before_beta = (self.root / "beta.db").read_bytes()
        with patch.object(rt.subprocess, "Popen") as spawn:
            held = wire.call("dispatch", repository="beta", operation="same-op")
            spawn.assert_not_called()
        self.assertEqual(held, {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unprocessed"}],
        })
        self.assertEqual((self.root / "beta.db").read_bytes(), before_beta)
        self.assertEqual(self.launches("beta"), [])
        # Upstream passes, then the same downstream operation ID succeeds.
        up = wire.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((up["state"], up["verdict"]), ("finished", "pass"))
        down = wire.call("dispatch", repository="beta", operation="same-op")
        self.assertEqual((down["state"], down["verdict"], down["repository"]), ("finished", "pass", "beta"))
        self.assertEqual(self.launches("beta"), [("same-op", "finished", 0)])
        # Even if upstream later becomes stale, re-dispatching the already-confirmed downstream op stays idempotent.
        self.write("alpha", b'{"changed": true}')
        with patch.object(rt.subprocess, "Popen") as spawn:
            again = wire.call("dispatch", repository="beta", operation="same-op")
            spawn.assert_not_called()
        self.assertEqual(again, down)

    def test_dependency_fixed_states_and_no_leak(self):
        def assert_held(wire, expected_deps, op="same-op"):
            with patch.object(rt.subprocess, "Popen") as spawn:
                res = wire.call("dispatch", repository="beta", operation=op)
                spawn.assert_not_called()
            self.assertEqual(res, {"state": "held", "reason": "dependency", "repository": "beta",
                                   "dependencies": expected_deps})
            text = json.dumps(res)
            self.assertNotIn(str(self.root), text)
            self.assertNotIn(".db", text)
            self.assertNotIn("manifest.json", text)
            self.assertNotIn("Error", text)

        # not_found (missing upstream op and hidden upstream op)
        wire = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "missing-op"}]}))
        assert_held(wire, [{"repository": "alpha", "operation": "missing-op", "state": "not_found"}])
        self.control("alpha").set_history(self.alpha, readable=False)
        wire_same = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]}))
        assert_held(wire_same, [{"repository": "alpha", "operation": "same-op", "state": "not_found"}])
        self.control("alpha").set_history(self.alpha, readable=True)

        # Unknown downstream operation must return not_found without leaking upstream state.
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="no-such-op"),
                         {"state": "not_found", "repository": "beta"})

        # running
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'running',1,NULL,NULL)",
                       (self.alpha.namespace, "worker", "same-op", "pool", self.alpha.reservation))
        assert_held(wire_same, [{"repository": "alpha", "operation": "same-op", "state": "running"}])

        # unresolved (stopped)
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE launches SET state='stopped', finished=2, code=-9 WHERE op='same-op'")
        assert_held(wire_same, [{"repository": "alpha", "operation": "same-op", "state": "unresolved"}])

        # failed (invalid manifest)
        self.write("alpha", b'{"broken":')
        self.issue("alpha", "bad-op", run="r2")
        wire_bad = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "bad-op"}]}))
        self.assertEqual(wire_bad.call("dispatch", repository="alpha", operation="bad-op")["verdict"], "fail")
        assert_held(wire_bad, [{"repository": "alpha", "operation": "bad-op", "state": "failed"}])

        # stale (passed on old input, then manifest changed)
        self.write("alpha", b"{}")
        self.issue("alpha", "good-op", run="r3")
        wire_good = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "good-op"}]}))
        self.assertEqual(wire_good.call("dispatch", repository="alpha", operation="good-op")["verdict"], "pass")
        self.write("alpha", b'{"v": 2}')
        assert_held(wire_good, [{"repository": "alpha", "operation": "good-op", "state": "stale"}])

        # unreadable (upstream manifest removed)
        (self.root / "alpha/manifest.json").unlink()
        assert_held(wire_good, [{"repository": "alpha", "operation": "good-op", "state": "unreadable"}])

        # undisclosed (defensive guard when a dependency is not visible on this connection)
        repos = mcp_project.Repositories(self.with_deps({"beta": [{"repository": "alpha", "operation": "good-op"}]}))
        repos.receivers.pop("alpha")
        wire_hidden = Connection(repos, specs=repos.TOOLS)
        assert_held(wire_hidden, [{"state": "undisclosed"}])
        self.assertEqual(self.launches("beta"), [])

    def test_dependency_stale_after_worker_replacement_and_late_result(self):
        entries = self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]})
        repositories = mcp_project.Repositories(entries)
        old = Connection(repositories, specs=repositories.TOOLS)
        receiver, newer = repositories.receivers["alpha"], []
        wait = receiver._wait

        def replaced(child, ticket):
            result = wait(child, ticket)
            self.issue("alpha", "replacement", publish=False)
            newer.append(self.connect(entries).call("dispatch", repository="alpha", operation="replacement"))
            return result

        with patch.object(receiver, "_wait", side_effect=replaced):
            late = old.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((late["state"], late["verdict"]), ("historical", "unverified"))
        self.assertEqual(newer[0]["state"], "finished")
        wire = self.connect(entries)
        with patch.object(rt.subprocess, "Popen") as spawn:
            held = wire.call("dispatch", repository="beta", operation="same-op")
            spawn.assert_not_called()
        self.assertEqual(held, {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "stale"}],
        })
        self.assertEqual(self.launches("beta"), [])

    def test_dependency_one_sided_ledger_outage_does_not_touch_downstream(self):
        entries = self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]})
        wire = self.connect(entries)
        before_beta = (self.root / "beta.db").read_bytes()
        ledger, away = self.root / "alpha.db", self.root / "away.db"
        ledger.rename(away)
        ledger.mkdir()
        try:
            held = wire.call("dispatch", repository="beta", operation="same-op")
            self.assertEqual(held, {
                "state": "held", "reason": "dependency", "repository": "beta",
                "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
            })
            self.assertEqual((self.root / "beta.db").read_bytes(), before_beta)
            self.assertEqual(self.groups(wire, "beta")["unprocessed"], ["same-op"])
        finally:
            ledger.rmdir()
            away.rename(ledger)
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["verdict"], "pass")

    def test_direct_dependency_only_in_three_repo_chain(self):
        self.add("gamma")
        self.issue("gamma")
        entries = self.with_deps({
            "beta": [{"repository": "alpha", "operation": "same-op"}],
            "gamma": [{"repository": "beta", "operation": "same-op"}],
        })
        wire = self.connect(entries)
        self.assertEqual(wire.call("dispatch", repository="gamma", operation="same-op"), {
            "state": "held", "reason": "dependency", "repository": "gamma",
            "dependencies": [{"repository": "beta", "operation": "same-op", "state": "unprocessed"}],
        })
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["verdict"], "pass")
        # Mutating alpha does not automatically invalidate gamma when beta's own input is unchanged.
        self.write("alpha", b'{"drifted": true}')
        res = wire.call("dispatch", repository="gamma", operation="same-op")
        self.assertEqual((res["state"], res["verdict"], res["repository"]), ("finished", "pass", "gamma"))

    def test_transient_downstream_lock_never_bypasses_dependency_check(self):
        entries = self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]})
        wire = self.connect(entries)
        locked, release = threading.Event(), threading.Event()
        real_connect = sqlite3.connect

        def short_connect(path, *args, **kwargs):
            if os.path.abspath(str(path)) == os.path.abspath(self.entries[1]["db"]):
                kwargs["timeout"] = 0.05
            return real_connect(path, *args, **kwargs)

        def hold_exclusive_lock():
            with closing(real_connect(self.entries[1]["db"], isolation_level=None)) as db:
                db.execute("BEGIN EXCLUSIVE")
                locked.set()
                release.wait(10.0)
                db.execute("ROLLBACK")

        real_read = mcp_project.ProjectReceiver._read

        def read_then_release(receiver_self, operation):
            out = real_read(receiver_self, operation)
            if out == {"state": "reconcile"}:
                release.set()
                locker.join(10)
            return out

        locker = threading.Thread(target=hold_exclusive_lock)
        locker.start()
        try:
            self.assertTrue(locked.wait(10))
            with (patch.object(mcp_project.sqlite3, "connect", side_effect=short_connect),
                  patch.object(mcp_project.ProjectReceiver, "_read", autospec=True, side_effect=read_then_release),
                  patch.object(rt.subprocess, "Popen") as spawn):
                res = wire.call("dispatch", repository="beta", operation="same-op")
                spawn.assert_not_called()
        finally:
            release.set()
            locker.join(10)
        self.assertEqual(res, {"state": "reconcile", "repository": "beta"})
        self.assertEqual(self.launches("beta"), [])
        self.assertEqual(self.launches("alpha"), [])
        # After the lock clears, retrying still holds on unmet dependency without consuming the ID.
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unprocessed"}],
        })
        self.assertEqual(self.launches("beta"), [])
        # Once upstream passes, the same downstream operation ID succeeds.
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")
        down = wire.call("dispatch", repository="beta", operation="same-op")
        self.assertEqual((down["state"], down["verdict"], down["repository"]), ("finished", "pass", "beta"))

    def test_duplicate_json_key_in_repositories_config_is_rejected(self):
        (self.root / "bin").mkdir()
        (self.root / "bin/mcp_stdio.py").write_text("def serve(receiver, specs): pass\n", encoding="utf-8")
        a, b = self.entries
        raw_beta = json.dumps(b)[:-1] + (
            ', "depends_on": [{"repository": "alpha", "operation": "same-op"}], "depends_on": []}'
        )
        config = self.root / "dup.json"
        config.write_text(f"[{json.dumps(a)}, {raw_beta}]", encoding="utf-8")
        code = ("import runpy, sys; sys.path[:0] = sys.argv[1:3]; program = sys.argv[3]; "
                "sys.argv = sys.argv[3:]; runpy.run_path(program, run_name='__main__')")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.root / "bin"), str(ROOT / "unharness"),
                                 str(ROOT / "unharness/mcp_project.py"), "--repositories", str(config)],
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate JSON key", result.stderr)

    def test_multiple_dependencies_and_unmet_edge_states_hold(self):
        self.add("gamma")
        self.issue("gamma")
        entries = self.with_deps({
            "gamma": [
                {"repository": "alpha", "operation": "same-op"},
                {"repository": "beta", "operation": "same-op"},
            ],
        })
        wire = self.connect(entries)
        # Passing only the first dependency must still hold on the second.
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")
        with patch.object(rt.subprocess, "Popen") as spawn:
            held = wire.call("dispatch", repository="gamma", operation="same-op")
            spawn.assert_not_called()
        self.assertEqual(held, {
            "state": "held", "reason": "dependency", "repository": "gamma",
            "dependencies": [{"repository": "beta", "operation": "same-op", "state": "unprocessed"}],
        })
        # Passing both allows gamma to proceed.
        self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op")["verdict"], "pass")
        res = wire.call("dispatch", repository="gamma", operation="same-op")
        self.assertEqual((res["state"], res["verdict"], res["repository"]), ("finished", "pass", "gamma"))

        # Reverse order: passing only the second dependency must still hold on the first.
        for repo in ("alpha", "beta", "gamma"):
            self.issue(repo, "rev-op", run="r-rev")
        wire_rev = self.connect(self.with_deps({
            "gamma": [
                {"repository": "alpha", "operation": "rev-op"},
                {"repository": "beta", "operation": "rev-op"},
            ],
        }))
        self.assertEqual(wire_rev.call("dispatch", repository="beta", operation="rev-op")["verdict"], "pass")
        with patch.object(rt.subprocess, "Popen") as spawn:
            held_rev = wire_rev.call("dispatch", repository="gamma", operation="rev-op")
            spawn.assert_not_called()
        self.assertEqual(held_rev, {
            "state": "held", "reason": "dependency", "repository": "gamma",
            "dependencies": [{"repository": "alpha", "operation": "rev-op", "state": "unprocessed"}],
        })

        # Upstream claimed (not yet running) must hold as running.
        t_claimed = self.issue("alpha", "claimed-op", run="r-clm")
        self.issue("beta", "wait-clm", run="r-clm")
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'claimed',NULL,NULL,NULL)",
                       (t_claimed.namespace, t_claimed.actor, t_claimed.operation,
                        t_claimed.pool, t_claimed.reservation))
        wire_clm = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "claimed-op"}]}))
        self.assertEqual(wire_clm.call("dispatch", repository="beta", operation="wait-clm"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "claimed-op", "state": "running"}],
        })

        # Upstream finished with verdict=="unverified" on current input must hold as unresolved.
        self.issue("alpha", "unverified-op", run="r-unv")
        self.issue("beta", "wait-unv", run="r-unv")
        popen = subprocess.Popen
        registered = (self.root / "alpha/manifest.json").read_bytes()

        def replaced(*args, **options):
            self.write("alpha", b"[]")
            child = popen(*args, **options)
            child.wait(30)
            self.write("alpha", registered)
            return child

        wire_unv = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "unverified-op"}]}))
        with patch.object(rt.subprocess, "Popen", replaced):
            up = wire_unv.call("dispatch", repository="alpha", operation="unverified-op")
        self.assertEqual((up["state"], up["verdict"]), ("finished", "unverified"))
        self.assertEqual(wire_unv.call("dispatch", repository="beta", operation="wait-unv"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "unverified-op", "state": "unresolved"}],
        })

        # Upstream reconcile (corrupted launch record) and held (missing repository binding) must hold as unreadable.
        self.issue("beta", "wait-edge", run="r-edge")
        wire_same = self.connect(self.with_deps({"beta": [{"repository": "alpha", "operation": "same-op"}]}))
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE launches SET code=NULL WHERE op='same-op'")
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="wait-edge"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
        })
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE launches SET code=0 WHERE op='same-op'")
            db.execute("DELETE FROM repository_bindings")
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="wait-edge"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
        })
        mcp_project.bind_repository(self.entries[0]["db"], "client", "harness", "alpha", self.entries[0]["directory"])

        # Upstream paired supervision ledger check (watch_pair without matching .watch file) must hold as unreadable.
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("CREATE TABLE watch_pair (id TEXT NOT NULL)")
            db.execute("INSERT INTO watch_pair VALUES ('rev-1')")
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="wait-edge"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
        })
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("DROP TABLE watch_pair")

        # Deeply nested ticket triggers RecursionError and must return reconcile/unreadable, not crash.
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            orig_ticket = db.execute("SELECT ticket FROM tasks WHERE op='same-op'").fetchone()[0]
            db.execute("UPDATE tasks SET ticket=? WHERE op='same-op'", ("[" * 5000,))
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="wait-edge"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
        })
        self.assertEqual(wire_same.call("status", repository="alpha", operation="same-op"),
                         {"state": "reconcile", "repository": "alpha"})
        self.assertEqual(wire_same.call("dispatch", repository="alpha", operation="same-op"),
                         {"state": "reconcile", "repository": "alpha"})
        listed = wire_same.call("operations", repository="alpha")
        self.assertEqual(listed["state"], "listed")
        self.assertIn("same-op", [r["operation"] for r in listed["unresolved"] if r["state"] == "reconcile"])
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("UPDATE tasks SET ticket=? WHERE op='same-op'", (orig_ticket,))

        # Corrupted upstream SQLite file (read exception inside connect/query) must hold as unreadable.
        (self.root / "alpha.db").write_bytes(b"not a sqlite database")
        self.assertEqual(wire_same.call("dispatch", repository="beta", operation="wait-edge"), {
            "state": "held", "reason": "dependency", "repository": "beta",
            "dependencies": [{"repository": "alpha", "operation": "same-op", "state": "unreadable"}],
        })
        self.assertEqual(self.launches("beta"), [("rev-op", "finished", 0), ("same-op", "finished", 0)])


class TwoRepoConditions(RepositoryCase):
    """Cross-order and one-sided recovery conditions on two dependent repositories."""

    def with_deps(self, op="same-op", *, overrides=None):
        entries = []
        for entry in self.entries:
            item = dict(entry, **(overrides.get(entry["project"], {}) if overrides else {}))
            if entry["project"] == "beta":
                item["depends_on"] = [{"repository": "alpha", "operation": op}]
            entries.append(item)
        return entries

    def db_bytes(self, project):
        return (self.root / (project + ".db")).read_bytes()

    def dep_held(self, op, state):
        return {"state": "held", "reason": "dependency", "repository": "beta",
                "dependencies": [{"repository": "alpha", "operation": op, "state": state}]}

    def issue_as(self, project, actor, operation, run="run"):
        plan = compile_plan(dict(project=project, reason="manifest", profile="Micro", risks=[]), catalog=CATALOG)
        t = rt.Ticket("client", "harness", project, actor, operation, run, rt.revision(plan),
                      manifest.target(self.root / project), "test", "v1", "lease-" + operation, "pool")
        control = self.control(project)
        control.register(t)
        control.limit(t, 5)
        self.grant(t)
        return t

    def run_while_paused(self, entries, side, operation, during, *, after_wait=None):
        repos = mcp_project.Repositories(entries)
        wire = Connection(repos, specs=repos.TOOLS)
        rx = repos.receivers[side]
        entered, release, waited, done_after, results = (
            threading.Event(), threading.Event(), threading.Event(), threading.Event(), [])
        wait = rx._wait

        def paused(child, ticket):
            entered.set()
            release.wait(20)
            out = wait(child, ticket)
            if after_wait is not None:
                waited.set()
                done_after.wait(20)
            return out

        with patch.object(rx, "_wait", side_effect=paused):
            thread = threading.Thread(target=lambda: results.append(
                wire.call("dispatch", repository=side, operation=operation)))
            thread.start()
            try:
                self.assertTrue(entered.wait(20))
                during(wire)
                release.set()
                if after_wait is not None:
                    self.assertTrue(waited.wait(20))
                    after_wait()
            finally:
                release.set()
                done_after.set()
                thread.join(20)
        return results[0]

    def test_handover_holds_downstream_until_replacement_passes(self):
        entries_old, before_beta = self.with_deps(), self.db_bytes("beta")

        def while_old_runs(wire):
            with patch.object(rt.subprocess, "Popen") as spawn:
                self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op"),
                                 self.dep_held("same-op", "running"))
                spawn.assert_not_called()
            self.assertEqual(self.db_bytes("beta"), before_beta)

        late = self.run_while_paused(
            entries_old, "alpha", "same-op", while_old_runs,
            after_wait=lambda: self.issue_as("alpha", "worker-2", "handover-op"))
        self.assertEqual((late["state"], late["verdict"]), ("historical", "unverified"))
        entries_new = self.with_deps("handover-op", overrides={"alpha": {"actor": "worker-2"}})
        wire_old, wire_new = self.connect(entries_old), self.connect(entries_new)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire_old.call("dispatch", repository="beta", operation="same-op"),
                             self.dep_held("same-op", "stale"))
            self.assertEqual(wire_new.call("dispatch", repository="beta", operation="same-op"),
                             self.dep_held("handover-op", "unprocessed"))
            spawn.assert_not_called()
        self.assertEqual(self.db_bytes("beta"), before_beta)
        self.assertEqual(wire_new.call("dispatch", repository="alpha", operation="handover-op")["verdict"], "pass")
        down = wire_new.call("dispatch", repository="beta", operation="same-op")
        self.assertEqual((down["state"], down["verdict"], down["repository"]), ("finished", "pass", "beta"))
        self.assertEqual(self.launches("beta"), [("same-op", "finished", 0)])

        # Replacing the live actor while the child is still running stops the child and never passes.
        slow_t = self.issue("alpha", "slow-handover", run="r-slow-h")
        slow_entries = self.with_deps("slow-handover")
        slow_repos = mcp_project.Repositories(slow_entries)
        slow_rx = slow_repos.receivers["alpha"]
        entered, before_beta2 = threading.Event(), self.db_bytes("beta")
        orig_wait = slow_rx._wait

        def wait_and_handover(child, ticket):
            entered.set()
            return orig_wait(child, ticket)

        stopped_res = []
        with (patch.object(slow_rx, "_command", return_value=("-c", "import time; time.sleep(5)")),
              patch.object(slow_rx, "_wait", side_effect=wait_and_handover)):
            th = threading.Thread(target=lambda: stopped_res.append(
                slow_repos.dispatch("alpha", slow_t.operation)))
            th.start()
            try:
                self.assertTrue(entered.wait(10))
                self.issue_as("alpha", "worker-2", "slow-handover-new", run="r-slow-h")
            finally:
                th.join(15)
        self.assertEqual((stopped_res[0]["state"], stopped_res[0]["verdict"]), ("stopped", "unverified"))
        self.assertEqual(self.db_bytes("beta"), before_beta2)

    def test_authority_revocation_isolates_running_confirmed_and_unrelated_side(self):
        entries = self.with_deps()
        wire, before_beta = self.connect(entries), self.db_bytes("beta")
        self.control("alpha").revoke(self.alpha)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op"),
                             {"state": "held", "reason": "authority", "repository": "alpha"})
            self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op"),
                             self.dep_held("same-op", "unprocessed"))
            spawn.assert_not_called()
        self.assertEqual(self.db_bytes("beta"), before_beta)
        self.grant(self.alpha)
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")

        finished = self.run_while_paused(
            entries, "beta", "same-op", lambda _: self.control("alpha").revoke(self.alpha))
        self.assertEqual((finished["state"], finished["verdict"]), ("finished", "pass"))
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(self.connect(entries).call("dispatch", repository="beta", operation="same-op"), finished)
            spawn.assert_not_called()

        up2, down2 = self.issue("alpha", "up-2", run="r2"), self.issue("beta", "down-2", run="r2")
        wire2 = self.connect(self.with_deps("up-2"))
        up2_res = wire2.call("dispatch", repository="alpha", operation="up-2")
        self.assertEqual(up2_res["verdict"], "pass")
        before_alpha = self.db_bytes("alpha")
        self.control("beta").revoke(down2)
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire2.call("dispatch", repository="beta", operation="down-2"),
                             {"state": "held", "reason": "authority", "repository": "beta"})
            spawn.assert_not_called()
        self.assertEqual(self.db_bytes("alpha"), before_alpha)
        self.assertEqual(wire2.call("status", repository="alpha", operation=up2.operation), up2_res)

        # Revoking the running side itself stops the child and leaves the other ledger untouched.
        rev_t = self.issue("alpha", "up-rev-run", run="r-rev-run")
        rev_repos = mcp_project.Repositories(self.with_deps("up-rev-run"))
        rev_rx = rev_repos.receivers["alpha"]
        entered, before_beta3, rev_res = threading.Event(), self.db_bytes("beta"), []
        orig_wait = rev_rx._wait

        def wait_and_revoke(child, ticket):
            entered.set()
            return orig_wait(child, ticket)

        with (patch.object(rev_rx, "_command", return_value=("-c", "import time; time.sleep(5)")),
              patch.object(rev_rx, "_wait", side_effect=wait_and_revoke)):
            th = threading.Thread(target=lambda: rev_res.append(rev_repos.dispatch("alpha", rev_t.operation)))
            th.start()
            try:
                self.assertTrue(entered.wait(10))
                self.control("alpha").revoke(rev_t)
            finally:
                th.join(15)
        self.assertEqual((rev_res[0]["state"], rev_res[0]["verdict"]), ("stopped", "unverified"))
        self.assertEqual(self.db_bytes("beta"), before_beta3)

    def test_disconnect_replay_and_operations_classification_across_repos(self):
        """Verify reconnect classification, non-relaunch replay, and recovery after a lost reply."""
        entries = self.with_deps()
        for side, other, expected_other in (("alpha", "beta", "unprocessed"), ("beta", "alpha", "confirmed")):
            def during_run(_):
                reconnected = self.connect(entries)
                self.assertEqual(self.groups(reconnected, side)["unresolved"], ["same-op"])
                self.assertEqual(self.groups(reconnected, other)[expected_other], ["same-op"])
                with patch.object(rt.subprocess, "Popen") as spawn:
                    self.assertEqual(reconnected.call("dispatch", repository=side, operation="same-op")["state"],
                                     "running")
                    if side == "alpha":
                        self.assertEqual(reconnected.call("dispatch", repository="beta", operation="same-op"),
                                         self.dep_held("same-op", "running"))
                    spawn.assert_not_called()

            res = self.run_while_paused(entries, side, "same-op", during_run)
            after = self.connect(entries)
            with patch.object(rt.subprocess, "Popen") as spawn:
                self.assertEqual(after.call("dispatch", repository=side, operation="same-op"), res)
                spawn.assert_not_called()
            self.assertEqual(self.groups(after, side)["confirmed"], ["same-op"])
        self.assertEqual((len(self.launches("alpha")), len(self.launches("beta"))), (1, 1))

        # Reply lost after completion: reconnecting and replaying fetches the finished result without relaunch.
        lost_op = self.issue("alpha", "lost-reply", run="r-lost")
        repos_lost = mcp_project.Repositories(self.with_deps("lost-reply"))
        orig_dispatch = repos_lost.dispatch

        def drop_reply(*args, **kwargs):
            orig_dispatch(*args, **kwargs)
            raise BrokenPipeError("reply lost before reaching caller")

        with patch.object(repos_lost, "dispatch", side_effect=drop_reply):
            with self.assertRaises(BrokenPipeError):
                repos_lost.dispatch("alpha", lost_op.operation)
        reconnected = self.connect(self.with_deps("lost-reply"))
        with patch.object(rt.subprocess, "Popen") as spawn:
            replayed = reconnected.call("dispatch", repository="alpha", operation=lost_op.operation)
            self.assertEqual((replayed["state"], replayed["verdict"]), ("finished", "pass"))
            spawn.assert_not_called()

    def test_late_result_from_old_actor_never_overwrites_new_actor_on_either_side(self):
        cases = (("alpha", self.alpha, "same-op", "alpha-new"), ("beta", self.beta, "alpha-new", "beta-new"))
        for side, original, dep_op, new_op in cases:
            self.issue(side, side + "-old", publish=False)
            self.grant(original)
            entries = self.with_deps(dep_op)
            repos = mcp_project.Repositories(entries)
            wire = Connection(repos, specs=repos.TOOLS)
            rx, newer = repos.receivers[side], []
            wait = rx._wait

            def replaced(child, ticket):
                out = wait(child, ticket)
                self.issue(side, new_op, publish=False)
                newer.append(self.connect(entries).call("dispatch", repository=side, operation=new_op))
                return out

            with patch.object(rx, "_wait", side_effect=replaced):
                late = wire.call("dispatch", repository=side, operation="same-op")
            self.assertEqual((late["state"], late["verdict"]), ("historical", "unverified"))
            self.assertEqual((newer[0]["state"], newer[0]["verdict"]), ("finished", "pass"))
            with patch.object(rt.subprocess, "Popen") as spawn:
                self.assertEqual(wire.call("status", repository=side, operation=new_op), newer[0])
                self.assertEqual(wire.call("dispatch", repository=side, operation=side + "-old"),
                                 {"state": "held", "reason": "binding", "repository": side})
                if side == "alpha":
                    self.assertEqual(wire.call("dispatch", repository="beta", operation="same-op"),
                                     self.dep_held("same-op", "stale"))
                spawn.assert_not_called()

    def test_directory_swap_refuses_without_modifying_either_ledger(self):
        other = self.root / "other"
        other.mkdir()
        (other / "manifest.json").write_bytes(b"{}")
        swapped_up = self.connect(self.with_deps(overrides={"alpha": {"directory": str(other)}}))
        for phase in ("before_pass", "after_pass"):
            if phase == "after_pass":
                self.assertEqual(self.connect(self.with_deps()).call(
                    "dispatch", repository="alpha", operation="same-op")["verdict"], "pass")
            before = (self.db_bytes("alpha"), self.db_bytes("beta"))
            with patch.object(rt.subprocess, "Popen") as spawn:
                self.assertEqual(swapped_up.call("dispatch", repository="beta", operation="same-op"),
                                 self.dep_held("same-op", "unreadable"))
                spawn.assert_not_called()
            self.assertEqual((self.db_bytes("alpha"), self.db_bytes("beta")), before)

        swapped_down = self.connect(self.with_deps(overrides={"beta": {"directory": str(other)}}))
        before = (self.db_bytes("alpha"), self.db_bytes("beta"))
        with patch.object(rt.subprocess, "Popen") as spawn:
            for name, extra in (("dispatch", {"operation": "same-op"}),
                                ("status", {"operation": "same-op"}), ("operations", {})):
                self.assertEqual(swapped_down.call(name, repository="beta", **extra),
                                 dict(ELSEWHERE, repository="beta"))
            spawn.assert_not_called()
        self.assertEqual((self.db_bytes("alpha"), self.db_bytes("beta")), before)

    def test_one_sided_failure_recovery_preserves_succeeded_side(self):
        self.write("alpha", b'{"broken":')
        self.issue("alpha", "up-fail", run="r-fail")
        wire_fail = self.connect(self.with_deps("up-fail"))
        before_beta = self.db_bytes("beta")
        self.assertEqual(wire_fail.call("dispatch", repository="alpha", operation="up-fail")["verdict"], "fail")
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire_fail.call("dispatch", repository="beta", operation="same-op"),
                             self.dep_held("up-fail", "failed"))
            spawn.assert_not_called()
        self.assertEqual(self.db_bytes("beta"), before_beta)

        # Upstream stopped (no verdict) also holds downstream as unresolved without modifying beta.
        up_stop = self.issue("alpha", "up-stop", run="r-up-stop")
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'stopped',1,2,-9)",
                       (up_stop.namespace, "worker", "up-stop", "pool", up_stop.reservation))
        wire_stop = self.connect(self.with_deps("up-stop"))
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire_stop.call("dispatch", repository="beta", operation="same-op"),
                             self.dep_held("up-stop", "unresolved"))
            spawn.assert_not_called()
        self.assertEqual(self.db_bytes("beta"), before_beta)

        self.write("alpha", b"{}")
        self.issue("alpha", "up-fix", run="r-fix")
        wire_fix = self.connect(self.with_deps("up-fix"))
        self.assertEqual(wire_fix.call("dispatch", repository="alpha", operation="up-fix")["verdict"], "pass")
        self.assertEqual(wire_fix.call("dispatch", repository="beta", operation="same-op")["verdict"], "pass")
        before_alpha = self.db_bytes("alpha")

        self.write("beta", b'{"broken":')
        self.issue("beta", "down-fail", run="r-dfail")
        failed = wire_fix.call("dispatch", repository="beta", operation="down-fail")
        self.assertEqual((failed["state"], failed["verdict"]), ("finished", "fail"))
        stopped = self.issue("beta", "down-stop", run="r-dstop")
        with closing(sqlite3.connect(self.entries[1]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'stopped',1,2,-9)",
                       (stopped.namespace, "worker", "down-stop", "pool", stopped.reservation))
        self.write("beta", b"{}")
        self.issue("beta", "down-ok", run="r-dok")
        self.assertEqual(wire_fix.call("dispatch", repository="beta", operation="down-ok")["verdict"], "pass")
        self.assertEqual(self.db_bytes("alpha"), before_alpha)
        listed = wire_fix.call("operations", repository="beta")
        confirmed = {row["operation"]: row for row in listed["confirmed"]}
        self.assertEqual((confirmed["down-fail"]["verdict"], confirmed["down-fail"]["current"]), ("fail", False))
        self.assertEqual([row["operation"] for row in listed["unresolved"]], ["down-stop"])
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire_fix.call("status", repository="beta", operation="down-fail"), failed)
            self.assertEqual(wire_fix.call("dispatch", repository="beta", operation="down-fail"), failed)
            self.assertEqual(wire_fix.call("dispatch", repository="beta", operation="down-stop")["state"], "stopped")
            spawn.assert_not_called()


class DependencyBackwardCompatibility(RepositoryCase):
    """Existing properties fixed for configurations without depends_on."""

    def test_without_depends_on_response_ledger_and_reads_are_unchanged(self):
        repositories = mcp_project.Repositories(self.entries)
        wire = Connection(repositories, specs=repositories.TOOLS)
        alpha = repositories.receivers["alpha"]
        beta = repositories.receivers["beta"]
        before_alpha = (self.root / "alpha.db").read_bytes()
        opened = []
        real_connect = sqlite3.connect

        def track_connect(database, *args, **kwargs):
            opened.append(str(database))
            return real_connect(database, *args, **kwargs)

        with (patch.object(sqlite3, "connect", side_effect=track_connect),
              patch.object(alpha, "_read", wraps=alpha._read) as alpha_read,
              patch.object(beta, "_read", wraps=beta._read) as beta_read):
            result = wire.call("dispatch", repository="beta", operation="same-op")
        self.assertEqual((result["state"], result["verdict"], result["repository"]), ("finished", "pass", "beta"))
        self.assertEqual(set(result), {"state", "started", "finished", "code", "run", "target", "verdict",
                                       "evidence", "unverified", "usage", "repository"})
        alpha_read.assert_not_called()
        self.assertFalse(any("alpha.db" in path for path in opened), opened)
        # Only the two reads inside ProjectReceiver.dispatch (pre-check + final status); no extra read.
        self.assertEqual(beta_read.call_count, 2)
        self.assertEqual((self.root / "alpha.db").read_bytes(), before_alpha)
        self.assertEqual(self.launches("alpha"), [])
        self.assertEqual(self.launches("beta"), [("same-op", "finished", 0)])


class SingleRepoLifecycle(RepositoryCase):
    """Issue #10 item 1: track target version and run across check, rejection, re-check, settlement, and recovery.

    Host-owned steps (baseline pinning, placement reservation, file edit, Control register/grant,
    settlement) are marked explicitly; MCP alone only exposes dispatch, status, and operations.
    """

    def test_end_to_end_tracking_rejection_recheck_late_old_and_recovery(self):
        import allowance
        import placement
        from test_placement import TASK, WEEK, option

        db_path = Path(self.entries[0]["db"])
        alpha_dir = Path(self.entries[0]["directory"])
        ctrl = rt.Control(db_path)
        ctrl.limit(self.alpha, 10)
        wire = self.connect()

        # [Host] 0. Baseline pinned; 1. Configure allowance ledger.
        base_target = manifest.target(alpha_dir)
        self.assertIsNotNone(base_target)
        ledger = allowance.Ledger(db_path)
        week = replace(WEEK, tenant="client", contract="harness")
        ledger.configure(week, allowance.Policy(cap=10))
        self.assertEqual((ledger.balance(week, 9).local_left, ledger.balance(week, 9).available), (10, 10))

        # Skipped-step check: dispatching an unregistered operation returns not_found without leaking run.
        skipped = wire.call("dispatch", repository="alpha", operation="never-registered")
        self.assertEqual(skipped, {"state": "not_found", "repository": "alpha"})
        self.assertNotIn("run", skipped)

        # [Host] 2. Edit manifest to v1 (invalid JSON), reserve slot for v1_target, and register op-v1 under "run-change-1".
        self.write("alpha", b'{"version": "v1", "broken":')
        v1_target = manifest.target(alpha_dir)
        self.assertNotEqual(v1_target, base_target)
        task_v1 = replace(TASK, tenant="client", contract="harness", project="alpha",
                          target=v1_target, operation="op-v1")
        placed_v1 = placement.place(ledger, task_v1, [option(week, task=task_v1)], lambda: 10, reserve=True)
        self.assertEqual(placed_v1["state"], "reserved")
        bal_v1_pre = ledger.balance(week, 10)
        self.assertEqual((bal_v1_pre.local_left, bal_v1_pre.available, bal_v1_pre.unreflected), (7, 7, 3))
        t_v1 = self.issue("alpha", "op-v1", run="run-change-1", publish=True)
        ctrl.limit(t_v1, 10)

        # [MCP] 3. Check v1 -> finished/fail with run="run-change-1" and target matching reservation.
        chk_v1 = wire.call("dispatch", repository="alpha", operation="op-v1")
        self.assertEqual((chk_v1["state"], chk_v1["verdict"], chk_v1["run"], chk_v1["target"]),
                         ("finished", "fail", "run-change-1", v1_target))
        self.assertEqual(task_v1.target, chk_v1["target"])
        # Skipping fix and replaying op-v1 returns the cached fail without relaunching.
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(wire.call("dispatch", repository="alpha", operation="op-v1"), chk_v1)
            spawn.assert_not_called()
        # [Host] Settle v1 reservation and verify return value, remaining cap, and settled portion row.
        self.assertEqual(ledger.settle(task_v1.key(), {week: 1}, 11), None)
        bal_v1_post = ledger.balance(week, 11)
        self.assertEqual((bal_v1_post.local_left, bal_v1_post.available, bal_v1_post.unreflected), (9, 9, 1))
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(
                db.execute("SELECT estimate, actual, settled FROM portions WHERE op=?", (task_v1.key(),)).fetchone(),
                (3, 1, 11),
            )

        # [Host] 4-5. After rejection, fix manifest to v2, reserve slot for v2_target, and register op-v2 under the SAME run.
        self.write("alpha", b'{"version": "v2", "ok": true}')
        v2_target = manifest.target(alpha_dir)
        self.assertNotEqual(v2_target, v1_target)
        task_v2 = replace(TASK, tenant="client", contract="harness", project="alpha",
                          target=v2_target, operation="op-v2")
        placed_v2 = placement.place(ledger, task_v2, [option(week, task=task_v2)], lambda: 12, reserve=True)
        self.assertEqual(placed_v2["state"], "reserved")
        bal_v2_pre = ledger.balance(week, 12)
        self.assertEqual((bal_v2_pre.local_left, bal_v2_pre.available, bal_v2_pre.unreflected), (6, 6, 4))
        t_v2 = self.issue("alpha", "op-v2", run="run-change-1", publish=False)
        ctrl.limit(t_v2, 10)

        # [MCP] Re-check v2 -> finished/pass with the SAME run; operations() links op-v1 (current=False) & op-v2 (current=True).
        chk_v2 = wire.call("dispatch", repository="alpha", operation="op-v2")
        self.assertEqual((chk_v2["state"], chk_v2["verdict"], chk_v2["run"], chk_v2["target"]),
                         ("finished", "pass", "run-change-1", v2_target))
        self.assertEqual(task_v2.target, chk_v2["target"])
        listed = wire.call("operations", repository="alpha")
        by_op = {row["operation"]: row for row in listed["confirmed"]}
        self.assertEqual((by_op["op-v1"]["run"], by_op["op-v1"]["current"], by_op["op-v1"]["verdict"]),
                         ("run-change-1", False, "fail"))
        self.assertEqual((by_op["op-v2"]["run"], by_op["op-v2"]["current"], by_op["op-v2"]["verdict"]),
                         ("run-change-1", True, "pass"))

        # Plan change requires a new run (Control.publish refuses mutating plan on the same run).
        changed_plan = compile_plan(dict(project="alpha", reason="revised", profile="Micro", risks=[]), catalog=CATALOG)
        with self.assertRaises(ValueError):
            ctrl.publish(replace(t_v2, plan=rt.revision(changed_plan)), changed_plan,
                         dict(run="run-change-1", plan=rt.revision(changed_plan), target="test", as_of=99,
                              covered=list(changed_plan["steps"]), attempts=[]))

        # [Host] 6. Settle v2 reservation in allowance and verify return value, remaining cap, and reservation state.
        self.assertEqual(ledger.settle(task_v2.key(), {week: 1}, 13), None)
        bal_v2_post = ledger.balance(week, 13)
        self.assertEqual((bal_v2_post.local_left, bal_v2_post.available, bal_v2_post.unreflected), (8, 8, 2))
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(
                db.execute("SELECT op, estimate, actual, settled FROM portions ORDER BY op").fetchall(),
                [(task_v1.key(), 3, 1, 11), (task_v2.key(), 3, 1, 13)],
            )
            bindings = {op: json.loads(b) for op, b in db.execute("SELECT op, binding FROM placements").fetchall()}
            self.assertEqual(bindings[task_v1.key()][4], v1_target)
            self.assertEqual(bindings[task_v2.key()][4], v2_target)

        # [MCP] 7. Out-of-order / late pass from old version (v1) after v2 already passed never overwrites v2.
        self.write("alpha", b'{"version": "v1-late-ok"}')
        t_late_v1 = self.issue("alpha", "op-late-v1", run="run-late", publish=True)
        ctrl.limit(t_late_v1, 10)
        repos_late = mcp_project.Repositories(self.entries)
        rx_late = repos_late.receivers["alpha"]
        orig_wait = rx_late._wait
        newer = []

        def finish_v2_while_v1_runs(child, ticket):
            out = orig_wait(child, ticket)
            self.write("alpha", b'{"version": "v2-late-ok"}')
            t_late_v2 = self.issue("alpha", "op-late-v2", run="run-late", publish=False)
            ctrl.limit(t_late_v2, 10)
            newer.append(self.connect().call("dispatch", repository="alpha", operation="op-late-v2"))
            return out

        with patch.object(rx_late, "_wait", side_effect=finish_v2_while_v1_runs):
            late_res = Connection(repos_late, specs=repos_late.TOOLS).call(
                "dispatch", repository="alpha", operation="op-late-v1")
        self.assertEqual((late_res["state"], late_res["verdict"], late_res["run"]),
                         ("historical", "unverified", "run-late"))
        self.assertEqual((newer[0]["state"], newer[0]["verdict"], newer[0]["run"]),
                         ("finished", "pass", "run-late"))
        self.assertEqual(wire.call("status", repository="alpha", operation="op-late-v2"), newer[0])

        # [MCP] 8. Mid-run disconnect & actor handover recovery on the same run.
        cur_target = manifest.target(alpha_dir)
        t_rec1 = self.issue("alpha", "op-rec-1", run="run-rec", publish=True)
        ctrl.limit(t_rec1, 10)
        repos_rec = mcp_project.Repositories(self.entries)
        rx_rec = repos_rec.receivers["alpha"]
        entered, orig_wait2, rec1_out = threading.Event(), rx_rec._wait, []

        def pause_and_handover(child, ticket):
            entered.set()
            return orig_wait2(child, ticket)

        with (patch.object(rx_rec, "_command", return_value=("-c", "import time; time.sleep(5)")),
              patch.object(rx_rec, "_wait", side_effect=pause_and_handover)):
            th = threading.Thread(target=lambda: rec1_out.append(repos_rec.dispatch("alpha", "op-rec-1")))
            th.start()
            try:
                self.assertTrue(entered.wait(10))
                # Reconnected client sees running operation with its run id.
                st_mid = self.connect().call("status", repository="alpha", operation="op-rec-1")
                self.assertEqual((st_mid["state"], st_mid["run"]), ("running", "run-rec"))
                # [Host] Handover to worker-2 under the same run.
                t_rec2 = replace(t_rec1, actor="worker-2", operation="op-rec-2", reservation="res-rec-2")
                ctrl.register(t_rec2)
                self.grant(t_rec2)
            finally:
                th.join(15)
        self.assertEqual((rec1_out[0]["state"], rec1_out[0]["verdict"], rec1_out[0]["run"]),
                         ("stopped", "unverified", "run-rec"))
        entries_w2 = [dict(self.entries[0], actor="worker-2"), self.entries[1]]
        w2_wire = self.connect(entries_w2)
        rec2_out = w2_wire.call("dispatch", repository="alpha", operation="op-rec-2")
        self.assertEqual((rec2_out["state"], rec2_out["verdict"], rec2_out["run"]),
                         ("finished", "pass", "run-rec"))

        # Unauthorized actor / hidden history / other repository never reveal run or existence.
        ctrl.set_history(t_v2, readable=False)
        for hidden_res in (
            wire.call("status", repository="alpha", operation="op-v2"),
            w2_wire.call("status", repository="alpha", operation="op-v1"),
            wire.call("status", repository="beta", operation="op-v1"),
        ):
            self.assertEqual(hidden_res["state"], "not_found")
            self.assertNotIn("run", hidden_res)
        self.assertNotIn("op-v2", [r["operation"] for g in ("unprocessed", "confirmed", "unresolved")
                                   for r in wire.call("operations", repository="alpha")[g]])

        # Damaged record missing required ticket fields (including run) is isolated as reconcile without a run key on all 3 paths.
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("INSERT INTO tasks VALUES(?,?,?,?)",
                       (t_v1.namespace, "worker", "op-damaged-run", '{"target": "' + cur_target + '"}'))
        listed_after = wire.call("operations", repository="alpha")
        bad_row, = [r for r in listed_after["unresolved"] if r["operation"] == "op-damaged-run"]
        self.assertEqual(bad_row["state"], "reconcile")
        self.assertNotIn("run", bad_row)
        self.assertEqual(wire.call("status", repository="alpha", operation="op-damaged-run"),
                         {"state": "reconcile", "repository": "alpha"})
        self.assertEqual(wire.call("dispatch", repository="alpha", operation="op-damaged-run"),
                         {"state": "reconcile", "repository": "alpha"})

    def test_run_consistency_matrix_surrogate_and_evidence_backup(self):
        import ledger_copy

        alpha_dir = Path(self.entries[0]["directory"])
        cur_target = manifest.target(alpha_dir)
        plan = compile_plan(dict(project="alpha", reason="matrix", profile="Micro", risks=[]), catalog=CATALOG)
        plan_rev = rt.revision(plan)
        prior_attempts = [
            dict(id="first", run="run", plan=plan_rev, step=step, start=3 * i, delivered=3 * i + 1, received=3 * i + 2)
            for i, step in enumerate(("scope", "spec", "red", "build"))
        ]

        def make_db(name):
            p = self.root / f"{name}.db"
            ctrl = rt.Control(p)
            mcp_project.bind_repository(p, "client", "harness", "alpha", str(alpha_dir))
            t = rt.Ticket("client", "harness", "alpha", "worker", "same-op", "run", plan_rev,
                          cur_target, "test", "route-1", "res-1", "pool")
            ctrl.register(t)
            ctrl.publish(t, plan, dict(run="run", plan=plan_rev, target="test", as_of=20,
                                       covered=list(plan["steps"]), attempts=prior_attempts))
            ctrl.limit(t, 5)
            entries = [dict(self.entries[0], db=str(p)), self.entries[1]]
            return p, ctrl, t, self.connect(entries)

        def seed_launch(db_path, t, state):
            rows = {
                "claimed": (t.pool, t.reservation, "claimed", None, None, None),
                "running": (t.pool, t.reservation, "running", 1, None, None),
                "pass": (t.pool, t.reservation, "finished", 1, 2, 0),
                "fail": (t.pool, t.reservation, "finished", 1, 2, manifest.INVALID),
                "stopped": (t.pool, t.reservation, "stopped", 1, 2, -9),
                "timeout": (t.pool, t.reservation, "timeout", 1, 2, -9),
                "historical": (t.pool, t.reservation, "historical", 1, 2, 0),
                "unused": (None, t.reservation, "unused", None, None, None),
                "reconcile": (t.pool, t.reservation, "finished", None, 2, 0),
            }
            if state == "unprocessed":
                return
            pool, res, st, started, finished, code = rows[state]
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                           (t.namespace, t.actor, t.operation, pool, res, st, started, finished, code))

        def apply_damage(db_path, t, damage):
            if damage == "none":
                return
            with closing(sqlite3.connect(db_path)) as db, db:
                if damage == "pool":
                    db.execute("UPDATE launches SET pool='other-pool' WHERE op=?", (t.operation,))
                elif damage == "reservation":
                    db.execute("UPDATE launches SET reservation='other-res' WHERE op=?", (t.operation,))
                elif damage == "code":
                    db.execute("UPDATE launches SET code=NULL WHERE op=?", (t.operation,))
                elif damage == "unused_pool":
                    db.execute("UPDATE launches SET pool='pool' WHERE op=?", (t.operation,))
                elif damage == "unused_started":
                    db.execute("UPDATE launches SET started=1 WHERE op=?", (t.operation,))
                elif damage == "unused_finished":
                    db.execute("UPDATE launches SET finished=2 WHERE op=?", (t.operation,))
                elif damage == "unused_code":
                    db.execute("UPDATE launches SET code=0 WHERE op=?", (t.operation,))
                else:
                    raw = json.loads(t.encode())
                    if damage == "run_missing":
                        del raw["run"]
                        encoded = json.dumps(raw, sort_keys=True)
                    elif damage == "run_surrogate":
                        encoded = replace(t, run="\ud800").encode()
                    else:
                        bad_values = {
                            "run_int": 5,
                            "run_list": ["a"],
                            "run_dict": {"a": 1},
                            "run_empty": "",
                            "run_null": None,
                            "run_padded": " run ",
                            "run_spaces": "   ",
                        }
                        raw["run"] = bad_values[damage]
                        encoded = json.dumps(raw, sort_keys=True)
                    db.execute("UPDATE tasks SET ticket=? WHERE op=?", (encoded, t.operation))

        def find_op_row(listed, op):
            found = [r for g in ("unprocessed", "confirmed", "unresolved") for r in listed[g] if r["operation"] == op]
            self.assertEqual(len(found), 1, (op, listed))
            return found[0]

        def assert_utf8_json(payload):
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.assertIsInstance(encoded, bytes)

        states = ("unprocessed", "claimed", "running", "pass", "fail", "stopped", "timeout", "historical", "unused", "reconcile")
        expected_base_state = {
            "unprocessed": "unprocessed", "claimed": "claimed", "running": "running",
            "pass": "finished", "fail": "finished", "stopped": "stopped", "timeout": "timeout",
            "historical": "historical", "unused": "unused", "reconcile": "reconcile",
        }
        damages = (
            "none", "pool", "reservation", "code",
            "unused_pool", "unused_started", "unused_finished", "unused_code",
            "run_int", "run_list", "run_dict", "run_empty", "run_null", "run_surrogate", "run_missing",
            "run_padded", "run_spaces",
        )
        bad_run_non_surrogate = {"run_int", "run_list", "run_dict", "run_empty", "run_null", "run_padded", "run_spaces"}
        terminal_states = {"pass", "fail", "stopped", "timeout", "historical", "unused"}

        idx = 0
        for state in states:
            for damage in damages:
                # Skip impossible state/damage combinations (documented as N/A in the matrix).
                if state == "unprocessed" and damage in ("pool", "reservation", "code", "unused_pool", "unused_started", "unused_finished", "unused_code"):
                    continue
                if state != "unused" and damage.startswith("unused_"):
                    continue
                if state == "unused" and damage in ("pool", "code"):
                    continue
                if state in ("claimed", "running") and damage == "code":
                    continue
                idx += 1
                with self.subTest(state=state, damage=damage):
                    db_path, ctrl, t, wire = make_db(f"mat_{idx}_{state}_{damage}")
                    seed_launch(db_path, t, state)
                    apply_damage(db_path, t, damage)
                    with patch.object(rt.subprocess, "Popen") as spawn:
                        st = wire.call("status", repository="alpha", operation="same-op")
                        dp = wire.call("dispatch", repository="alpha", operation="same-op")
                        listed = wire.call("operations", repository="alpha")
                        spawn.assert_not_called()
                    for resp in (st, dp, listed):
                        assert_utf8_json(resp)
                    op_row = find_op_row(listed, "same-op")

                    if state == "unprocessed":
                        if damage == "run_missing":
                            for resp in (st, dp, op_row):
                                self.assertEqual(resp["state"], "reconcile")
                                self.assertNotIn("run", resp)
                        else:
                            self.assertEqual(op_row["state"], "unprocessed")
                            self.assertIn("run", op_row)
                            self.assertEqual(op_row["run"], "run" if damage == "none" else None)
                            self.assertEqual(st, {"state": "not_found", "repository": "alpha"})
                            self.assertNotIn("run", st)
                            if damage in ("run_list", "run_dict", "run_surrogate"):
                                self.assertEqual(dp, {"state": "reconcile", "repository": "alpha"})
                            else:
                                self.assertEqual(dp, {"state": "held", "reason": "authority", "repository": "alpha"})
                            self.assertNotIn("run", dp)
                        continue

                    # All launched states must agree across dispatch, status, and operations on state and run presence/value.
                    self.assertEqual((st["state"], dp["state"], op_row["state"]),
                                     (st["state"], st["state"], st["state"]))
                    self.assertEqual(("run" in st, "run" in dp, "run" in op_row),
                                     ("run" in st, "run" in st, "run" in st))
                    if "run" in st:
                        self.assertEqual((st["run"], dp["run"], op_row["run"]), (st["run"], st["run"], st["run"]))

                    if state == "reconcile":
                        self.assertEqual(st["state"], "reconcile")
                        self.assertNotIn("run", st)
                    elif damage == "run_missing":
                        self.assertEqual(st["state"], "reconcile")
                        self.assertNotIn("run", st)
                    elif damage == "none":
                        self.assertEqual(st["state"], expected_base_state[state])
                        self.assertEqual(st["run"], "run")
                    elif state in ("claimed", "running"):
                        self.assertEqual(st["state"], state)
                        if damage in ("pool", "reservation"):
                            self.assertEqual(st["run"], "run")
                        else:
                            self.assertIn("run", st)
                            self.assertIsNone(st["run"])
                    elif state in terminal_states:
                        if damage == "run_surrogate":
                            self.assertEqual(st["state"], expected_base_state[state])
                            self.assertIn("run", st)
                            self.assertIsNone(st["run"])
                        else:
                            # pool, reservation, code, unused_*, and non-surrogate invalid run all reconcile without run.
                            self.assertEqual(st["state"], "reconcile")
                            self.assertNotIn("run", st)

        # Unchanged responses: unregistered, hidden, wrong actor, wrong repo, location mismatch, and dispatch holds never include run.
        db_u, ctrl_u, t_u, wire_u = make_db("unchanged")
        ctrl_u.set_history(t_u, readable=False)
        for resp in (
            wire_u.call("status", repository="alpha", operation="no-such-op"),
            wire_u.call("dispatch", repository="alpha", operation="no-such-op"),
            wire_u.call("status", repository="alpha", operation="same-op"),
            wire_u.call("dispatch", repository="alpha", operation="same-op"),
        ):
            self.assertEqual(resp, {"state": "not_found", "repository": "alpha"})
            self.assertNotIn("run", resp)
        self.assertEqual(wire_u.call("operations", repository="alpha")["unprocessed"], [])
        other_dir = self.root / "elsewhere_mat"
        other_dir.mkdir()
        (other_dir / "manifest.json").write_bytes(b"{}")
        moved_wire = self.connect([dict(self.entries[0], db=str(db_u), directory=str(other_dir)), self.entries[1]])
        ctrl_u.set_history(t_u, readable=True)
        for method, kwargs in (
            ("status", {"repository": "alpha", "operation": "same-op"}),
            ("dispatch", {"repository": "alpha", "operation": "same-op"}),
            ("operations", {"repository": "alpha"}),
        ):
            resp = moved_wire.call(method, **kwargs)
            self.assertEqual(resp, {"state": "held", "reason": "repository", "repository": "alpha"})
            self.assertNotIn("run", resp)
        # Budget exhaustion hold also omits run.
        ctrl_u.grant(t_u, enabled=True, expires=rt.now_ms() + 60000)
        ctrl_u.limit(t_u, 0)
        held_budget = wire_u.call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual(held_budget, {"state": "held", "reason": "budget", "repository": "alpha"})
        self.assertNotIn("run", held_budget)

        # Mixed ledger with normal and lone-surrogate run tickets: operations() serializes cleanly as UTF-8 JSON.
        db_mix = self.root / "mixed_surrogate.db"
        ctrl_mix = rt.Control(db_mix)
        mcp_project.bind_repository(db_mix, "client", "harness", "alpha", str(alpha_dir))
        t_ok = rt.Ticket("client", "harness", "alpha", "worker", "op-normal", "run-ok", plan_rev,
                         cur_target, "test", "route-1", "res-ok", "pool")
        ctrl_mix.register(t_ok)
        surrogate_specs = (
            ("op-sur-unp", "res-s1", None),
            ("op-sur-clm", "res-s2", ("pool", "claimed", None, None, None)),
            ("op-sur-run", "res-s3", ("pool", "running", 1, None, None)),
            ("op-sur-pas", "res-s4", ("pool", "finished", 1, 2, 0)),
            ("op-sur-stp", "res-s5", ("pool", "stopped", 1, 2, -9)),
            ("op-sur-unu", "res-s6", (None, "unused", None, None, None)),
        )
        for op_name, res_name, launch in surrogate_specs:
            t_sur = replace(t_ok, operation=op_name, run="\ud800", reservation=res_name)
            ctrl_mix.register(t_sur)
            if launch is not None:
                pool_v, st_v, s_v, f_v, c_v = launch
                with closing(sqlite3.connect(db_mix)) as db, db:
                    db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                               (t_sur.namespace, t_sur.actor, op_name, pool_v, res_name, st_v, s_v, f_v, c_v))
        wire_mix = self.connect([dict(self.entries[0], db=str(db_mix)), self.entries[1]])
        listed_mix = wire_mix.call("operations", repository="alpha")
        assert_utf8_json(listed_mix)
        all_rows = {r["operation"]: r for g in ("unprocessed", "confirmed", "unresolved") for r in listed_mix[g]}
        self.assertEqual(all_rows["op-normal"]["run"], "run-ok")
        for op_name, _, _ in surrogate_specs:
            self.assertIn("run", all_rows[op_name])
            self.assertIsNone(all_rows[op_name]["run"])

        # Evidence backup with bind_repository + damaged observed.data:
        # (a) ledger_copy.backup fails with ValueError; (b) runtime.transaction + sqlite3.Connection.backup preserves "{broken".
        db_ev = self.root / "evidence_src.db"
        ctrl_ev = rt.Control(db_ev)
        mcp_project.bind_repository(db_ev, "client", "harness", "alpha", str(alpha_dir))
        t_ev = replace(t_ok, operation="op-ev", reservation="res-ev")
        ctrl_ev.register(t_ev)
        with closing(sqlite3.connect(db_ev)) as db, db:
            db.execute("INSERT INTO observed VALUES(?,?,?,?,?)",
                       (t_ev.namespace, t_ev.run, t_ev.step, 1, "{broken"))
        with self.assertRaises(ValueError):
            ledger_copy.backup(db_ev, self.root / "evidence_archive.zip")
        backup_db = self.root / "evidence_backup.db"
        with rt.transaction(db_ev):
            with (closing(sqlite3.connect(db_ev.resolve().as_uri() + "?mode=ro", uri=True)) as src,
                  closing(sqlite3.connect(backup_db)) as dst):
                src.backup(dst)
        # Mutate source observed row after backup to confirm backup preserved the original damaged evidence.
        with closing(sqlite3.connect(db_ev)) as db, db:
            db.execute("UPDATE observed SET seq=2, data='{}' WHERE ns=? AND run=? AND step=?",
                       (t_ev.namespace, t_ev.run, t_ev.step))
        with closing(sqlite3.connect(backup_db)) as db:
            self.assertEqual(
                db.execute("SELECT seq, data FROM observed WHERE ns=? AND run=? AND step=?",
                           (t_ev.namespace, t_ev.run, t_ev.step)).fetchone(),
                (1, "{broken"),
            )
            self.assertIsNotNone(db.execute("SELECT directory FROM repository_bindings WHERE ns=?",
                                            (t_ev.namespace,)).fetchone())


if __name__ == "__main__":
    unittest.main()
