"""Synthetic candidate. Compare required axes and consumers without turning missing evidence into 'unaffected'."""


def compare_axes(requirements, facts, *, impact_requested=False, history=()):
    """A requirement is {"axis", "when", "expected"}. A fact is {"axis", "value", "scope"}."""
    states, findings = {}, []
    for need in requirements:
        axis = need["axis"]
        if need["when"] == "impact" and not impact_requested:
            states[axis] = "not_applicable"
            continue
        values = {f["value"] for f in facts if f["axis"] == axis}
        if not values:
            states[axis] = "unknown"
            # An older record may explain the gap. It never fills it.
            findings.append("only_previous_version" if axis in history else "missing_fact")
        elif len(values) > 1:
            states[axis] = "conflict"
            findings.append("conflicting_facts")
        else:
            states[axis] = "match" if values == {need["expected"]} else "different"
    return {"states": states, "findings": findings}


def compare_impacts(consumers, deltas, evidence, scope):
    """Every consumer needs evidence for every change in the same scope before it counts as unaffected."""
    groups = {"affected": [], "unaffected": [], "unknown": []}
    for consumer in consumers:
        found = {e["delta"]: e["affected"] for e in evidence
                 if e["consumer"] == consumer and e["scope"] == scope and e["delta"] in deltas}
        if any(found.values()):
            groups["affected"].append(consumer)
        elif deltas and set(found) == set(deltas):
            groups["unaffected"].append(consumer)
        else:
            groups["unknown"].append(consumer)
    return groups
