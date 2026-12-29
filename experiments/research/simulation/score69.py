"""Judge paired synthetic labels and enforce the ordering of evidence."""
from datetime import datetime
from score66 import index


def verify_history(prior, answers, previous):
    if prior.keys() != answers.keys():
        raise ValueError("source ids")
    for column in ("pr", "fix"):
        if index(list(answers.values()), column).keys() & {a.get(column) for a in previous}:
            raise ValueError("overlap " + column)
    at = datetime.fromisoformat
    for k, row in answers.items():
        p, c = prior[k], row["chronology"]
        stamp = at(p["before"])
        if not (at(p["head_at"]) <= stamp == at(c["reported_at"]) <
                at(c["first_test"]["at"]) < at(row["fixed_at"]) < at(row["merged"])):
            raise ValueError("chronology " + k)
        if row["fix"] != c["first_fix"]["sha"] or c["first_fix"]["at"] != row["fixed_at"]:
            raise ValueError("fix " + k)
        if c.get("first_design") and not stamp < at(c["first_design"]["at"]) < at(c["first_test"]["at"]):
            raise ValueError("first design " + k)


def judge(ratings, methods):
    if len(ratings) != 2:
        raise ValueError("two ratings required")
    votes = {m: [] for m in methods}
    for r in ratings:
        if (sorted(r["order"]) != sorted(methods) or len(r["marks"]) != len(methods)
                or not r["why"] or any(v not in (0, 1) for v in r["marks"])):
            raise ValueError("invalid rating")
        for m, v in zip(r["order"], r["marks"]):
            votes[m].append(v)
    return votes


def conditions(labels, ids, methods):
    scores = {i: judge(labels[i]["ratings"], methods) for i in ids}
    return {m: {"both": sorted(i for i, pair in scores.items() if all(pair[m])),
                "split": sorted(i for i, pair in scores.items() if len(set(pair[m])) > 1)}
            for m in methods}


def detect(pred, labels, ids, reviewer=None):
    out = {k: [] for k in ("hit", "miss", "false_alarm", "correct_known", "split")}
    for i in sorted(ids):
        truth = [x["decided"] for x in labels[i]["prior"]]
        if len(truth) != 2 or any(type(t) is not bool for t in truth):
            raise ValueError("invalid prior judgment")
        if reviewer is None and truth[0] != truth[1]:
            out["split"].append(i)
            continue
        known = truth[reviewer or 0]
        flag = not pred[i]["D"]["decided"]
        key = ("false_alarm" if flag else "correct_known") if known else ("hit" if flag else "miss")
        out[key].append(i)
    return out


def report(prev, prior, answers, pred, labels, stage, previous):
    verify_history(prior, answers, previous)
    if (prev.keys() & prior.keys() or prev.keys() | prior.keys() != pred.keys()
            or labels.keys() != pred.keys() or stage.keys() != prior.keys()):
        raise ValueError("id sets")
    for i, r in pred.items():
        if type(r["D"]["decided"]) is not bool or r["D"]["id"] != i:
            raise ValueError("invalid prediction")
        if i in stage and (answers[i]["chronology"]["first_test"]["sha"] not in
                           stage[i]["first_test_example"] or r["C"]["id"] != i):
            raise ValueError("stage input")
    return {"old_n": len(prev), "new_n": len(prior),
            "design": {str(reviewer): detect(pred, labels, prev, reviewer)
                       for reviewer in (None, 0, 1)},
            "reused": conditions(labels, prev, "CD"),
            "additional": conditions(labels, prior, "CD"),
            "after_tests": conditions(stage, prior, "DS"),
            "late_design_merge": [i for i, a in answers.items()
                                  if a["chronology"].get("design_merged_at")
                                  and datetime.fromisoformat(a["chronology"]["design_merged_at"]) >
                                  datetime.fromisoformat(a["fixed_at"])]}
