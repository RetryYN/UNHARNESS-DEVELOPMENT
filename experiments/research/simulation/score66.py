"""Vote-based evaluation of synthetic forecasts only."""
from collections import Counter
from datetime import datetime
import json


def read(name):
    rows = []
    if name == "answers63":
        return rows
    for i, kind in enumerate(("運用", "試験", "レビュー")):
        key = "EMR"[i] + "01"
        if name == "cases66":
            row = dict(kind=kind, stamp="2000-01-01", at="2000-01-02",
                       sha="base", refs=[dict(lines=[1])])
        elif name == "predictions66":
            row = {m:dict(ref=(1,1), phase="T" if j >= i else "D",
                          target="sample", action="change", check="verify")
                   for j,m in enumerate("ABC")}
        elif name == "answers66":
            row = dict(pr=i, fix="synthetic-" + key, fixed_at="2000-01-03", merged="2000-01-04",
                       phase="T", audit=dict(source=True,probe=False),
                       votes={m:[(1,1,"K"),(1,1,"K")] for m in "ABC"},
                       checks={m:(1,1) for m in "ABC"})
        else:
            raise ValueError("unknown sample")
        rows.append(dict(row,id=key))
    return rows


def index(rows, field="id"):
    out = {r[field]: r for r in rows}
    if len(out) != len(rows):
        raise ValueError("duplicate " + field)
    return out


def check_history(answers, cases, old):
    for field in ("pr", "fix"):
        if set(index(answers, field)).intersection(o.get(field) for o in old):
            raise ValueError("previous " + field)
    for a in answers:
        c = cases[a["id"]]
        stamp, at, fixed, merged = (datetime.fromisoformat(s.replace("Z", "+00:00"))
                                    for s in (c["stamp"], c["at"], a["fixed_at"], a["merged"]))
        if not stamp <= at < fixed <= merged or c["sha"] == a["fix"]:
            raise ValueError("order " + a["id"])


def judge(forecast, phase, votes, checks):
    (t1, a1, g1), (t2, a2, g2) = votes
    h1, h2 = checks
    if not ({t1, t2, a1, a2, h1, h2} <= {0, 1} and {g1, g2} <= set("KXMN")
            and phase in set("SDBTOW") and forecast["phase"] in set("SDBTOWU")):
        raise ValueError("invalid vote")
    match = forecast["phase"] == phase
    active = forecast["phase"] != "U"
    guard = (g1 if g1 == g2 else "?") if active else "U"
    return dict(phase=match, target=bool(match and t1 and t2),
                full=bool(match and t1 and t2 and a1 and a2),
                any_full=bool(match and ((t1 and a1) or (t2 and a2))),
                guard=guard, any_x=active and "X" in (g1, g2),
                test=bool(h1 and h2), test_split=h1 != h2,
                target_split=t1 != t2, action_split=a1 != a2,
                chars=sum(len(forecast[k]) for k in ("target", "action", "check")),
                extra=len(forecast.get("rule", "")))


def evaluate():
    cases, predictions = (index(read(f)) for f in ("cases66","predictions66"))
    answers = read("answers66")
    if not cases.keys() == predictions.keys() == index(answers).keys():
        raise ValueError("case sets")
    check_history(answers, cases, read("answers63"))
    out = {}
    for a in answers:
        key = a["id"]
        c, p = cases[key], predictions[key]
        doc, line = p["C"]["ref"]
        if not 1 <= doc <= len(c["refs"]) or line not in c["refs"][doc-1]["lines"]:
            raise ValueError("missing line " + key)
        out[key] = dict(kind=c["kind"], audit=a["audit"])
        for m in "ABC":
            out[key][m] = judge(p[m], a["phase"], a["votes"][m], a["checks"][m])
    return out


def summarize(rows, m):
    selected = [r[m] for r in rows]
    counts = Counter(r["guard"] for r in selected)
    totals = {k: sum(r[k] for r in selected) for k in selected[0] if k != "guard"}
    return dict(n=len(rows), **totals, guards=dict(counts),
                rated=sum(counts[g] for g in "KXM"))


def compare(data, key):
    groups = {"both": [], "B": [], "C": [], "neither": []}
    for case, row in data.items():
        b, c = row["B"][key], row["C"][key]
        groups["both" if b and c else "B" if b else "C" if c else "neither"].append(case)
    return groups


def report(data):
    stats = {}
    for label in ("all", "運用", "試験", "レビュー", "E", "M", "R"):
        subset = [row for i, row in data.items()
                  if label in ("all", row["kind"], i[0])]
        stats[label] = {m: summarize(subset, m) for m in "ABC"}
    stats["paired"] = {key: compare(data, key) for key in ("full", "test")}
    stats["audit"] = {k: [i for i, row in data.items() if row["audit"][k]]
                      for k in ("source", "probe")}
    return stats


if __name__ == "__main__":
    print(json.dumps(report(evaluate()), ensure_ascii=False, indent=2))
