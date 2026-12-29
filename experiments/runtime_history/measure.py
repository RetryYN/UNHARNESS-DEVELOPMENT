"""Exercise the local receiver on synthetic plans, or time it against direct launches of the same check.

  python3 -B experiments/runtime_history/measure.py
  python3 -B experiments/runtime_history/measure.py --benchmark --rounds 15

Every ledger is temporary and local. The timings apply to this machine only and are not a product target.
"""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
import runtime as r
from route import SAMPLE, compile_plan, demo, read
from review import scope


def request(plan, run, target, op="check"):
    return r.Ticket("local", "isolated", "demo", "demo-worker", op, run, r.revision(plan), target, "test",
                    "local-worker-1", "reservation-" + op, "trial")


def client(path, t):
    return r.Receiver(path, t.tenant, t.contract, t.project, t.actor)


def activate(ctrl, t, plan, snap):
    ctrl.register(t)
    ctrl.publish(t, plan, snap)
    ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
    ctrl.limit(t, 1)


def plans(folder=SAMPLE.parent):
    """The folder also contains boards and comparison tables. Only process plans name a profile and a project."""
    for path in sorted(folder.glob("*.json")):
        config = read(path)
        if isinstance(config, dict) and {"project", "profile"} <= config.keys():
            yield path.stem, compile_plan(config)


def exercise(selected=None):
    """Control case: every input of an already authorized test is received, so the test may start."""
    manifest = r.baseline()
    initial, final, skipped, count = [], [], [], 0
    for name, plan in selected or plans():
        if "test" not in plan["steps"]:
            skipped.append(name)
            continue
        count += 1
        t = request(plan, "control-case", manifest)
        snap = dict(plan=t.plan, run=t.run, as_of=99, target="test", covered=list(plan["steps"]), attempts=[])
        for i, step in enumerate(scope(plan, "test")):
            if step != "test":
                snap["attempts"].append(dict(plan=t.plan, run=t.run, step=step, id="1",
                                             start=i*3, delivered=i*3+1, received=i*3+2))
        action = r.route(plan, snap)["steps"]["test"]
        if action["state"] != "unstarted":
            raise AssertionError(action)
        if action["action"] != "candidate":
            initial.append(name)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger"
            activate(r.Control(path), t, plan, snap)
            response = client(path, t).dispatch(t.operation)
            if response.get("state") != "finished" or response["code"] != 0:
                final.append([name, response])
    return dict(plans=count, without_test=skipped, initial_reviews=initial, final_holds=final)


def benchmark(rounds=15):
    if rounds < 1:
        raise ValueError("positive rounds required")
    plan = compile_plan(read(SAMPLE))
    pinned = r.baseline()
    samples = []

    def run(check):
        start = time.perf_counter_ns()
        check()
        return (time.perf_counter_ns() - start) / 1e6

    def direct():
        subprocess.run([sys.executable, "-E", "-s", "-B", *r.COMMANDS["test"]], check=True,
                       env=r.child_environment(), cwd=r.ROOT, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for i in range(rounds + 1):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger"
            snap = demo(plan)
            t = request(plan, snap["run"], pinned)
            activate(r.Control(path), t, plan, snap)
            rec = client(path, t)

            def controlled():
                result = rec.dispatch(t.operation)
                if result.get("state") != "finished" or result.get("code") != 0:
                    raise AssertionError(result)

            # Two direct launches against the first and the redelivered request of one receiver.
            pairs = (("direct", direct), ("controlled", controlled))
            sample = {name: [round(run(call), 3), round(run(call), 3)] for name, call in pairs[::1 if i % 2 else -1]}
            if i:  # The first round only warms the caches.
                samples.append(sample)
    medians = {name: [round(statistics.median(f(s[name]) for s in samples), 3)
                      for f in (lambda x: x[0], lambda x: x[1], sum)] for name in ("direct", "controlled")}
    return dict(fields=["first_ms", "second_ms", "both_ms"], medians_ms=medians, samples_ms=samples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--rounds", type=int, default=15)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.rounds) if args.benchmark else exercise(), indent=2))
