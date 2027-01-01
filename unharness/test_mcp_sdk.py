"""Real MCP SDK 2 client and server processes over stdio, on the synthetic repositories of test_mcp_project."""
import asyncio
from contextlib import closing
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest

import mcp_project
import mcp_stdio
import runtime as rt
from test_mcp_project import ELSEWHERE, RepositoryCase

try:
    SDK = version("mcp") == "2.0.0"
except PackageNotFoundError:
    SDK = False
HERE = Path(__file__).resolve().parent
# The server process is never patched. Without O_DIRECTORY it must refuse to check a project.
READS = hasattr(os, "O_DIRECTORY")
REFUSED = {"state": "held", "reason": "target_changed"}


@unittest.skipUnless(SDK, "optional MCP SDK 2.0.0")
class RealSDK(RepositoryCase):
    def connect(self, entries=None, *, command=None, mode="auto"):
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client
        if command is None:
            config = self.root / "repositories.json"
            config.write_text(json.dumps(self.entries if entries is None else entries), encoding="utf-8")
            command = ("mcp_project.py", "--repositories", config)
        program, *args = map(str, command)
        return Client(stdio_client(StdioServerParameters(
            command=sys.executable, args=["-B", str(HERE / program), *args])), mode=mode, read_timeout_seconds=60)

    async def call(self, client, name, **arguments):
        result = await client.call_tool(name, arguments)
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        return result.structured_content

    async def refused(self, client, name, **arguments):
        from mcp import MCPError
        with self.assertRaises(MCPError) as raised:
            await client.call_tool(name, arguments)
        self.assertEqual(raised.exception.error.code, -32602)

    async def listed(self, client, repository):
        result = await self.call(client, "operations", repository=repository)
        self.assertEqual((result["state"], result["repository"]), ("listed", repository), result)
        return [[row["operation"] for row in result[name]] for name in ("unprocessed", "confirmed", "unresolved")]

    def seed(self, operation, state, finished=None, code=None):
        t = self.issue("alpha", operation, run=operation)
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,1,?,?)",
                       (t.namespace, t.actor, operation, t.pool, t.reservation, state, finished, code))

    def test_two_repositories_over_one_connection(self):
        alpha, beta = (dict(repository=name, operation="same-op") for name in ("alpha", "beta"))

        async def first():
            async with self.connect() as client:
                self.assertEqual(client.protocol_version, mcp_stdio.PROTOCOL)
                self.assertEqual({t.name: t.input_schema for t in (await client.list_tools()).tools},
                                 {t["name"]: t["parameters"] for t in mcp_project.Repositories.TOOLS})
                for name in ("alpha", "beta"):
                    self.assertEqual(await self.listed(client, name), [["same-op"], [], []])
                for arguments in ({"operation": "same-op"}, dict(alpha, directory="x"), dict(alpha, operation=1)):
                    await self.refused(client, "dispatch", **arguments)
                for name in ("dispatch", "status"):
                    self.assertEqual(await self.call(client, name, repository="gamma", operation="same-op"),
                                     dict(ELSEWHERE, repository="gamma"))
                result = await self.call(client, "dispatch", **alpha)
                self.assertEqual(await self.call(client, "status", **beta), {"state": "not_found", "repository": "beta"})
                return result

        async def second():
            async with self.connect() as client:
                self.assertEqual(await self.listed(client, "beta"), [["same-op"], [], []])
                return await self.listed(client, "alpha"), await self.call(client, "dispatch", **alpha)

        result = asyncio.run(first())
        rows = self.launches("alpha")
        if READS:
            self.assertEqual((result["state"], result["verdict"]), ("finished", "pass"), result)
            self.assertEqual(rows, [("same-op", "finished", 0)])
        else:
            self.assertEqual(result, dict(REFUSED, repository="alpha"))
            self.assertEqual(rows, [])
        groups = [[], ["same-op"], []] if READS else [["same-op"], [], []]
        self.assertEqual(asyncio.run(second()), (groups, result))
        self.assertEqual((self.launches("alpha"), self.launches("beta")), (rows, []))

    def test_swapped_or_unrecorded_location_is_refused(self):
        swapped = [dict(a, directory=b["directory"]) for a, b in zip(self.entries, reversed(self.entries))]
        with closing(sqlite3.connect(self.entries[1]["db"])) as db, db:
            db.execute("DELETE FROM repository_bindings")

        async def trial(entries, repository):
            async with self.connect(entries) as client:
                for name in ("dispatch", "status"):
                    self.assertEqual(await self.call(client, name, repository=repository, operation="same-op"),
                                     dict(ELSEWHERE, repository=repository))
                self.assertEqual(await self.call(client, "operations", repository=repository),
                                 dict(ELSEWHERE, repository=repository))

        asyncio.run(trial(swapped, "alpha"))
        asyncio.run(trial(self.entries, "beta"))
        self.assertEqual((self.launches("alpha"), self.launches("beta")), ([], []))

    def test_recorded_work_and_one_sided_failures_over_the_wire(self):
        # Receipts written by the test, not by a check. Only the connection is real here.
        self.seed("lost", "running")
        self.seed("done", "finished", 2, 0)
        before = self.launches("alpha")

        async def trial():
            async with self.connect() as client:
                self.assertEqual(await self.listed(client, "alpha"), [["same-op"], ["done"], ["lost"]])
                for operation, state in (("lost", "running"), ("done", "finished")):
                    for name in ("status", "dispatch"):
                        result = await self.call(client, name, repository="alpha", operation=operation)
                        self.assertEqual(result["state"], state)
                self.control("alpha").revoke(self.alpha)
                self.assertEqual(await self.call(client, "dispatch", repository="alpha", operation="same-op"),
                                 {"state": "held", "reason": "authority", "repository": "alpha"})
                self.assertEqual(self.launches("alpha"), before)
                Path(self.entries[0]["db"]).write_bytes(b"not a ledger" * 100)
                for name, extra in (("dispatch", {"operation": "done"}), ("operations", {})):
                    self.assertEqual(await self.call(client, name, repository="alpha", **extra),
                                     {"state": "reconcile", "repository": "alpha"})
                self.assertEqual(await self.listed(client, "beta"), [["same-op"], [], []])
                result = await self.call(client, "dispatch", repository="beta", operation="same-op")
                self.assertEqual(result["state"], "finished" if READS else "held", result)

        asyncio.run(trial())

    def test_disconnect_during_a_real_check_never_starts_a_second_one(self):
        # The common receiver runs its real checkout check on every platform.
        t = replace(self.alpha, operation="whole", reservation="whole", target=rt.baseline())
        self.control("alpha").register(t)
        self.grant(t)
        command = ("mcp_stdio.py", self.entries[0]["db"], "client", "harness", "alpha", "worker")

        def launches():
            with closing(sqlite3.connect(self.entries[0]["db"])) as db:
                return db.execute("SELECT op,state,started FROM launches").fetchall()

        async def cut():
            async with self.connect(command=command) as client:
                request = asyncio.create_task(client.call_tool("dispatch", {"operation": "whole"}))
                while not (rows := launches()) or rows[0][1] == "claimed":
                    self.assertFalse(request.done(), rows)
                    await asyncio.sleep(0.01)
            # The client left without an answer. The SDK gives the server a moment, then ends its processes.
            await asyncio.gather(request, return_exceptions=True)
            return rows

        async def resume():
            async with self.connect(command=command) as client:
                return [await self.call(client, name, operation="whole") for name in ("status", "dispatch", "status")]

        (operation, state, started), = asyncio.run(asyncio.wait_for(cut(), 60))
        self.assertEqual((operation, state), ("whole", "running"))
        receipts = asyncio.run(resume())
        self.assertEqual(receipts, [receipts[0]] * 3)
        self.assertIn((receipts[0]["state"], receipts[0]["code"]), (("finished", 0), ("running", None)))
        self.assertEqual(launches(), [("whole", receipts[0]["state"], started)])

    def test_single_repository_command_and_legacy_session(self):
        entry = self.entries[0]
        command = ("mcp_project.py", entry["db"], entry["directory"], "client", "harness", "alpha", "worker",
                   "per-request")

        async def legacy():
            async with self.connect(command=command, mode="legacy") as client:
                await self.refused(client, "dispatch", operation="same-op")

        async def single():
            async with self.connect(command=command) as client:
                self.assertEqual({t.name: t.input_schema["required"] for t in (await client.list_tools()).tools},
                                 {"dispatch": ["operation"], "status": ["operation"]})
                await self.refused(client, "operations")
                await self.refused(client, "dispatch", operation="same-op", repository="alpha")
                self.assertEqual(await self.call(client, "status", operation="same-op"), {"state": "not_found"})
                return await self.call(client, "dispatch", operation="same-op")

        asyncio.run(legacy())
        self.assertEqual(self.launches("alpha"), [])
        result = asyncio.run(single())
        if READS:
            self.assertEqual((result["state"], result["verdict"]), ("finished", "pass"), result)
        else:
            self.assertEqual((result, self.launches("alpha")), (REFUSED, []))


if __name__ == "__main__":
    unittest.main()
