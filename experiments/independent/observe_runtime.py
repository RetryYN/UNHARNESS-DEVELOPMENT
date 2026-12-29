"""Observe the actual CLI and MCP receiver in disposable host workspaces.

Run from a Git checkout with CPython 3.12+ and the project's MCP SDK.
Print observations, not acceptance decisions. No connection to upstream repos.
"""
import argparse
from contextlib import closing
from dataclasses import fields, replace
import importlib.metadata
from itertools import count
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
IDENTITY = ("lab", "offline", "paired", "observer")
# Log real PIDs *after* Popen has returned, and exit codes from wait().
# No replacement of Popen, the checked program, its arguments, or the receiver.
PROBE = """
import json, runpy, subprocess, sys
out, program = sys.argv[1:3]
sys.argv = sys.argv[2:]
mon = sys.monitoring
mon.use_tool_id(3, 'child receipts')
def emit(code, offset, value):
    proc = sys._getframe(1).f_locals['self']
    if getattr(proc, 'pid', None) and 'tools/check_vmodel_docs.py' in proc.args:
        with open(out, 'a') as target:
            target.write(json.dumps([code.co_name, proc.pid, value]) + '\\n')
mon.register_callback(3, mon.events.PY_RETURN, emit)
for method in (subprocess.Popen.__init__, subprocess.Popen.wait):
    mon.set_local_events(3, method.__code__, mon.events.PY_RETURN)
runpy.run_path(program, run_name='__main__')
"""


def probe_source():
    """Select the pinned input for tests launched from a local.py export."""
    value = os.environ.get("UNHARNESS_PROBE_SOURCE")
    if value is None:
        return ["--worktree"]
    exported, repo, sha = json.loads(value)
    if (Path(exported).resolve() != ROOT or not Path(repo).is_absolute() or len(sha) != 40
            or any(c not in "0123456789abcdef" for c in sha)):
        raise ValueError("wrong probe source")
    return ["--repo", repo, "--ref", sha]


def checkout(dest, ref, worktree, *, repo=None):
    # A pinned launcher can run outside Git. Read only its requested input from the source repo.
    if worktree:
        if repo is not None:
            raise ValueError("cannot read a worktree through --repo")
        files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT)
        for f in files.decode().split('\0'):
            if f and (ROOT / f).is_file():
                (dest / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / f, dest / f)
        return "tracked worktree"
    repo = repo or ROOT
    tree_id = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', ref + '^{tree}'], cwd=repo, text=True).strip()
    with subprocess.Popen(['git', 'archive', tree_id], cwd=repo, stdout=subprocess.PIPE) as git:
        with tarfile.open(fileobj=git.stdout, mode='r|') as tree:
            tree.extractall(dest, filter='data')
        if git.wait() != 0:
            raise RuntimeError("cannot freeze checkout")
    return tree_id


