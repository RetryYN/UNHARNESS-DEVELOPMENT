"""Summarize completed paired trials. Missing or duplicate samples are errors."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys

stages = "issue reserve recover decision publish check precommit committed".split()
rows = [json.loads(line) for line in Path(sys.argv[1]).read_text("utf-8-sig").splitlines()]
keys = [(mode, case) for mode in ("base","graph") for case in stages + ["revoked","reassigned"]]
if Counter((r["mode"],r["case"]) for r in rows) != Counter(keys + [("graph","pause")]):
    raise ValueError("incomplete or duplicate trials")
for mode in ("base", "graph"):
    samples = {r["case"]:r["steps"] for r in rows if r["mode"] == mode}
    for case in stages + ["revoked","reassigned"]:
        steps = samples[case]
        expected = ("held" if case not in stages else "replay" if case=="committed" else "received")
        if (steps["resume"]["state"] != expected or steps["first"]["state"] != "exit71"
                or steps["other"]["state"] != "received"
                or case == "reassigned" and steps["successor"]["state"] != "received"):
            raise ValueError((mode,case))
    first = samples["issue"]["first"]
    print(mode, "first worker", first)
    for label, group in (("restart", ["resume"]), ("crash + restart", ["first","resume"]),
                         ("including other", ["first","other","resume"])):
        values = [[samples[case][step] for step in group] for case in stages]
        def totals(key):
            return [sum(s[key] for s in trial) for trial in values]
        print(label, "wall s", round(sum(totals("wall_ms"))/1000,3),
              "median ms", round(median(totals("wall_ms")),1),
              "CPU s", round(sum(totals("cpu_ms"))/1000,3),
              "peak MiB", round(max(s["peak_commit_bytes"] for trial in values for s in trial)/2**20,1))
    print("resume calls", Counter(name for case in stages for name in samples[case]["resume"]["calls"]))
    print("late attempts", [samples[case]["resume"]["calls"] for case in ("revoked","reassigned")])
