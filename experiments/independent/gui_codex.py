"""Identify the caller's existing VS Code thread. Never resume it or inject a user turn."""
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path

from gui_delivery import digest
from subscription_probe import _rpc


@dataclass(frozen=True)
class Codex:
    destination: str
    model: str
    family: str = "gpt"


def identify(thread, workspace, env):
    here = env.get("CODEX_THREAD_ID")
    model = thread.get("model")
    if not (here and env.get("CODEX_SESSION_ID") == here == thread.get("id") == thread.get("sessionId")
            and env.get("CODEX_INTERNAL_ORIGINATOR_OVERRIDE") == "codex_vscode"
            and thread.get("source") == "vscode" and thread.get("modelProvider") == "openai"
            and isinstance(model, str) and model.startswith("gpt-") and thread.get("cwd")
            and Path(thread["cwd"]).is_absolute() and Path(thread["cwd"]).resolve() == workspace):
        raise ValueError("unverified VS Code thread")
    return Codex(digest(here), model)


async def current(binary, workspace):
    """Return the verified thread binding only. A host can then listen via its bound Session."""
    if not (Path(binary).is_absolute() and Path(binary).is_file() and os.environ.get("CODEX_THREAD_ID")):
        raise ValueError("missing Codex context")
    root = Path(workspace).resolve(strict=True)
    proc = await asyncio.create_subprocess_exec(
        str(binary), "app-server", "--stdio", cwd=root, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(25):
            client = dict(name="unharness_gui", title="UNHARNESS GUI", version="0.1.0")
            await _rpc(proc, "initialize", dict(clientInfo=client), 0)
            await _rpc(proc, "initialized", {})
            result = await _rpc(proc, "thread/read", dict(threadId=os.environ["CODEX_THREAD_ID"]), 1)
            return identify(result["thread"], root, os.environ)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
