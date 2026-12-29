"""Require identity evidence on receiver rows only. Forecasts have no ID counters."""
import unharness74 as u


def clean_ids(row):
    return all(type(row.get(k)) is int and row[k] == 0 for k in ("missing", "duplicates"))


def assessment(rows, target, scenarios=None, deadline=u.DEADLINE):
    # Keep unmeasured designs out of the ranking while retaining their explanations.
    excluded = {}
    for name, matrix in rows.items():
        bad = [key+"/identity" for key in scenarios or matrix if not clean_ids(matrix[key])]
        if bad:
            excluded[name] = bad
    result = u.assessment(rows, target, scenarios, deadline)
    if not excluded:
        return result
    eligible = {n:matrix for n,matrix in rows.items() if n not in excluded}
    ranked = u.assessment(eligible, target, scenarios, deadline)
    for key in ("selected","eligible","pareto"):
        result[key] = ranked[key]
    for name, reasons in excluded.items():
        result["missed"][name].extend(reasons)
        result["costs"][name]["missed"] = len(result["missed"][name])
    return result
