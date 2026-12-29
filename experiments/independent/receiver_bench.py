"""Frozen Linux host comparison. No models, network calls or external state."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from importlib.metadata import version
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from reconnect import IDENTITY, LEGACY, Wire

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from snapshot import snapshot


# Same CLI / stdio main, fixed by the host before starting either transport.
HOST = """
import sys, atexit, resource
sys.path.insert(0, 'unharness')
import runtime
from fixed_digest import FixedDigest, ResidentDigest
stats, kind, worker, key = sys.argv[1:5]
del sys.argv[1:5]
def record():
    own, kids = (resource.getrusage(i) for i in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    with open(stats, 'a') as out:
        print(own.ru_utime+own.ru_stime+kids.ru_utime+kids.ru_stime, max(own.ru_maxrss, kids.ru_maxrss), file=out)
atexit.register(record)
if kind == 'resident':
    with ResidentDigest(worker, workers=2, expected=key) as verify:
        runtime.main(verify=verify)
else:
    verify = None if kind == 'current' else (FixedDigest() if kind == 'python' else
             FixedDigest(worker, workers=2, expected=key))
    runtime.main(verify=verify)
"""


def ms(start):
    return (perf_counter_ns() - start) / 1_000_000


def summary(values):
    return dict(p50=round(statistics.median(values), 3),
                p90=round(sorted(values)[math.ceil(len(values)*.90)-1], 3))


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def register(rt, control, plan, key, op):
    t = rt.Ticket(*IDENTITY, op, "run-" + op, rt.revision(plan), key, "test", "v1", op, op)
    rows = [dict(id="first", run=t.run, plan=t.plan, step=k, start=i*3, delivered=i*3+1, received=i*3+2)
            for i, k in enumerate(("scope", "spec", "red", "build"))]
    control.register(t)
    control.publish(t, plan, dict(run=t.run, plan=t.plan, target="test", as_of=20,
                                  covered=list(plan["steps"]), attempts=rows))
    control.limit(t, 1)
    control.grant(t, enabled=True, expires=rt.now_ms()+120000)


@contextmanager
def connect(root, cmd, transport):
    if transport == "cli":
        def call(op, action="dispatch"):
            return json.loads(subprocess.check_output([*cmd, action, op], cwd=root, timeout=20))
        yield call
        return
    with subprocess.Popen([*cmd, "stdio"], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, cwd=root) as server:
        try:
            client = Wire(server)
            require(client.hello() == LEGACY, "MCP negotiation")
            yield client.call
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                raise
    require(server.returncode == 0, "abnormal MCP exit")


def cycle(keys, i):
    # Each variant spends the same number of rounds in each position.
    keys = list(keys)
    j = i % len(keys)
    return keys[j:] + keys[:j]


def digest_trials(checks, target, n):
    out = {}
    for concurrency in (1, 3):
        times = {k: [] for k in checks}
        with ThreadPoolExecutor(concurrency) as pool:
            for i in range(-1, n):
                for name in cycle(checks, i):
                    start = perf_counter_ns()
                    values = list(pool.map(lambda f: f(), [checks[name]] * concurrency))
                    elapsed = ms(start)
                    require(values == [target[name]] * concurrency, "digest mismatch " + name)
                    if i >= 0:
                        times[name].append(elapsed)
        out[str(concurrency)] = {k: summary(samples) for k, samples in times.items()}
    return out


def transport_trials(rt, plan, root, db, worker, transport, keys, rounds):
    modes = ["python", "rust2", "resident"] if "resident" in keys else ["current", "python", "rust2"]
    clients, startup, stats = {}, {}, {}
    samples = {k: [] for k in modes}
    control = rt.Control(db)
    with ExitStack() as stack:
        for kind in modes:
            stats[kind] = db.with_suffix("." + kind)
            cmd = [sys.executable, "-B", "-c", HOST, stats[kind], kind, worker, keys[kind], db, *IDENTITY]
            start = perf_counter_ns()
            clients[kind] = stack.enter_context(connect(root, cmd, transport))
            startup[kind] = round(ms(start), 3) if transport == "mcp" else 0
        for i in range(-1, rounds):
            for kind in cycle(modes, i):
                op = f"{transport}-{kind}-{i}"
                call = clients[kind]
                start = perf_counter_ns()
                register(rt, control, plan, keys[kind], op)
                first = call(op)
                replay, status = call(op), call(op, "status")
                elapsed = ms(start)
                require(first == replay == status and first.get("state") == "finished" and
                        first["code"] == 0, (op, first, replay, status))
                if i >= 0:
                    samples[kind].append(round(elapsed, 3))
        with rt.transaction(db) as conn:
            require(conn.execute("SELECT count(*) FROM launches").fetchone()[0] ==
                    (rounds + 1)*len(modes), "unexpected starts")
    results = {}
    for name, values in samples.items():
        usage = [row.split() for row in stats[name].read_text().splitlines()]
        results[name] = dict(**summary(values), init_ms=startup[name], samples=values,
                             host_cpu_ms=round(sum(float(cpu) for cpu, _ in usage)*1000, 2),
                             max_process_kib=max(int(rss) for _, rss in usage))
    last = modes[-1]
    results[last+"_wins"] = {k: sum(a < b for a, b in zip(samples[last], samples[k]))
                             for k in modes[:-1]}
    checked = [k for k in modes if k != "current"]
    with ExitStack() as stack:
        for kind in checked:
            cmd = [sys.executable, "-B", "-c", HOST, db.with_suffix(".control"),
                   kind, worker, keys[kind], db, *IDENTITY]
            clients[kind] = stack.enter_context(connect(root, cmd, transport))
        # Permission-only drift must block before launching. Restore the original mode.
        path = root / "REQUIREMENTS.md"
        saved = path.stat().st_mode
        try:
            path.chmod(saved ^ 0o100)
            for kind in checked:
                op = "mode-" + kind
                register(rt, control, plan, keys[kind], op)
                require(clients[kind](op) == {"state": "held", "reason": "target_changed"}, "mode drift")
                require(clients[kind](op, "status") == {"state": "not_found"}, "charged mode drift")
        finally:
            path.chmod(saved)
        require(clients["python"]("mode-" + last)["code"] == 0, "rollback on the original input")
    return results


def check_drift(root, checks, key):
    path = root / "REQUIREMENTS.md"
    data = path.read_bytes()
    other = root / "docs/design/追加.json"
    def rejected():
        require(checks["python"]() != key, "Python missed drift")
        for k in ("rust1", "rust2", "rust4"):
            require(checks[k]() is None, "worker missed drift " + k)
    try:
        path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        rejected()
        path.unlink()
        rejected()
        path.write_bytes(data)
        other.write_bytes(b"{}")
        rejected()
    finally:
        other.unlink(missing_ok=True)
        path.write_bytes(data)
    require(checks["python"]() == checks["rust2"]() == key, "restored input")


def run(folder, args):
    start = perf_counter_ns()
    root = folder / "fixed"
    repo = getattr(args, "repo", None) or ROOT
    commit = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                      args.ref+"^{commit}"], cwd=repo, text=True).strip()
    info = snapshot(repo, commit, root)
    setup = ms(start)
    sys.path.insert(0, str(root / "unharness"))
    import runtime as rt
    from fixed_digest import FixedDigest
    from process_plan import compile_plan
    require(rt.ROOT == root, "wrong checkout")
    plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
    binary = args.binary.resolve(strict=True)
    start = perf_counter_ns()
    key = FixedDigest()()
    pin_ms = ms(start)
    original = rt.baseline()
    require(key and key.endswith(":" + original), "reference disagreement")
    checks = {"current": rt.baseline, "python": FixedDigest()}
    for n in (1, 2, 4):
        checks["rust"+str(n)] = FixedDigest(binary, expected=key, workers=n)
    keys = {k: original if k == "current" else key for k in checks}
    check_drift(root, checks, key)
    results = dict(python=sys.version.split()[0], mcp_sdk=version("mcp"), protocol=LEGACY,
                   snapshot=info["manifest_sha256"], input=key, rounds=args.rounds,
                   export_ms=round(setup, 3), pin_ms=round(pin_ms, 3), binary_bytes=binary.stat().st_size)
    with ExitStack() as stack:
        if args.resident:
            from fixed_digest import ResidentDigest
            keys["resident"] = key
            checks = {k: checks[k] for k in ("python", "rust2")}
            checks["resident"] = stack.enter_context(ResidentDigest(binary, expected=key, workers=2))
        results["digest"] = digest_trials(checks, keys, args.rounds)
    # A CLI exits after one tool call. Only the long-lived MCP session can
    # amortize the worker across calls without a second service.
    for transport in (("mcp",) if args.resident else ("cli", "mcp")):
        results[transport] = transport_trials(rt, plan, root, folder / (transport+".db"),
                                              binary, transport, keys, args.rounds)
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, help="source Git repository for --ref")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=24)
    p.add_argument("--resident", action="store_true", help="compare the private worker on a persistent MCP session")
    options = p.parse_args()
    if options.rounds < 1:
        p.error("rounds must be positive")
    with TemporaryDirectory(prefix="runtime-comparison-") as tmp:
        print(json.dumps(run(Path(tmp), options), indent=2))
