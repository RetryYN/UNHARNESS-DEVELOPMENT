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
        self.assertEqual(set(result), {"state", "started", "finished", "code", "target", "verdict", "evidence",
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


if __name__ == "__main__":
    unittest.main()
