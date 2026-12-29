"""Opt-in per-request stdio transport. The default initialize transport stays in runtime.py."""
import argparse
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path

from provider_tools import tools
from runtime import Receiver

PROTOCOL = "2026-07-28"
VERSION = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"


def serve(receiver):
    try:
        supported = version("mcp") == "2.0.0"
    except PackageNotFoundError:
        supported = False
    if not supported:
        raise SystemExit("This adapter needs mcp==2.0.0 in a separate environment. "
                         "See experiments/independent/protocol.md.")

    import anyio
    from mcp import MCPError, types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    def check_envelope(ctx):
        # SDK 2 also accepts initialize. This entry point must never run a tool
        # from a negotiated legacy session, including one with mixed metadata.
        meta = (ctx.params or {}).get("_meta")
        if (ctx.protocol_version != PROTOCOL or not isinstance(meta, dict)
                or meta.get(VERSION) != PROTOCOL or not isinstance(meta.get(CAPABILITIES), dict)):
            raise MCPError(-32602, "Expected per-request MCP version and capabilities")

    async def list_tools(ctx, params):
        check_envelope(ctx)
        return types.ListToolsResult(tools=[
            types.Tool(name=t["name"], description=t["description"], input_schema=t["parameters"])
            for t in tools("openai")
        ])

    async def call_tool(ctx, params):
        check_envelope(ctx)
        methods = {"dispatch": receiver.dispatch, "status": receiver.status}
        raw = ctx.params
        args = raw.get("arguments")
        operation = args.get("operation") if isinstance(args, dict) else None
        if (raw.keys() != {"_meta", "name", "arguments"} or raw["name"] not in methods
                or not isinstance(operation, str) or args.keys() != {"operation"}
                or not operation.isprintable() or not operation or operation.strip() != operation):
            raise MCPError(-32602, "Expected one operation ID for dispatch or status")
        result = await anyio.to_thread.run_sync(methods[raw["name"]], operation)
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(result))],
                                    structured_content=result)

    async def run():
        server = Server("unharness-local", version="1", on_list_tools=list_tools, on_call_tool=call_tool)
        async with stdio_server() as streams:
            await server.run(*streams, server.create_initialization_options())

    anyio.run(run)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("identity", nargs=4, metavar="ID", help="host-bound tenant contract project actor")
    args = parser.parse_args()
    serve(Receiver(args.db, *args.identity))
