"""One SendMessage courier to a pinned, already running VS Code Claude Code conversation.

Only the optional sender imports the Agent SDK. Its response is never the target's
answer. The observer reads only a new verified local peer turn, from a host-selected
project transcript, following parent IDs. It never reads another conversation.
"""
import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
import secrets
import time

from gui_delivery import Reply, digest


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _subscription(auth, env):
    _require(auth.get("authMethod") == "claude.ai" and auth.get("loggedIn") is True
             and auth.get("subscriptionType") and not any(env.get(k) for k in (
                 "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")),
             "unconfirmed subscription route")


def _target(roster, root, destination):
    matches = [a for a in roster if a.get("kind") == "interactive" and a.get("cwd")
               and Path(a["cwd"]).is_absolute() and Path(a["cwd"]).resolve() == root
               and a.get("sessionId") and digest(a["sessionId"]) == destination]
    _require(len(matches) == 1, "missing or ambiguous Claude conversation")
    name = matches[0].get("name")
    _require(isinstance(name, str) and name.isprintable() and name.strip() == name and 0 < len(name) <= 120
             and sum(1 for a in roster if str(a.get("name")).casefold() == name.casefold()) == 1,
             "ambiguous Claude address")
    return matches[0]


def peer_reply(data, destination, note, marker):
    """Fail closed on a changed log format or a reply on a different branch."""
    chain = set()
    for raw in data.splitlines(keepends=True):
        if not raw.endswith(b"\n"):
            break  # append still in progress
        item = json.loads(raw)
        if (not item.get("sessionId") or digest(item["sessionId"]) != destination
                or item.get("isSidechain") is not False or not item.get("uuid")):
            continue
        if item.get("type") == "user":
            origin = item.get("origin") or {}
            if (item.get("entrypoint") == "claude-vscode" and item.get("turnOrigin") == "peer"
                    and origin.get("kind") == "peer" and origin.get("verifiedLocal") is True
                    and origin.get("body") == note):
                _require(not chain, "duplicated inbound note")
                chain.add(item["uuid"])
            continue
        if item.get("parentUuid") not in chain or item["type"] not in ("attachment", "assistant"):
            continue
        chain.add(item["uuid"])
        if item["type"] != "assistant":
            continue
        message = item["message"]
        parts = message.get("content") or []
        _require(not any(p["type"] == "tool_use" for p in parts), "unexpected target action")
        text = "".join(p["text"] for p in parts if p["type"] == "text").strip()
        if text.partition("\n")[0].strip() == marker and message.get("stop_reason") == "end_turn":
            model = message.get("model", "")
            _require(model.startswith("claude-"), "unknown Claude model")
            usage = {k: n for k, n in (message.get("usage") or {}).items() if type(n) is int
                     and k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                               "cache_creation_input_tokens")}
            return Reply(destination, model, "claude", text, usage or None, completed=True)
    return None


class _SingleSend:
    """Ephemeral in-process check. Never grants a permission or edits Claude settings."""
    def __init__(self, name, note, ready=None):
        self.fields = dict(to=name, message="UNHARNESS-" + digest(note)[:24])
        self.note, self.ready = note, ready
        self.seen = self.refused = False

    def matches(self, args):
        # The VS Code binary can emit both SendMessage field sets. Never forward
        # aliases, generated metadata, options or a model-written summary.
        return (isinstance(args, dict) and set(args) <= {
                    "to", "message", "summary", "type", "recipient", "recipient_kind", "content"}
                and args.get("type") in (None, "message")
                and args.get("recipient") in (None, self.fields["to"])
                and args.get("content") in (None, self.fields["message"])
                and all(args.get(k) == v for k, v in self.fields.items()))

    async def check(self, event, tool_id, context):
        args = event.get("tool_input") or {}
        if (not self.seen and not self.refused and event.get("tool_name") == "SendMessage"
                and self.matches(args)):
            self.seen = True
            try:
                if self.ready:
                    await self.ready()
            except (OSError, ValueError, TimeoutError):
                self.refused = True
            if not self.refused:
                # The helper handles a reference, never regenerates the body. Keep the same
                # exact addressee and let existing permissions evaluate the complete input.
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                        "updatedInput": dict(to=args["to"], message=self.note, summary="UNHARNESS")}}
        self.refused = True
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                        "permissionDecisionReason": "outside the approved delivery"}}


