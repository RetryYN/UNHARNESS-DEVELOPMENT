"""Audit inferred causes and first repairs against independent table draws."""
from collections import Counter
from itertools import product
from statistics import median

import cause31 as model


def check(record):
    if len(record["ns"]) != 5 or not min(record["ns"]) > 0 or median(record["ns"]) != record["cpu"]:
        raise ValueError("inconsistent measurements")


def score(forecast, observed):
    if forecast["version"] != observed["version"]:
        raise ValueError("different SQLite version")
    totals = {name: Counter() for name in ("time", "detail")}
    evidence = []
    for size, group, actual in zip(product(model.SIZES, model.CARDS), forecast["groups"],
                                   observed["groups"], strict=True):
        ref = group["ref"]
        if (group["n"], group["card"]) != size or sorted(group["labels"]) != sorted(model.KNOWN+["U"]):
            raise ValueError("different test population")
        for record in [*ref.values(), *actual.values(), *group["blind"]]:
            check(record)
        for label, sample, predictions in zip(group["labels"], group["blind"], group["diagnosis"], strict=True):
            if model.diagnose(ref, sample) != predictions:
                raise ValueError("different diagnosis")
            row = {"size": list(size), "label": label}
            for name, decision in predictions.items():
                t = totals[name]
                mask, candidate = decision["mask"], decision["first"]
                row[name] = [mask, candidate]
                if label == "U":
                    t["unknown"] += 1
                    t["unknown_as_known_fault"] += bool(mask)
                    continue
                t["known"] += 1
                t["exact"] += mask == label
                if not label:
                    t["false_alarm"] += bool(mask)
                    continue
                if len(label)>1:
                    t["multi"] += 1
                    t["multi_exact"] += mask == label
                t["changed"] += 1
                if sample["cpu"] >= 1.2*ref[""]["cpu"]:
                    t["overrun"] += 1
                    t["overrun_exact"] += mask == label
                current = actual[label]["cpu"]
                t["baseline20"] += abs(ref[""]["cpu"]-current) <= .2*current
                t["predicted20"] += abs(decision["expected_ns"]-current) <= .2*current
                times = {c: actual[label.replace(c,"")]["cpu"] for c in label}
                best = min(times.values())
                repaired = times.get(candidate, current)
                row["repair_ns"] = times
                t["real_cause"] += candidate in times
                t["best5"] += repaired <= 1.05*best
                t["faster"] += repaired < current
                t["restored20"] += abs(repaired-actual[""]["cpu"]) <= .2*actual[""]["cpu"]
            evidence.append(row)
    return dict(counts=totals, cases=evidence)
