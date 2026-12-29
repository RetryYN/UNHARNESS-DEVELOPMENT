"""SimGrid 4.0 S4U replay. SIMGRID_PYTHON can select a separate interpreter."""
import itertools
import json
import os
import subprocess
import sys


def simulate():
    import simgrid as sg

    modes = {"live_slot": (True, True), "stale_slot": (False, True),
             "live_full": (True, False), "stale_full": (False, False)}
    cases = list(itertools.product(modes, itertools.permutations("CFPR")))
    result = {mode: {"starts": [], "mutant": []} for mode in modes}
    engine = sg.Engine(["simgrid77"])
    host = engine.netzone_root.add_host("local", "1Gf")
    engine.netzone_root.seal()
    inbox = engine.mailbox_by_name_or_create("coordinator")

    def send(event):
        for i, (_, order) in enumerate(cases):
            sg.this_actor.sleep_until(4 * i + order.index(event) + 1)
            inbox.put((i, event), 0)

    def receive():
        for i, (mode, expected) in enumerate(cases):
            live, slot = modes[mode]
            prefix = ""
            started = mutant = unsafe = False
            for step in range(1, 5):
                case, event = inbox.get()
                if case != i or sg.Engine.clock != 4 * i + step or event != expected[step - 1]:
                    raise RuntimeError("Incorrect delivery time or order")
                if event == "R":
                    ready = slot and "F" in prefix and "P" in prefix
                    started = ready and live and "C" in prefix
                    mutant = ready
                prefix += event
                allowed = live and slot and len(prefix) == 4 and event == "R"
                unsafe |= mutant and not allowed
                if started != allowed or unsafe != (mutant and not started):
                    raise RuntimeError((mode, prefix))
            if started:
                result[mode]["starts"].append(prefix)
            if mutant:
                result[mode]["mutant"].append(prefix)
            completed.append((mode, prefix))

    completed = []
    for event in "FPCR":
        engine.add_actor(event, host, send, event)
    engine.add_actor("coordinator", host, receive)
    engine.run()
    if len(completed) != 96 or len(set(completed)) != 96:
        raise RuntimeError("Incomplete SimGrid run")
    return result


def run():
    # A fresh process isolates the native engine singleton across repeated runs.
    python = os.environ.get("SIMGRID_PYTHON", sys.executable)
    return json.loads(subprocess.check_output([python, __file__, "--worker"], timeout=30))


if __name__ == "__main__":
    print(json.dumps(simulate() if sys.argv[1:] == ["--worker"] else run(), indent=2))
