"""Finite synthetic decision tables for offline replay."""
from collections import Counter
from itertools import combinations, product
import json
FIELDS = ("kind", "state", "tagged", "adopted", "production")
DOMAIN = (("issues", "pull"), ("OPEN", "CLOSED", "MERGED"), (False, True),
          (False, True), (False, True))



def read(name):
    if name != "matrix69":
        raise ValueError("only synthetic decisions are available")
    rows = []
    for x in product(*DOMAIN):
        kind, state, tag, adopted, production = x
        after = decision(x)
        before = decision(("issues", state, tag, adopted, production))
        if state == "MERGED":
            before = ["unreadable", "invalid"]
        rows.append(dict(zip(FIELDS,x), before=before, after=after))
    return rows


def decision(x):
    kind, state, tag, adopted, production = x
    hold = "OPEN" if state == "OPEN" else "CLOSED"
    if kind == "issues" and state == "MERGED":
        return [hold, "invalid"]
    if not tag:
        return [hold, "outside"]
    ok = kind == "issues" and state == "CLOSED" and adopted and production
    return [hold, "allowed" if ok else "denied"]


def inputs(rows):
    table = {}
    for row in rows:
        x = tuple(row[f] for f in FIELDS)
        if x in table or row["after"] != decision(x):
            raise ValueError(("duplicate or wrong outcome", x))
        table[x] = row
    if table.keys() != set(product(*DOMAIN)):
        raise ValueError("incomplete domain")
    return {k: v for k, v in table.items() if v["after"][1] != "invalid"}


def witnesses(table, axis, stage, consumer):
    return [(x, y) for x, y in combinations(table, 2)
            if x[axis] != y[axis] and x[:axis] + x[axis+1:] == y[:axis] + y[axis+1:]
            and table[x][stage][consumer] != table[y][stage][consumer]]


def projected(keys, t):
    return {(indices, tuple(k[i] for i in indices))
            for indices in combinations(range(len(FIELDS)), t) for k in keys}


def contrast(table):
    result = {}
    for stage, j in product(("before", "after"), range(2)):
        result[stage + ("_hold", "_poc")[j]] = {
            f: len(witnesses(table, i, stage, j)) for i, f in enumerate(FIELDS)}
    changed = [x for x, r in table.items()
               if r["before"][1] == "allowed" and r["after"][1] == "denied"]
    remaining = [x for x in table if x not in changed]
    result["allowed_to_denied"] = changed
    result["without_that_transition"] = {
        t: (len(projected(remaining, t)), len(projected(table, t)))
        for t in range(1, len(FIELDS) + 1)}
    result["changes"] = [sum(r["before"][j] != r["after"][j] for r in table.values())
                         for j in range(2)]
    return result


def review(before_rules, alternatives):
    """Keep unresolved decisions explicit. Never vote on missing outcomes."""
    compatible = {k: v for k, v in alternatives.items()
                  if all(v.get(x) == y for x, y in before_rules.items())}
    if not compatible:
        raise ValueError("no candidate matches the supplied requirements")
    keys = set().union(*(r.keys() for r in compatible.values()))
    if any(set(v) != keys for v in compatible.values()):
        raise ValueError("candidate domain mismatch")
    result = {}
    for k in sorted(keys):
        values = sorted(set(v[k] for v in compatible.values()))
        result[k] = dict(options=values, needs_decision=len(values) > 1)
    return result


def portfolios():
    """Each tuple contains input, expected, corrected, initial and overbroad output."""
    return {
        "approval": [("base", True, True, False, True),
                     ("no evidence", False, False, False, True),
                     ("stale evidence", False, False, False, True)],
        "visibility": [("base", "read", "read", "deny", "read"),
                       ("unavailable", "deny", "deny", "deny", "read"),
                       ("readable", "read", "read", "deny", "read")],
    }


def budget(cases, existing, strategy):
    totals = Counter()
    counts = {}
    for key, rows in cases.items():
        stats = Counter()
        base, *variants = rows
        previous = [base] if existing else []
        for probe in variants:
            choices = {"repeat": [base], "change": [probe],
                       "adapt": [probe] if existing else [base], "two": [base, probe]}
            selected = previous + choices[strategy]
            fixed, original, broad = [any(t[i] != t[1] for t in selected) for i in (2, 3, 4)]
            stats.update(n=1, false_alarm=int(fixed), original=int(original),
                         broad=int(broad), both=int(original and broad))
        counts[key] = stats["both"]
        totals.update(stats)
    return dict(**totals, by_case=counts, possible=sum(v > 0 for v in counts.values()))


def report():
    table = inputs(read("matrix69"))
    cases = portfolios()
    options = {"drop": {"normal": "outside", "tagged": "outside"},
               "preserve": {"normal": "outside", "tagged": "denied"}}
    return {"usable": len(table), "contrast": contrast(table),
            "before_ruling": review({"normal": "outside"}, options),
            "after_ruling": review({"normal": "outside", "tagged": "denied"}, options),
            "budget": {e: {s: budget(cases, e == "present", s)
                           for s in ("repeat", "change", "adapt", "two")}
                       for e in ("absent", "present")}}


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
