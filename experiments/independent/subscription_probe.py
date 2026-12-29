"""Optional one-shot account diagnostics. Pass only previously authorized, absolute executable paths."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from runtime import now_ms
from subscription_limits import read_ag, read_codex


async def _rpc(proc, method, params=None, index=None):
    message = dict(method=method)
    if index is not None:
        message["id"] = index
    if params is not None:
        message["params"] = params
    proc.stdin.write(json.dumps(message).encode() + b"\n")
    await proc.stdin.drain()
    if index is not None:
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if "method" not in reply and reply.get("id") == index:
                if not isinstance(reply.get("result"), dict):
                    raise ValueError("no result")
                return reply["result"]
        raise ValueError("no response")


async def _read(provider, proc):
    if provider == "codex":
        client = dict(name="unharness_limits", title="UNHARNESS limits", version="0.1.0")
        await _rpc(proc, "initialize", dict(clientInfo=client), 0)
        await _rpc(proc, "initialized", {})
        data = await _rpc(proc, "account/rateLimits/read", index=1)
        return read_codex(data, "codex", now_ms())
    raw, _ = await proc.communicate()
    if proc.returncode != 0:
        raise ValueError("probe failed")
    data = json.loads(raw)
    if provider == "claude":
        return dict(logged_in=data.get("loggedIn") is True,
                    subscription_listed=bool(data.get("subscriptionType")), limits="unobserved")
    checked = now_ms()
    groups = data["command"]["data"]["groups"]
    return dict(groups=[read_ag(data, g["name"], checked) for g in groups],
                usage_command_only=data.get("num_turns") == 0 and data.get("usage", {}).get("total_tokens") == 0)


COMMANDS = {"codex": ("app-server", "--stdio"), "ag": ("usage", "--json"),
            "claude": ("auth", "status", "--json")}


async def probe(provider, binary):
    try:
        if not binary.is_absolute() or not binary.is_file():
            raise ValueError("absolute executable path required")
        proc = await asyncio.create_subprocess_exec(
            str(binary), *COMMANDS[provider], stdin=asyncio.subprocess.PIPE if provider == "codex"
            else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            return await asyncio.wait_for(_read(provider, proc), 25)
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        # Do not expose provider output, account details or environment in an error.
        return dict(status="unavailable")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in COMMANDS:
        parser.add_argument("--" + key, type=Path)
    requested = {k: p for k, p in vars(parser.parse_args()).items() if p is not None}
    if not requested:
        parser.error("select at least one authorized binary")
    data = await asyncio.gather(*(probe(k, p) for k, p in requested.items()))
    print(json.dumps(dict(zip(requested, data))))


if __name__ == "__main__":
    asyncio.run(main())
