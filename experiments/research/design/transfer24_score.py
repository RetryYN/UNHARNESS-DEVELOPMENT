"""Replay synthetic records, reporting each of two main outcomes and one secondary separately."""
from statistics import median

from transfer24 import FULL, OLD, TEST, check, duration, forecast, read, sample, values
from schedule_design_score import compare


def panels(case, version, records):
    jobs = list(sample(case, version, records))
    for j in jobs:
        if case == "shard" and not version:
            check(TEST in j[OLD][3])
        else:
            for unit in ["stateful", "bulk-1", "bulk-2"] + (["bulk-3"] if case == "biome" else []):
                check(f"execute {unit} and seal receipt" in j[FULL + unit][3])
    return jobs


def score():
    fixed = read("forecast.json")
    check(fixed == forecast())
    outcome = {}
    before, after = read("before.json"), read("after.json")
    check(before.keys() == after.keys() == fixed.keys())
    for case, pred in fixed.items():
        old = panels(case, 0, before[case])
        new = panels(case, 1, after[case])
        result = outcome[case] = dict(valid=[len(old), len(new)],
                                      candidates=[len(before[case]), len(after[case])])
        if min(result["valid"]) < 3:
            continue
        for k in pred.keys() - {"n"}:
            prior, gain = pred[k]
            base = median(values(j, case, 0)[k] for j in old)
            end = median(values(j, case, 1)[k] for j in new)
            check(base == prior)
            result[k] = dict(old_s=base, new_s=end, delta_s=base-end,
                             **compare(base, base-end, prior, gain))
        # Secondary diagnostics only. The forecast and panel definitions remain fixed.
        sensitivity = []
        for jobs, version in ((old, 0), (new, 1)):
            ts = [values(j, case, version)["total"] for j in jobs]
            leave_one = [median(ts[:i]+ts[i+1:]) for i in range(len(ts))]
            sensitivity.append([min(leave_one), max(leave_one)])
        result["loo_elapsed_s"] = sensitivity
        if case == "shard":
            units = ("bulk-1", "bulk-2", "stateful")
            result["stateful_last"] = sum(
                j[FULL+"stateful"][2] > max(j[FULL+u][2] for u in units[:-1]) for j in new)
            result["outside_longest_s"] = [
                median(values(j, case, 0)["total"] - duration(j[OLD][3][TEST]) for j in old),
                median(values(j, case, 1)["total"] - max(
                    duration(j[FULL+u][3][f"execute {u} and seal receipt"]) for u in units)
                       for j in new)]
            result["old_test_s"] = median(duration(j[OLD][3][TEST]) for j in old)
            result["new_test_s"] = {
                unit: median(duration(j[FULL+unit][3][f"execute {unit} and seal receipt"])
                             for j in new)
                for unit in ("bulk-1", "bulk-2", "stateful")}
    return outcome
