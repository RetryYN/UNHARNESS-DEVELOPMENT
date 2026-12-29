"""Score an independent trial using the frozen virtual forecasts."""
from statistics import median

from speed27 import CASES, CALLS, check, predict


def choice(gains):
    return next((n for n in CALLS[1:] if gains[str(n)] >= 15), 4)


def score(forecasts, actual, key, cases=CASES):
    pairs = [(forecasts[c][key][str(n)], actual[c]["gain_pct"][str(n)])
             for c in cases for n in CALLS[1:]]
    qualified = [(p, a) for p, a in pairs if a >= 5]
    selected = [choice(forecasts[c][key]) == choice(actual[c]["gain_pct"]) for c in cases]
    return dict(plans=len(pairs), median_abs_pp=median(abs(p-a) for p, a in pairs),
                improved=len(qualified), within20=sum(abs(p-a) <= .2*a for p,a in qualified),
                cases=len(selected), correct_choice=sum(selected))


def verify(data):
    forecasts = predict(data["runs"], True)
    check(data["forecasts"] == forecasts)
    return forecasts


def report(data, observed):
    forecasts = verify(data)
    actual = predict(observed["runs"], False)
    subsets = {kind: [c for c in CASES if c.startswith(kind)]
               for kind in ("single", "held", "yield")}
    subsets["all"] = list(CASES)
    return dict(actual=actual, scores={
        name: {method: score(forecasts, actual, key, cases)
               for method, key in (("static", "static_pct"), ("virtual", "gain_pct"))}
        for name, cases in subsets.items()})
