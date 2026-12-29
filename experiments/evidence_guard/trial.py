"""Run one local Git projection check per operation and emit local evidence fixtures."""
from datetime import datetime, timezone
import json
import platform
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from bridge import encode, machine_check, read_pair
from guard import git
import test_guard


def collect(root, order, base, tree, number):
    op = order.operation
    folder = root / op
    folder.mkdir()
    suite, case = "projection.py", "Projection.both_parents"
    env = dict(os=platform.system(), python=platform.python_version(), autocrlf=False,
               node="fixture", packages="fixture", runtime="Python " + platform.python_version())
    request = dict(operation=op, actor=order.worker, generation=order.generation, pr=number,
                   base=base, head=order.target, tree=tree, suites={suite: [env, [case]]})
    commit = git(root, "commit-tree", tree, "-p", base, "-p", order.target, "-m", "trial")
    now = lambda: datetime.now(timezone.utc).isoformat()
    at, start = now(), monotonic()
    passed = (git(root, "show", commit + ":shared") == "base" and
              git(root, "show", commit + ":" + op) == op)
    seconds = round(monotonic() - start, 4)
    row = dict(at=at, ended=now(), source="local-trial", attempt=uuid4().hex, clean=True,
               tree=tree, commit=commit, parents=[base, order.target], suite=suite, env=env,
               selected=[case], events=[[case, "pass" if passed else "fail"]],
               exit=int(not passed), seconds=seconds)
    # Synthesize the check-only publication referring back to the measured attempt.
    item = dict(suite=suite, reason="full", ci="missing", outside=False, local="passed",
                state="passed", action="same-tree-suite-env", saved=seconds, seconds=0,
                attempt=row["attempt"])
    pull = dict(pr=number, base=base, head=order.target, tree=tree, state="complete", suites=[item])
    totals = dict(ci=0, outside=0, missing=0, failed=0, reused=1)
    summary = dict(base=base, pulls=[pull], totals=totals, elapsed=0, seconds=0, saved=seconds, untimed=0)
    (folder / "summary.json").write_bytes(encode(summary))
    (folder / "evidence.json").write_bytes(encode(dict(runs=[row])))
    return request


def prepare(root):
    requests, issued = {}, {}
    host = test_guard.Guard(root).host
    original = type(host).node

    def issue(self, order, action, **args):
        if action == "prepare":
            op = order.operation
            request = collect(root, order, args["base"], args["tree"], len(requests) + 1)
            requests[op] = request
            try:
                check = machine_check(request, read_pair(root / op))
            except (OSError, KeyError, TypeError, ValueError):
                # Fail only this operation in the fixture's shared issuance loop.
                check = dict(name="fixture", result="fail", evidenceId="invalid")
            args["checks"] = [check]
        result = original(self, order, action, **args)
        if action == "prepare":
            issued[op] = encode(result)
        return result

    # Only the input to the fixture issuer changes. No replacement decision or delivery.
    with patch.object(type(host), "node", issue):
        test_guard.prepare(root)
    return requests, issued
