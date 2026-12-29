"""Freeze cases from a design, then try one weakened copy and the original candidate."""
from copy import deepcopy
from itertools import islice, product

import engine


# Exhaust the small snapshots. Larger inputs get explicit, bounded samples.
MAX_BITS = 10
BOUNDARY_LIMIT = 64
RULE_LIMIT = 16


def _subsets(values):
    for flags in product((False, True), repeat=len(values)):
        yield [v for v, present in zip(values, flags) if present]


def _expected(pack, evidence, unavailable):
    """Declarative oracle. Does not call the candidate's routing or counting logic."""
    down = set(unavailable)
    entry = None
    if not down.intersection(pack["common"]):
        entry = next((key for key, needs in pack["entries"].items() if not down.intersection(needs)), None)
    by_kind = {}
    for fact in evidence:
        if fact["target"] == "sample" and fact["revision"] == 2:
            by_kind.setdefault(fact["kind"], set()).add(fact["key"])
    enough = all(len(by_kind.get(r["kind"], set()).intersection(r["keys"])) >= r["minimum"]
                 for r in pack["rules"])
    return {"status": "ready" if enough and entry is not None else "hold", "entry": entry}


def _matrix(atoms, conditions, quorum, exhaustive):
    if exhaustive:
        for evidence in _subsets(atoms):
            for outage in _subsets(conditions):
                yield evidence, outage
        return
    yield [], []
    yield atoms, []
    yield quorum, conditions
    # Interleave evidence boundaries and outages to exercise both under the cap.
    for i in range(max(len(quorum), len(conditions))):
        if i < len(quorum):
            yield quorum[:i] + quorum[i+1:], []
        if i < len(conditions):
            yield quorum, [conditions[i]]


def _unknown(rule):
    allowed = set(rule["keys"])
    key = "unlisted"
    while key in allowed:
        key += "_"
    return key


def _supplement(rules, quorum):
    yield "duplicate", quorum + quorum
    for rule in rules[:RULE_LIMIT]:
        removed = next(f for f in quorum if f["kind"] == rule["kind"])
        rest = [f for f in quorum if f != removed]
        yield "late", rest + [dict(removed, revision=1)]
        yield "other", rest + [dict(removed, target="other")]
        yield "unlisted", rest + [dict(removed, key=_unknown(rule))]
        if rule["minimum"] > 1:
            yield "duplicate-short", rest + [next(f for f in rest if f["kind"] == rule["kind"])]


def specifications(pack):
    """Produce executable inputs and expected outputs before observing any result."""
    engine.validate(pack)
    atoms, quorum = [], []
    for r in pack["rules"]:
        group = [dict(target="sample", revision=2, kind=r["kind"], key=k) for k in r["keys"]]
        atoms.extend(group)
        quorum.extend(group[:r["minimum"]])
    conditions = sorted(pack["labels"])
    exhaustive = len(atoms) + len(conditions) <= MAX_BITS
    cases = []

    def add(kind, evidence, unavailable):
        inputs = dict(target="sample", revision=2, evidence=[dict(f) for f in evidence],
                      unavailable=list(unavailable))
        cases.append({"id": f"{pack['id']}/v{pack['revision']}/{kind}-{len(cases)+1:04d}",
                      "kind": kind, "input": inputs, "expected": _expected(pack, evidence, unavailable)})

    grid = _matrix(atoms, conditions, quorum, exhaustive)
    if not exhaustive:
        grid = islice(grid, BOUNDARY_LIMIT)
    for evidence, down in grid:
        add("matrix", evidence, down)
    size = len(cases)
    for kind, evidence in _supplement(pack["rules"], quorum):
        add(kind, evidence, [])
    return {"mode": "exhaustive" if exhaustive else "boundary", "matrix": size,
            "supplemental": len(cases) - size, "total": len(cases), "cases": cases}


def _weaken(pack):
    """Mutate one constraint only. Never change the source or generate new oracles here."""
    candidate = deepcopy(pack)
    rule = candidate["rules"][0]
    keys = rule["keys"]
    if rule["minimum"] == 1:
        keys.append(_unknown(rule))
        label = f"{rule['label']}で未登録の証拠を許可"
    elif rule["minimum"] == len(keys):
        key = keys.pop((len(keys) - 1) // 2)
        rule["minimum"] -= 1
        label = f"{rule['label']}の {key} を不要に変更"
    else:
        rule["minimum"] -= 1
        label = f"{rule['label']}の下限を{rule['minimum']}件に緩和"
    return candidate, label


def _actual(pack, case):
    answer = engine.decide(pack, **deepcopy(case["input"]))
    return {"status": answer["status"], "entry": answer.get("entry")}


def derive(pack):
    report = specifications(pack)
    mutant, label = _weaken(pack)
    witness = None
    mismatches = []
    for row in report["cases"]:
        red = _actual(mutant, row) if witness is None else None
        actual = _actual(pack, row)
        row.update(actual=actual, match=(actual == row["expected"]))
        if not row["match"]:
            mismatches.append(row["id"])
        elif red is not None and red != row["expected"]:
            witness = row["id"]
            row["mutant"] = red

    # Do not credit the mutation for an example already failing on the original.
    passed = {c["label"] for c in engine.check_examples(pack) if c["match"]}
    failures = [c["label"] for c in engine.check_examples(mutant) if c["label"] in passed and not c["match"]]
    report.update(passed=report["total"] - len(mismatches), mismatches=mismatches,
                  red={"label": label, "detected": witness is not None, "witness": witness,
                       "examplesDetected": bool(failures), "exampleFailures": failures})
    return report
