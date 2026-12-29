"""Opt-in MCP 2 stdio integration with synthetic provider requests. See protocol.md."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from observe_runtime import PROBE, ROOT
from receiver_bench import register
from reconnect import CLIENT, IDENTITY, LEGACY, META, MODERN, Wire
from mcp_probe import classify

sys.path.insert(0, str(ROOT / "unharness"))
import runtime
from mcp_stdio import VERSION
from process_plan import compile_plan
from provider_tools import handle, tools
from test_provider_tools import samples


class Remote:
    """Deliver one already parsed provider call over a local pipe."""
    def __init__(self, wire):
        self.wire = wire

    def dispatch(self, operation):
        return self.wire.call(operation, _meta=META)

    def status(self, operation):
        return self.wire.call(operation, "status", _meta=META)


class ProtocolTrial(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "control.db"
        self.log = Path(tmp.name) / "children.jsonl"
        self.log.touch()
        self.control = runtime.Control(self.db)
        plan = compile_plan(json.loads((ROOT / "docs/design/examples/local.json").read_text()))
        register(runtime, self.control, plan, runtime.baseline(), "local-op")
        with runtime.transaction(self.db) as db:
            self.ticket = runtime.Ticket(**json.loads(db.execute("SELECT ticket FROM tasks").fetchone()[0]))

    @contextmanager
    def peer(self, *, legacy=False, identity=IDENTITY):
        directory = ROOT / "unharness"
        python = sys.executable if legacy else os.environ["MCP_V2_PYTHON"]
        program = directory / ("runtime.py" if legacy else "mcp_stdio.py")
        cmd = [python, "-B", "-c", PROBE, self.log, program, self.db, *identity]
        if legacy:
            cmd.append("stdio")
        with subprocess.Popen(cmd, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            try:
                yield Wire(proc)
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=15), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def check_children(self, launches):
        events = [json.loads(row) for row in self.log.read_text().splitlines()]
        started = [pid for method, pid, _ in events if method == "__init__"]
        self.assertEqual(len(started), launches, events)
        self.assertEqual({pid for method, pid, rc in events if method == "wait" and rc == 0}, set(started))
        with runtime.transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], launches)

    def test_profile_and_rejections(self):
        with self.peer() as wire:
            reply = wire.request("server/discover", {"_meta": META})
            self.assertEqual(classify("server/discover", reply), {"status": "ok"})
            result = wire.request("tools/list", {"_meta": META})["result"]
            self.assertEqual(result["resultType"], "complete")
            self.assertEqual({t["name"]: t["inputSchema"] for t in result["tools"]},
                             {t["name"]: t["parameters"] for t in tools("openai")})
            args = {"operation": "local-op"}
            call = dict(name="dispatch", arguments=args, _meta=META)
            unknown = {**META, VERSION: "2099-01-01"}
            reply = wire.request("tools/call", dict(call, _meta=unknown))["error"]
            self.assertEqual(reply["code"], -32022)
            self.assertEqual(reply["data"], dict(requested=unknown[VERSION], supported=[MODERN]))
            for change in (dict(_meta={VERSION: MODERN}), dict(name="grant"), dict(actor="admin"),
                           dict(arguments=dict(args, actor="other")), dict(arguments=dict(args, verifier="x")),
                           dict(arguments=dict(args, command="extra")), dict(arguments=dict(operation=42)),
                           dict(arguments=dict(operation="local-op "))):
                with self.subTest(change=change):
                    self.assertEqual(wire.request("tools/call", dict(call, **change))["error"]["code"], -32602)
            self.assertEqual(wire.call("local-op"), {"error": -32602})
            init = dict(protocolVersion=LEGACY, capabilities={}, clientInfo=CLIENT)
            self.assertIn("error", wire.request("initialize", init))
            self.assertEqual(wire.call("local-op", "status", _meta=META), {"state": "not_found"})
        self.check_children(0)

    def test_legacy_mixed_session(self):
        with self.peer() as modern:
            self.assertEqual(modern.hello(), LEGACY)
            self.assertEqual(modern.call("local-op", _meta=META), {"error": -32600})
            self.assertEqual(modern.call("local-op"), {"error": -32602})
        with self.peer(legacy=True) as legacy:
            self.assertEqual(legacy.hello(), LEGACY)
            self.assertIn("error", legacy.call("local-op", _meta=META))
        self.check_children(0)

    def test_expiry_and_actor(self):
        with self.peer(identity=(*IDENTITY[:3], "other")) as other:
            meta = dict(META, actor=IDENTITY[-1])
            self.assertEqual(other.call("local-op", _meta=meta), {"state": "not_found"})
        with self.peer() as wire:
            self.control.grant(self.ticket, enabled=True, expires=runtime.now_ms())
            self.assertEqual(wire.call("local-op", _meta=META), {"state": "held", "reason": "expired"})
            self.control.revoke(self.ticket)
            self.assertEqual(wire.call("local-op", _meta=META), {"state": "held", "reason": "authority"})
        self.check_children(0)

    def test_unread_response(self):
        with self.peer() as first:
            request = dict(name="dispatch", arguments={"operation": "local-op"}, _meta=META)
            first.send("tools/call", request)
            # Wait for a reply to be written, then discard it without decoding it.
            self.assertTrue(select.select([first.p.stdout], [], [], 15)[0])
        with self.peer() as second:
            receipt = second.call("local-op", "status", _meta=META)
            self.assertEqual((receipt["state"], receipt["code"]), ("finished", 0))
            self.assertEqual(second.call("local-op", _meta=META), receipt)
        self.check_children(1)

    def test_three_providers_one_check(self):
        def deliver(pair, name="dispatch"):
            provider, wire = pair
            result = handle(provider, samples(name)[provider], Remote(wire))
            if provider == "openai":
                self.assertEqual(result["call_id"], "oa-1")
                return json.loads(result["output"])
            if provider == "anthropic":
                self.assertEqual(result["tool_use_id"], "ant-2")
                return json.loads(result["content"])
            self.assertEqual(result["functionResponse"]["id"], "g-3")
            return result["functionResponse"]["response"]

        with self.peer() as first, self.peer() as second, self.peer() as third:
            peers = first, second, third
            for wire in peers:
                self.assertIn("result", wire.request("server/discover", {"_meta": META}))
            with ThreadPoolExecutor(3) as pool:
                results = list(pool.map(deliver, zip(samples(), peers)))
            receipt = runtime.Receiver(self.db, *IDENTITY).status("local-op")
            self.assertEqual((receipt["state"], receipt["code"]), ("finished", 0), results)
            self.assertIn(receipt, results)
            self.assertTrue(all(r == receipt or r["state"] in ("claimed", "running") for r in results))
            self.assertEqual([deliver(pair) for pair in zip(samples(), peers)], [receipt] * 3)
            self.assertEqual([deliver(pair, "status") for pair in zip(samples(), peers)], [receipt] * 3)
        with self.peer(legacy=True) as wire:
            self.assertEqual(wire.hello(), LEGACY)
            self.assertEqual(wire.call("local-op"), receipt)
        with self.peer() as wire:
            self.assertEqual(Remote(wire).status("local-op"), receipt)
            self.control.set_history(self.ticket, readable=False)
            self.assertEqual(Remote(wire).dispatch("local-op"), {"state": "not_found"})
            self.assertEqual(Remote(wire).status("local-op"), {"state": "not_found"})
        self.check_children(1)


if __name__ == "__main__":
    if not os.environ.get("MCP_V2_PYTHON"):
        raise SystemExit("Set MCP_V2_PYTHON to the separate SDK 2 interpreter. See protocol.md.")
    unittest.main()
