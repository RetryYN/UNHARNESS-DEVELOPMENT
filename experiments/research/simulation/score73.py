"""Score synthetic examples and the separate contrast follow-up."""
from collections import Counter
import json

from vote73 import DIRECTIONS, by_id, cases, data, queries, rank


def grades(judges, columns, max_mark):
    if len(judges) != 2:
        raise ValueError("two judges required")
    rows = []
    for j in judges:
        order = j["order"]
        if (sorted(order) != sorted(columns) or len(j["marks"]) != len(order)
                or len(j["why"]) != len(order)
                or any(not 0 <= m <= max_mark for m in j["marks"])):
            raise ValueError("invalid grades")
        rows.append([j["marks"][order.index(d)] for d in columns])
    return [x if x == y else 0 for x,y in zip(*rows)], sum(x!=y for x,y in zip(*rows))


def score():
    prior = cases()
    truth = by_id(data("answers69.json") + data("answers73.json"))
    check = by_id(data("review73.json"))
    ratings, extra = data("ratings73.json"), data("extra73.json")
    contrasts = by_id(data("contrast73.json"))
    if any(set(d) != set(prior) for d in (ratings,extra,truth,contrasts)):
        raise ValueError("case id mismatch")
    if check.keys() != by_id(queries()).keys():
        raise ValueError("review did not follow margin")
    totals = {k:Counter() for k in ("U","N")}
    rows = []
    for key,(case,proposals) in prior.items():
        target = truth[key]
        if not case["head_at"] <= case["before"] < target.get("first_at",target["fixed_at"]):
            raise ValueError("check timestamps for "+key)
        order, support = rank(case, proposals)
        reviewed = key in check
        i = order[0]
        # The primary reviewer used existing proposals in every reviewed case.
        j = order["ABCD".index(check[key]["choice"])] if reviewed else i
        marks, split = grades(ratings[key], DIRECTIONS, 1)
        alt, divided = grades(extra[key], (*DIRECTIONS,"contrast"), len(target.get("guards",[1])))
        stats = totals[key[0]]
        stats["n"] += 1
        stats["disagree"] += split
        stats["reviewed"] += reviewed
        stats["switched"] += i != j
        for name,mark in zip(DIRECTIONS,marks):
            stats[name] += mark
        stats["rank1"] += marks[i]
        stats["top2"] += any(marks[k] for k in order[:2])
        stats["any4"] += any(marks)
        stats["final"] += marks[j]
        stats["absent"] += not any(marks)
        stats["ranking_loss"] += any(marks) and not marks[i]
        stats["rescue"] += marks[j] > marks[i]
        stats["harm"] += marks[j] < marks[i]
        stats["extra_split"] += divided
        stats["extra_first"] += bool(alt[i])
        stats["contrast"] += bool(alt[4])
        stats["contrast_reviewed"] += reviewed and bool(alt[4])
        stats["different_guard"] += bool(alt[4]) and alt[4] != alt[i]
        # A disputed older hit cannot serve as evidence of novelty.
        old_marks = {m for jg in extra[key] for d,m in zip(jg["order"],jg["marks"])
                     if d != "contrast"}
        stats["new_to_four"] += bool(alt[4]) and alt[4] not in old_marks
        stats["second_low_support"] += bool(alt[order[-1]]) and alt[order[-1]] != alt[i]
        rows.append(dict(id=key, ranked=[DIRECTIONS[k] for k in order],
                         support=[round(support[k],6) for k in order],
                         hits=[d for d,v in zip(DIRECTIONS,marks) if v],
                         reviewed=reviewed, final=DIRECTIONS[j], hit=bool(marks[j]),
                         graded_guards=alt))
    return dict(totals=totals, cases=rows)


if __name__ == "__main__":
    print(json.dumps(score(), ensure_ascii=False, indent=2))
