"""Probe the existing isolated stdio adapter. No install, external endpoint or credentials."""
from contextlib import closing
import argparse
import asyncio
import importlib.metadata
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile

SERVER = Path(__file__).resolve().parents[1] / "reuse" / "test_mcp.py"
LEGACY = "2025-11-25"
MODERN = "2026-07-28"
CLIENT = {"name": "local-probe", "version": "1"}
META = {"io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": CLIENT,
        "io.modelcontextprotocol/clientCapabilities": {}}
METHODS = ("server/discover", "tools/list")


def versions(items):
    return isinstance(items, list) and bool(items) and all(isinstance(v, str) and v for v in items)


def classify(method, reply):
    """Only the two read probes against this fixture, not a conformance validator."""
    invalid = {"status": "invalid-reply"}
    if ("result" in reply) == ("error" in reply):
        return invalid
    if "error" in reply:
        error = reply["error"]
        if not isinstance(error, dict) or not isinstance(error.get("message"), str):
            return invalid
        code, data = error.get("code"), error.get("data")
        if type(code) is not int:
            return invalid
        if code == -32022:
            if (isinstance(data, dict) and data.get("requested") == MODERN
                    and versions(data.get("supported")) and MODERN not in data["supported"]):
                return {"status": "unsupported-version", "code": code, "supported": data["supported"]}
            return {**invalid, "code": code}
        return {"status": "invalid-params" if code == -32602 else "rpc-error", "code": code}

    result = reply["result"]
    if not isinstance(result, dict) or result.get("resultType") != "complete":
        return invalid
    ttl = result.get("ttlMs")
    if (type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl < 0
            or result.get("cacheScope") not in ("public", "private")):
        return invalid
    if method == "server/discover":
        supported, capabilities = result.get("supportedVersions"), result.get("capabilities")
        if (not versions(supported) or MODERN not in supported
                or not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict)):
            return invalid
    else:
        tools = result.get("tools")
        if not isinstance(tools, list) or not any(
                isinstance(t, dict) and t.get("name") == "submit"
                and isinstance(t.get("inputSchema"), dict) for t in tools):
            return invalid
    return {"status": "ok"}


def summarize(replies):
    probes = {m: classify(m, replies[m]) for m in METHODS}
    states = {p["status"] for p in probes.values()}
    if states == {"ok"}:
        status = "queries-passed"
    elif states <= {"invalid-params", "unsupported-version"}:
        status = "unsupported"
    else:
        status = "inconclusive"
    return {"status": status, "probes": probes}


def check_legacy(first, again, rows):
    if (first != {"status": 201, "id": 1} or again != {"status": 200, "id": 1}
            or rows != [(1, "K", "one")]):
        raise RuntimeError("legacy receipt regression")


async def session(db, mode):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-B", str(SERVER), "server", str(db), cwd=db.parent,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

    async def rpc(method, params, number):
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if number is not None:
            request["id"] = number
        proc.stdin.write((json.dumps(request) + "\n").encode())
        await proc.stdin.drain()
        if number is None:
            return
        response = json.loads(await asyncio.wait_for(proc.stdout.readline(), timeout=10))
        if response.get("id") != number or response.get("jsonrpc") != "2.0":
            raise RuntimeError("unexpected message")
        return response

    try:
        if mode == "legacy":
            hello = await rpc("initialize", {"protocolVersion": LEGACY, "capabilities": {},
                                              "clientInfo": CLIENT}, 1)
            if hello["result"]["protocolVersion"] != LEGACY:
                raise RuntimeError("legacy version mismatch")
            await rpc("notifications/initialized", {}, None)
            listing = await rpc("tools/list", {}, 2)
            if "submit" not in {t["name"] for t in listing["result"]["tools"]}:
                raise RuntimeError("legacy submit missing")
            reply = await rpc("tools/call", {"name": "submit", "arguments": {
                "key": "K", "payload": "one"}}, 3)
            if reply["result"].get("isError"):
                raise RuntimeError("legacy submit failed")
            return reply["result"]["structuredContent"]
        return await rpc(mode, {"_meta": META}, 1)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode:
            raise RuntimeError(f"stdio process exited {proc.returncode}")


async def main(require_modern):
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "probe.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")
            first = await session(db, "legacy")
            modern = summarize({m: await session(db, m) for m in METHODS})
            again = await session(db, "legacy")
            rows = conn.execute("SELECT rowid, k, payload FROM receipt").fetchall()
        check_legacy(first, again, rows)
        print(json.dumps({"sdk": importlib.metadata.version("mcp"), LEGACY: [first, again],
                          MODERN: modern, "receipts": len(rows)}, ensure_ascii=False))
        return int(require_modern and modern["status"] != "queries-passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-modern", action="store_true",
                        help="also require both modern read probes to pass")
    sys.exit(asyncio.run(main(parser.parse_args().require_modern)))
