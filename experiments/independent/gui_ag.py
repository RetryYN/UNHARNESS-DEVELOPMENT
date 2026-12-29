"""Opt-in ACP transport. A shared transcript ID does not mean the open GUI received a turn.

Do not use ACP to wake an open pane. The live GUI boundary is in gui_ag_hook.
"""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import time

from gui_delivery import Reply, digest


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


class _Rpc:
    def __init__(self, child):
        self.child, self.counter = child, 0

    async def write(self, envelope):
        self.child.stdin.write(json.dumps({"jsonrpc": "2.0", **envelope}).encode() + b"\n")
        await self.child.stdin.drain()

    async def call(self, method, *, expected_note=None, **params):
        self.counter += 1
        await self.write(dict(id=self.counter, method=method, params=params))
        chunks, tools, changed = [], False, False
        question, answering, matches, collecting = "", False, 0, expected_note is None
        while line := await self.child.stdout.readline():
            event = json.loads(line)
            if "method" in event:
                if "id" in event:
                    if event["method"] == "session/request_permission":
                        tools = True
                        await self.write(dict(id=event["id"], result={"outcome": {"outcome": "cancelled"}}))
                    else:
                        await self.write(dict(id=event["id"], error=dict(code=-32601, message="not available")))
                    continue
                info = event.get("params", {})
                if (event["method"] != "session/update" or not params.get("sessionId")
                        or info.get("sessionId") != params["sessionId"]):
                    continue
                update = info.get("update", {})
                kind, part = update.get("sessionUpdate"), update.get("content", {})
                if expected_note is not None and kind == "user_message_chunk":
                    if answering:
                        question, answering = "", False
                    question += part["text"] if part.get("type") == "text" else "\0"
                    collecting = False
                if kind == "agent_message_chunk":
                    if expected_note is not None and not answering:
                        answering, collecting = True, question == expected_note
                        matches += int(collecting)
                    if collecting and part.get("type") == "text":
                        chunks.append(part["text"])
                if method == "session/prompt":
                    tools |= kind in ("tool_call", "tool_call_update")
                    changed |= kind in ("current_mode_update", "config_option_update")
                continue
            if event.get("id") == self.counter:
                _require("result" in event and not tools and not changed, "unexpected ACP outcome")
                _require(expected_note is None or matches == 1, "no unique AG turn")
                return event["result"], "".join(chunks)
        raise EOFError("ACP connection interrupted")


@asynccontextmanager
async def _client(executable, root):
    child = await asyncio.create_subprocess_exec(
        str(executable), "acp", "--stdio", "--app-data-dir", "antigravity",
        cwd=root, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024)
    try:
        yield _Rpc(child)
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 8)
        except TimeoutError:
            # This is our transport only. Never terminate a GUI, its hub or another session.
            if child.returncode is None:
                child.terminate()
            await child.wait()


async def _list(rpc, root):
    init, _ = await rpc.call("initialize", protocolVersion=1, clientCapabilities={},
                             clientInfo=dict(name="unharness", version="1"))
    caps = init.get("agentCapabilities", {}).get("sessionCapabilities", {})
    _require(init.get("protocolVersion") == 1 and all(isinstance(caps.get(key), dict)
             for key in ("list", "resume", "load")), "missing ACP support")
    params, rows, seen = {"cwd": str(root)}, [], set()
    while True:
        page, _ = await rpc.call("session/list", **params)
        for item in page["sessions"]:
            if item.get("cwd") and Path(item["cwd"]).is_absolute() and Path(item["cwd"]).resolve() == root:
                rows.append(item)
        cursor = page.get("nextCursor")
        if not cursor:
            return rows
        _require(cursor not in seen, "incomplete session listing")
        seen.add(cursor)
        params["cursor"] = cursor


class Antigravity:
    """A host supplies the exact session hash after verifying its workspace and activity."""
    def __init__(self, executable, workspace, destination):
        self.executable = Path(executable)
        _require(self.executable.is_absolute() and self.executable.is_file(), "unknown ACP client")
        self.root = Path(workspace).resolve(strict=True)
        self.destination = destination

    async def inventory(self):
        async with asyncio.timeout(40), _client(self.executable, self.root) as rpc:
            return [(digest(item["sessionId"]), item.get("updatedAt")) for item in await _list(rpc, self.root)]

    async def _connect(self, rpc, permit, method, note=None):
        _require(permit.family == "gemini" and permit.model.startswith("gemini-")
                 and permit.destination == self.destination, "wrong AG binding")
        rows = await _list(rpc, self.root)
        matched = [row for row in rows if digest(row["sessionId"]) == self.destination]
        _require(len(matched) == 1, "missing or ambiguous AG conversation")
        sid = matched[0]["sessionId"]
        config, history = await rpc.call(method, expected_note=note, sessionId=sid, cwd=str(self.root), mcpServers=[])
        _require(config.get("sessionId") == sid
                 and config.get("models", {}).get("currentModelId") == permit.model, "changed AG model")
        return sid, history

    async def checkpoint(self, permit):
        _require(permit.destination == self.destination and permit.until > time.time_ns() // 1000000,
                 "wrong or expired binding")
        return 0  # exact challenge and exact session, no raw history checkpoint

    async def deliver(self, permit, note, marker, cursor, revalidate):
        async with asyncio.timeout(permit.until / 1000 - time.time()), _client(self.executable, self.root) as rpc:
            sid, _ = await self._connect(rpc, permit, "session/resume")
            revalidate()
            _require(permit.until > time.time_ns() // 1000000, "expired before prompt")
            result, text = await rpc.call("session/prompt", sessionId=sid, prompt=[dict(type="text", text=note)])
            _require(result.get("stopReason") == "end_turn", "uncertain AG response")
            usage = {k: v for k, v in (result.get("usage") or {}).items()
                     if k in ("inputTokens", "outputTokens", "totalTokens") and type(v) is int}
            return Reply(self.destination, permit.model, permit.family, text.strip(), usage or None, completed=True)

    async def observe(self, permit, note, marker, cursor):
        async with asyncio.timeout(permit.deadline(True) / 1000 - time.time()), _client(self.executable, self.root) as rpc:
            _, history = await self._connect(rpc, permit, "session/load", note)
            _require(history.count(marker) == 1, "no unique AG response")
            return Reply(self.destination, permit.model, permit.family, history.strip())
