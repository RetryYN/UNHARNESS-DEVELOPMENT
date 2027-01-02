"""Optional VS Code stdio adaptor for a supervisor-bound GUI. No account or editor settings."""
import inspect

from gui_relay import Session


def server(session: Session):
    """Start only from a trusted launcher. The caller cannot choose an actor, DB or verifier."""
    import anyio
    from mcp.server.fastmcp import FastMCP

    calls = {name: getattr(session, name) for name in ("active", "send", "view", "ack", "start", "report", "receive",
                                                     "received")}
    calls["listen"] = session.listen

    class BoundServer(FastMCP):
        async def call_tool(self, name, arguments):
            if name not in calls or not isinstance(arguments, dict):
                raise ValueError("unknown GUI request")
            meta = self.get_context().request_context.meta
            if meta is not None and {"io.modelcontextprotocol/protocolVersion",
                                     "io.modelcontextprotocol/clientCapabilities"} & meta.model_fields_set:
                raise ValueError("legacy session required")
            # Reject extra identity or authority fields before SDK coercion.
            inspect.signature(calls[name]).bind(**arguments)
            for key, value in arguments.items():
                expected = int if key in ("seconds", "seq", "generation") else str
                if type(value) is not expected:
                    raise ValueError("unexpected parameter type")
            return await super().call_tool(name, arguments)

    app = BoundServer("unharness-gui", log_level="ERROR")

    @app.tool()
    async def listen(seconds: int = 0) -> dict[str, object]:
        """Wait for pending notices in this GUI. A notice is NOT an execution grant."""
        if not 0 <= seconds <= 600:
            raise ValueError("invalid wait")
        end = anyio.current_time() + seconds
        while True:
            batch = await anyio.to_thread.run_sync(session.listen)
            left = end - anyio.current_time()
            if seconds and not any(m["kind"] != "progress" for m in batch):
                batch = []
            if batch or left <= 0:
                return {"notices": batch}
            await anyio.sleep(min(0.5, left))

    @app.tool()
    def active() -> dict[str, object]:
        """Recover this session's outstanding assignments, including acknowledged ones."""
        return {"jobs": session.active()}

    @app.tool()
    def send(operation: str, generation: int) -> dict[str, object]:
        """Send one previously authorized request. Cannot set destination, budget or content."""
        return {"phase": session.send(operation, generation)}

    @app.tool()
    def view(operation: str, generation: int) -> dict[str, object]:
        """Read the current scope, unfinished work, evidence pointers and budget."""
        return session.view(operation, generation)

    @app.tool()
    def ack(seq: int) -> dict[str, object]:
        """Acknowledge one notification only."""
        return {"phase": session.ack(seq)}

    @app.tool()
    def start(operation: str, generation: int, target: str, question: str) -> dict[str, object]:
        """Claim an approved job. Only start=true permits starting that job once."""
        return session.start(operation, generation, target, question)

    @app.tool()
    def report(operation: str, generation: int, run: str, kind: str, evidence: str) -> dict[str, object]:
        """Submit an opaque evidence ID with progress, done, pass or fail. Never authorizes merge."""
        return {"phase": session.report(operation, generation, run, kind, evidence)}

    @app.tool()
    def receive(operation: str, generation: int, run: str, evidence: str) -> dict[str, object]:
        """Collect a result only after it has been independently confirmed by the host."""
        return {"decision": session.receive(operation, generation, run, evidence)}

    @app.tool()
    def received() -> dict[str, object]:
        """Find received results after a reconnect. Starts nothing. A missing one is no evidence of non-receipt."""
        return {"results": session.received()}

    return app


def binding(session, operations):
    """Trusted host only. Make an explicit allowlist for an already authorised, isolated client."""
    host, peer = session.host, session.peer
    grants = {}
    for op, generation in operations:
        view = session.view(op, generation)
        grants[op] = _grant(view)
    return dict(database=str(host.path.absolute()), scope=list(host.ids), actor=peer.actor,
                epoch=peer.epoch, grants=grants)


def _grant(job):
    return dict(target=job["target"], generation=job["generation"], actor=job["actor"],
                source=job["source"], question=job["brief"]["question"],
                authority=job["brief"]["scope"], expires=job["expires"])


def attach(path):
    """Host-owned live binding, outside the checkout. Re-read before each action, fail closed."""
    import json
    from pathlib import Path
    from gui_relay import Peer, Supervisor

    def read():
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("grants"), dict):
            raise ValueError("invalid binding")
        return data

    config = read()
    database = Path(config["database"])
    if not database.is_absolute() or not database.is_file() or database.is_symlink():
        raise ValueError("expected an initialized private ledger")
    peer = Peer(config["actor"], config["epoch"])
    identity = {k: v for k, v in config.items() if k != "grants"}

    def verify(job):
        try:
            live = read()
        except (ValueError, OSError):
            return False
        if {k: v for k, v in live.items() if k != "grants"} != identity:
            return False
        grant = live["grants"].get(job["operation"])
        return json.dumps(grant, sort_keys=True) == json.dumps(_grant(job), sort_keys=True)

    from allowance import Ledger
    return Session(Supervisor(Ledger(database), *config["scope"], verify=verify), peer)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binding_file", type=Path, help="supervisor-provided connection and allowed jobs")
    args = parser.parse_args()
    server(attach(args.binding_file)).run(transport="stdio")
