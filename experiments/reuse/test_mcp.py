"""Optional stdio round trips against a test adapter, never a product endpoint."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "experiments/pyramid")]
import observe
import process_plan


def receipt(db_path, key, payload):
    with closing(sqlite3.connect(db_path, isolation_level=None)) as db:
        # Deliberately preserve the AT-09 fixture's unscoped key for the counterexample.
        return observe.submit(db, key, payload, "reject")


def serve(db_path):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("isolated-reuse", log_level="ERROR")

    @server.tool()
    def plan(config: dict[str, object]) -> dict[str, object]:
        return process_plan.compile_plan(config)

    @server.tool()
    def submit(key: str, payload: str) -> dict[str, object]:
        code, rid = receipt(db_path, key, payload)
        return {"status": code, "id": rid}

    server.run(transport="stdio")


class ReceiptRace(unittest.TestCase):
    def test_ordinary_sqlite_transaction_is_a_control_for_a_queue(self):
        # Align both reads in the non-transactional case. The control instead serialises
        # before the read. No busy retry or crash recovery is supplied by this adapter.
        def trial(locked, second):
            barrier = Barrier(2, timeout=5)

            class AlignedRead(sqlite3.Connection):
                def execute(self, statement, *args):
                    cursor = super().execute(statement, *args)
                    if not locked and statement.startswith("SELECT rowid"):
                        barrier.wait()
                    return cursor

            def send(payload):
                with closing(sqlite3.connect(path, isolation_level=None, factory=AlignedRead)) as db:
                    if locked:
                        barrier.wait()
                        db.execute("BEGIN IMMEDIATE")
                    try:
                        result = observe.submit(db, "K", payload, "reject")
                    except sqlite3.IntegrityError as exc:
                        if exc.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                            raise
                        return "duplicate"
                    db.commit()
                    return result

            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "race.db"
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(send, ["A", second]))
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM receipt").fetchone(), (1,))
                return results

        self.assertCountEqual(trial(False, "A"), [[201, 1], "duplicate"])
        self.assertCountEqual(trial(True, "A"), [[201, 1], [200, 1]])
        self.assertCountEqual(trial(True, "B"), [[201, 1], [409, None]])


class StdioTrial(unittest.IsolatedAsyncioTestCase):
    async def test_cli_to_mcp_and_back(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")
            cli = [sys.executable, "-B", str(HERE), "submit", str(path)]
            # Lose the CLI response, retaining only the independent database observation.
            subprocess.run([*cli, "K", "A"], check=True, stdout=subprocess.DEVNULL, cwd=tmp)
            with closing(sqlite3.connect(path)) as db:
                saved = db.execute("SELECT rowid, payload FROM receipt").fetchall()
            self.assertEqual(saved, [(1, "A")])
            server = StdioServerParameters(command=sys.executable, cwd=tmp,
                                            args=["-B", str(HERE), "server", str(path)])
            async with stdio_client(server) as streams, ClientSession(*streams) as client:
                await client.initialize()
                self.assertEqual({t.name for t in (await client.list_tools()).tools}, {"plan", "submit"})

                async def call(name, **args):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.isError, response.content)
                    return response.structuredContent

                for name in ("existing-project", "resume", "capacity"):
                    config = (ROOT / "docs/design/examples" / f"{name}.json").read_bytes()
                    direct = subprocess.check_output([sys.executable, "-B", str(ROOT / "tools/process_plan.py"),
                                                      "-", "--json"], input=config, cwd=tmp)
                    self.assertEqual(await call("plan", config=json.loads(config)), json.loads(direct))
                self.assertEqual(await call("submit", key="K", payload="A"), {"status": 200, "id": 1})
                self.assertEqual(await call("submit", key="K", payload="B"), {"status": 409, "id": None})
                self.assertEqual(await call("submit", key="L", payload="B"), {"status": 201, "id": 2})
            # CLI after the server exits. The fixture cannot isolate two customers using the same key.
            self.assertEqual(json.loads(subprocess.check_output([*cli, "L", "B"], cwd=tmp)), [200, 2])
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT rowid,payload FROM receipt ORDER BY rowid").fetchall(),
                                 [*saved, (2, "B")])
                self.assertEqual([c[1] for c in db.execute("PRAGMA table_info(receipt)")], ["k", "payload"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["server"]:
        serve(sys.argv[2])
    elif sys.argv[1:2] == ["submit"]:
        print(json.dumps(receipt(*sys.argv[2:])))
    else:
        unittest.main(verbosity=2)
