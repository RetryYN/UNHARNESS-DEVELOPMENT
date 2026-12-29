"""Follow-up: abstain if the inferred mechanism conflicts with measured work."""
from collections import Counter
from itertools import product
import random
import sqlite3

import cause31 as model
from cause31_score import check

CONFIGS = list(product((24576, 65536), (12, 48, 96)))


def workload(db, mode):
    if mode != "V":
        return model.workload(db, mode)
    # Simulate per-row representation changes in the application layer.
    db.create_function("alt", 1, lambda x: int.from_bytes(x.to_bytes(4, "little"), "little"))
    return [db.execute("SELECT sum(alt(price)) FROM sale WHERE owner=?", (i,)).fetchone()[0]
            for i in (0, 1, 2)]


def predict(ref, sample):
    diagnosis = model.infer(ref, sample)
    signature = model.compose(ref, diagnosis["mask"])
    conflict = (sample["calls"] != signature["calls"] or
                abs(sample["vm"] - signature["vm"]) > max(200, 0.1*signature["vm"]))
    return dict(cause=diagnosis["mask"], hold=conflict)


def run():
    out = []
    for n, k in CONFIGS:
        ref = model.observe(n, k, 3130, ["", *model.CAUSES])
        labels = random.Random(n+k).sample(model.KNOWN+["U","V"], len(model.KNOWN)+2)
        measured = model.observe(n, k, 3140, labels, workload)
        blind = [measured[k] for k in labels]
        decisions = [predict(ref, sample) for sample in blind]
        out.append(dict(n=n, card=k, ref=ref, observations=blind, decisions=decisions, labels=labels))
    return dict(version=sqlite3.sqlite_version, groups=out)


def score(data):
    results = {k: Counter() for k in ("known", "U", "V")}
    for size, group in zip(CONFIGS, data["groups"], strict=True):
        if (group["n"],group["card"]) != size or sorted(group["labels"]) != sorted(model.KNOWN+["U","V"]):
            raise ValueError("wrong conditions")
        for item, output, label in zip(group["observations"],group["decisions"],group["labels"],strict=True):
            check(item)
            if output != predict(group["ref"], item):
                raise ValueError("changed forecast")
            record = results[label if label in ("U","V") else "known"]
            record["n"] += 1
            record["overrun"] += item["cpu"] >= 1.2*group["ref"][""]["cpu"]
            record["exact_without_hold"] += label == output["cause"]
            record["hold"] += output["hold"]
            if not output["hold"]:
                record["accepted_exact"] += label == output["cause"]
                record["accepted_wrong"] += label != output["cause"]
    return results