def collect(folder, options):
    root = folder / 'host-a'
    source = checkout(root, options.ref, options.worktree)
    sys.path.insert(0, str(root / 'unharness'))
    import runtime
    from process_plan import compile_plan

    plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
    original = runtime.baseline()
    db = folder / "host.db"
    journal = folder / "children.jsonl"
    journal.touch()
    control = runtime.Control(db)
    report = dict(source=source, python=sys.version.split()[0], mcp=importlib.metadata.version('mcp'),
                  target=original, ticket_fields=[f.name for f in fields(runtime.Ticket)])
    events = report["calls"] = []

    def issue(op, *, expires=None, reservation=None, capacity=1):
        t = runtime.Ticket(*IDENTITY, op, "run-" + op, runtime.revision(plan), original, "test",
                           "local-1", reservation or "seat-" + op, "pool-" + op)
        # Synthesize upstream handoffs independently of the route decision.
        rows = [dict(id="first", run=t.run, plan=t.plan, step=step,
                     start=i*10, delivered=i*10+1, received=i*10+2)
                for i, step in enumerate(("scope", "spec", "red", "build"))]
        snapshot = dict(run=t.run, plan=t.plan, target=t.step, as_of=50,
                        covered=list(plan["steps"]), attempts=rows)
        control.register(t)
        control.publish(t, plan, snapshot)
        control.limit(t, capacity)
        control.grant(t, enabled=True, expires=expires if expires is not None
                      else time.time_ns() // 1_000_000 + 120000)
        return t

    def run(*args, host=root, identity=IDENTITY, python=sys.executable, **opts):
        return subprocess.Popen([python, '-B', '-c', PROBE, str(journal),
                                 str(host / 'unharness/runtime.py'), str(db), *identity, *args],
                                cwd=host, text=True, **opts)

    def cli(op, cmd='dispatch', lose=False, **opts):
        with run(cmd, op, stdout=subprocess.DEVNULL if lose else subprocess.PIPE, **opts) as p:
            data, _ = p.communicate(timeout=30)
            if p.returncode:
                raise RuntimeError((op, p.returncode))
            return "discarded" if lose else json.loads(data)

    def observe(label, op, *answers):
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as reader:
            records = reader.execute(
                'SELECT state,started,finished,code FROM launches WHERE op=?', (op,)).fetchall()
            tasks = reader.execute('SELECT COUNT(*) FROM tasks WHERE op=?', (op,)).fetchone()[0]
        entries = [json.loads(row) for row in journal.read_text().splitlines()]
        events.append(dict(label=label, op=op, answers=answers, tasks=tasks, ledger=records,
                           launches=sum(name == "__init__" for name, *_ in entries),
                           exits=[ret for name, pid, ret in entries if name == "wait"]))

    with run('stdio', stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        # Plain JSON-RPC client, independent of the server SDK's convenience client.
        ids = count(1)

        def send(method, params, rid=None):
            packet = dict(jsonrpc="2.0", method=method, params=params)
            if rid is not None:
                packet['id'] = rid
            proc.stdin.write(json.dumps(packet) + '\n')
            proc.stdin.flush()

        def read(rid):
            message = json.loads(proc.stdout.readline())
            if message.get('id') != rid or 'error' in message:
                raise RuntimeError(message)
            return message['result']

        def mcp(op, cmd='dispatch'):
            rid = next(ids)
            send('tools/call', dict(name=cmd, arguments={'operation': op}), rid)
            reply = read(rid)
            if reply.get('isError'):
                raise RuntimeError(reply)
            return reply['structuredContent']

        try:
            rid = next(ids)
            send('initialize', dict(protocolVersion="2025-06-18", capabilities={},
                                    clientInfo=dict(name='independent', version='1')), rid)
            report['protocol'] = read(rid)['protocolVersion']
            send('notifications/initialized', {})
            t = issue('a')
            observe('cli-discard', 'a', cli('a', lose=True))
            observe('mcp-replay', 'a', mcp('a'), mcp('a', 'status'))
            try:
                control.register(replace(t, target="different"))
                report["rebind"] = "registered"
            except ValueError as exc:
                report["rebind"] = str(exc)
            control.revoke(t)
            observe('revoked-after', 'a', mcp('a'), cli('a', 'status'))
            if hasattr(control, 'set_history'):
                control.set_history(t, readable=False)
                observe('hidden', 'a', mcp('a'), mcp('a', 'status'), cli('a'), cli('a', 'status'))
                observe('unregistered', 'absent', mcp('absent'), mcp('absent', 'status'),
                        cli('absent'), cli('absent', 'status'))
                control.set_history(t, readable=True)
                observe('read-restored', 'a', cli('a'), mcp('a', 'status'))
            observe('other-project', 'a', cli('a', identity=('lab', 'offline', 'other', 'observer')))
            issue('b')
            mcp('b')  # ignore the already received answer, leave no client-side state
            observe('mcp-discard-cli-replay', 'b', cli('b'), cli('b', 'status'))
            issue('c')
            rid = next(ids)
            send('tools/call', dict(name='dispatch', arguments={'operation': 'c'}), rid)
            others = [run('dispatch', 'c', stdout=subprocess.PIPE) for _ in range(3)]
            results = [json.loads(p.communicate(timeout=30)[0]) for p in others]
            observe('four-dispatches', 'c', read(rid)['structuredContent'], *results, mcp('c', 'status'))
            control.revoke(issue('d'))
            observe('revoked-before', 'd', mcp('d'))
            issue('e', expires=1)
            observe('expired', 'e', cli('e'))
            issue('f', capacity=0)
            observe('capacity-zero', 'f', cli('f'))
            issue('g', reservation="seat-a")
            observe('used-reservation', 'g', mcp('g'))
        finally:
            proc.stdin.close()
            proc.wait(timeout=15)

    second = folder / 'host-b'
    shutil.copytree(root, second)
    observe('other-host-same-tree', 'b', cli('b', host=second))
    # Change one input between calls in the disposable checkout only.
    for tag, file, op in [('requirements', 'REQUIREMENTS.md', 'h'),
                          ('index', 'docs/design/index.md', 'i')]:
        issue(op)
        path = root / file
        contents = path.read_bytes()
        try:
            path.write_bytes(contents + b'\n')
            report[tag + '_target'] = runtime.baseline()
            observe(tag + '-changed', op, cli('b', 'status'), cli(op))
        finally:
            path.write_bytes(contents)
        observe(tag + '-restored', op, cli(op))
    report['restored_target'] = runtime.baseline()
    if options.alternate_python:
        alt = options.alternate_python
        report['alternate_python'] = subprocess.check_output(
            [alt, '-B', '-c', 'import sys; print(sys.version.split()[0])'], text=True).strip()
        issue('j')
        observe('different-python', 'j', cli('b', 'status', python=alt), cli('j', python=alt))
        observe('original-python', 'j', cli('j', 'status'))
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--alternate-python', type=Path, help='second trusted CPython 3.12+ executable')
    group = p.add_mutually_exclusive_group()
    group.add_argument('--ref', default='HEAD', help='Git revision of the receiver and fixture')
    group.add_argument('--worktree', action='store_true', help='include tracked edits instead of HEAD')
    with tempfile.TemporaryDirectory(prefix="runtime-observe-") as temp:
        print(json.dumps(collect(Path(temp), p.parse_args()), indent=2))
