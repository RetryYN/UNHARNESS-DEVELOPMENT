"""Rank four blind proposals without an answer key. Support is not a probability."""
import json
import unicodedata
from statistics import mean

DIRECTIONS = ("forward", "reverse", "shared", "time")
FIELDS = ("symptom", "design", "downstream")


def data(name):
    """Small artificial voting cohorts. Each call creates independent inputs."""
    keys = ("U1", "N1")
    if name in ("prior69.json", "prior73.json"):
        return [dict(id=keys[name=="prior73.json"], head_at=0, before=1,
                     symptom="queue", design="queue", downstream="wait")]
    if name == "proposals73.json":
        return {k:{d:dict(input=s,expected="") for d,s in
                   zip(DIRECTIONS, ("queue","empty","block","age"))} for k in keys}
    if name in ("answers69.json", "answers73.json"):
        return [dict(id=keys[name=="answers73.json"], fixed_at=2)]
    if name == "review73.json":
        return [dict(id=k, choice="A") for k in keys]
    if name in ("ratings73.json","extra73.json"):
        columns = DIRECTIONS if name == "ratings73.json" else (*DIRECTIONS,"contrast")
        return {k:[dict(order=columns, marks=[int(i==j) for i in range(len(columns))],
                        why=["sample"]*len(columns)) for _ in range(2)] for j,k in enumerate(keys)}
    if name == "contrast73.json":
        return [dict(id=k) for k in keys]
    raise ValueError("unknown synthetic cohort")


def by_id(rows):
    index = {r["id"]: r for r in rows}
    if len(index) != len(rows):
        raise ValueError("duplicate case")
    return index


def grams(s):
    chars = [c for c in unicodedata.normalize("NFKC", s).lower() if c.isalnum()]
    return set(zip(chars, chars[1:]))


def dice(a, b):
    return 2 * len(a & b) / (len(a) + len(b)) if a or b else 0


def rank(case, proposals):
    source = [grams(case[f]) for f in FIELDS]
    candidates = [grams(p["input"] + p["expected"]) for p in proposals]
    if len(candidates) != len(DIRECTIONS):
        raise ValueError("expected four proposals")
    support = []
    for i, a in enumerate(candidates):
        direct = mean(dice(a, s) for s in source)
        agreement = mean(dice(a, b) for j, b in enumerate(candidates) if i != j)
        support.append((direct+agreement)/2)
    order = sorted(range(len(candidates)), key=lambda i: -support[i])
    return order, support


def cases():
    prior = by_id(data("prior69.json") + data("prior73.json"))
    proposals = data("proposals73.json")
    if set(prior) != set(proposals):
        raise ValueError("missing case")
    return {key: (case, [proposals[key][d] for d in DIRECTIONS])
            for key, case in prior.items()}


def request(group):
    queries = []
    for key, (case, proposals) in group.items():
        order, support = rank(case, proposals)
        fields = {k: case[k] for k in FIELDS}
        options = {letter: dict(**proposals[i], support=round(support[i], 6))
                   for letter, i in zip("ABCD", order)}
        margin = support[order[0]] - support[order[1]]
        queries.append((margin, key, dict(id=key, **fields, options=options)))
    return [q for _, _, q in sorted(queries)[:(len(queries)+1)//2]]


def queries():
    rows = cases()
    return [q for group in ("U", "N")
            for q in request({k: v for k, v in rows.items() if k.startswith(group)})]


if __name__ == "__main__":
    print(json.dumps(queries(), ensure_ascii=False, indent=2))