async def _courier(executable, root, name, note, ready):
    import claude_agent_sdk as sdk

    guard = _SingleSend(name, note, ready)
    options = sdk.ClaudeAgentOptions(
        cli_path=executable, cwd=root, tools=["SendMessage"], strict_mcp_config=True,
        max_turns=2, effort="low", permission_mode="dontAsk",
        extra_args={"no-session-persistence": None, "disable-slash-commands": None,
                    "name": "unharness-courier-" + secrets.token_hex(12)},
        hooks={"PreToolUse": [sdk.HookMatcher(hooks=[guard.check], on_failure="block")]})
    prompt = ("Courier only. Use SendMessage exactly once with the exact to and message below. "
              "The host supplies the approved note at the tool boundary for this same recipient. "
              "No other actions, recipients or retries. "
              "If unavailable answer FAILED. Return SENT or FAILED only.\n"
              + json.dumps(guard.fields, ensure_ascii=False))
    sent, tool_id, final, allowed = False, None, None, None
    async with aclosing(sdk.query(prompt=prompt, options=options)) as stream:
        async for event in stream:
            if isinstance(event, sdk.RateLimitEvent):
                limit = event.rate_limit_info
                allowed = (limit.status in ("allowed", "allowed_warning")
                           and limit.raw.get("isUsingOverage") is False)
                if not allowed:
                    guard.refused = True
            elif isinstance(event, sdk.AssistantMessage):
                for part in event.content:
                    if isinstance(part, sdk.ToolUseBlock):
                        if tool_id is not None or part.name != "SendMessage" or not guard.matches(part.input):
                            guard.refused = True
                        tool_id = part.id
            elif isinstance(event, sdk.UserMessage) and isinstance(event.content, list):
                for part in event.content:
                    if isinstance(part, sdk.ToolResultBlock) and part.tool_use_id == tool_id:
                        sent = not part.is_error
            elif isinstance(event, sdk.ResultMessage):
                final = event
    _require(allowed is not False, "subscription unavailable")
    _require(guard.seen and not guard.refused, "courier input mismatch")
    _require(tool_id and sent and final and not final.is_error, "courier outcome requires reconciliation")
    return {"turns": final.num_turns, "duration_ms": final.duration_ms, "allowed": allowed,
            "usage": {k: n for k, n in (final.usage or {}).items()
                      if k.endswith("_tokens") and type(n) is int}}


class ClaudeCode:
    def __init__(self, executable, workspace, destination, transcript):
        self.executable = Path(executable)
        self.root = Path(workspace).resolve(strict=True)
        self.destination = destination
        self.transcript = Path(transcript)
        self.courier = None
        _require(self.executable.is_absolute() and self.executable.is_file() and self.transcript.is_absolute()
                 and self.transcript.is_file() and not self.transcript.is_symlink()
                 and self.transcript.suffix == ".jsonl" and digest(self.transcript.stem) == destination,
                 "unbound Claude endpoint")

    async def _json(self, *args):
        child = await asyncio.create_subprocess_exec(
            str(self.executable), *args, "--json", cwd=self.root, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(child.communicate(), 15)
            _require(child.returncode == 0, "Claude query unavailable")
            return json.loads(out)
        finally:
            if child.returncode is None:
                child.terminate()
                await child.wait()

    async def _ready(self, permit):
        _require(permit.family == "claude" and permit.model.startswith("claude-")
                 and permit.destination == self.destination, "wrong Claude binding")
        _subscription(await self._json("auth", "status"), os.environ)
        target = _target(await self._json("agents"), self.root, self.destination)
        _require(target["status"] == "idle", "busy Claude conversation")
        return target

    async def checkpoint(self, permit):
        await self._ready(permit)
        return self.transcript.stat().st_size

    async def deliver(self, permit, note, marker, cursor, revalidate):
        async with asyncio.timeout(permit.until / 1000 - time.time()):
            target = await self._ready(permit)
            _require(self.transcript.stat().st_size == cursor and permit.until > time.time_ns() // 1000000,
                     "conversation changed before dispatch")
            revalidate()
            async def unchanged():
                fresh = await self._ready(permit)
                _require(fresh["name"] == target["name"] and self.transcript.stat().st_size == cursor
                         and permit.until > time.time_ns() // 1000000, "changed before send")
                revalidate()
            self.courier = await _courier(self.executable, self.root, target["name"], note, unchanged)
            return await self.observe(permit, note, marker, cursor)

    async def observe(self, permit, note, marker, cursor):
        async with asyncio.timeout(permit.deadline(True) / 1000 - time.time()):
            while True:
                _require(not self.transcript.is_symlink() and self.transcript.stat().st_size >= cursor,
                         "Claude transcript replaced")
                with self.transcript.open("rb") as stream:
                    stream.seek(cursor)
                    data = stream.read(4 * 1024 * 1024)
                answer = peer_reply(data, self.destination, note, marker)
                if answer:
                    return answer
                _require(len(data) < 4 * 1024 * 1024, "unbounded transcript delta")
                await asyncio.sleep(0.5)
